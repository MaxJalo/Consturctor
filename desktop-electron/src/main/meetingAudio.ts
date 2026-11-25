import {
  app,
  BrowserWindow,
  ipcMain,
  powerSaveBlocker,
  screen,
  session,
  shell,
  type IpcMainEvent,
  type IpcMainInvokeEvent
} from 'electron'
import { execFileSync } from 'node:child_process'
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, unlinkSync, writeFileSync, writeSync } from 'node:fs'
import { randomUUID } from 'node:crypto'
import { basename, isAbsolute, join, relative, resolve } from 'node:path'
import {
  emptyMeetingAudioState,
  isMeetingAudioCommand,
  meetingWavFileName,
  readMeetingAudioState,
  wavHeader,
  type MeetingAudioBegin,
  type MeetingAudioState
} from '../shared/meetingWav'

/**
 * Microphone capture lives in a small always-shown window. Minimizing the main
 * window would otherwise mark the page hidden and Chrome would suspend the mic.
 * While the main window is open the recorder is parked off-screen; on minimize
 * it becomes the on-screen plaque.
 */

const DOCK_WIDTH = 540
const DOCK_HEIGHT = 140

interface StartResult {
  ok: boolean
  path?: string
  dir?: string
  error?: string
}

class WavSink {
  private fd: number | null = null
  private dataBytes = 0
  private lastPatch = 0

  constructor(
    readonly filePath: string,
    private readonly sampleRate: number
  ) {
    this.fd = openSync(filePath, 'w')
    writeSync(this.fd, Buffer.from(wavHeader(0, sampleRate)))
  }

  write(chunk: Buffer): void {
    if (this.fd == null || chunk.length === 0) return
    const even = chunk.length % 2 === 0 ? chunk : chunk.subarray(0, chunk.length - 1)
    if (even.length === 0) return
    writeSync(this.fd, even)
    this.dataBytes += even.length
    const now = Date.now()
    if (now - this.lastPatch > 2000) {
      this.patch()
      this.lastPatch = now
    }
  }

  finish(): string {
    if (this.fd == null) return this.filePath
    this.patch()
    closeSync(this.fd)
    this.fd = null
    return this.filePath
  }

  discard(): void {
    if (this.fd != null) {
      closeSync(this.fd)
      this.fd = null
    }
    try {
      unlinkSync(this.filePath)
    } catch {
      /* already gone */
    }
  }

  private patch(): void {
    if (this.fd == null) return
    const header = Buffer.from(wavHeader(this.dataBytes, this.sampleRate))
    writeSync(this.fd, header, 0, header.length, 0)
  }
}

let mainWindow: BrowserWindow | null = null
let dock: BrowserWindow | null = null
let dockReady = false
let readyWaiters: Array<() => void> = []
let page: { devUrl: string; file: string } = { devUrl: '', file: '' }
let sink: WavSink | null = null
let sinkDir = ''
let sessionSubject = 'Совещание'
let active = false
let abortBegin = false
let allowDockClose = false
let pendingStart: ((result: StartResult) => void) | null = null
let startTimer: NodeJS.Timeout | null = null
let hideTimer: NodeJS.Timeout | null = null
let sleepBlocker = 0
let plaqueVisible = false
let dockPos: { x: number; y: number } | null = null
let dragOrigin: { x: number; y: number } | null = null
let latest: MeetingAudioState = emptyMeetingAudioState()
const transcribeWaiters = new Map<string, (result: { ok: boolean; error?: string }) => void>()
let dockLoad: Promise<BrowserWindow> | null = null

export function installMeetingAudioPermissions(): void {
  session.defaultSession.setPermissionRequestHandler((_webContents, permission, callback, details) => {
    if (permission !== 'media') {
      callback(true)
      return
    }
    const types = 'mediaTypes' in details ? details.mediaTypes : undefined
    callback(!types || types.length === 0 || types.every((item) => item === 'audio'))
  })
}

export function setMeetingAudioPage(devUrl: string, file: string): void {
  page = { devUrl: devUrl || '', file: file || '' }
}

