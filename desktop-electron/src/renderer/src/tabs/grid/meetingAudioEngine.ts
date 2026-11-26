import { useSyncExternalStore } from 'react'
import {
  emptyMeetingAudioState,
  floatToInt16,
  silentLevels,
  BAR_COUNT,
  type MeetingAudioBegin,
  type MeetingAudioState
} from '@shared/meetingWav'

/**
 * Captures the microphone in the plaque window. That window stays shown (parked
 * off-screen) so minimizing Оркестратор does not suspend the AudioContext.
 */

interface LegacyAudioContext extends AudioContext {
  createScriptProcessor(
    bufferSize: number,
    numberOfInputChannels: number,
    numberOfOutputChannels: number
  ): ScriptProcessorNode
}

class CaptureCancelled extends Error {
  constructor() {
    super('cancelled')
    this.name = 'CaptureCancelled'
  }
}

let snap: MeetingAudioState = emptyMeetingAudioState()
const listeners = new Set<() => void>()
let phase: MeetingAudioState['phase'] = 'idle'
let meetingKey = ''
let subject = ''
let path = ''
let dir = ''
let error = ''
let elapsedAccum = 0
let segmentStart = 0
let accepting = false
let stopWanted = false
let timer = 0
let ctx: AudioContext | null = null
let stream: MediaStream | null = null
let sourceNode: MediaStreamAudioSourceNode | null = null
let analyser: AnalyserNode | null = null
let mute: GainNode | null = null
let worklet: AudioWorkletNode | null = null
let processor: ScriptProcessorNode | null = null

function elapsedNow(): number {
  if (phase !== 'recording') return elapsedAccum
  return elapsedAccum + (performance.now() - segmentStart)
}

function readBars(): number[] {
  if (!analyser || (phase !== 'recording' && phase !== 'paused')) return silentLevels()
  const bins = new Uint8Array(analyser.frequencyBinCount)
  analyser.getByteFrequencyData(bins)
  const levels: number[] = []
  const step = Math.max(1, Math.floor(bins.length / BAR_COUNT))
  for (let index = 0; index < BAR_COUNT; index += 1) {
    const from = index * step
    const to = Math.min(bins.length, from + step)
    let sum = 0
    for (let bin = from; bin < to; bin += 1) sum += bins[bin] || 0
    const avg = to > from ? sum / (to - from) : 0
    levels.push(Math.max(0.06, Math.min(1, Math.sqrt(avg / 255))))
  }
  return levels
}

function currentState(): MeetingAudioState {
  return {
    meetingKey,
    subject,
    phase,
    elapsedMs: elapsedNow(),
    levels: readBars(),
    path,
    dir,
    error
  }
}

function publish(): void {
  snap = currentState()
  listeners.forEach((listener) => listener())
  window.api.meetingAudio.publish(snap)
}

function startClock(): void {
  if (timer) return
  timer = window.setInterval(() => {
    if (phase === 'recording' && ctx?.state === 'suspended') void ctx.resume()
    if (phase === 'recording' || phase === 'paused' || phase === 'starting') publish()
  }, 80)
}

function stopClock(): void {
  if (!timer) return
  window.clearInterval(timer)
  timer = 0
}

function ensureActive(): void {
  if (stopWanted) throw new CaptureCancelled()
}

function micError(err: unknown): string {
  const name = err instanceof DOMException ? err.name : ''
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
    return 'Нет доступа к микрофону. Разрешите его в параметрах Windows.'
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') return 'Микрофон не найден.'
  if (name === 'NotReadableError') return 'Микрофон занят другим приложением.'
  if (err instanceof Error && err.message.trim() && err.name !== 'CaptureCancelled') return err.message
  return 'Не удалось начать аудиозапись.'
}

function workletModuleUrl(): string {
  const code = `
    class MeetingRecorderProcessor extends AudioWorkletProcessor {
      constructor() {
        super()
        this.pending = new Float32Array(2048)
        this.used = 0
      }
      process(inputs) {
        const channel = inputs[0] && inputs[0][0]
        if (!channel || !channel.length) return true
        let offset = 0
        while (offset < channel.length) {
          const space = this.pending.length - this.used
          const take = Math.min(space, channel.length - offset)
          this.pending.set(channel.subarray(offset, offset + take), this.used)
          this.used += take
          offset += take
          if (this.used === this.pending.length) {
            this.port.postMessage(new Float32Array(this.pending))
            this.used = 0
          }
        }
        return true
      }
    }
    registerProcessor('meeting-recorder', MeetingRecorderProcessor)
  `
  return URL.createObjectURL(new Blob([code], { type: 'application/javascript' }))
}

