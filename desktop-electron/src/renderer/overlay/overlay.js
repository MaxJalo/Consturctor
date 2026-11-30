'use strict'

const $ = (selector) => document.querySelector(selector)

// ---------- transport: the Constructor backend (/api/v1/bp) and the Electron main process ----------

const bridge = window.api.observe
const PING_MS = 20000
const EVENTS_POLL_MS = 700
const conn = { backendUrl: '', token: '', sessionId: '', seq: 0 }
const eventListeners = []

async function http(method, path, body, { raw = false, contentType = '' } = {}) {
  const headers = { Authorization: `Bearer ${conn.token}` }
  let payload
  if (raw) {
    payload = body
    headers['Content-Type'] = contentType || 'application/octet-stream'
  } else if (body !== undefined) {
    payload = JSON.stringify(body)
    headers['Content-Type'] = 'application/json'
  }
  const response = await fetch(`${conn.backendUrl}/api/v1/bp${path}`, { method, headers, body: payload })
  let data = null
  try {
    data = await response.json()
  } catch {
    data = null
  }
  if (!response.ok) {
    const detail = data && data.detail
    throw new Error((typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : '') || `Ошибка сервера (${response.status})`)
  }
  return data
}

function sessionPath(action) {
  return `/sessions/${encodeURIComponent(conn.sessionId)}/${action}`
}

const RPC_ROUTES = {
  'session.recording': 'recording',
  'session.screen': 'screen',
  'session.tool': 'tool',
  'session.utter': 'utter',
  'session.confirm': 'confirm',
  'session.skip': 'skip',
  'session.demoStart': 'demo-start',
  'session.demoEnd': 'demo-end'
}

function base64Bytes(base64) {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return bytes
}

async function stopServerSession(videoBytes) {
  if (!conn.sessionId) return
  try {
    await http('POST', sessionPath('stop'), { videoBytes: videoBytes || 0 })
  } catch {
    // the server watchdog closes an abandoned session on its own
  }
}

const ipc = {
  rpc: (method, params) => {
    const route = RPC_ROUTES[method]
    if (!route) return Promise.reject(new Error(`Неизвестный вызов ${method}`))
    const { sessionId: _sessionId, ...body } = params || {}
    return http('POST', sessionPath(route), body)
  },
  onEvent: (callback) => eventListeners.push(callback),
  observe: {
    finish: async () => {
      try {
        return { ok: true, result: await http('POST', sessionPath('finish')) }
      } catch (error) {
        return { ok: false, error: error.message }
      }
    },
    stop: async (videoBytes) => {
      await stopServerSession(videoBytes)
      await bridge.close()
    },
    resize: (height) => bridge.resize(height),
    chunk: async (data) => {
      const reply = await http('POST', sessionPath('chunk'), data, { raw: true, contentType: 'video/webm' })
      return Number(reply && reply.bytes) || 0
    },
    frame: async (name, base64) => {
      const reply = await http('POST', `${sessionPath('frame')}?name=${encodeURIComponent(name)}`, base64Bytes(base64), {
        raw: true,
        contentType: 'image/jpeg'
      })
      return (reply && reply.name) || ''
    },
    showMain: () => bridge.showMain(),
    started: () => bridge.started(),
    failed: async (reason) => {
      await stopServerSession(0)
      await bridge.failed(reason)
    }
  }
}

async function pollEvents() {
  if (!conn.sessionId) return
  try {
    const reply = await http('GET', `${sessionPath('events')}?since=${conn.seq}`)
    conn.seq = Number(reply.seq) || conn.seq
    for (const message of reply.events || []) {
      for (const callback of eventListeners) callback(message)
    }
    if (reply.alive === false && state.recording && !state.stopping) {
      showError('Сервер завершил сеанс наблюдения — сохраняю запись.')
      stopAll()
    }
  } catch {
    // transient network trouble: try again on the next tick
  }
}

const FRAME_MS = 1000
// Unchanged screen without new actions: still send a frame now and then so Gemini keeps the context.
const IDLE_FRAME_MS = 6000
const FRAME_MAX_WIDTH = 1280
// All monitors are stitched side by side into one recording no wider than this.
const COMPOSITE_MAX_WIDTH = 2560
const COMPOSITE_MAX_HEIGHT = 1440
const EVENTS_MS = 2500
const RECORD_FPS = 15
const CHUNK_MS = 5000
// The backend judges the stage and the moment for a question by the latest frame and screen stability.
const SCREEN_PUSH_MS = 2000
const SCREEN_FRAME_MS = 4000
// End of an utterance: no new words for this long.
const UTTER_PAUSE_MS = 1600
// An unfinished thought waits for its continuation, then is processed as is.
const INCOMPLETE_WAIT_MS = 7000
const VOICE_YES = /^((да|верно|правильно|относится|подтверждаю)[.!,\s]*)+$/i
const VOICE_NO = /^(нет|неверно|не\s+относится)[.!,\s]*$/i
const CAPTURE_TIMEOUT_MS = 15000
const DEMO_START = /(сейчас|давайте?|я\s+вам)\s+покаж|покажу\s+на\s+экране/i
const DEMO_END = /(готово|я\s+показал[а]?|вот\s+и\s+вс[её]|закончил[а]?\s+показ\w*)[.!\s]*$/i

const state = {
  info: null,
  started: 0,
  recorder: null,
  screen: null,
  mic: null,
  micOn: true,
  voiceOn: false,
  bytes: 0,
  chunkWrites: Promise.resolve(),
  live: null,
  lastFrame: '',
  lastProbe: null,
  lastSent: 0,
  screenChanged: 0,
  screenPushed: 0,
  framePushed: 0,
  eventsSinceFrame: 0,
  pendingEvents: [],
  counters: { steps: 0, questions: 0, answered: 0, hypotheses: 0, rules: 0, actions: 0, ignored: 0 },
  pool: null,
  question: null,
  demo: null,
  speech: '',
  voiceTimer: 0,
  pending: null,
  thinking: null,
  turns: Promise.resolve(),
  chatOpen: false,
  unread: 0,
  recording: false,
  stopping: false,
  finishing: false,
  paused: false,
  askCollapsed: false,
  askEngaged: false,
  askReplies: 0,
  choice: -1,
  repliedTo: '',
  sources: [],
  composite: null,
  compositeRAF: 0,
  captureStream: null,
  useCanvas: false,
  timers: []
}

// Before the recording runs, any failure cancels the observation and returns the user to the main window.
function reportFailure(reason) {
  if (state.recording || state.stopping) {
    showError(reason)
    return
  }
  state.stopping = true
  ipc.observe.failed(reason)
}
window.addEventListener('error', (event) => reportFailure(event.message || 'ошибка в окне панели'))
window.addEventListener('unhandledrejection', (event) => reportFailure((event.reason && event.reason.message) || String(event.reason)))

// ---------- layout ----------

// The body is bottom-anchored and fixed-height, so popups that grow upward overflow out of
// view and are not counted by scrollHeight. Measure the real span from the topmost visible
// element down to the bar instead, and let the window grow upward to fit it.
function fit() {
  requestAnimationFrame(() => {
    const bar = $('#bar')
    const bottom = bar.getBoundingClientRect().bottom
    let top = bar.getBoundingClientRect().top
    for (const el of $('#stack').children) {
      if (el.classList.contains('hidden')) continue
      const rect = el.getBoundingClientRect()
      if (rect.height > 0 && rect.top < top) top = rect.top
    }
    ipc.observe.resize(Math.ceil(bottom - top) + 24)
  })
}