export function bindMeetingAudioWindow(win: BrowserWindow): void {
  mainWindow = win
  const flag = '__meetingAudioBound'
  const marked = win as BrowserWindow & { [flag]?: boolean }
  if (marked[flag]) return
  marked[flag] = true
  win.on('minimize', () => {
    setTimeout(() => {
      if (!mainWindow || mainWindow.isDestroyed() || !mainWindow.isMinimized()) return
      if (active) revealDock()
    }, 180)
  })
  win.on('restore', () => {
    clearHideTimer()
    if (active) concealDock()
    else hideDock()
  })
  win.on('close', () => {
    finishSink()
    active = false
    destroyDock()
  })
}

export function registerMeetingAudioIpc(): void {
  ipcListen('meeting-audio:dock-ready', (event) => {
    if (!isDock(event)) return
    dockReady = true
    const waiters = readyWaiters
    readyWaiters = []
    waiters.forEach((resolve) => resolve())
  })

  ipcListen('meeting-audio:pcm', (event, payload: unknown) => {
    if (!isDock(event) || !sink) return
    const chunk = asBuffer(payload)
    if (!chunk || chunk.length === 0 || chunk.length > 256 * 1024) return
    try {
      sink.write(chunk)
    } catch (err) {
      console.error('Meeting audio write failed', err)
    }
  })

  ipcListen('meeting-audio:publish', (event, payload: unknown) => {
    if (!isDock(event)) return
    const state = readMeetingAudioState(payload)
    if (!state) return
    latest = state
    if (state.phase === 'recording') {
      active = true
      resolveStart({ ok: true, path: state.path, dir: state.dir })
    }
    sendToMain(state)
  })

  ipcListen('meeting-audio:stop-sync', (event) => {
    if (!isDock(event)) return
    finishSink()
    active = false
  })

  ipcHandle('meeting-audio:begin', async (event, payload: unknown) => {
    if (!isMain(event)) return { ok: false, error: 'Запись запускается из окна Оркестратора' }
    if (active) return { ok: false, error: 'Уже идёт аудиозапись' }
    const begin = readBegin(payload)
    if (!begin) return { ok: false, error: 'Не выбрано совещание' }
    active = true
    abortBegin = false
    clearHideTimer()
    try {
      const win = await ensureDock()
      await waitDockReady()
      if (abortBegin) {
        active = false
        hideDock()
        return { ok: false, error: '' }
      }
      if (mainIsMinimized()) revealDock()
      else concealDock()
      const result = await new Promise<StartResult>((resolve) => {
        pendingStart = resolve
        startTimer = setTimeout(() => {
          resolveStart({ ok: false, error: 'Не удалось дождаться микрофона' })
          discardSink()
          active = false
          if (dock && !dock.isDestroyed()) dock.webContents.send('meeting-audio:command', 'stop')
          hideDock()
        }, 60_000)
        win.webContents.send('meeting-audio:begin', begin)
      })
      if (!result.ok) {
        active = false
        hideDock()
      }
      return result
    } catch (err) {
      active = false
      hideDock()
      const message = err instanceof Error ? err.message : 'Не удалось открыть окно записи'
      return { ok: false, error: message }
    }
  })

  ipcHandle('meeting-audio:open-file', (event, payload: unknown) => {
    if (!isDock(event)) return { ok: false, error: 'Запись отменена' }
    if (!pendingStart) return { ok: false, error: 'Запись отменена' }
    const sampleRate = normalizeRate((payload as { sampleRate?: unknown } | null)?.sampleRate)
    try {
      if (sink) sink.discard()
      const dir = meetingsDir()
      mkdirSync(dir, { recursive: true })
      const filePath = uniqueWavPath(dir, meetingWavFileName(sessionSubject))
      sink = new WavSink(filePath, sampleRate)
      sinkDir = dir
      blockSleep()
      return { ok: true, path: filePath, dir }
    } catch (err) {
      console.error('Meeting audio file create failed', err)
      return { ok: false, error: 'Не удалось создать файл WAV' }
    }
  })

  ipcHandle('meeting-audio:fail', (event, message: unknown) => {
    if (!isDock(event)) return { ok: false }
    discardSink()
    active = false
    resolveStart({ ok: false, error: String(message || 'Не удалось начать аудиозапись') })
    return { ok: true }
  })

  ipcHandle('meeting-audio:cancel', (event) => {
    if (!isDock(event)) return { ok: false }
    discardSink()
    active = false
    resolveStart({ ok: false, error: '' })
    return { ok: true }
  })

  ipcHandle('meeting-audio:stop', (event) => {
    if (!isDock(event)) return { ok: false, error: 'Нет записи' }
    const saved = finishSink()
    active = false
    resolveStart({ ok: true, path: saved.path, dir: saved.dir })
    if (mainIsMinimized() && saved.path) revealDock()
    else hideDock()
    return { ok: true, path: saved.path, dir: saved.dir }
  })

  ipcHandle('meeting-audio:command', (event, action: unknown) => {
    if (!isMeetingAudioCommand(action)) return { ok: false }
    if (isMain(event) && action === 'stop' && !sink) abortBegin = true
    if (!dock || dock.isDestroyed()) return { ok: abortBegin }
    if (event.sender.id === dock.webContents.id) return { ok: false }
    dock.webContents.send('meeting-audio:command', action)
    return { ok: true }
  })

  ipcHandle('meeting-audio:snapshot', () => latest)

  ipcHandle('meeting-audio:saved', (event) => {
    if (!isMain(event)) return {}
    return readSavedRecordings()
  })

  ipcHandle('meeting-audio:transcribe', async (event, payload: unknown) => {
    if (!isDock(event)) return { ok: false, error: 'Расшифровка запускается с плашки записи' }
    const request = readTranscribeRequest(payload)
    if (!request) return { ok: false, error: 'Файл записи не найден' }
    if (!mainWindow || mainWindow.isDestroyed()) return { ok: false, error: 'Окно Оркестратора закрыто' }
    const requestId = randomUUID()
    const result = await new Promise<{ ok: boolean; error?: string }>((resolve) => {
      const timer = setTimeout(() => {
        transcribeWaiters.delete(requestId)
        resolve({ ok: false, error: 'Оркестратор не ответил' })
      }, 5 * 60_000)
      transcribeWaiters.set(requestId, (value) => {
        clearTimeout(timer)
        resolve(value)
      })
      mainWindow?.webContents.send('meeting-audio:transcribe', { requestId, ...request })
    })
    if (result.ok) hideDock()
    return result
  })

  ipcListen('meeting-audio:transcribe-result', (event, payload: unknown) => {
    if (!isMain(event)) return
    const row = payload as { requestId?: unknown; ok?: unknown; error?: unknown } | null
    const requestId = String(row?.requestId || '')
    const done = transcribeWaiters.get(requestId)
    if (!done) return
    transcribeWaiters.delete(requestId)
    done({ ok: Boolean(row?.ok), error: String(row?.error || '') })
  })

  // CSS app-region drag does not move a transparent window on Windows.
  ipcListen('meeting-audio:drag-start', (event) => {
    if (!isDock(event) || !dock || dock.isDestroyed()) return
    const [x, y] = dock.getPosition()
    dragOrigin = { x, y }
  })

  ipcListen('meeting-audio:drag-move', (event, payload: unknown) => {
    if (!isDock(event) || !dragOrigin || !dock || dock.isDestroyed()) return
    const row = payload as { dx?: unknown; dy?: unknown } | null
    const dx = row?.dx
    const dy = row?.dy
    if (typeof dx !== 'number' || typeof dy !== 'number' || !Number.isFinite(dx) || !Number.isFinite(dy)) return
    if (Math.abs(dx) > 8000 || Math.abs(dy) > 8000) return
    const next = clampDock(dragOrigin.x + dx, dragOrigin.y + dy)
    dockPos = next
    dock.setPosition(next.x, next.y)
  })

  ipcListen('meeting-audio:drag-end', (event) => {
    if (!isDock(event)) return
    dragOrigin = null
  })

  ipcHandle('meeting-audio:reveal', (_event, filePath: unknown) => {
    const target = typeof filePath === 'string' ? filePath.trim() : ''
    if (!target || !existsSync(target) || !isInsideMeetings(target)) {
      return { ok: false, error: 'Файл не найден' }
    }
    shell.showItemInFolder(target)
    return { ok: true }
  })
}