async function connectGraph(context: AudioContext, media: MediaStream): Promise<void> {
  sourceNode = context.createMediaStreamSource(media)
  analyser = context.createAnalyser()
  analyser.fftSize = 256
  analyser.smoothingTimeConstant = 0.72
  mute = context.createGain()
  mute.gain.value = 0.00001
  sourceNode.connect(analyser)
  try {
    const url = workletModuleUrl()
    try {
      await context.audioWorklet.addModule(url)
    } finally {
      URL.revokeObjectURL(url)
    }
    worklet = new AudioWorkletNode(context, 'meeting-recorder')
    worklet.port.onmessage = (event: MessageEvent<Float32Array>) => {
      if (!accepting) return
      const data = event.data
      if (!(data instanceof Float32Array) || data.length === 0) return
      window.api.meetingAudio.pushPcm(floatToInt16(data))
    }
    analyser.connect(worklet)
    worklet.connect(mute)
  } catch (err) {
    console.warn('AudioWorklet недоступен, запасной захват', err)
    try {
      worklet?.disconnect()
    } catch {
      /* node was not connected */
    }
    worklet = null
    const legacy = context as LegacyAudioContext
    processor = legacy.createScriptProcessor(4096, 1, 1)
    processor.onaudioprocess = (event: AudioProcessingEvent) => {
      if (!accepting) return
      window.api.meetingAudio.pushPcm(floatToInt16(event.inputBuffer.getChannelData(0)))
    }
    analyser.connect(processor)
    processor.connect(mute)
  }
  mute.connect(context.destination)
}

async function teardown(): Promise<void> {
  accepting = false
  stopClock()
  try {
    worklet?.port.close()
  } catch {
    /* already closed */
  }
  try {
    worklet?.disconnect()
  } catch {
    /* already disconnected */
  }
  try {
    processor?.disconnect()
  } catch {
    /* already disconnected */
  }
  try {
    analyser?.disconnect()
  } catch {
    /* already disconnected */
  }
  try {
    sourceNode?.disconnect()
  } catch {
    /* already disconnected */
  }
  try {
    mute?.disconnect()
  } catch {
    /* already disconnected */
  }
  worklet = null
  processor = null
  analyser = null
  sourceNode = null
  mute = null
  stream?.getTracks().forEach((track) => track.stop())
  stream = null
  if (ctx) {
    const closing = ctx
    ctx = null
    await closing.close().catch(() => undefined)
  }
}

async function startCapture(input: MeetingAudioBegin): Promise<void> {
  if (phase !== 'idle') return
  stopWanted = false
  error = ''
  path = ''
  dir = ''
  meetingKey = input.meetingKey
  subject = input.subject || 'Совещание'
  phase = 'starting'
  elapsedAccum = 0
  segmentStart = performance.now()
  publish()
  startClock()
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1
      },
      video: false
    })
    ensureActive()
    ctx = new AudioContext()
    if (ctx.state === 'suspended') await ctx.resume()
    ensureActive()
    const opened = await window.api.meetingAudio.openFile({ sampleRate: ctx.sampleRate })
    ensureActive()
    if (!opened.ok || !opened.path) throw new Error(opened.error || 'Не удалось создать файл WAV')
    path = opened.path
    dir = opened.dir || ''
    await connectGraph(ctx, stream)
    ensureActive()
    accepting = true
    phase = 'recording'
    segmentStart = performance.now()
    elapsedAccum = 0
    publish()
  } catch (err) {
    const cancelled = stopWanted || err instanceof CaptureCancelled
    stopWanted = false
    accepting = false
    await teardown()
    path = ''
    dir = ''
    phase = 'idle'
    error = cancelled ? '' : micError(err)
    publish()
    if (cancelled) await window.api.meetingAudio.cancel()
    else await window.api.meetingAudio.fail(error)
  }
}

function pauseCapture(): void {
  if (phase !== 'recording') return
  elapsedAccum += performance.now() - segmentStart
  phase = 'paused'
  accepting = false
  publish()
}

function resumeCapture(): void {
  if (phase !== 'paused') return
  phase = 'recording'
  accepting = true
  segmentStart = performance.now()
  if (ctx?.state === 'suspended') void ctx.resume()
  publish()
}

async function finishCapture(): Promise<void> {
  if (phase !== 'recording' && phase !== 'paused') return
  if (phase === 'recording') elapsedAccum += performance.now() - segmentStart
  accepting = false
  phase = 'saving'
  publish()
  stopClock()
  await new Promise((resolve) => window.setTimeout(resolve, 80))
  await teardown()
  const saved = await window.api.meetingAudio.stop()
  path = saved.path || path
  dir = saved.dir || dir
  error = saved.ok === false ? saved.error || 'Не удалось сохранить запись' : ''
  phase = 'idle'
  publish()
}

function requestStop(): void {
  if (phase === 'saving' || phase === 'idle') return
  if (phase === 'starting') {
    stopWanted = true
    stream?.getTracks().forEach((track) => track.stop())
    return
  }
  void finishCapture()
}

export function useDockCapture(): MeetingAudioState {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => snap,
    () => snap
  )
}

export function dockPause(): void {
  pauseCapture()
}

export function dockResume(): void {
  resumeCapture()
}

export function dockStop(): void {
  requestStop()
}

function registerDock(): void {
  window.api.meetingAudio.onBegin((payload) => {
    void startCapture(payload)
  })
  window.api.meetingAudio.onCommand((action) => {
    if (action === 'pause') pauseCapture()
    else if (action === 'resume') resumeCapture()
    else requestStop()
  })
  window.addEventListener('beforeunload', () => {
    if (phase === 'idle') return
    accepting = false
    window.api.meetingAudio.stopSync()
  })
  window.api.meetingAudio.dockReady()
}

if (new URLSearchParams(window.location.search).get('view') === 'meeting-audio') {
  registerDock()
}