// Drag the bar by anything except its buttons. The main process keeps this corner when the card grows.
// Once capture is running, screenX in this window no longer follows the cursor, so the drag is tracked
// from the OS cursor in the main process.
function enableDrag(node) {
  let gesture = 0
  bridge.onDragEnded(() => node.classList.remove('dragging'))
  node.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || (event.target instanceof Element && event.target.closest('button, textarea, input, a, select'))) return
    event.preventDefault()
    const mine = ++gesture
    node.classList.add('dragging')
    try {
      node.setPointerCapture(event.pointerId)
    } catch {
      /* capture can fail while the screen is being recorded; the main process still tracks the cursor */
    }
    const started = bridge.dragStart()
    const finish = () => {
      node.removeEventListener('pointerup', finish)
      node.removeEventListener('pointercancel', finish)
      if (mine !== gesture) return
      node.classList.remove('dragging')
      void started
        .then((res) => {
          if (mine !== gesture || !res?.ok) return null
          return bridge.dragEnd(res.id)
        })
        .catch(() => {})
    }
    node.addEventListener('pointerup', finish)
    node.addEventListener('pointercancel', finish)
  })
}
enableDrag($('#bar'))

// Popups slide/fade in above the bar and animate out before the window shrinks.
// A card hidden and shown again in one tick (next question) must not be hidden by the stale fade-out.
function showPop(node) {
  node.popToken = (node.popToken || 0) + 1
  node.classList.remove('hidden')
  requestAnimationFrame(() => {
    node.classList.add('show')
    fit()
  })
}

function hidePop(node) {
  if (node.classList.contains('hidden')) return
  node.classList.remove('show')
  const token = node.popToken = (node.popToken || 0) + 1
  let done = false
  const finish = () => {
    if (done) return
    done = true
    node.removeEventListener('transitionend', finish)
    if (node.popToken !== token) return
    node.classList.add('hidden')
    fit()
  }
  node.addEventListener('transitionend', finish)
  setTimeout(finish, 240)
  fit()
}

function showError(text) {
  const node = $('#error')
  if (!text) {
    hidePop(node)
    return
  }
  node.textContent = text
  showPop(node)
}

// The status light: green when Gemini watches, red on trouble; details in the tooltip.
function setLive(text, kind = '') {
  const node = $('#live')
  node.title = text
  node.className = `live ${kind}`
}

function seen(text) {
  $('#seen').textContent = text
  $('#seen').title = text
}

const POOL_LABEL = { waiting: 'ждут момента', ready: 'готовы', incomplete: 'ответ неполный', confirmed: 'прояснено' }

function renderCounters() {
  const c = state.counters
  const info = state.info || {}
  const parts = []
  if (info.gapsRunning) parts.push('пробелы ищутся')
  if (state.pool) {
    const counts = state.pool.counts || {}
    const pool = Object.entries(POOL_LABEL).filter(([key]) => counts[key]).map(([key, label]) => `${label} ${counts[key]}`)
    parts.push(`вопросы: ${pool.join(', ') || 'нет'}`)
  }
  parts.push(`действий ${c.actions}`, `шагов ${c.steps}`)
  if (c.ignored) parts.push(`отброшено ${c.ignored}`)
  if (c.rules) parts.push(`правил ${c.rules}`)
  $('#counters').textContent = parts.join(' · ')
  const decision = state.pool && state.pool.decision ? `\nДиспетчер вопросов: ${state.pool.decision}` : ''
  $('#proc').title = `${state.info && state.info.process ? `${state.info.process.code} ${state.info.process.name}` : ''}\n${parts.join(' · ')}${decision}`.trim()
}

function clock(ms) {
  const total = Math.max(0, Math.floor(ms / 1000))
  const m = String(Math.floor(total / 60)).padStart(2, '0')
  const s = String(total % 60).padStart(2, '0')
  return total >= 3600 ? `${Math.floor(total / 3600)}:${m}:${s}` : `${m}:${s}`
}

// ---------- Gemini Live: watches the screen and hears the employee ----------

class LiveClient {
  constructor(config, handlers) {
    this.config = config
    this.handlers = handlers
    this.ws = null
    this.ready = false
    this.closed = false
    this.retries = 0
    // A planned refresh (server GoAway, about every 10 minutes) starts a blank session.
    this.freshStart = false
    this.proactive = !/3\.1|2\.5|2\.0/.test(config.model)
    this.asyncTools = !/3\.1|2\.5|2\.0/.test(config.model)
    this.queue = []
  }

  connect() {
    if (this.closed) return
    this.ready = false
    const ws = new WebSocket(this.config.proxyUrl)
    ws.binaryType = 'arraybuffer'
    this.ws = ws
    const timer = setTimeout(() => {
      if (this.ws === ws && !this.ready) ws.close()
    }, 12000)
    ws.addEventListener('close', () => clearTimeout(timer))
    ws.onopen = () => ws.send(JSON.stringify({ setup: this.setup() }))
    ws.onmessage = (event) => {
      const text = typeof event.data === 'string' ? event.data : new TextDecoder().decode(event.data)
      let message
      try {
        message = JSON.parse(text)
      } catch {
        return
      }
      this.onMessage(message)
    }
    ws.onclose = (event) => {
      if (this.ws !== ws) return
      const wasReady = this.ready
      this.ready = false
      if (this.closed) return
      // Some models reject optional setup fields; retry once without them.
      if (!wasReady && this.proactive) {
        this.proactive = false
        this.connect()
        return
      }
      this.retries += 1
      const reason = event.reason ? `: ${event.reason}` : ''
      // 4503 — сеть не успела: повтор имеет смысл. Остальные 4xxx — отказ Gemini (ключ, регион, модель).
      const refused = !wasReady && event.code >= 4000 && event.code !== 4503
      if (refused || this.retries > 6) {
        this.handlers.status(`Gemini недоступен${reason}`, 'bad')
        this.handlers.fatal(`Gemini Live закрыл соединение (код ${event.code})${reason}. Запись продолжается; вопросы по очереди и диалог в окне работают.`)
        return
      }
      this.handlers.status('Gemini: переподключение…', 'bad')
      setTimeout(() => this.connect(), Math.min(1000 * 2 ** (this.retries - 1), 15000))
    }
  }

  setup() {
    const setup = {
      model: this.config.model.startsWith('models/') ? this.config.model : `models/${this.config.model}`,
      generationConfig: { responseModalities: ['AUDIO'] },
      systemInstruction: { parts: [{ text: this.config.systemInstruction }] },
      tools: this.config.tools,
      inputAudioTranscription: {},
      contextWindowCompression: { slidingWindow: {} }
    }
    if (this.proactive) setup.proactivity = { proactiveAudio: true }
    return setup
  }

