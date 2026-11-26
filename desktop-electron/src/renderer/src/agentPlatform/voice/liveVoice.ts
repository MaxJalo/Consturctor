import { platformUrl } from '../api/client'

/**
 * Голосовой разговор с Gemini Live через прокси платформы (/api/v1/platform/voice/live):
 * микрофон уходит PCM 16 кГц, ответ приходит PCM 24 кГц.
 *
 * Gemini генерирует речь быстрее, чем она звучит: длинный ответ целиком лежит в очереди воспроизведения,
 * когда сервер уже считает ход законченным и interrupted не пришлёт. Поэтому перебивание ловится и здесь:
 * голос человека в микрофоне сразу глушит воспроизведение, остаток хода отбрасывается.
 */

const INPUT_RATE = 16000
const OUTPUT_RATE = 24000
/** 64 мс на кадр: перебивание замечается быстро. */
const MIC_FRAME = 1024
const SETUP_TIMEOUT_MS = 12000
const MAX_RETRIES = 4
/** RMS кадра микрофона, начиная с которого это речь человека (после шумо- и эхоподавления браузера). */
const VOICE_RMS = 0.025
/** Столько кадров подряд с речью (~250 мс) — человек перебивает, а не кашлянул. */
const BARGE_FRAMES = 4
/** Сообщения приложения ждут паузы: человек молчит столько и модель не говорит. */
const QUIET_MS = 1200
/** Микрофон хранится столько: из него вырезается реплика для распознавания по-русски. */
const RECENT_MS = 30_000
/** RMS кадра, с которого считаем, что человек начал говорить (тише, чем порог перебивания). */
const SPEECH_RMS = 0.01
/** Первые слова звучат раньше, чем Gemini присылает первый кусок их расшифровки. */
const SPEECH_LOOKBACK_MS = 5000
const SPEECH_FALLBACK_MS = 2500
const SPEECH_PREROLL_MS = 400

export type VoiceState = 'connecting' | 'listening' | 'speaking' | 'error' | 'closed'

export interface FunctionCall {
  id: string
  name: string
  args: Record<string, unknown>
}

export interface FunctionDeclaration {
  name: string
  description: string
  parameters?: Record<string, unknown>
}

export interface VoiceConfig {
  model: string
  voice: string
  systemInstruction: string
  /** Дописывается к инструкции при каждом подключении: диалог с агентом и последние реплики разговора. */
  context: () => string
  tools: FunctionDeclaration[]
}

export interface VoiceHandlers {
  state: (state: VoiceState, detail?: string) => void
  /**
   * Распознанная речь: who — человек или модель; final — реплика закончена.
   * utterance — номер реплики человека: её текст может прийти позже ответа модели.
   */
  caption: (who: 'user' | 'bot', text: string, final: boolean, utterance?: number) => void
  toolCall: (call: FunctionCall) => Promise<Record<string, unknown>>
  /** Записать реплику по-русски (WAV в base64). */
  transcribe?: (wavBase64: string) => Promise<string>
}

interface MicFrame {
  at: number
  rms: number
  pcm: Int16Array
}

/** Gemini Live сам угадывает язык расшифровки и путает русскую речь с испанской или португальской. */
export function looksRussian(text: string): boolean {
  const cyrillic = (text.match(/[а-яё]/gi) || []).length
  const latin = (text.match(/[a-z]/gi) || []).length
  return cyrillic > 0 && cyrillic >= latin
}

