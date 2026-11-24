import { app } from 'electron'
import { type ChildProcess } from 'node:child_process'
import { existsSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { resolveWindowsPythonExe, spawnHidden } from './spawnHidden'

const READY_MS = 4000
const POST_MS = 250

export interface WatchStatus {
  available: boolean
  uia: boolean
}

interface WatchRequest {
  sessionId: string
  token: string
  backendUrl: string
  ignoreExe: string
}

interface Pending {
  events: Record<string, unknown>[]
  lastActionMs: number
  lastKeyMs: number
  available: boolean
  uia: boolean
  dirty: boolean
}

let child: ChildProcess | null = null
let sessionId = ''
let token = ''
let backendUrl = ''
let ready: ((status: WatchStatus) => void) | null = null
let readyTimer: NodeJS.Timeout | null = null
let postTimer: NodeJS.Timeout | null = null
let posting = false
let stopped = true
let sawReady = false
const pending: Pending = { events: [], lastActionMs: 0, lastKeyMs: 0, available: false, uia: false, dirty: false }

export function scriptPath(): string {
  const candidates = [
    process.resourcesPath,
    app.getAppPath(),
    resolve(app.getAppPath(), '..'),
    resolve(__dirname, '..', '..'),
    process.cwd()
  ]
  for (const base of candidates) {
    const guess = join(base, 'pybridge', 'screen_observer_run.py')
    if (existsSync(guess)) return guess
  }
  return ''
}

export function pythonExe(): string {
  const bundled = join(process.resourcesPath, 'python', process.platform === 'win32' ? 'python.exe' : 'python')
  if (app.isPackaged && existsSync(bundled)) return bundled
  return resolveWindowsPythonExe()
}

function finishReady(status: WatchStatus): void {
  if (readyTimer) clearTimeout(readyTimer)
  readyTimer = null
  const resolveReady = ready
  ready = null
  resolveReady?.(status)
}

function schedulePost(): void {
  if (postTimer || stopped) return
  postTimer = setTimeout(() => {
    postTimer = null
    void flush()
  }, POST_MS)
}

async function flush(): Promise<void> {
  if (posting || stopped || !sessionId) return
  if (!pending.dirty && !pending.events.length) return
  posting = true
  const events = pending.events.splice(0, 40)
  const body = {
    sentAt: Date.now(),
    events,
    lastActionMs: pending.lastActionMs,
    lastKeyMs: pending.lastKeyMs,
    available: pending.available,
    uia: pending.uia
  }
  pending.dirty = false
  try {
    const response = await fetch(`${backendUrl}/api/v1/bp/sessions/${encodeURIComponent(sessionId)}/actions`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    })
    if (response.ok && sawReady) finishReady({ available: body.available, uia: body.uia })
    else if (response.status === 404 || response.status === 400) {
      finishReady({ available: false, uia: false })
      stopInputWatcher()
    }
  } catch (error) {
    console.error(`[input-watcher] ${error instanceof Error ? error.message : String(error)}`)
  } finally {
    posting = false
    if (!stopped && (pending.dirty || pending.events.length)) schedulePost()
  }
}

function onLine(line: string): void {
  let message: { type?: string; available?: boolean; uia?: boolean; lastActionMs?: number; lastKeyMs?: number; events?: Record<string, unknown>[] }
  try {
    message = JSON.parse(line)
  } catch {
    return
  }
  if (message.type === 'ready') {
    sawReady = true
    pending.available = Boolean(message.available)
    pending.uia = Boolean(message.uia)
    if (!pending.available) {
      finishReady({ available: false, uia: false })
      stopInputWatcher()
      return
    }
    pending.dirty = true
    schedulePost()
    return
  }
  if (message.type === 'activity') {
    pending.lastActionMs = Number(message.lastActionMs) || pending.lastActionMs
    pending.lastKeyMs = Number(message.lastKeyMs) || pending.lastKeyMs
    pending.dirty = true
    schedulePost()
    return
  }
  if (message.type === 'events' && Array.isArray(message.events)) {
    pending.events.push(...message.events)
    if (pending.events.length > 120) pending.events.splice(0, pending.events.length - 120)
    pending.dirty = true
    schedulePost()
  }
}

export function stopInputWatcher(): void {
  stopped = true
  sessionId = ''
  if (postTimer) clearTimeout(postTimer)
  postTimer = null
  finishReady({ available: false, uia: false })
  const proc = child
  child = null
  if (proc && !proc.killed) proc.kill()
}

export function startInputWatcher(request: WatchRequest): Promise<WatchStatus> {
  if (!stopped && child && sessionId === request.sessionId) {
    return Promise.resolve({ available: pending.available, uia: pending.uia })
  }
  stopInputWatcher()
  const script = scriptPath()
  if (!script || !request.sessionId) return Promise.resolve({ available: false, uia: false })
  stopped = false
  sawReady = false
  sessionId = request.sessionId
  token = request.token
  backendUrl = request.backendUrl.replace(/\/+$/, '')
  pending.events = []
  pending.lastActionMs = 0
  pending.lastKeyMs = 0
  pending.available = false
  pending.uia = false
  pending.dirty = false

  const status = new Promise<WatchStatus>((resolveStatus) => {
    ready = resolveStatus
    readyTimer = setTimeout(() => finishReady({ available: false, uia: false }), READY_MS)
  })

  let buffer = ''
  const proc = spawnHidden(pythonExe(), ['-u', script, request.ignoreExe], {
    cwd: join(script, '..'),
    env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    stdio: ['ignore', 'pipe', 'pipe']
  })
  child = proc
  proc.stdout?.setEncoding('utf8')
  proc.stdout?.on('data', (chunk: string) => {
    buffer += chunk
    const lines = buffer.split(/\r?\n/)
    buffer = lines.pop() || ''
    for (const line of lines) if (line.trim()) onLine(line.trim())
  })
  proc.stderr?.setEncoding('utf8')
  proc.stderr?.on('data', (chunk: string) => {
    const text = String(chunk).trim()
    if (text) console.error(`[input-watcher] ${text}`)
  })
  proc.on('error', (error) => {
    console.error(`[input-watcher] ${error.message}`)
    if (child === proc) finishReady({ available: false, uia: false })
  })
  proc.on('exit', () => {
    if (child !== proc) return
    child = null
    if (!stopped) finishReady({ available: pending.available, uia: pending.uia })
  })
  return status
}