  onMessage(message) {
    if (message.setupComplete) {
      this.ready = true
      this.retries = 0
      this.handlers.status('Gemini наблюдает', 'ok')
      const queued = this.queue.splice(0)
      queued.forEach((item) => this.send(item))
      if (this.freshStart) {
        this.freshStart = false
        this.text('[СОЕДИНЕНИЕ ОБНОВЛЕНО] Предыдущие кадры этого соединения недоступны. Продолжай наблюдать молча с текущего экрана; неясности — через note_question.')
      }
      return
    }
    // The socket lives about 10 minutes. Resuming a session that already had
    // screen frames and microphone audio is rejected (close 1007), so start a new one.
    if (message.goAway) {
      this.retries = 0
      this.freshStart = true
      this.handlers.status('Gemini: обновляю соединение…', '')
      this.reconnect()
      return
    }
    if (message.toolCall) {
      this.handlers.toolCall(message.toolCall.functionCalls || [])
    }
    const content = message.serverContent
    if (content && content.inputTranscription && content.inputTranscription.text) this.handlers.userSpeech(content.inputTranscription.text)
  }

  reconnect() {
    const old = this.ws
    this.ws = null
    if (old) {
      old.onclose = null
      old.close()
    }
    this.connect()
  }

  send(payload, { queue = true } = {}) {
    if (this.ready && this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload))
    } else if (queue && !this.closed) {
      this.queue.push(payload)
      if (this.queue.length > 50) this.queue.shift()
    }
  }

  text(text) {
    this.send({ realtimeInput: { text } })
  }

  frame(base64) {
    this.send({ realtimeInput: { video: { mimeType: 'image/jpeg', data: base64 } } }, { queue: false })
  }

  audio(base64) {
    this.send({ realtimeInput: { audio: { mimeType: 'audio/pcm;rate=16000', data: base64 } } }, { queue: false })
  }

  audioEnd() {
    this.send({ realtimeInput: { audioStreamEnd: true } }, { queue: false })
  }

  respond(responses) {
    const functionResponses = responses.map((item) => ({
      ...item,
      ...(this.asyncTools ? { scheduling: 'SILENT' } : {})
    }))
    this.send({ toolResponse: { functionResponses } })
  }

  close() {
    this.closed = true
    const ws = this.ws
    this.ws = null
    if (ws) ws.close()
  }
}

function sendLive(text) {
  if (state.live) state.live.text(text)
}

// Gemini Live only observes; what is said in the dialog is context for its notes.
function tellLive(text) {
  sendLive(`[ДИАЛОГ] ${text}\n(Для контекста. Не отвечай.)`)
}

// ---------- reading questions and replies aloud (only when «Озвучка» is on) ----------

function speak(text) {
  if (!state.voiceOn || !window.speechSynthesis || !text) return
  window.speechSynthesis.cancel()
  const utterance = new SpeechSynthesisUtterance(text)
  utterance.lang = 'ru-RU'
  const voice = window.speechSynthesis.getVoices().find((v) => v.lang && v.lang.toLowerCase().startsWith('ru'))
  if (voice) utterance.voice = voice
  window.speechSynthesis.speak(utterance)
}

// ---------- capture: screen recording, frames, microphone ----------

function evenSize(value) {
  const rounded = Math.max(2, Math.round(value))
  return rounded - (rounded % 2)
}

function desktopCapture(sourceId) {
  return navigator.mediaDevices.getUserMedia({
    audio: false,
    video: {
      mandatory: {
        chromeMediaSource: 'desktop',
        chromeMediaSourceId: sourceId,
        maxFrameRate: RECORD_FPS
      }
    }
  })
}

async function desktopCaptureRetry(sourceId) {
  try {
    return await desktopCapture(sourceId)
  } catch {
    await new Promise((resolve) => window.setTimeout(resolve, 400))
    return desktopCapture(sourceId)
  }
}

async function captureScreen() {
  const sourceId = state.info && state.info.screenSourceId
  if (sourceId) {
    try {
      return await desktopCapture(sourceId)
    } catch {
      // The direct source is refused; ask the system through the capture handler.
    }
  }
  return navigator.mediaDevices.getDisplayMedia({
    video: { frameRate: { ideal: RECORD_FPS, max: 30 } },
    audio: false
  })
}

// The element the recorder and frame grabber read from: a single screen video or the
// composite canvas of all monitors.
function sourceEl() { return state.useCanvas ? state.composite : $('#screen') }
function sourceW() { return state.useCanvas ? state.composite.width : $('#screen').videoWidth }
function sourceH() { return state.useCanvas ? state.composite.height : $('#screen').videoHeight }

// Stitch every monitor into one canvas, placed by its position on the virtual desktop.
async function startComposite(screens) {
  const minX = Math.min(...screens.map((s) => s.bounds.x))
  const minY = Math.min(...screens.map((s) => s.bounds.y))
  const maxX = Math.max(...screens.map((s) => s.bounds.x + s.bounds.width))
  const maxY = Math.max(...screens.map((s) => s.bounds.y + s.bounds.height))
  const totalW = Math.max(1, maxX - minX)
  const totalH = Math.max(1, maxY - minY)
  const scale = Math.min(1, COMPOSITE_MAX_WIDTH / totalW, COMPOSITE_MAX_HEIGHT / totalH)
  const canvas = document.createElement('canvas')
  canvas.width = evenSize(totalW * scale)
  canvas.height = evenSize(totalH * scale)
  const ctx = canvas.getContext('2d')

  const tiles = []
  for (const scr of screens) {
    let stream
    try {
      stream = await desktopCaptureRetry(scr.id)
    } catch {
      continue
    }
    const video = document.createElement('video')
    video.muted = true
    video.playsInline = true
    video.srcObject = stream
    video.style.cssText = 'position:fixed;width:1px;height:1px;opacity:0;pointer-events:none;left:-10px;top:-10px;'
    document.body.append(video)
    try {
      await video.play()
    } catch {
      // keeps streaming even if play() rejects on an inactive window
    }
    tiles.push({ video, b: scr.bounds })
    state.sources.push(stream)
  }
  if (!tiles.length) return false
  state.compositeCount = tiles.length

  tiles[0].video.srcObject.getVideoTracks()[0].addEventListener('ended', () => stopAll())
  const draw = () => {
    if (state.stopping) return
    ctx.fillStyle = '#000'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    for (const tile of tiles) {
      if (!tile.video.videoWidth) continue
      ctx.drawImage(
        tile.video,
        Math.round((tile.b.x - minX) * scale),
        Math.round((tile.b.y - minY) * scale),
        Math.round(tile.b.width * scale),
        Math.round(tile.b.height * scale)
      )
    }
    state.compositeRAF = requestAnimationFrame(draw)
  }
  draw()
  state.composite = canvas
  state.useCanvas = true
  state.captureStream = canvas.captureStream(RECORD_FPS)
  return true
}