function wavBase64(frames: Int16Array[], rate: number): string {
  const samples = frames.reduce((sum, frame) => sum + frame.length, 0)
  const bytes = new Uint8Array(44 + samples * 2)
  const view = new DataView(bytes.buffer)
  const ascii = (offset: number, text: string): void => {
    for (let index = 0; index < text.length; index += 1) view.setUint8(offset + index, text.charCodeAt(index))
  }
  ascii(0, 'RIFF')
  view.setUint32(4, 36 + samples * 2, true)
  ascii(8, 'WAVE')
  ascii(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, rate, true)
  view.setUint32(28, rate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  ascii(36, 'data')
  view.setUint32(40, samples * 2, true)
  let offset = 44
  for (const frame of frames) {
    for (let index = 0; index < frame.length; index += 1) {
      view.setInt16(offset, frame[index], true)
      offset += 2
    }
  }
  return toBase64(bytes)
}

function toBase64(bytes: Uint8Array): string {
  let binary = ''
  for (let index = 0; index < bytes.length; index += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(index, index + 0x8000))
  }
  return btoa(binary)
}

function fromBase64(data: string): Int16Array {
  const binary = atob(data)
  const bytes = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index)
  return new Int16Array(bytes.buffer, 0, bytes.length >> 1)
}

function level(analyser: AnalyserNode | null, buffer: Uint8Array<ArrayBuffer>): number {
  if (!analyser) return 0
  analyser.getByteTimeDomainData(buffer)
  let sum = 0
  for (const value of buffer) {
    const centered = (value - 128) / 128
    sum += centered * centered
  }
  return Math.min(1, Math.sqrt(sum / buffer.length) * 4)
}

export class LiveVoice {
  private ws: WebSocket | null = null
  private ready = false
  private closed = false
  private retries = 0
  private refreshing = false
  private slimSetup = false
  private queue: string[] = []
  private mic: MediaStream | null = null
  private micCtx: AudioContext | null = null
  private micAnalyser: AnalyserNode | null = null
  private outCtx: AudioContext | null = null
  private outAnalyser: AnalyserNode | null = null
  private playing = new Set<AudioBufferSourceNode>()
  private playhead = 0
  private userText = ''
  private botText = ''
  private meter = new Uint8Array(new ArrayBuffer(512))
  /** Ход модели ещё идёт на сервере: от первого кусочка ответа до turnComplete / interrupted. */
  private turnOpen = false
  /** Человек перебил посреди хода — остаток этого хода не играем. */
  private dropTurn = false
  private loudFrames = 0
  private lastVoiceAt = 0
  private pending: { text: string; tag: string }[] = []
  private recent: MicFrame[] = []
  private transcriptStartedAt = 0
  private utterance = 0
  muted = false

  constructor(
    private readonly config: VoiceConfig,
    private readonly handlers: VoiceHandlers
  ) {}