export function finalizeMeetingAudio(): void {
  finishSink()
  active = false
  destroyDock()
}

function ipcHandle(channel: string, handler: (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown): void {
  ipcMain.removeHandler(channel)
  ipcMain.handle(channel, handler)
}

function ipcListen(channel: string, listener: (event: IpcMainEvent, ...args: unknown[]) => void): void {
  ipcMain.removeAllListeners(channel)
  ipcMain.on(channel, listener)
}

function readBegin(input: unknown): MeetingAudioBegin | null {
  if (!input || typeof input !== 'object') return null
  const row = input as { meetingKey?: unknown; subject?: unknown }
  const meetingKey = String(row.meetingKey || '').trim()
  if (!meetingKey) return null
  const subject = String(row.subject || '').trim().slice(0, 200) || 'Совещание'
  sessionSubject = subject
  latest = { ...latest, meetingKey, subject, error: '' }
  return { meetingKey, subject }
}

function resolveStart(result: StartResult): void {
  if (startTimer) clearTimeout(startTimer)
  startTimer = null
  const waiter = pendingStart
  pendingStart = null
  waiter?.(result)
}

function meetingsDir(): string {
  return join(app.getPath('documents'), 'Оркестратор', 'Совещания')
}

const RECORDINGS_INDEX = 'recordings.json'

interface SavedRecording {
  path: string
  dir: string
  name: string
}

function recordingsIndexPath(): string {
  return join(meetingsDir(), RECORDINGS_INDEX)
}

function readSavedRecordings(): Record<string, SavedRecording> {
  let parsed: unknown
  try {
    parsed = JSON.parse(readFileSync(recordingsIndexPath(), 'utf8'))
  } catch {
    return {}
  }
  const items = (parsed as { items?: unknown } | null)?.items
  if (!items || typeof items !== 'object') return {}
  const saved: Record<string, SavedRecording> = {}
  let dropped = false
  for (const [key, row] of Object.entries(items as Record<string, unknown>)) {
    const meetingKey = key.trim().slice(0, 400)
    const item = row as { path?: unknown; dir?: unknown; name?: unknown } | null
    const filePath = String(item?.path || '').trim()
    if (!meetingKey || !filePath || !isInsideMeetings(filePath) || !existsSync(filePath)) {
      dropped = true
      continue
    }
    saved[meetingKey] = {
      path: filePath,
      dir: String(item?.dir || ''),
      name: String(item?.name || basename(filePath))
    }
  }
  if (dropped) writeSavedRecordings(saved)
  return saved
}

function writeSavedRecordings(items: Record<string, SavedRecording>): void {
  const dir = meetingsDir()
  mkdirSync(dir, { recursive: true })
  const file = recordingsIndexPath()
  const temp = `${file}.tmp`
  writeFileSync(temp, JSON.stringify({ version: 1, items }, null, 2), 'utf8')
  hideFile(temp)
  try {
    unlinkSync(file)
  } catch {
    /* first write */
  }
  renameSync(temp, file)
  hideFile(file)
}

function hideFile(filePath: string): void {
  if (process.platform !== 'win32') return
  try {
    execFileSync('attrib', ['+h', filePath], { windowsHide: true, stdio: 'ignore' })
  } catch {
    /* the index stays readable either way */
  }
}

function readTranscribeRequest(payload: unknown): { meetingKey: string; path: string; subject: string } | null {
  if (!payload || typeof payload !== 'object') return null
  const row = payload as { meetingKey?: unknown; path?: unknown; subject?: unknown }
  const meetingKey = String(row.meetingKey || '').trim().slice(0, 400)
  const filePath = String(row.path || '').trim()
  const subject = String(row.subject || '').trim().slice(0, 200)
  if (!meetingKey || !filePath || !isInsideMeetings(filePath) || !existsSync(filePath)) return null
  const known = readSavedRecordings()[meetingKey]
  const current = latest.meetingKey === meetingKey && latest.path && resolve(latest.path) === resolve(filePath)
  const indexed = Boolean(known && resolve(known.path) === resolve(filePath))
  if (!current && !indexed) return null
  return { meetingKey, path: filePath, subject }
}

function rememberRecording(meetingKey: string, filePath: string, dir: string): void {
  const key = meetingKey.trim().slice(0, 400)
  if (!key || !filePath || !isInsideMeetings(filePath)) return
  const saved = readSavedRecordings()
  saved[key] = { path: filePath, dir, name: basename(filePath) }
  writeSavedRecordings(saved)
}

function isInsideMeetings(filePath: string): boolean {
  const rel = relative(resolve(meetingsDir()), resolve(filePath))
  return rel !== '' && !rel.startsWith('..') && !isAbsolute(rel)
}

function uniqueWavPath(dir: string, fileName: string): string {
  const dot = fileName.lastIndexOf('.')
  const stem = dot > 0 ? fileName.slice(0, dot) : fileName
  const ext = dot > 0 ? fileName.slice(dot) : '.wav'
  let candidate = join(dir, fileName)
  let index = 2
  while (existsSync(candidate)) {
    candidate = join(dir, `${stem} (${index})${ext}`)
    index += 1
  }
  return candidate
}

function normalizeRate(value: unknown): number {
  const rate = Math.round(Number(value))
  if (!Number.isFinite(rate) || rate < 8000 || rate > 192000) return 48000
  return rate
}

function asBuffer(payload: unknown): Buffer | null {
  if (Buffer.isBuffer(payload)) return payload
  if (payload instanceof Uint8Array) return Buffer.from(payload)
  return null
}

function finishSink(): { path: string; dir: string } {
  unblockSleep()
  if (!sink) return { path: '', dir: '' }
  const filePath = sink.finish()
  sink = null
  const dir = sinkDir
  console.log(`Аудиозапись совещания: ${filePath}`)
  if (filePath && latest.meetingKey) rememberRecording(latest.meetingKey, filePath, dir)
  return { path: filePath, dir }
}

function discardSink(): void {
  unblockSleep()
  sink?.discard()
  sink = null
}

function blockSleep(): void {
  if (sleepBlocker && powerSaveBlocker.isStarted(sleepBlocker)) return
  sleepBlocker = powerSaveBlocker.start('prevent-app-suspension')
}

function unblockSleep(): void {
  if (sleepBlocker && powerSaveBlocker.isStarted(sleepBlocker)) powerSaveBlocker.stop(sleepBlocker)
  sleepBlocker = 0
}

function isMain(event: IpcMainInvokeEvent | IpcMainEvent): boolean {
  return Boolean(mainWindow && !mainWindow.isDestroyed() && event.sender.id === mainWindow.webContents.id)
}

function isDock(event: IpcMainInvokeEvent | IpcMainEvent): boolean {
  return Boolean(dock && !dock.isDestroyed() && event.sender.id === dock.webContents.id)
}

function sendToMain(state: MeetingAudioState): void {
  if (!mainWindow || mainWindow.isDestroyed()) return
  mainWindow.webContents.send('meeting-audio:state', state)
}

function clearHideTimer(): void {
  if (!hideTimer) return
  clearTimeout(hideTimer)
  hideTimer = null
}

async function ensureDock(): Promise<BrowserWindow> {
  if (dock && !dock.isDestroyed()) return dock
  if (!dockLoad) {
    dockLoad = createDock().finally(() => {
      dockLoad = null
    })
  }
  return dockLoad
}

async function createDock(): Promise<BrowserWindow> {
  dockReady = false
  const win = new BrowserWindow({
    width: DOCK_WIDTH,
    height: DOCK_HEIGHT,
    show: false,
    frame: false,
    transparent: true,
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    hasShadow: false,
    backgroundColor: '#00000000',
    title: 'Аудиозапись',
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true,
      backgroundThrottling: false
    }
  })
  dock = win
  win.setAlwaysOnTop(true, 'floating')
  win.webContents.setBackgroundThrottling(false)
  win.on('closed', () => {
    if (dock === win) {
      dock = null
      dockReady = false
    }
  })
  win.on('close', (event) => {
    if (allowDockClose) return
    event.preventDefault()
    if (active) win.webContents.send('meeting-audio:command', 'stop')
    else hideDock()
  })
  win.webContents.on('render-process-gone', () => {
    finishSink()
    active = false
  })
  try {
    if (page.devUrl) {
      const url = new URL(page.devUrl)
      url.searchParams.set('view', 'meeting-audio')
      await win.loadURL(url.toString())
    } else if (page.file && existsSync(page.file)) {
      await win.loadFile(page.file, { query: { view: 'meeting-audio' } })
    } else {
      throw new Error('Не удалось открыть окно записи')
    }
  } catch (err) {
    allowDockClose = true
    if (!win.isDestroyed()) win.destroy()
    if (dock === win) dock = null
    allowDockClose = false
    throw err
  }
  return win
}