async function startCapture() {
  const screens = (state.info && state.info.screens) || []
  const composed = screens.length > 1 ? await startComposite(screens) : false
  if (!composed) {
    state.useCanvas = false
    state.screen = await captureScreen()
    const video = $('#screen')
    video.srcObject = state.screen
    await video.play()
    state.captureStream = state.screen
    state.screen.getVideoTracks()[0].addEventListener('ended', () => stopAll())
  }
  try {
    state.mic = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    })
  } catch {
    state.mic = null
    state.micOn = false
    note('Микрофон недоступен — отвечайте текстом.')
  }
  const tracks = [...state.captureStream.getVideoTracks(), ...(state.mic ? state.mic.getAudioTracks() : [])]
  const mime = ['video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm'].find((type) => MediaRecorder.isTypeSupported(type))
  state.recorder = new MediaRecorder(new MediaStream(tracks), { mimeType: mime, videoBitsPerSecond: 2_500_000 })
  state.recorder.ondataavailable = (event) => {
    if (!event.data || !event.data.size) return
    state.chunkWrites = state.chunkWrites
      .then(() => event.data.arrayBuffer())
      .then((data) => ipc.observe.chunk(data))
      .then((bytes) => { state.bytes = bytes || state.bytes })
      .catch(() => {})
  }
  state.recorder.start(CHUNK_MS)
  state.started = Date.now()
  await ipc.rpc('session.recording', { sessionId: state.info.sessionId, startedMs: state.started })
  if (screens.length > 1 && composed) {
    const got = state.compositeCount || screens.length
    note(got >= screens.length
      ? `Запись охватывает все экраны: ${screens.length}.`
      : `Запись охватывает ${got} из ${screens.length} экранов.`)
  }
  if (state.mic) startMicStream()
}

function startMicStream() {
  const ctx = new AudioContext({ sampleRate: 16000 })
  const source = ctx.createMediaStreamSource(state.mic)
  const processor = ctx.createScriptProcessor(4096, 1, 1)
  processor.onaudioprocess = (event) => {
    if (state.paused || !state.micOn || !state.live) return
    const input = event.inputBuffer.getChannelData(0)
    const pcm = new Int16Array(input.length)
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]))
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff
    }
    state.live.audio(toBase64(new Uint8Array(pcm.buffer)))
  }
  const mute = ctx.createGain()
  mute.gain.value = 0
  source.connect(processor)
  processor.connect(mute)
  mute.connect(ctx.destination)
  state.micCtx = ctx
}

function toBase64(bytes) {
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000))
  }
  return btoa(binary)
}

function screenChanged() {
  const probe = $('#probe')
  const ctx = probe.getContext('2d', { willReadFrequently: true })
  ctx.drawImage(sourceEl(), 0, 0, probe.width, probe.height)
  const pixels = ctx.getImageData(0, 0, probe.width, probe.height).data
  const gray = new Uint8Array(probe.width * probe.height)
  for (let i = 0; i < gray.length; i++) gray[i] = (pixels[i * 4] + pixels[i * 4 + 1] + pixels[i * 4 + 2]) / 3
  const previous = state.lastProbe
  state.lastProbe = gray
  if (!previous) return true
  let diff = 0
  for (let i = 0; i < gray.length; i++) if (Math.abs(gray[i] - previous[i]) > 12) diff++
  return diff > gray.length * 0.004
}

function grabFrame() {
  const w = sourceW()
  const h = sourceH()
  if (!w) return ''
  const scale = Math.min(1, FRAME_MAX_WIDTH / w)
  const canvas = $('#frame')
  canvas.width = Math.round(w * scale)
  canvas.height = Math.round(h * scale)
  canvas.getContext('2d').drawImage(sourceEl(), 0, 0, canvas.width, canvas.height)
  return canvas.toDataURL('image/jpeg', 0.7).split(',')[1] || ''
}

function frameTick() {
  if (state.stopping || state.paused || !sourceW()) return
  const now = Date.now()
  const changed = screenChanged()
  if (changed) state.screenChanged = now
  if (changed || state.eventsSinceFrame || now - state.lastSent >= IDLE_FRAME_MS) {
    const frame = grabFrame()
    if (frame) {
      state.lastFrame = frame
      state.lastSent = now
      state.eventsSinceFrame = 0
      if (state.live) state.live.frame(frame)
    }
  }
  pushScreen(now)
}

function pushScreen(now) {
  if (now - state.screenPushed < SCREEN_PUSH_MS) return
  state.screenPushed = now
  const fresh = state.lastFrame && state.lastSent > state.framePushed && now - state.framePushed >= SCREEN_FRAME_MS
  if (fresh) state.framePushed = now
  ipc.rpc('session.screen', {
    sessionId: state.info.sessionId,
    changedMs: state.screenChanged,
    frame: fresh ? state.lastFrame : ''
  }).catch(() => {})
}

async function saveFrame(name) {
  const frame = grabFrame() || state.lastFrame
  if (!frame) return ''
  try {
    return await ipc.observe.frame(`${name}-${Date.now()}`, frame)
  } catch {
    return ''
  }
}

// ---------- UI events from the local observer ----------

function flushEvents() {
  if (state.paused || !state.pendingEvents.length) return
  const batch = state.pendingEvents.splice(0).slice(-30)
  sendLive(`[СОБЫТИЯ ИНТЕРФЕЙСА]\n${batch.map((event) => event.text).join('\n')}`)
}

function stageText(stage) {
  if (!stage || !(stage.stage || stage.doing)) return ''
  const step = stage.step ? `шаг ${stage.step}` : 'этап'
  return `${step}: ${stage.stage || '—'}${stage.doing ? ` · ${stage.doing}` : ''}`
}

ipc.onEvent((message) => {
  if (!state.info || message.sessionId !== state.info.sessionId) return
  if (message.event === 'observer') {
    for (const event of message.events) {
      state.pendingEvents.push(event)
      state.counters.actions += 1
    }
    state.eventsSinceFrame += message.events.length
    renderCounters()
  } else if (message.event === 'question') {
    showQuestion(message.question)
  } else if (message.event === 'question_closed') {
    if (state.question && state.question.id === message.questionId) {
      closeQuestion()
      note(message.reason)
    }
  } else if (message.event === 'stage') {
    const text = stageText(message.stage)
    if (text) seen(text)
  } else if (message.event === 'pool') {
    state.pool = { counts: message.counts, decision: message.decision }
    renderCounters()
    if (state.finishing && !state.stopping && typeof message.remaining === 'number' && message.remaining) {
      setFinishing(message.remaining)
    }
  } else if (message.event === 'gaps') {
    state.info.gapsRunning = false
    renderCounters()
    if (message.error) {
      note(`Агент не нашёл пробелы в инструкции: ${message.error}. Наблюдение продолжается.`)
      return
    }
    state.info.gaps = message.gaps
    note(`Агент дочитал регламент: пробелов в инструкции ${message.gaps.length}. Вопросы по ним в очереди — спрошу, когда вы дойдёте до нужного шага.`)
    sendLive(message.text)
  } else if (message.event === 'finishing') {
    if (message.remaining) setFinishing(message.remaining)
  } else if (message.event === 'finalize') {
    finalizeNow()
  }
})

// ---------- Gemini Live function calls ----------

async function onToolCalls(calls) {
  const responses = []
  for (const call of calls) {
    let result
    try {
      result = await ipc.rpc('session.tool', { sessionId: state.info.sessionId, name: call.name, args: call.args || {} })
    } catch (error) {
      result = { status: 'error', reason: error.message }
    }
    responses.push({ id: call.id, name: call.name, response: { result } })
    noteTool(call, result)
  }
  if (state.live) state.live.respond(responses)
}