  async start(): Promise<void> {
    this.handlers.state('connecting')
    this.mic = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    })
    this.outCtx = new AudioContext({ sampleRate: OUTPUT_RATE })
    this.outAnalyser = this.outCtx.createAnalyser()
    this.outAnalyser.fftSize = 512
    this.outAnalyser.connect(this.outCtx.destination)
    this.startMic(this.mic)
    await this.connect()
  }

  /** Громкость для волны: человек или модель, что громче. */
  levels(): { input: number; output: number } {
    return {
      input: this.muted ? 0 : level(this.micAnalyser, this.meter),
      output: this.playing.size ? level(this.outAnalyser, this.meter) : 0
    }
  }

  /**
   * Сообщение приложения (итог работы, ход работы): модель отвечает на него голосом. Уходит в паузу —
   * иначе текст посреди речи человека или модели обрывает её. Сообщение с тем же tag, ещё ждущее
   * паузы, заменяется новым: устаревший ход работы не нужен.
   */
  say(text: string, tag = ''): void {
    if (tag) this.drop(tag)
    this.pending.push({ text, tag })
    this.flushPending()
  }

  /** Снять ещё не отправленные сообщения с этим tag. */
  drop(tag: string): void {
    this.pending = this.pending.filter((item) => item.tag !== tag)
  }

  private flushPending(): void {
    if (!this.pending.length || !this.ready || this.playing.size || this.turnOpen || this.userText) return
    if (Date.now() - this.lastVoiceAt < QUIET_MS) return
    const text = this.pending.splice(0).map((item) => item.text).join('\n\n')
    this.send({ realtimeInput: { text } })
  }

  private bargeIn(): void {
    if (!this.playing.size) return
    if (this.turnOpen) this.dropTurn = true
    this.stopPlayback()
    this.flushBot()
  }

  setMuted(muted: boolean): void {
    this.muted = muted
    if (muted) this.send({ realtimeInput: { audioStreamEnd: true } }, false)
  }

  close(): void {
    this.closed = true
    this.stopPlayback()
    const ws = this.ws
    this.ws = null
    if (ws) ws.close()
    this.mic?.getTracks().forEach((track) => track.stop())
    void this.micCtx?.close()
    void this.outCtx?.close()
    this.mic = null
    this.micCtx = null
    this.outCtx = null
    this.recent = []
    this.handlers.state('closed')
  }

  private startMic(stream: MediaStream): void {
    const ctx = new AudioContext({ sampleRate: INPUT_RATE })
    const source = ctx.createMediaStreamSource(stream)
    const analyser = ctx.createAnalyser()
    analyser.fftSize = 512
    const processor = ctx.createScriptProcessor(MIC_FRAME, 1, 1)
    processor.onaudioprocess = (event) => {
      if (this.muted || !this.ready) {
        this.loudFrames = 0
        this.flushPending()
        return
      }
      const input = event.inputBuffer.getChannelData(0)
      const pcm = new Int16Array(input.length)
      let energy = 0
      for (let index = 0; index < input.length; index += 1) {
        const sample = Math.max(-1, Math.min(1, input[index]))
        energy += sample * sample
        pcm[index] = sample < 0 ? sample * 0x8000 : sample * 0x7fff
      }
      const rms = Math.sqrt(energy / input.length)
      this.remember(pcm, rms)
      if (rms >= VOICE_RMS) {
        this.loudFrames += 1
        if (this.loudFrames >= BARGE_FRAMES) {
          this.lastVoiceAt = Date.now()
          this.bargeIn()
        }
      } else {
        this.loudFrames = 0
      }
      this.flushPending()
      this.send(
        { realtimeInput: { audio: { mimeType: `audio/pcm;rate=${INPUT_RATE}`, data: toBase64(new Uint8Array(pcm.buffer)) } } },
        false
      )
    }
    const silent = ctx.createGain()
    silent.gain.value = 0
    source.connect(analyser)
    source.connect(processor)
    processor.connect(silent)
    silent.connect(ctx.destination)
    this.micCtx = ctx
    this.micAnalyser = analyser
  }

  private async connect(): Promise<void> {
    if (this.closed) return
    this.ready = false
    const base = await platformUrl()
    const ws = new WebSocket(`${base.replace(/^http/, 'ws')}/api/v1/platform/voice/live`)
    this.ws = ws
    const timer = window.setTimeout(() => {
      if (this.ws === ws && !this.ready) ws.close()
    }, SETUP_TIMEOUT_MS)
    ws.onopen = () => ws.send(JSON.stringify({ setup: this.setup() }))
    ws.onmessage = (event) => {
      const text = typeof event.data === 'string' ? event.data : new TextDecoder().decode(event.data as ArrayBuffer)
      try {
        this.onMessage(JSON.parse(text))
      } catch {
        /* не JSON — пропускаем */
      }
    }
    ws.binaryType = 'arraybuffer'
    ws.onclose = (event) => {
      window.clearTimeout(timer)
      if (this.ws !== ws || this.closed) return
      const wasReady = this.ready
      this.ready = false
      this.stopPlayback()
      const reason = event.reason ? `: ${event.reason}` : ''
      // Отказ рукопожатия (ключ, сеть) сервер уже объяснил. Отказ setup — одна попытка без лишних полей.
      if (!wasReady && !this.refreshing) {
        if (!this.slimSetup && event.code < 4500) {
          this.slimSetup = true
          void this.connect()
          return
        }
        this.handlers.state(
          'error',
          event.reason
            ? `Gemini: ${event.reason}`
            : `Gemini Live не принял соединение (код ${event.code})`
        )
        return
      }
      this.retries += 1
      if (this.retries > MAX_RETRIES) {
        this.handlers.state('error', `Связь с Gemini Live потеряна${reason}`)
        return
      }
      this.refreshing = true
      this.handlers.state('connecting')
      window.setTimeout(() => void this.connect(), Math.min(1000 * 2 ** (this.retries - 1), 8000))
    }
  }

  private setup(): Record<string, unknown> {
    const model = this.config.model.startsWith('models/') ? this.config.model : `models/${this.config.model}`
    const generationConfig: Record<string, unknown> = { responseModalities: ['AUDIO'] }
    if (!this.slimSetup && this.config.voice) {
      generationConfig.speechConfig = { voiceConfig: { prebuiltVoiceConfig: { voiceName: this.config.voice } } }
    }
    const context = this.config.context().trim()
    const instruction = context ? `${this.config.systemInstruction}\n\n${context}` : this.config.systemInstruction
    const setup: Record<string, unknown> = {
      model,
      generationConfig,
      systemInstruction: { parts: [{ text: instruction }] }
    }
    // Короткий повтор: без tools и транскрипции. Аудио только в generationConfig —
    // поле responseModalities в корне setup Live API не принимает.
    if (this.slimSetup) {
      return {
        model,
        generationConfig: { responseModalities: ['AUDIO'] },
        systemInstruction: { parts: [{ text: instruction }] }
      }
    }
    return {
      ...setup,
      tools: [{ functionDeclarations: this.config.tools }],
      inputAudioTranscription: {},
      outputAudioTranscription: {},
      contextWindowCompression: { slidingWindow: {} }
    }
  }

  private onMessage(message: Record<string, any>): void {
    if (message.setupComplete) {
      this.ready = true
      this.turnOpen = false
      this.dropTurn = false
      this.handlers.state('listening')
      this.refreshing = false
      for (const item of this.queue.splice(0)) this.ws?.send(item)
      return
    }
    if (message.goAway) {
      // Сеанс, в котором уже был звук, Gemini не возобновляет — начинаем новый, разговор уходит в инструкцию.
      this.retries = 0
      this.refreshing = true
      const old = this.ws
      this.ws = null
      if (old) {
        old.onclose = null
        old.close()
      }
      this.handlers.state('connecting')
      void this.connect()
      return
    }
    if (message.toolCall) {
      for (const call of message.toolCall.functionCalls || []) void this.runTool(call)
    }
    const content = message.serverContent
    if (!content) return
    if (content.interrupted) {
      this.stopPlayback()
      this.flushBot()
    }
    if (content.inputTranscription?.text) {
      this.lastVoiceAt = Date.now()
      this.flushBot()
      if (!this.userText) {
        this.transcriptStartedAt = Date.now()
        this.utterance += 1
      }
      this.userText += content.inputTranscription.text
      this.handlers.caption('user', this.shownUserText(), false, this.utterance)
    }
    if (content.outputTranscription?.text && !this.dropTurn) {
      this.flushUser()
      this.botText += content.outputTranscription.text
      this.handlers.caption('bot', this.botText, false)
    }
    const parts = content.modelTurn?.parts || []
    if (parts.length) this.turnOpen = true
    for (const part of parts) {
      const data = part.inlineData
      if (data?.data && String(data.mimeType || '').startsWith('audio/') && !this.dropTurn) this.play(data.data)
    }
    if (content.turnComplete || content.generationComplete) {
      this.flushUser()
      if (content.turnComplete) this.flushBot()
    }
    if (content.turnComplete || content.interrupted) {
      this.turnOpen = false
      this.dropTurn = false
      this.flushPending()
    }
  }

  private shownUserText(): string {
    const text = this.userText.trim()
    return looksRussian(text) || !this.handlers.transcribe ? text : 'Распознаю…'
  }

  private flushUser(): void {
    const text = this.userText.trim()
    this.userText = ''
    if (!text) return
    const utterance = this.utterance
    const transcribe = this.handlers.transcribe
    if (looksRussian(text) || !transcribe) {
      this.handlers.caption('user', text, true, utterance)
      return
    }
    const audio = this.utteranceAudio()
    if (!audio) {
      this.handlers.caption('user', text, true, utterance)
      return
    }
    this.handlers.caption('user', 'Распознаю…', false, utterance)
    void transcribe(audio)
      .then((russian) => russian.trim() || text)
      .catch(() => text)
      .then((final) => {
        if (!this.closed) this.handlers.caption('user', final, true, utterance)
      })
  }

  private remember(pcm: Int16Array, rms: number): void {
    const now = Date.now()
    this.recent.push({ at: now, rms, pcm })
    while (this.recent.length && now - this.recent[0].at > RECENT_MS) this.recent.shift()
  }

  /** Реплика человека: от первого громкого кадра перед расшифровкой до этой минуты. */
  private utteranceAudio(): string {
    const anchor = this.transcriptStartedAt || Date.now()
    const spoken = this.recent.find(
      (frame) => frame.at >= anchor - SPEECH_LOOKBACK_MS && frame.at <= anchor && frame.rms >= SPEECH_RMS
    )
    const from = (spoken ? spoken.at : anchor - SPEECH_FALLBACK_MS) - SPEECH_PREROLL_MS
    const frames = this.recent.filter((frame) => frame.at >= from).map((frame) => frame.pcm)
    return frames.length ? wavBase64(frames, INPUT_RATE) : ''
  }

  private flushBot(): void {
    if (!this.botText.trim()) return
    this.handlers.caption('bot', this.botText.trim(), true)
    this.botText = ''
  }

  private async runTool(call: { id: string; name: string; args?: Record<string, unknown> }): Promise<void> {
    let response: Record<string, unknown>
    try {
      response = await this.handlers.toolCall({ id: call.id, name: call.name, args: call.args || {} })
    } catch (reason) {
      response = { ok: false, error: reason instanceof Error ? reason.message : String(reason) }
    }
    this.send({ toolResponse: { functionResponses: [{ id: call.id, name: call.name, response }] } })
  }

  private play(data: string): void {
    const ctx = this.outCtx
    if (!ctx || !this.outAnalyser) return
    const pcm = fromBase64(data)
    if (!pcm.length) return
    const buffer = ctx.createBuffer(1, pcm.length, OUTPUT_RATE)
    const channel = buffer.getChannelData(0)
    for (let index = 0; index < pcm.length; index += 1) channel[index] = pcm[index] / 0x8000
    const source = ctx.createBufferSource()
    source.buffer = buffer
    source.connect(this.outAnalyser)
    const at = Math.max(ctx.currentTime, this.playhead)
    source.start(at)
    this.playhead = at + buffer.duration
    this.playing.add(source)
    if (this.playing.size === 1) this.handlers.state('speaking')
    source.onended = () => {
      this.playing.delete(source)
      if (this.playing.size) return
      if (this.ready) this.handlers.state('listening')
      this.flushPending()
    }
  }

  private stopPlayback(): void {
    for (const source of this.playing) {
      source.onended = null
      try {
        source.stop()
      } catch {
        /* уже остановлен */
      }
    }
    this.playing.clear()
    this.playhead = 0
    if (this.ready) this.handlers.state('listening')
  }

  private send(payload: unknown, queue = true): void {
    const text = JSON.stringify(payload)
    if (this.ready && this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(text)
    } else if (queue && !this.closed) {
      this.queue.push(text)
      if (this.queue.length > 30) this.queue.shift()
    }
  }
}