function waitDockReady(): Promise<void> {
  if (dockReady) return Promise.resolve()
  return new Promise((resolve, reject) => {
    let settled = false
    let timer: ReturnType<typeof setTimeout> | null = null
    const done = (): void => {
      if (settled) return
      settled = true
      if (timer) clearTimeout(timer)
      resolve()
    }
    timer = setTimeout(() => {
      readyWaiters = readyWaiters.filter((item) => item !== done)
      if (settled) return
      settled = true
      reject(new Error('Окно записи не открылось'))
    }, 15_000)
    readyWaiters.push(done)
    if (dockReady) done()
  })
}

function mainIsMinimized(): boolean {
  return Boolean(mainWindow && !mainWindow.isDestroyed() && mainWindow.isMinimized())
}

function concealDock(): void {
  const win = dock
  if (!win || win.isDestroyed()) return
  plaqueVisible = false
  win.setIgnoreMouseEvents(true)
  parkOffScreen(win)
  if (!win.isVisible()) win.showInactive()
}

function revealDock(): void {
  const win = dock
  if (!win || win.isDestroyed()) return
  if (!plaqueVisible) placeDock(win)
  plaqueVisible = true
  win.setIgnoreMouseEvents(false)
  if (!win.isVisible()) win.showInactive()
}