function noteTool(call, result) {
  const args = call.args || {}
  const status = result && result.status
  if (call.name === 'record_step' && status === 'ignored') {
    state.counters.ignored += 1
  } else if (call.name === 'record_step' && status === 'saved') {
    state.counters.steps += 1
    if (result.hypothesis_id) state.counters.hypotheses += 1
  } else if (call.name === 'record_hypothesis' && status === 'saved') {
    state.counters.hypotheses += 1
  } else if ((call.name === 'note_question' || call.name === 'ask_question') && status === 'queued') {
    seen(`ИИ заметил неясность — спросит в подходящий момент: ${args.question}`)
  }
  renderCounters()
}

// ---------- dialog ----------

const KIND_LABEL = { question: 'Вопрос', confirm: 'Правильно ли я понял?', relevance: 'Относится ли к процессу?' }
const CHOICE_KINDS = new Set(['confirm', 'relevance'])
const ACTIONS = {
  question: [['demo', 'Сейчас покажу', ''], ['skip', 'Пропустить', '']],
  confirm: [['yes', 'Да, верно', 'ok'], ['no', 'Нет', ''], ['skip', 'Не знаю', '']],
  relevance: [['yes', 'Да, относится', 'ok'], ['no', 'Нет, не относится', ''], ['skip', 'Не знаю', '']]
}
const VERDICT_TEXT = {
  confirm: { yes: 'Да, верно', no: 'Нет, неверно' },
  relevance: { yes: 'Да, относится к процессу', no: 'Нет, не относится к процессу' }
}

function addMessage(who, text, { meta = '', reason = '', cls = '', silent = false } = {}) {
  const node = document.createElement('div')
  node.className = `msg ${who} ${cls}`.trim()
  if (meta) {
    const head = document.createElement('div')
    head.className = 'msg-meta'
    head.textContent = meta
    node.append(head)
  }
  const body = document.createElement('div')
  body.className = 'msg-text'
  body.textContent = text
  node.append(body)
  if (reason) {
    const why = document.createElement('div')
    why.className = 'msg-reason'
    why.textContent = reason
    node.append(why)
  }
  $('#log').append(node)
  // The full dialog stays behind the messages button. A new line only raises the badge.
  if (!silent && who !== 'note' && cls !== 'thinking' && !state.chatOpen) state.unread += 1
  renderChat()
  return node
}

function note(text) {
  return addMessage('note', text)
}

function aiSays(text) {
  if (!text) return
  addMessage('ai', text)
  speak(text)
}

function thinking(text) {
  stopThinking()
  state.thinking = addMessage('ai', text, { cls: 'thinking' })
}

function stopThinking() {
  if (state.thinking) state.thinking.remove()
  state.thinking = null
  renderChat()
}

function renderChat() {
  const chat = $('#chat')
  const log = $('#log')
  const open = state.chatOpen && log.children.length > 0
  if (open) showPop(chat)
  else hidePop(chat)
  $('#chat-toggle').classList.toggle('on', open)
  const unread = $('#unread')
  if (!open && state.unread) {
    unread.textContent = state.unread > 9 ? '9+' : String(state.unread)
    unread.classList.remove('hidden')
  } else {
    unread.classList.add('hidden')
  }
  log.scrollTop = log.scrollHeight
  updateComposer()
}

// One shared composer: it rides under the open question, the dialog, a demo, or live dictation.
function updateComposer() {
  const question = state.question && !state.askCollapsed ? state.question : null
  const answer = $('#answer')
  const listening = answer.classList.contains('listening')
  const visible = Boolean(question || state.chatOpen || state.demo || listening)
  $('#composer').classList.toggle('hidden', !visible)
  $('#composer').classList.toggle('answering', Boolean(question))
  const options = renderOptions()
  answer.placeholder = state.demo
    ? 'Комментируйте показ. «Готово» — когда закончите'
    : !question
      ? 'Спросите или поясните, что делаете'
      : options
        ? 'Или напишите свой ответ'
        : question.kind === 'question'
          ? 'Ответьте голосом или текстом'
          : 'Да, нет или своими словами'
  autosize()
}

function autosize() {
  const answer = $('#answer')
  answer.style.height = '20px'
  answer.style.height = `${Math.min(120, Math.max(20, answer.scrollHeight))}px`
  $('#send').disabled = !answer.value.trim() && !chosenOption()
  fit()
}

function clearComposer() {
  clearTimeout(state.voiceTimer)
  state.speech = ''
  const answer = $('#answer')
  answer.value = ''
  answer.classList.remove('listening')
  setChoice(-1)
}

// ---------- answer options under the question ----------

function questionOptions() {
  const question = state.question
  if (!question || state.askCollapsed || state.demo || state.repliedTo === question.id) return []
  return Array.isArray(question.options) ? question.options : []
}

function chosenOption() {
  return questionOptions()[state.choice] || null
}

// Returns the number of options shown, so the composer can adjust its hint.
function renderOptions() {
  const options = questionOptions()
  const box = $('#options')
  if (!options.length) {
    hidePop(box)
    return 0
  }
  const list = $('#options-list')
  if (list.dataset.q !== state.question.id) {
    list.dataset.q = state.question.id
    list.replaceChildren(...options.map((option, index) => {
      const button = document.createElement('button')
      button.type = 'button'
      button.className = 'option'
      button.dataset.index = String(index)
      button.setAttribute('role', 'radio')
      const mark = document.createElement('span')
      mark.className = 'option-mark'
      const text = document.createElement('span')
      text.className = 'option-text'
      text.textContent = option.text
      if (option.recommended) {
        const hint = document.createElement('span')
        hint.className = 'option-hint'
        hint.textContent = ' (рекомендуется)'
        text.append(hint)
      }
      button.append(mark, text)
      return button
    }))
  }
  for (const button of list.children) {
    const selected = Number(button.dataset.index) === state.choice
    button.classList.toggle('selected', selected)
    button.setAttribute('aria-checked', String(selected))
  }
  showPop(box)
  return options.length
}

// A chosen option greys out the draft; typing again drops the choice and the draft continues.
function setChoice(index) {
  state.choice = index
  const answer = $('#answer')
  answer.classList.toggle('muted', index >= 0 && Boolean(answer.value.trim()))
  if (index >= 0) {
    clearTimeout(state.voiceTimer)
    answer.classList.remove('listening')
  }
  renderOptions()
  autosize()
}

// Answers to the open question stay on the card. The whole history is behind the messages button.
function rememberReply(text, { replace = false } = {}) {
  if (!state.question || state.askCollapsed || !text) return
  const box = $('#ask-replies')
  if (!box) return
  let row = replace ? box.lastElementChild : null
  if (!row) {
    row = document.createElement('div')
    row.className = 'ask-reply'
    box.append(row)
    state.askReplies = (state.askReplies || 0) + 1
    state.askEngaged = true
  }
  row.textContent = text
  box.scrollTop = box.scrollHeight
  fit()
}

