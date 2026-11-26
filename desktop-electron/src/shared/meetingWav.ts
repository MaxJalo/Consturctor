/** PCM WAV helpers shared by the recorder window and the file writer. */

export const BAR_COUNT = 24

export type MeetingAudioPhase = 'idle' | 'starting' | 'recording' | 'paused' | 'saving'

export type MeetingAudioCommand = 'pause' | 'resume' | 'stop'

export interface MeetingAudioBegin {
  meetingKey: string
  subject: string
}

export interface MeetingAudioState {
  meetingKey: string
  subject: string
  phase: MeetingAudioPhase
  elapsedMs: number
  levels: number[]
  path: string
  dir: string
  error: string
}

const PHASES = new Set<MeetingAudioPhase>(['idle', 'starting', 'recording', 'paused', 'saving'])

export function silentLevels(): number[] {
  return Array.from({ length: BAR_COUNT }, () => 0.08)
}

export function emptyMeetingAudioState(): MeetingAudioState {
  return {
    meetingKey: '',
    subject: '',
    phase: 'idle',
    elapsedMs: 0,
    levels: silentLevels(),
    path: '',
    dir: '',
    error: ''
  }
}

export function isMeetingAudioCommand(value: unknown): value is MeetingAudioCommand {
  return value === 'pause' || value === 'resume' || value === 'stop'
}

export function readMeetingAudioState(input: unknown): MeetingAudioState | null {
  if (!input || typeof input !== 'object') return null
  const row = input as Partial<MeetingAudioState>
  const phase = String(row.phase || '') as MeetingAudioPhase
  if (!PHASES.has(phase)) return null
  const levelsIn = Array.isArray(row.levels) ? row.levels : []
  const levels: number[] = []
  for (let index = 0; index < BAR_COUNT; index += 1) {
    const value = Number(levelsIn[index])
    levels.push(Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0.08)
  }
  return {
    meetingKey: String(row.meetingKey || '').slice(0, 400),
    subject: String(row.subject || '').slice(0, 200),
    phase,
    elapsedMs: Math.max(0, Math.min(Number(row.elapsedMs) || 0, 24 * 60 * 60 * 1000)),
    levels,
    path: String(row.path || '').slice(0, 1000),
    dir: String(row.dir || '').slice(0, 1000),
    error: String(row.error || '').slice(0, 500)
  }
}

export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const seconds = total % 60
  const pad = (value: number): string => String(value).padStart(2, '0')
  if (hours > 0) return `${hours}:${pad(minutes)}:${pad(seconds)}`
  return `${pad(minutes)}:${pad(seconds)}`
}

/** Windows file name from the meeting subject. */
export function safeMeetingSubject(subject: string): string {
  const clean = subject
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/g, '')
    .slice(0, 60)
    .trim()
  return clean || 'Совещание'
}

export function meetingWavFileName(subject: string, when = new Date()): string {
  const pad = (value: number): string => String(value).padStart(2, '0')
  const stamp = `${when.getFullYear()}-${pad(when.getMonth() + 1)}-${pad(when.getDate())}_${pad(when.getHours())}-${pad(when.getMinutes())}`
  return `${stamp} ${safeMeetingSubject(subject)}.wav`
}

/** 16-bit mono PCM WAV header. `dataBytes` is the size of the sample payload. */
export function wavHeader(dataBytes: number, sampleRate: number, channels = 1, bitsPerSample = 16): Uint8Array {
  const blockAlign = channels * (bitsPerSample / 8)
  const buffer = new ArrayBuffer(44)
  const view = new DataView(buffer)
  writeAscii(view, 0, 'RIFF')
  view.setUint32(4, 36 + dataBytes, true)
  writeAscii(view, 8, 'WAVE')
  writeAscii(view, 12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, channels, true)
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * blockAlign, true)
  view.setUint16(32, blockAlign, true)
  view.setUint16(34, bitsPerSample, true)
  writeAscii(view, 36, 'data')
  view.setUint32(40, dataBytes, true)
  return new Uint8Array(buffer)
}

/** Pack float samples [-1, 1] into little-endian 16-bit PCM. */
export function floatToInt16(input: Float32Array): Uint8Array {
  const out = new Uint8Array(input.length * 2)
  const view = new DataView(out.buffer)
  for (let index = 0; index < input.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, input[index] || 0))
    view.setInt16(index * 2, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true)
  }
  return out
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let index = 0; index < text.length; index += 1) {
    view.setUint8(offset + index, text.charCodeAt(index))
  }
}