function hideDock(): void {
  const win = dock
  if (!win || win.isDestroyed()) return
  plaqueVisible = false
  win.hide()
}

function destroyDock(): void {
  clearHideTimer()
  plaqueVisible = false
  allowDockClose = true
  const win = dock
  dock = null
  dockReady = false
  dragOrigin = null
  readyWaiters = []
  if (win && !win.isDestroyed()) win.destroy()
  allowDockClose = false
}

function placeDock(win: BrowserWindow): void {
  const [width, height] = win.getSize()
  if (width !== DOCK_WIDTH || height !== DOCK_HEIGHT) win.setSize(DOCK_WIDTH, DOCK_HEIGHT)
  if (!dockPos) {
    const point = screen.getCursorScreenPoint()
    const area = screen.getDisplayNearestPoint(point).workArea
    dockPos = clampDock(area.x + area.width - DOCK_WIDTH - 16, area.y + area.height - DOCK_HEIGHT - 16)
  } else {
    dockPos = clampDock(dockPos.x, dockPos.y)
  }
  win.setPosition(dockPos.x, dockPos.y)
}

function clampDock(x: number, y: number): { x: number; y: number } {
  let minX = 0
  let minY = 0
  let maxX = DOCK_WIDTH
  let maxY = DOCK_HEIGHT
  const displays = screen.getAllDisplays()
  if (displays.length) {
    minX = Infinity
    minY = Infinity
    maxX = -Infinity
    maxY = -Infinity
    for (const display of displays) {
      const area = display.workArea
      minX = Math.min(minX, area.x)
      minY = Math.min(minY, area.y)
      maxX = Math.max(maxX, area.x + area.width)
      maxY = Math.max(maxY, area.y + area.height)
    }
  }
  const keep = 80
  return {
    x: Math.round(Math.min(Math.max(x, minX), maxX - keep)),
    y: Math.round(Math.min(Math.max(y, minY), maxY - keep))
  }
}

function parkOffScreen(win: BrowserWindow): void {
  let maxX = 0
  let maxY = 0
  for (const display of screen.getAllDisplays()) {
    maxX = Math.max(maxX, display.bounds.x + display.bounds.width)
    maxY = Math.max(maxY, display.bounds.y + display.bounds.height)
  }
  win.setPosition(maxX + 240, maxY + 240)
}