function showQuestion(question) {
  if (!question) return
  if (state.question) closeQuestion()
  const choice = CHOICE_KINDS.has(question.kind)
  const gap = question.gap ? ` · пробел ${question.gap.id}: ${question.gap.kind}` : ''
  const follow = question.parent_id && question.kind === 'question' ? ' · уточнение' : ''
  const meta = `${KIND_LABEL[question.kind] || 'Вопрос'}${follow}`
  state.question = question
  state.askCollapsed = false
  state.askEngaged = false
  state.askReplies = 0
  state.choice = -1
  state.repliedTo = ''
  // A new question takes the place of the dialog history; the history is one click away.
  state.chatOpen = false
  $('#answer').classList.remove('muted')
  $('#options-list').dataset.q = ''
  const replies = $('#ask-replies')
  if (replies) replies.replaceChildren()

  $('#ask-meta').textContent = meta
  $('#ask-meta').title = gap.replace(/^ · /, '')
  $('#ask-text').textContent = question.text
  const reason = $('#ask-reason')
  reason.textContent = question.reason || ''
  reason.classList.toggle('hidden', !question.reason)
  const actions = $('#ask-actions')
  actions.innerHTML = ''
  for (const [act, label, cls] of ACTIONS[question.kind] || ACTIONS.question) {
    const button = document.createElement('button')
    button.className = `chip ${cls}`.trim()
    button.dataset.act = act
    button.dataset.q = question.id
    button.textContent = label
    actions.append(button)
  }
  const ask = $('#ask')
  ask.classList.toggle('choice', choice)
  showPop(ask)

  // Keep the conversation history in the dialog log too.
  addMessage('ai', question.text, { meta, reason: question.reason, cls: choice ? 'choice' : 'ask', silent: true })
  if (question.kind !== 'confirm') state.counters.questions += 1
  renderCounters()
  updateComposer()
  updateReopen()
  speak(question.text)
  tellLive(`Система спросила сотрудника: «${question.text}»`)
}

// The question stays until the employee has answered at least once and then clicks back to work.
function collapseAsk() {
  if (!state.question || state.askCollapsed || !(state.askReplies > 0)) return
  state.askCollapsed = true
  hidePop($('#ask'))
  updateComposer()
  updateReopen()
}

function expandAsk() {
  if (!state.question) return
  state.askCollapsed = false
  showPop($('#ask'))
  updateComposer()
  updateReopen()
  $('#answer').focus()
}

function updateReopen() {
  $('#reopen').classList.toggle('hidden', !(state.question && state.askCollapsed))
}

function closeQuestion() {
  if (!state.question) return
  state.question = null
  state.askCollapsed = false
  state.askEngaged = false
  state.askReplies = 0
  state.choice = -1
  $('#answer').classList.remove('muted')
  const replies = $('#ask-replies')
  if (replies) replies.replaceChildren()
  hidePop($('#ask'))
  updateComposer()
  updateReopen()
}

// ---------- Conversation Manager: every utterance is processed as a dialog turn ----------

function queueTurn(task) {
  state.turns = state.turns.then(task).catch((error) => showError(error.message))
  return state.turns
}

function send(via = 'text') {
  const option = chosenOption()
  if (option) {
    clearComposer()
    utter(option.text, 'text', { picked: true })
    return
  }
  const text = $('#answer').value.trim()
  if (!text) return
  clearComposer()
  const question = state.question
  if (state.demo) {
    if (DEMO_END.test(text)) {
      endDemo()
    } else {
      state.demo.speech += ` ${text}`
      addMessage('me', text, { meta: via === 'voice' ? 'голосом, во время показа' : 'во время показа' })
    }
    return
  }
  if (DEMO_START.test(text) && text.length < 60) {
    addMessage('me', text, { meta: via === 'voice' ? 'голосом' : '' })
    startDemo(text)
    return
  }
  if (question && CHOICE_KINDS.has(question.kind) && (VOICE_YES.test(text) || VOICE_NO.test(text))) {
    answerChoice(VOICE_YES.test(text) ? 'yes' : 'no', '', text)
    return
  }
  utter(text, via)
}

function utter(text, via, { final = false, picked = false } = {}) {
  const pending = state.pending
  let bubble
  if (pending) {
    clearTimeout(pending.timer)
    state.pending = null
    text = `${pending.text} ${text}`.trim()
    bubble = pending.bubble
    bubble.querySelector('.msg-text').textContent = text
    bubble.classList.remove('waiting')
    const hint = bubble.querySelector('.msg-reason')
    if (hint) hint.remove()
    rememberReply(text, { replace: true })
  } else {
    bubble = addMessage('me', text, { meta: picked ? 'вариант из списка' : via === 'voice' ? 'голосом' : '' })
    rememberReply(text)
  }
  const question = state.question
  if (question && !state.askCollapsed) {
    state.repliedTo = question.id
    updateComposer()
  }
  return queueTurn(async () => {
    thinking('ИИ разбирает реплику…')
    let result
    try {
      result = await ipc.rpc('session.utter', {
        sessionId: state.info.sessionId,
        text,
        via,
        questionId: question ? question.id : '',
        final
      })
    } finally {
      stopThinking()
    }
    onTurn(result, { text, via, bubble, question })
  })
}

function onTurn(result, { text, via, bubble, question }) {
  if (result.type === 'incomplete') {
    bubble.classList.add('waiting')
    const hint = document.createElement('div')
    hint.className = 'msg-reason'
    hint.textContent = 'Жду, когда вы договорите…'
    bubble.append(hint)
    state.pending = {
      text,
      via,
      bubble,
      timer: setTimeout(() => {
        if (state.pending && state.pending.bubble === bubble) utter('', via, { final: true })
      }, INCOMPLETE_WAIT_MS)
    }
    renderChat()
    return
  }
  if (result.type === 'chatter') {
    if (question && state.repliedTo === question.id && state.askReplies <= 1) {
      state.repliedTo = ''
      updateComposer()
    }
    bubble.classList.add('chatter')
    const meta = bubble.querySelector('.msg-meta') || bubble.insertBefore(document.createElement('div'), bubble.firstChild)
    meta.className = 'msg-meta'
    meta.textContent = 'не для ИИ — не записано'
    renderChat()
    return
  }
  if (result.error) showError(`Разбор реплики без модели: ${result.error}`)
  else showError('')
  if (question && result.type === 'answer') state.counters.answered += 1
  if (result.command === 'skip' && state.question && (!question || state.question.id === question.id)) closeQuestion()
  if (result.type === 'answer' && result.answerStatus === 'incomplete' && !result.question) {
    note('Ответ записан как неполный — вернусь к теме позже.')
  }
  aiSays(result.reply)
  tellLive(`Сотрудник${via === 'voice' ? ' сказал' : ' написал'}: «${text}». Система ответила: «${result.reply}»`)
  if (result.question) showQuestion(result.question)
  if (result.command === 'demo_start') startDemo(text)
  else if (result.command === 'demo_end' && state.demo) endDemo()
  else if (result.command === 'pause') note('Вопросы отложены на 3 минуты — продолжаю наблюдать.')
  renderCounters()
}

async function answerChoice(verdict, comment, shown = '') {
  const question = state.question
  if (!question) return
  const label = VERDICT_TEXT[question.kind][verdict]
  const shownText = shown || (label && comment ? `${label}. ${comment}` : label || comment)
  addMessage('me', shownText)
  rememberReply(shownText)
  $('#ask-actions').querySelectorAll('button').forEach((button) => { button.disabled = true })
  try {
    await ipc.rpc('session.confirm', { sessionId: state.info.sessionId, questionId: question.id, verdict, text: comment })
  } catch (error) {
    showError(error.message)
    return
  }
  state.counters.answered += 1
  if (question.kind === 'relevance') {
    if (verdict === 'no') state.counters.ignored += 1
    note(verdict === 'yes' ? 'Записано: это часть процесса.' : 'Отброшено: это не часть процесса.')
    tellLive(`Сотрудник ответил на «${question.text}»: ${label}.${verdict === 'yes' ? ' Похожие действия дальше отмечай relevance=process.' : ' Похожие действия дальше отмечай relevance=unrelated.'}`)
  } else {
    if (verdict === 'yes') state.counters.rules += 1
    note(verdict === 'yes' ? 'Подтверждено — вошло в знания о процессе.' : 'Отклонено.')
    tellLive(`Сотрудник ответил на «${question.text}»: ${label}.`)
  }
  renderCounters()
}

async function skipQuestion() {
  const question = state.question
  if (!question) return
  addMessage('me', CHOICE_KINDS.has(question.kind) ? 'Не знаю' : 'Пропустить')
  closeQuestion()
  try {
    await ipc.rpc('session.skip', { sessionId: state.info.sessionId, questionId: question.id })
  } catch (error) {
    showError(error.message)
  }
}

function onUserSpeech(text) {
  if (state.demo) {
    state.demo.speech += text
    if (Date.now() - state.demo.started > 3000 && DEMO_END.test(state.demo.speech.slice(-40))) endDemo()
    return
  }
  state.speech += text
  const answer = $('#answer')
  if (document.activeElement === answer && !answer.classList.contains('listening')) return
  if (state.choice >= 0) setChoice(-1)
  answer.value = state.speech.trim()
  answer.classList.add('listening')
  autosize()
  if (state.pending) clearTimeout(state.pending.timer)
  clearTimeout(state.voiceTimer)
  state.voiceTimer = setTimeout(() => {
    if (!answer.value.trim() || !answer.classList.contains('listening')) return
    send('voice')
  }, UTTER_PAUSE_MS)
}

// ---------- demonstration: «Сейчас покажу» ----------

async function startDemo(text = '') {
  if (state.demo) return
  clearTimeout(state.voiceTimer)
  const question = state.question
  const frame = await saveFrame(`${question ? question.id : 'show'}-demo-start`)
  let result
  try {
    result = await ipc.rpc('session.demoStart', {
      sessionId: state.info.sessionId,
      questionId: question ? question.id : '',
      frame,
      text: question ? '' : text
    })
  } catch (error) {
    showError(error.message)
    return
  }
  closeQuestion()
  state.demo = { questionId: result.questionId, question: result.question, started: Date.now(), speech: '' }
  $('#demo-question').textContent = result.question
  showPop($('#demo'))
  updateComposer()
  note('Показывайте как обычно — ИИ смотрит и слушает. Скажите «Готово» или нажмите «Готово, показал».')
  sendLive(`[ДЕМОНСТРАЦИЯ НАЧАЛАСЬ] Сотрудник показывает: «${result.question}». Внимательно смотри и фиксируй шаги. Не отвечай.`)
}

function endDemo() {
  const demo = state.demo
  if (!demo) return
  state.demo = null
  hidePop($('#demo'))
  updateComposer()
  sendLive('[ДЕМОНСТРАЦИЯ ЗАВЕРШЕНА] Не отвечай.')
  return queueTurn(async () => {
    const frame = await saveFrame(`${demo.questionId}-demo-end`)
    thinking('ИИ разбирает показ…')
    let result
    try {
      result = await ipc.rpc('session.demoEnd', { sessionId: state.info.sessionId, frame, speech: demo.speech.trim() })
    } finally {
      stopThinking()
    }
    state.counters.answered += 1
    note(`Показ записан (${result.seconds} с).`)
    if (result.error) showError(`Разбор показа без модели: ${result.error}`)
    aiSays(result.reply)
    if (result.question) showQuestion(result.question)
    renderCounters()
  })
}

// ---------- controls ----------

$('#ask-actions').addEventListener('click', (event) => {
  const button = event.target.closest('[data-act]')
  if (!button || !state.question || button.dataset.q !== state.question.id) return
  const act = button.dataset.act
  if (act === 'demo') startDemo()
  else if (act === 'skip') skipQuestion()
  else if (act === 'yes' || act === 'no') {
    const comment = $('#answer').value.trim()
    clearComposer()
    answerChoice(act, comment)
  }
})

// Mark the question as engaged once the user touches it; then a click elsewhere collapses it.
$('#ask').addEventListener('mousedown', () => { state.askEngaged = true })
$('#answer').addEventListener('focus', () => { state.askEngaged = true })
$('#reopen').addEventListener('click', expandAsk)
window.addEventListener('blur', () => {
  if (state.question && !state.askCollapsed && !state.demo && state.askEngaged) collapseAsk()
})

$('#answer').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    send($('#answer').classList.contains('listening') ? 'voice' : 'text')
  }
})
$('#answer').addEventListener('input', () => {
  clearTimeout(state.voiceTimer)
  $('#answer').classList.remove('listening')
  state.speech = $('#answer').value
  if (state.choice >= 0) setChoice(-1)
  else autosize()
})

$('#options-list').addEventListener('click', (event) => {
  const button = event.target.closest('.option')
  if (!button || !state.question) return
  state.askEngaged = true
  const index = Number(button.dataset.index)
  setChoice(state.choice === index ? -1 : index)
})

$('#send').addEventListener('click', () => send($('#answer').classList.contains('listening') ? 'voice' : 'text'))
$('#demo-end').addEventListener('click', endDemo)

$('#chat-toggle').addEventListener('click', () => {
  state.chatOpen = !state.chatOpen
  if (state.chatOpen) state.unread = 0
  renderChat()
})

$('#mic').addEventListener('click', () => {
  if (!state.mic) return
  state.micOn = !state.micOn
  state.mic.getAudioTracks().forEach((track) => { track.enabled = state.micOn })
  if (!state.micOn && state.live) state.live.audioEnd()
  renderToggles()
})

$('#voice').addEventListener('click', () => {
  state.voiceOn = !state.voiceOn
  if (!state.voiceOn && window.speechSynthesis) window.speechSynthesis.cancel()
  renderToggles()
})

$('#pause').addEventListener('click', togglePause)
$('#show-main').addEventListener('click', () => ipc.observe.showMain())
$('#stop').addEventListener('click', finishFlow)

// «Стоп» = завершить: система сначала дозадаёт оставшиеся вопросы, затем собирает регламент.
async function finishFlow() {
  if (state.stopping || state.finishing) return
  if (state.paused) togglePause()
  $('#stop').disabled = true
  $('#stop').title = 'Проверяю, всё ли выяснено…'
  let reply
  try {
    reply = await ipc.observe.finish()
  } catch (error) {
    $('#stop').disabled = false
    showError(error.message)
    return
  }
  $('#stop').disabled = false
  if (!reply || !reply.ok) {
    showError((reply && reply.error) || 'Не удалось завершить наблюдение')
    return
  }
  if (reply.result && reply.result.done) { finalizeNow(); return }
  setFinishing((reply.result && reply.result.remaining) || 0)
}

function setFinishing(remaining) {
  state.finishing = true
  $('#bar').classList.add('finishing')
  $('#stop').title = 'Дожидаюсь оставшихся вопросов'
  $('#finish-text').textContent = remaining
    ? `Перед завершением задам оставшиеся вопросы (${remaining}). Ответьте текстом или «Сейчас покажу» — потом запись завершится и соберётся регламент.`
    : 'Собираю инструкцию с регламентом…'
  $('#finish-now').classList.add('hidden')
  showPop($('#finish'))
}

$('#finish-now').addEventListener('click', () => finalizeNow())

function finalizeNow() {
  if (state.stopping) return
  state.finishing = true
  $('#finish-now').classList.add('hidden')
  $('#bar').classList.add('finishing')
  $('#finish-text').textContent = 'Сохраняю запись. Итоговый вариант откроется в приложении…'
  showPop($('#finish'))
  stopAll()
}

function togglePause() {
  if (!state.recording || state.stopping) return
  state.paused = !state.paused
  if (state.paused) {
    if (state.recorder && state.recorder.state === 'recording') state.recorder.pause()
    seen('Пауза — запись и вопросы приостановлены.')
  } else {
    if (state.recorder && state.recorder.state === 'paused') state.recorder.resume()
    seen('Запись продолжается.')
  }
  renderToggles()
}

function renderToggles() {
  const micLive = state.micOn && Boolean(state.mic)
  $('#mic').classList.toggle('mic-live', micLive)
  $('#mic').disabled = !state.mic
  $('#mic').title = state.mic ? (state.micOn ? 'Микрофон включён' : 'Микрофон выключен') : 'Микрофон недоступен'
  $('#mic .i-mic').classList.toggle('hidden', !micLive)
  $('#mic .i-mic-off').classList.toggle('hidden', micLive)

  $('#voice').classList.toggle('on', state.voiceOn)
  $('#voice').title = state.voiceOn ? 'Озвучка включена' : 'Озвучка выключена'
  $('#voice .i-wave').classList.toggle('hidden', !state.voiceOn)

  $('#pause').classList.toggle('on', state.paused)
  $('#pause').title = state.paused ? 'Продолжить' : 'Пауза'
  $('#pause .i-pause').classList.toggle('hidden', state.paused)
  $('#pause .i-play').classList.toggle('hidden', !state.paused)
  $('#bar').classList.toggle('paused', state.paused)
}

// ---------- lifecycle ----------

async function stopAll() {
  if (state.stopping) return
  state.stopping = true
  $('#stop').disabled = true
  $('#pause').disabled = true
  $('#stop').title = 'Сохраняю…'
  seen('Сохраняю запись…')
  if (state.demo) await endDemo()
  await state.turns
  state.timers.forEach((timer) => clearInterval(timer))
  flushEvents()
  if (state.live) state.live.close()
  if (window.speechSynthesis) window.speechSynthesis.cancel()
  const recorder = state.recorder
  if (recorder && recorder.state !== 'inactive') {
    await new Promise((resolve) => {
      recorder.addEventListener('stop', resolve, { once: true })
      recorder.stop()
    })
  }
  await state.chunkWrites
  if (state.compositeRAF) cancelAnimationFrame(state.compositeRAF)
  for (const stream of [state.screen, state.mic, ...state.sources]) {
    if (stream) stream.getTracks().forEach((track) => track.stop())
  }
  if (state.micCtx) state.micCtx.close()
  await ipc.observe.stop(state.bytes)
}

async function boot() {
  const init = await bridge.init()
  if (!init || !init.processId) {
    reportFailure('окно записи открыто без процесса')
    return
  }
  conn.backendUrl = String(init.backendUrl || '').replace(/\/+$/, '')
  conn.token = init.token || ''
  let info
  try {
    info = await http('POST', `/processes/${encodeURIComponent(init.processId)}/sessions`)
  } catch (error) {
    reportFailure(`не удалось начать сеанс: ${error.message}`)
    return
  }
  conn.sessionId = info.sessionId
  const screens = await bridge.sources().catch(() => ({ primary: '', list: [] }))
  info.screenSourceId = screens.primary || ''
  info.screens = screens.list || []
  if (info.live && info.live.proxyPath) {
    info.live.proxyUrl = `${conn.backendUrl.replace(/^http/i, 'ws')}${info.live.proxyPath}?token=${encodeURIComponent(conn.token)}`
  }
  if (bridge.watch) {
    const watcher = await bridge.watch(info.sessionId).catch(() => ({ available: false, uia: false }))
    info.observer = { available: Boolean(watcher && watcher.available), uia: Boolean(watcher && watcher.uia) }
  }
  state.timers.push(setInterval(pollEvents, EVENTS_POLL_MS))
  state.timers.push(setInterval(() => {
    if (!state.stopping) http('POST', sessionPath('ping')).catch(() => {})
  }, PING_MS))
  await onInit(info)
}

async function onInit(info) {
  state.info = info
  $('#proc').textContent = `${info.process.code} ${info.process.name}`
  $('#proc').title = $('#proc').textContent
  note('Наблюдение началось. Работайте как обычно: ИИ дождётся удобного момента и спросит здесь о том, что вы делаете. Отвечайте голосом или текстом, можно «Сейчас покажу». Сказать или написать ИИ можно и без вопроса.')
  if (info.pool) note(`В очереди вопросов: ${info.pool}. Задам их, когда вы дойдёте до нужного шага, а не подряд.`)
  if (info.gapsRunning) note('Агент параллельно читает регламент и ищет пробелы в инструкции — вопросы по ним встанут в очередь.')
  renderToggles()
  renderCounters()
  updateComposer()
  setLive('Запись экрана…', '')
  seen('Запускаю запись экрана…')
  try {
    await Promise.race([
      startCapture(),
      new Promise((_resolve, reject) => setTimeout(() => reject(new Error('Windows не дал доступ к экрану за 15 секунд')), CAPTURE_TIMEOUT_MS))
    ])
  } catch (error) {
    reportFailure(`не удалось начать запись экрана: ${error.message}`)
    return
  }
  state.recording = true
  ipc.observe.started()
  seen('Работайте как обычно — ИИ определяет этап и спросит, когда будет удобно.')
  renderToggles()
  state.timers.push(setInterval(() => { $('#rec-time').textContent = clock(Date.now() - state.started) }, 1000))
  state.timers.push(setInterval(() => {
    if (state.demo) $('#demo-time').textContent = `${Math.floor((Date.now() - state.demo.started) / 1000)} с`
  }, 500))
  state.timers.push(setInterval(frameTick, FRAME_MS))
  state.timers.push(setInterval(flushEvents, EVENTS_MS))
  if (!info.observer.available) note('Сбор действий ОС недоступен — ИИ опирается только на кадры экрана.')
  else if (!info.observer.uia) note('Клики и клавиши собираются. Имена кнопок не читаются — на компьютере нет пакета uiautomation.')
  if (!info.live) {
    setLive('Без Gemini', 'bad')
    note('Ключ Gemini не задан: идёт запись экрана и действий; вопросы из очереди система задаст по совпадению с вашими действиями, отвечайте текстом.')
    return
  }
  setLive('Gemini: подключение…', '')
  state.live = new LiveClient(info.live, {
    status: setLive,
    fatal: showError,
    toolCall: onToolCalls,
    userSpeech: onUserSpeech
  })
  state.live.connect()
  sendLive('[НАЧАЛО НАБЛЮДЕНИЯ] Сотрудник начинает работу. Наблюдай молча и фиксируй шаги; неясности — через note_question.')
}

boot()
