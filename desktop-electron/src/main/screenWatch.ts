import {
  app,
  BrowserWindow,
  dialog,
  Menu,
  nativeImage,
  powerMonitor,
  safeStorage,
  screen,
  Tray,
  type IpcMainInvokeEvent
} from 'electron'
import { spawn, type ChildProcess } from 'node:child_process'
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { pythonExe, scriptPath } from './inputWatcher'
import { markBackgroundWindow } from './notifications'
import { spawnHidden } from './spawnHidden'
import { captureScreens } from './captureScreens'
import { observeActive } from './observe'
import { beginWindowDrag, endWindowDrag, isWindowDragging, prewarmWindowDrag } from './windowDrag'

/**
 * «Видео экрана»: запись экрана в фоне фрагментами по 30 секунд.
 *
 * Фрагмент сначала ложится в очередь на диске и только потом уходит на сервер, поэтому без связи
 * запись не прерывается: очередь отправится, когда сервер снова ответит. Запись держится, пока
 * включён компьютер: окно Конструктора прячется в трей, а после перезагрузки приложение само
 * стартует (--screen-watch) и продолжает запись, если сегодняшний день входит в наблюдение.
 */

export const AUTOSTART_ARG = '--screen-watch'
const FRAGMENT_MS = 30_000
const RECORD_FPS = 5
const BITRATE = 1_500_000
const MAX_WIDTH = 1920
const MAX_HEIGHT = 1200
// Several monitors share one frame. Keep each one large enough to read.
const COMPOSITE_MAX_WIDTH = 3840
const COMPOSITE_MAX_HEIGHT = 2160
const UPLOAD_MS = 5_000
const RETRY_MAX_MS = 5 * 60_000
const UPLOAD_TIMEOUT_MS = 120_000
const DAY_CHECK_MS = 60_000
const RESTART_MS = 5_000
const STOP_WAIT_MS = 4_000
// Пять минут без мыши и клавиатуры — сотрудник отошёл, пустой фрагмент не отправляем.
const IDLE_SKIP_S = 300
const QUEUE_LIMIT_BYTES = 3 * 1024 ** 3
const EVENTS_KEEP_MS = 15 * 60_000
const EVENTS_RESTART_MS = 30_000

interface PauseSync {
  paused: boolean
  at: number
  day: string
  time: string
  comment: string
}

interface RestSync {
  resting: boolean
  day: string
}

interface Armed {
  campaignId: string
  key: string
  backendUrl: string
  /** agent — запись одного процесса для ИИ-агента до остановки; пусто — наблюдение для регламента. */
  purpose: string
  daysTotal: number
  days: string[]
  /** «Прочее»: последний день записи включительно. Пусто — срок в рабочих днях. */
  untilDay: string
  /** День, на который сотрудник остановил запись до завтра. */
  restDay: string
  /** Остановка до завтра или продолжение, которые ещё не дошли до сервера. */
  restSync: RestSync | null
  /** Пауза, которую поставил сотрудник. Переживает перезагрузку, пока он сам не продолжит. */
  paused: boolean
  pausedAt: number
  /** Куда сотрудник отлучился. Пусто, пока запись идёт. */
  pausedComment: string
  /** Нажатие паузы, которое ещё не дошло до сервера. */
  pauseSync: PauseSync | null
}

interface StoredArmed extends Omit<Armed, 'key'> {
  key: string
  encrypted: boolean
}

interface QueueMeta {
  campaignId: string
  key: string
  encrypted: boolean
  backendUrl: string
  day: string
  time: string
  startedAt: number
  durationMs: number
  mime: string
  events: Record<string, unknown>[]
}

export interface ScreenWatchStatus {
  armed: boolean
  campaignId: string
  purpose: string
  recording: boolean
  /** Сотрудник поставил запись на паузу. */
  paused: boolean
  pausedAt: number
  /** Куда сотрудник отлучился. */
  pausedComment: string
  /** Экран заблокирован или компьютер спит. */
  locked: boolean
  day: string
  daysTotal: number
  days: string[]
  untilDay: string
  /** Запись остановлена до завтра, если совпадает с day. */
  restDay: string
  queued: number
  uploaded: number
  lastUploadAt: number
  error: string
  autostart: boolean
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Handle = (channel: string, handler: (evt: IpcMainInvokeEvent, ...args: any[]) => unknown) => void

interface Hooks {
  iconPath: string
  showMain: () => void
}

let hooks: Hooks | null = null
let armed: Armed | null = null
let recorder: BrowserWindow | null = null
let recorderClosing: Promise<void> | null = null
const stoppedWaiters = new Set<() => void>()
let restartTimer: NodeJS.Timeout | null = null
let dayTimer: NodeJS.Timeout | null = null
let uploadTimer: NodeJS.Timeout | null = null
let uploading = false
let retryAt = 0
let retryDelay = UPLOAD_MS
let locked = false
let tray: Tray | null = null
let trayHintShown = false
let events: Record<string, unknown>[] = []
/** Последняя смена окна: переживает чистку журнала, если сотрудник долго сидит в одном окне. */
let lastWindow: Record<string, unknown> | null = null
let eventsChild: ChildProcess | null = null
let eventsRestart: NodeJS.Timeout | null = null
let shuttingDown = false
let syncingPause = false
let watchdogStarted = false

const status: ScreenWatchStatus = {
  armed: false,
  campaignId: '',
  purpose: '',
  recording: false,
  paused: false,
  pausedAt: 0,
  pausedComment: '',
  locked: false,
  day: '',
  daysTotal: 0,
  days: [],
  untilDay: '',
  restDay: '',
  queued: 0,
  uploaded: 0,
  lastUploadAt: 0,
  error: '',
  autostart: false
}

function stateFile(): string {
  return join(app.getPath('userData'), 'screen-watch.json')
}

function queueDir(): string {
  const dir = join(app.getPath('userData'), 'screen-watch-queue')
  mkdirSync(dir, { recursive: true })
  return dir
}

function seal(value: string): { key: string; encrypted: boolean } {
  if (safeStorage.isEncryptionAvailable()) {
    return { key: safeStorage.encryptString(value).toString('base64'), encrypted: true }
  }
  return { key: value, encrypted: false }
}

function unseal(value: string, encrypted: boolean): string {
  if (!encrypted) return value
  try {
    return safeStorage.decryptString(Buffer.from(value, 'base64'))
  } catch {
    return ''
  }
}

function loadArmed(): Armed | null {
  try {
    const raw = JSON.parse(readFileSync(stateFile(), 'utf-8')) as StoredArmed
    const key = unseal(String(raw.key || ''), Boolean(raw.encrypted))
    if (!raw.campaignId || !key || !raw.backendUrl) return null
    const sync = raw.pauseSync
    const rest = raw.restSync
    return {
      campaignId: String(raw.campaignId),
      key,
      backendUrl: String(raw.backendUrl).replace(/\/+$/, ''),
      purpose: String(raw.purpose || ''),
      daysTotal: Number(raw.daysTotal) || 1,
      days: Array.isArray(raw.days) ? raw.days.map(String) : [],
      untilDay: String(raw.untilDay || ''),
      restDay: String(raw.restDay || ''),
      restSync:
        rest && typeof rest === 'object' ? { resting: Boolean(rest.resting), day: String(rest.day || '') } : null,
      paused: Boolean(raw.paused),
      pausedAt: Number(raw.pausedAt) || 0,
      pausedComment: String(raw.pausedComment || ''),
      pauseSync:
        sync && typeof sync === 'object'
          ? {
              paused: Boolean(sync.paused),
              at: Number(sync.at) || 0,
              day: String(sync.day || ''),
              time: String(sync.time || ''),
              comment: String(sync.comment || '')
            }
          : null
    }
  } catch {
    return null
  }
}

function saveArmed(value: Armed | null): void {
  if (!value) {
    rmSync(stateFile(), { force: true })
    return
  }
  const stored: StoredArmed = { ...value, ...seal(value.key) }
  writeFileSync(stateFile(), JSON.stringify(stored), 'utf-8')
}

export function hasArmedScreenWatch(): boolean {
  return Boolean(loadArmed())
}

export function launchedForScreenWatch(): boolean {
  return process.argv.includes(AUTOSTART_ARG)
}

/** Пока наблюдение включено, закрытие окна прячет Конструктор в трей, а не завершает запись. */
export function screenWatchKeepsRunning(): boolean {
  return Boolean(armed)
}

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

function localDay(at = new Date()): string {
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`
}

function localTime(at: Date): string {
  return `${pad(at.getHours())}:${pad(at.getMinutes())}:${pad(at.getSeconds())}`
}

function restingToday(): boolean {
  return Boolean(armed?.restDay) && armed?.restDay === localDay()
}

function forAgent(value: Armed | null = armed): boolean {
  return value?.purpose === 'agent'
}

function setAutostart(on: boolean): void {
  if (process.platform !== 'win32' || !app.isPackaged) {
    // Сборка для разработки без Vite не запустится, поэтому автозапуск только у установленного приложения.
    status.autostart = false
    return
  }
  app.setLoginItemSettings({ openAtLogin: on, path: process.execPath, args: [AUTOSTART_ARG] })
  status.autostart = on
}

function snapshot(): ScreenWatchStatus {
  status.armed = Boolean(armed)
  status.campaignId = armed?.campaignId || ''
  status.purpose = armed?.purpose || ''
  status.daysTotal = armed?.daysTotal || 0
  status.days = armed?.days || []
  status.untilDay = armed?.untilDay || ''
  status.restDay = armed?.restDay || ''
  status.paused = Boolean(armed?.paused)
  status.pausedAt = armed?.paused ? armed.pausedAt : 0
  status.pausedComment = armed?.paused ? armed.pausedComment : ''
  status.locked = locked
  status.queued = queueFiles().length
  return { ...status, days: [...status.days] }
}

function broadcast(): void {
  const payload = snapshot()
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed() && win !== recorder) win.webContents.send('screenWatch:status', payload)
  }
  updateTray()
  scheduleBadge()
}

// ---------- плашка «Идёт запись» в левом нижнем углу ----------

const BADGE_WIDTH = 300
const BADGE_HEIGHT = 60
const BADGE_PROMPT_WIDTH = 420
const BADGE_PROMPT_HEIGHT = 168
const BADGE_MARGIN = 12
const COMMENT_LIMIT = 300

let badge: BrowserWindow | null = null
let badgeTimer: NodeJS.Timeout | null = null
let badgeHooked = false
let badgeFocusable = false
/** Плашка развёрнута: сотрудник пишет, куда отлучается. */
let pausePrompt = false
let pausePromptFocused = false
// Where the user left the plaque. Null until the first show, then kept across hide/show.
let badgePos: { x: number; y: number } | null = null

/** Пока сотрудник в самом Конструкторе, плашка не нужна: управление есть на странице, а угол занят меню. */
function constructorInFront(): boolean {
  const win = BrowserWindow.getFocusedWindow()
  return Boolean(win && win !== badge && win !== recorder && win.isVisible() && !win.isMinimized())
}

function scheduleBadge(): void {
  if (badgeTimer) clearTimeout(badgeTimer)
  badgeTimer = setTimeout(() => {
    badgeTimer = null
    updateBadge()
  }, 200)
}

function badgeVisible(x: number, y: number): boolean {
  return screen.getAllDisplays().some((display) => {
    const area = display.workArea
    const left = Math.max(x, area.x)
    const top = Math.max(y, area.y)
    const right = Math.min(x + BADGE_WIDTH, area.x + area.width)
    const bottom = Math.min(y + BADGE_HEIGHT, area.y + area.height)
    return right - left >= 48 && bottom - top >= 24
  })
}

function compactOrigin(): { x: number; y: number } {
  const area = screen.getPrimaryDisplay().workArea
  const fallback = {
    x: area.x + BADGE_MARGIN,
    y: area.y + area.height - BADGE_HEIGHT - BADGE_MARGIN
  }
  const pos = badgePos && badgeVisible(badgePos.x, badgePos.y) ? badgePos : fallback
  badgePos = { x: Math.round(pos.x), y: Math.round(pos.y) }
  return badgePos
}

function settledBadgeBounds(pos: { x: number; y: number }): Electron.Rectangle {
  const width = pausePrompt ? BADGE_PROMPT_WIDTH : BADGE_WIDTH
  const height = pausePrompt ? BADGE_PROMPT_HEIGHT : BADGE_HEIGHT
  const area = screen.getDisplayNearestPoint(pos).workArea
  const x = Math.min(Math.max(pos.x, area.x), Math.max(area.x, area.x + area.width - width))
  const rawY = pausePrompt ? pos.y + BADGE_HEIGHT - height : pos.y
  const y = Math.min(Math.max(rawY, area.y), Math.max(area.y, area.y + area.height - height))
  return { x: Math.round(x), y: Math.round(y), width, height }
}

function badgeBounds(): Electron.Rectangle {
  return settledBadgeBounds(compactOrigin())
}

function moveBadgeTo(x: number, y: number): void {
  if (!badge || badge.isDestroyed() || pausePrompt) return
  const next = settledBadgeBounds({ x: Math.round(x), y: Math.round(y) })
  badgePos = { x: next.x, y: next.y }
  const current = badge.getBounds()
  if (current.x !== next.x || current.y !== next.y || current.width !== next.width || current.height !== next.height) {
    badge.setBounds(next)
  }
}

let badgeTeardown = false

function finishBadgeDrag(): void {
  if (badgeTeardown || !badge || badge.isDestroyed()) return
  updateBadge()
}

function endBadgeDrag(): void {
  if (!badgeTeardown && badge && !badge.isDestroyed()) badge.webContents.send('screenWatch:dragEnded')
  finishBadgeDrag()
}

function setBadgeFocusable(win: BrowserWindow, on: boolean): void {
  if (badgeFocusable === on) return
  badgeFocusable = on
  if (win.isVisible()) win.hide()
  win.setFocusable(on)
}

function ensureBadge(): BrowserWindow {
  if (badge && !badge.isDestroyed()) return badge
  badgeFocusable = false
  const win = new BrowserWindow({
    ...badgeBounds(),
    show: false,
    frame: false,
    transparent: true,
    resizable: false,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    focusable: false,
    hasShadow: false,
    alwaysOnTop: true,
    title: 'Запись экрана',
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true
    }
  })
  win.setAlwaysOnTop(true, 'screen-saver')
  prewarmWindowDrag()
  markBackgroundWindow(win)
  win.on('closed', () => {
    endWindowDrag(win)
    if (badge === win) badge = null
  })
  const devUrl = process.env['ELECTRON_RENDERER_URL']
  if (devUrl) win.loadURL(`${devUrl.replace(/\/+$/, '')}/screenwatch-badge.html`)
  else win.loadFile(join(__dirname, '../renderer/screenwatch-badge.html'))
  win.once('ready-to-show', () => updateBadge())
  badge = win
  return win
}

function updateBadge(): void {
  // Остановленная до завтра запись не висит плашкой: завтра она появится вместе с записью.
  if (!armed || shuttingDown || restingToday()) {
    pausePrompt = false
    pausePromptFocused = false
    destroyBadge()
    return
  }
  const win = ensureBadge()
  if (win.webContents.isLoading()) return
  if (constructorInFront() && !pausePrompt) {
    if (isWindowDragging(win)) endWindowDrag(win)
    pausePromptFocused = false
    setBadgeFocusable(win, false)
    if (win.isVisible()) win.hide()
    return
  }
  const dragging = isWindowDragging(win)
  if (!dragging) {
    const next = badgeBounds()
    const current = win.getBounds()
    if (
      !win.isVisible() ||
      current.x !== next.x ||
      current.y !== next.y ||
      current.width !== next.width ||
      current.height !== next.height
    ) {
      win.setBounds(next)
    }
  }
  if (pausePrompt) {
    setBadgeFocusable(win, true)
    if (!win.isVisible()) win.show()
    if (!dragging) win.moveTop()
    if (!pausePromptFocused) {
      pausePromptFocused = true
      win.focus()
      win.webContents.focus()
    }
    return
  }
  pausePromptFocused = false
  setBadgeFocusable(win, false)
  if (!win.isVisible()) win.showInactive()
  if (!dragging) win.moveTop()
}

/** Трей и плашка спрашивают, куда сотрудник отлучается, и только потом ставят паузу. */
function showPausePrompt(): void {
  if (!armed || armed.paused) return
  pausePrompt = true
  pausePromptFocused = false
  const win = ensureBadge()
  const send = (): void => {
    if (!win.isDestroyed()) win.webContents.send('screenWatch:askPause')
  }
  if (win.webContents.isLoading()) win.webContents.once('did-finish-load', send)
  else send()
  updateBadge()
}

function destroyBadge(): void {
  if (badgeTeardown) return
  badgeTeardown = true
  if (badgeTimer) clearTimeout(badgeTimer)
  badgeTimer = null
  const win = badge
  if (win && !win.isDestroyed()) endWindowDrag(win)
  if (win && !win.isDestroyed()) win.destroy()
  badge = null
  badgePos = null
  badgeFocusable = false
  badgeTeardown = false
}

function hookBadge(): void {
  if (badgeHooked) return
  badgeHooked = true
  app.on('browser-window-focus', scheduleBadge)
  app.on('browser-window-blur', scheduleBadge)
  screen.on('display-metrics-changed', scheduleBadge)
  screen.on('display-added', scheduleBadge)
  screen.on('display-removed', scheduleBadge)
}

// ---------- tray ----------

function periodLabel(value: Armed): string {
  if (forAgent(value)) return 'процесс для ИИ-агента'
  if (value.untilDay) {
    const [y, m, d] = value.untilDay.split('-').map(Number)
    return `до ${new Date(y, m - 1, d).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' })}`
  }
  const index = value.days.indexOf(localDay())
  return `день ${index >= 0 ? index + 1 : Math.max(1, value.days.length)} из ${value.daysTotal}`
}

function trayLabel(): string {
  if (!armed) return 'Видео экрана выключено'
  const day = periodLabel(armed)
  if (restingToday()) return `Запись остановлена до завтра · ${day}`
  if (armed.paused) return `Запись на паузе · ${day}`
  if (status.recording) return `Идёт запись экрана · ${day}`
  if (locked) return `Пауза — компьютер заблокирован · ${day}`
  return `Наблюдение включено · ${day}`
}

// Выхода в трее нет: пока идёт наблюдение, Конструктор работает в фоне. Закончить наблюдение можно,
// только попросив регламент — это фиксируется на сервере. «До завтра» лишь гасит запись на сегодня.
function updateTray(): void {
  if (!tray || tray.isDestroyed()) return
  tray.setToolTip(`Конструктор — ${trayLabel()}`)
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: trayLabel(), enabled: false },
      { type: 'separator' },
      restingToday() && !forAgent()
        ? { label: 'Продолжить запись сегодня', click: () => void setRest(false) }
        : armed?.paused
          ? { label: 'Продолжить запись', click: () => void setUserPause(false) }
          : { label: 'Поставить запись на паузу', click: () => showPausePrompt() },
      { label: 'Остановить запись…', click: () => void stopFromTray() },
      { type: 'separator' },
      { label: 'Открыть Конструктор', click: () => hooks?.showMain() }
    ])
  )
}

/** Окно Конструктора закрыли, а запись продолжается — один раз за запуск напомнить, где она. */
export function notifyHiddenToTray(): void {
  if (trayHintShown || !tray || tray.isDestroyed() || process.platform !== 'win32') return
  trayHintShown = true
  tray.displayBalloon({
    title: 'Конструктор продолжает запись экрана',
    content: 'Наблюдение идёт в фоне. Пауза и остановка — в окошке слева внизу экрана и в значке у часов.',
    iconType: 'info'
  })
}

function ensureTray(): void {
  if (tray && !tray.isDestroyed()) return
  const image = hooks?.iconPath ? nativeImage.createFromPath(hooks.iconPath) : nativeImage.createEmpty()
  tray = new Tray(image.isEmpty() ? image : image.resize({ width: 16, height: 16 }))
  tray.on('click', () => hooks?.showMain())
  updateTray()
}

function destroyTray(): void {
  if (tray && !tray.isDestroyed()) tray.destroy()
  tray = null
}

// ---------- журнал действий мышью и клавиатурой ----------

function startEvents(): void {
  if (eventsChild || shuttingDown) return
  const script = scriptPath()
  if (!script) return
  let buffer = ''
  const proc = spawnHidden(pythonExe(), ['-u', script, process.execPath], {
    cwd: join(script, '..'),
    env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    stdio: ['ignore', 'pipe', 'pipe']
  })
  eventsChild = proc
  proc.stdout?.setEncoding('utf8')
  proc.stdout?.on('data', (chunk: string) => {
    buffer += chunk
    const lines = buffer.split(/\r?\n/)
    buffer = lines.pop() || ''
    for (const line of lines) {
      try {
        const message = JSON.parse(line) as { type?: string; events?: Record<string, unknown>[] }
        if (message.type === 'events' && Array.isArray(message.events)) {
          events.push(...message.events)
          for (const event of message.events) if (isWindowEvent(event)) lastWindow = event
        }
      } catch {
        /* не строка журнала */
      }
    }
    const cutoff = Date.now() - EVENTS_KEEP_MS
    if (events.length > 3000 || (events[0] && Number(events[0].ts) < cutoff)) {
      events = events.filter((event) => Number(event.ts) >= cutoff).slice(-3000)
    }
  })
  let stderr = ''
  proc.stderr?.setEncoding('utf8')
  proc.stderr?.on('data', (chunk: string) => {
    stderr = (stderr + chunk).slice(-2000)
  })
  proc.on('error', (error) => console.warn('[screen-watch] action log failed to start:', error.message))
  proc.on('exit', (code) => {
    if (code && stderr.trim()) console.warn(`[screen-watch] action log exited with ${code}:\n${stderr.trim()}`)
    if (eventsChild !== proc) return
    eventsChild = null
    if (recorder && !shuttingDown && !eventsRestart) {
      eventsRestart = setTimeout(() => {
        eventsRestart = null
        if (recorder) startEvents()
      }, EVENTS_RESTART_MS)
    }
  })
}

function stopEvents(): void {
  if (eventsRestart) clearTimeout(eventsRestart)
  eventsRestart = null
  const proc = eventsChild
  eventsChild = null
  if (proc && !proc.killed) proc.kill()
  events = []
  lastWindow = null
}

function isWindowEvent(event: Record<string, unknown>): boolean {
  return event.action === 'switch_window' || event.action === 'window_title'
}

/** Окно, в котором сотрудник был к началу фрагмента. */
function windowAt(at: number): Record<string, unknown> | null {
  let found: Record<string, unknown> | null = null
  for (const event of events) {
    if (Number(event.ts) > at) break
    if (isWindowEvent(event)) found = event
  }
  return found || (lastWindow && Number(lastWindow.ts) <= at ? lastWindow : null)
}

function takeEvents(from: number, to: number): Record<string, unknown>[] {
  const inside = events.filter((event) => {
    const ts = Number(event.ts)
    return ts >= from - 500 && ts <= to + 500
  })
  // Без щелчков и клавиш журнал фрагмента пуст — тогда хотя бы окно, в котором сотрудник читает.
  const current = windowAt(from)
  if (!current) return inside
  const start: Record<string, unknown> = { ...current, ts: from, action: 'active_window' }
  delete start.id
  delete start.time
  return [start, ...inside]
}

// ---------- окно записи ----------

async function recordingSources(): Promise<{ sourceId: string; screens: Awaited<ReturnType<typeof captureScreens>> }> {
  const screens = await captureScreens()
  const primary = screens.find((item) => item.primary) || screens[0]
  return { sourceId: primary ? primary.id : '', screens }
}

function openRecorder(): void {
  if (recorder || recorderClosing || locked || armed?.paused || restingToday() || shuttingDown) return
  const win = new BrowserWindow({
    width: 320,
    height: 200,
    show: false,
    skipTaskbar: true,
    focusable: false,
    title: 'Запись экрана',
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true,
      backgroundThrottling: false
    }
  })
  markBackgroundWindow(win)
  recorder = win
  win.webContents.on('render-process-gone', () => restartRecorder('Окно записи аварийно закрылось'))
  win.webContents.on('did-fail-load', (_event, _code, description) => restartRecorder(`Окно записи не загрузилось: ${description}`))
  win.on('closed', () => {
    if (recorder === win) recorder = null
    status.recording = false
    broadcast()
  })
  const devUrl = process.env['ELECTRON_RENDERER_URL']
  if (devUrl) win.loadURL(`${devUrl.replace(/\/+$/, '')}/screenwatch.html`)
  else win.loadFile(join(__dirname, '../renderer/screenwatch.html'))
  startEvents()
}

/** Остановить запись: окно дописывает текущий фрагмент и закрывается. */
function closeRecorder(): Promise<void> {
  if (restartTimer) clearTimeout(restartTimer)
  restartTimer = null
  const win = recorder
  if (!win || win.isDestroyed()) {
    recorder = null
    stopEvents()
    return Promise.resolve()
  }
  if (recorderClosing) return recorderClosing
  recorderClosing = new Promise<void>((resolve) => {
    let finished = false
    const done = (): void => {
      if (finished) return
      finished = true
      stoppedWaiters.delete(done)
      clearTimeout(timer)
      if (!win.isDestroyed()) win.destroy()
      if (recorder === win) recorder = null
      recorderClosing = null
      stopEvents()
      status.recording = false
      broadcast()
      resolve()
    }
    const timer = setTimeout(done, STOP_WAIT_MS)
    win.once('closed', done)
    stoppedWaiters.add(done)
    win.webContents.send('screenWatch:recorderStop')
  })
  return recorderClosing
}

function restartRecorder(reason: string): void {
  status.error = reason
  const win = recorder
  recorder = null
  if (win && !win.isDestroyed()) win.destroy()
  status.recording = false
  broadcast()
  if (restartTimer || shuttingDown) return
  restartTimer = setTimeout(() => {
    restartTimer = null
    void evaluate()
  }, RESTART_MS)
}

// ---------- наблюдение и рабочие дни ----------

async function postJson(url: string, key: string, body: unknown): Promise<Response> {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Screen-Watch-Key': key },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(20_000)
  })
}

interface ServerState {
  recording?: boolean
  paused?: boolean
  pausedAt?: number
  pausedComment?: string
  restDay?: string
  finished?: boolean
  daysTotal?: number
  untilDay?: string
  days?: string[]
}

const KEY_REVOKED = 'Ключ записи больше не действует — включите запись заново на странице «Видео экрана»'

function applyServer(data: ServerState): void {
  if (!armed) return
  if (Array.isArray(data.days)) armed.days = data.days.map(String)
  if (data.daysTotal) armed.daysTotal = Number(data.daysTotal)
  if (typeof data.untilDay === 'string') armed.untilDay = data.untilDay
  // Пока нажатие на этом компьютере не дошло до сервера, верим нажатию, а не серверу.
  if (!armed.pauseSync && typeof data.paused === 'boolean') {
    armed.paused = data.paused
    armed.pausedAt = data.paused ? Number(data.pausedAt) || armed.pausedAt || Date.now() : 0
    armed.pausedComment = data.paused ? String(data.pausedComment || '') : ''
  }
  if (!armed.restSync && typeof data.restDay === 'string') armed.restDay = data.restDay
  saveArmed(armed)
}

/** Отправить на сервер остановку до завтра или продолжение. false — связи нет, повторим позже. */
async function syncRest(): Promise<boolean> {
  const current = armed
  const pending = current?.restSync
  if (!current || !pending) return true
  try {
    const response = await postJson(`${current.backendUrl}/api/v1/screen-watch/recorder/rest`, current.key, pending)
    if (response.status === 401 || response.status === 404) {
      status.error = KEY_REVOKED
      await disarm()
      return true
    }
    if (!response.ok && response.status !== 400) return false
    if (armed === current && current.restSync === pending) {
      current.restSync = null
      saveArmed(current)
    }
    return true
  } catch {
    return false
  }
}

/** «Нет» на вопрос о регламенте: запись гаснет до завтра, наблюдение и автозапуск остаются. */
async function setRest(on: boolean): Promise<ScreenWatchStatus> {
  if (!armed) return snapshot()
  const day = localDay()
  if (restingToday() !== on) {
    armed.restDay = on ? day : ''
    armed.restSync = { resting: on, day }
    if (on && armed.paused) {
      // Сервер закроет паузу сам, получив остановку до завтра.
      armed.paused = false
      armed.pausedAt = 0
      armed.pausedComment = ''
      armed.pauseSync = null
    }
    saveArmed(armed)
    pausePrompt = false
    if (on) await closeRecorder()
    broadcast()
  }
  await evaluate()
  return snapshot()
}

/** Отправить на сервер нажатие паузы. false — связи нет, повторим позже. */
async function syncPause(): Promise<boolean> {
  const current = armed
  const pending = current?.pauseSync
  if (!current || !pending) return true
  if (syncingPause) return false
  syncingPause = true
  try {
    const response = await postJson(`${current.backendUrl}/api/v1/screen-watch/recorder/pause`, current.key, pending)
    if (response.status === 401 || response.status === 404) {
      status.error = KEY_REVOKED
      await disarm()
      return true
    }
    // Наблюдение уже закончилось — пауза больше не нужна, сверка дня его снимет.
    if (!response.ok && response.status !== 400) return false
    if (armed === current && current.pauseSync === pending) {
      current.pauseSync = null
      saveArmed(current)
    }
    return true
  } catch {
    return false
  } finally {
    syncingPause = false
  }
}

function cleanComment(raw: string): string {
  return raw.replace(/\s+/g, ' ').trim().slice(0, COMMENT_LIMIT)
}

async function setUserPause(on: boolean, comment = ''): Promise<ScreenWatchStatus> {
  if (!armed) return snapshot()
  const note = cleanComment(comment)
  if (armed.paused !== on) {
    const now = new Date()
    armed.paused = on
    armed.pausedAt = on ? now.getTime() : 0
    armed.pausedComment = on ? note : ''
    armed.pauseSync = {
      paused: on,
      at: now.getTime(),
      day: localDay(now),
      time: localTime(now),
      comment: on ? note : ''
    }
    saveArmed(armed)
    pausePrompt = false
    if (on) await closeRecorder()
    broadcast()
  }
  await evaluate()
  return snapshot()
}

async function evaluate(): Promise<void> {
  if (!armed || shuttingDown) return
  const day = localDay()
  status.day = day
  const synced = (await syncPause()) && (await syncRest())
  if (!armed) return
  let recording: boolean
  try {
    if (!synced) throw new Error('offline')
    const response = await postJson(`${armed.backendUrl}/api/v1/screen-watch/recorder/day`, armed.key, { day })
    if (response.status === 401 || response.status === 404) {
      status.error = KEY_REVOKED
      await disarm()
      return
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const data = (await response.json()) as ServerState
    applyServer(data)
    if (data.finished) {
      status.error = ''
      await disarm()
      return
    }
    recording = Boolean(data.recording) && !armed.paused && !restingToday()
    status.error = ''
  } catch {
    // Без связи решаем по последнему ответу сервера: день уже засчитан или дни ещё остались.
    // Запись для ИИ-агента идёт без срока, до остановки.
    const inPeriod = forAgent()
      ? true
      : armed.untilDay
        ? day <= armed.untilDay
        : armed.days.includes(day) || armed.days.length < armed.daysTotal
    recording = !armed.paused && !restingToday() && inPeriod
    status.error = 'Нет связи с сервером — запись идёт, фрагменты ждут отправки'
  }
  if (recording) openRecorder()
  else await closeRecorder()
  broadcast()
}

/** Остановка из трея или плашки: регламент сейчас или запись до завтра. */
async function stopFromTray(): Promise<void> {
  const current = armed
  if (!current) return
  if (forAgent(current)) {
    await stopAgentRecording(current)
    return
  }
  const resting = restingToday()
  const answer = await dialog.showMessageBox({
    type: 'question',
    title: 'Видео экрана',
    message: 'Создать регламент сейчас?',
    detail: resting
      ? 'Запись завершится, ИИ разберёт бизнес-процессы по уже записанному и сформирует инструкции и регламент.'
      : 'Да — запись завершится, ИИ разберёт бизнес-процессы по уже записанному и сформирует инструкции и регламент.\n' +
        'Нет — запись остановится до завтра. Завтра после включения компьютера она начнётся сама.',
    buttons: resting ? ['Да, создать регламент', 'Отмена'] : ['Да, создать регламент', 'Нет, до завтра', 'Отмена'],
    defaultId: 0,
    cancelId: resting ? 1 : 2,
    noLink: true
  })
  if (armed !== current) return
  if (!resting && answer.response === 1) {
    await setRest(true)
    return
  }
  if (answer.response !== 0) return
  if (!(await finishOnServer(current, 'Остановите запись до завтра или поставьте на паузу'))) return
  status.error = ''
  await finishHere(current.campaignId)
}

/** Запись процесса для ИИ-агента: остановить — и ИИ разбирает процесс, вопросы ждут на странице записи. */
async function stopAgentRecording(current: Armed): Promise<void> {
  const answer = await dialog.showMessageBox({
    type: 'question',
    title: 'Видео экрана',
    message: 'Остановить запись и создать ИИ-агента?',
    detail:
      'ИИ разберёт показанный процесс. Если что-то останется непонятным, он задаст вопросы в Конструкторе, ' +
      'затем составит инструкцию и по ней начнёт создание агента.',
    buttons: ['Остановить и создать агента', 'Продолжить запись'],
    defaultId: 0,
    cancelId: 1,
    noLink: true
  })
  if (armed !== current || answer.response !== 0) return
  if (!(await finishOnServer(current, 'Поставьте запись на паузу'))) return
  status.error = ''
  await finishHere(current.campaignId)
  hooks?.showMain()
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed() && win !== recorder && win !== badge) win.webContents.send('screenWatch:agentRecorded', current.campaignId)
  }
}

/** Завершение должно дойти до сервера. Без связи запись продолжается, чтобы сервер и компьютер не разошлись. */
async function finishOnServer(current: Armed, offline: string): Promise<boolean> {
  try {
    const response = await postJson(`${current.backendUrl}/api/v1/screen-watch/recorder/finish`, current.key, {})
    if (!response.ok && response.status !== 401 && response.status !== 404) throw new Error(`HTTP ${response.status}`)
    return true
  } catch {
    await dialog.showMessageBox({
      type: 'warning',
      title: 'Видео экрана',
      message: 'Нет связи с сервером',
      detail: `Завершение должно дойти до сервера. ${offline} — это отправится, когда связь появится.`,
      buttons: ['Понятно'],
      noLink: true
    })
    return false
  }
}

/** Наблюдение завершено на сервере: дописать текущий фрагмент в очередь и снять запись с компьютера. */
async function finishHere(campaignId: string): Promise<void> {
  const current = armed
  if (!current || current.campaignId !== campaignId) return
  await closeRecorder()
  if (armed === current) await disarm()
}

async function disarm(): Promise<void> {
  armed = null
  saveArmed(null)
  setAutostart(false)
  await closeRecorder()
  destroyTray()
  broadcast()
}

function startTimers(): void {
  if (!dayTimer) {
    dayTimer = setInterval(() => {
      // Раз в минуту: новый день, неотправленная пауза или пауза, снятая со страницы на другом компьютере.
      if (armed) void evaluate()
    }, DAY_CHECK_MS)
  }
  if (!uploadTimer) uploadTimer = setInterval(() => void uploadQueue(), UPLOAD_MS)
}

// ---------- очередь фрагментов ----------

function queueFiles(): string[] {
  try {
    return readdirSync(queueDir())
      .filter((name) => name.endsWith('.json'))
      .sort()
  } catch {
    return []
  }
}

function dropItem(base: string): void {
  rmSync(join(queueDir(), `${base}.json`), { force: true })
  rmSync(join(queueDir(), `${base}.webm`), { force: true })
}

function trimQueue(): void {
  const names = queueFiles()
  let total = 0
  const sizes = names.map((name) => {
    const base = name.slice(0, -5)
    let size = 0
    try {
      size = statSync(join(queueDir(), `${base}.webm`)).size
    } catch {
      size = 0
    }
    total += size
    return { base, size }
  })
  for (const item of sizes) {
    if (total <= QUEUE_LIMIT_BYTES) break
    dropItem(item.base)
    total -= item.size
  }
}

function enqueue(data: ArrayBuffer, meta: { startedAt: number; durationMs: number; mime: string }): void {
  if (!armed) return
  const durationMs = Math.max(0, Number(meta.durationMs) || 0)
  if (durationMs < 1000 || powerMonitor.getSystemIdleTime() >= IDLE_SKIP_S) return
  const startedAt = Number(meta.startedAt) || Date.now() - durationMs
  const at = new Date(startedAt)
  const base = `${startedAt}-${Math.random().toString(36).slice(2, 8)}`
  const sealed = seal(armed.key)
  const item: QueueMeta = {
    campaignId: armed.campaignId,
    key: sealed.key,
    encrypted: sealed.encrypted,
    backendUrl: armed.backendUrl,
    day: localDay(at),
    time: localTime(at),
    startedAt,
    durationMs,
    mime: String(meta.mime || 'video/webm'),
    events: takeEvents(startedAt, startedAt + durationMs)
  }
  writeFileSync(join(queueDir(), `${base}.webm`), Buffer.from(data))
  writeFileSync(join(queueDir(), `${base}.json`), JSON.stringify(item), 'utf-8')
  trimQueue()
  retryAt = 0
  void uploadQueue()
}

async function uploadOne(base: string): Promise<'ok' | 'drop' | 'retry'> {
  let meta: QueueMeta
  let video: Buffer
  try {
    meta = JSON.parse(readFileSync(join(queueDir(), `${base}.json`), 'utf-8')) as QueueMeta
    video = readFileSync(join(queueDir(), `${base}.webm`))
  } catch {
    return 'drop'
  }
  const key = unseal(meta.key, meta.encrypted)
  if (!key) return 'drop'
  const form = new FormData()
  form.append(
    'meta',
    JSON.stringify({
      day: meta.day,
      time: meta.time,
      startedAt: meta.startedAt,
      durationMs: meta.durationMs,
      mime: meta.mime,
      events: meta.events
    })
  )
  form.append('video', new Blob([new Uint8Array(video)], { type: meta.mime.split(';')[0] }), `${base}.webm`)
  let response: Response
  try {
    response = await fetch(`${meta.backendUrl}/api/v1/screen-watch/recorder/fragments`, {
      method: 'POST',
      headers: { 'X-Screen-Watch-Key': key },
      body: form,
      signal: AbortSignal.timeout(UPLOAD_TIMEOUT_MS)
    })
  } catch {
    return 'retry'
  }
  // Ключ отозван, наблюдение удалено или фрагмент не подходит — повтор ничего не даст.
  if ([400, 401, 404, 413, 422].includes(response.status)) return 'drop'
  if (!response.ok) return 'retry'
  const data = (await response.json().catch(() => ({}))) as ServerState & { accepted?: boolean }
  if (armed && meta.campaignId === armed.campaignId) {
    applyServer(data)
    if (data.finished) void disarm()
    else if (armed.paused || (data.recording === false && meta.day === localDay())) void closeRecorder()
  }
  return 'ok'
}

async function uploadQueue(): Promise<void> {
  if (uploading || Date.now() < retryAt) return
  uploading = true
  try {
    for (const name of queueFiles()) {
      const base = name.slice(0, -5)
      const result = await uploadOne(base)
      if (result === 'retry') {
        retryDelay = Math.min(retryDelay * 2, RETRY_MAX_MS)
        retryAt = Date.now() + retryDelay
        status.error = 'Нет связи с сервером — фрагменты ждут отправки'
        break
      }
      dropItem(base)
      if (result === 'ok') {
        status.uploaded += 1
        status.lastUploadAt = Date.now()
        if (status.error.startsWith('Нет связи')) status.error = ''
      }
      retryDelay = UPLOAD_MS
    }
  } finally {
    uploading = false
    broadcast()
  }
}

// ---------- точки входа ----------

export function initScreenWatch(value: Hooks): void {
  hooks = value
}

export async function bootScreenWatch(): Promise<void> {
  armed = loadArmed()
  startTimers()
  powerMonitor.on('lock-screen', () => setLocked(true))
  powerMonitor.on('suspend', () => setLocked(true))
  powerMonitor.on('unlock-screen', () => setLocked(false))
  powerMonitor.on('resume', () => setLocked(false))
  hookBadge()
  void uploadQueue()
  if (!armed) {
    setAutostart(false)
    return
  }
  setAutostart(true)
  ensureTray()
  startWatchdog()
  await evaluate()
}

function setLocked(on: boolean): void {
  if (locked === on) return
  locked = on
  if (on) void closeRecorder()
  else void evaluate()
  broadcast()
}

/**
 * Если Конструктор сняли из диспетчера задач или он упал, сторож через пару секунд поднимает его
 * в фоне (--screen-watch). Обычный выход (обновление, выключение компьютера) отмечается в файле, и
 * сторож его не трогает; закончилось наблюдение — файла состояния нет, перезапуска тоже.
 */
// Сам Electron в режиме Node: PowerShell без консоли (detached) на этих машинах завершается, ничего не сделав.
const WATCHDOG_SOURCE = `const fs = require('fs')
const { spawn } = require('child_process')
const pid = Number(process.env.SW_PID)
function alive() {
  try {
    process.kill(pid, 0)
    return true
  } catch (error) {
    return error.code === 'EPERM'
  }
}
function relaunch() {
  if (!fs.existsSync(process.env.SW_STATE)) return
  let clean = ''
  try {
    clean = fs.readFileSync(process.env.SW_CLEAN, 'utf8').trim()
  } catch {}
  if (clean === String(pid)) return
  const env = { ...process.env }
  for (const name of ['ELECTRON_RUN_AS_NODE', 'SW_PID', 'SW_EXE', 'SW_ARG', 'SW_STATE', 'SW_CLEAN']) delete env[name]
  spawn(process.env.SW_EXE, [process.env.SW_ARG], { detached: true, stdio: 'ignore', env }).unref()
}
const timer = setInterval(() => {
  if (alive()) return
  clearInterval(timer)
  setTimeout(relaunch, 3000)
}, 2000)
`

function startWatchdog(): void {
  if (watchdogStarted || process.platform !== 'win32' || !app.isPackaged) return
  watchdogStarted = true
  rmSync(cleanExitFile(), { force: true })
  try {
    const script = join(app.getPath('userData'), 'screen-watch-watchdog.js')
    writeFileSync(script, WATCHDOG_SOURCE, 'utf-8')
    const child = spawn(process.execPath, [script], {
      detached: true,
      stdio: 'ignore',
      windowsHide: true,
      env: {
        ...process.env,
        ELECTRON_RUN_AS_NODE: '1',
        SW_PID: String(process.pid),
        SW_EXE: process.execPath,
        SW_ARG: AUTOSTART_ARG,
        SW_STATE: stateFile(),
        SW_CLEAN: cleanExitFile()
      }
    })
    child.on('error', () => undefined)
    child.unref()
  } catch {
    watchdogStarted = false
  }
}

function cleanExitFile(): string {
  return join(app.getPath('userData'), 'screen-watch.clean')
}

export function shutdownScreenWatch(): void {
  if (watchdogStarted) {
    try {
      writeFileSync(cleanExitFile(), String(process.pid), 'utf-8')
    } catch {
      /* сторож перезапустит — запись продолжится, это безопасно */
    }
  }
  shuttingDown = true
  if (dayTimer) clearInterval(dayTimer)
  if (uploadTimer) clearInterval(uploadTimer)
  dayTimer = uploadTimer = null
  if (restartTimer) clearTimeout(restartTimer)
  restartTimer = null
  stopEvents()
  if (recorder && !recorder.isDestroyed()) recorder.destroy()
  recorder = null
  destroyBadge()
  destroyTray()
}

export function registerScreenWatchIpc(handle: Handle): void {
  handle('screenWatch:arm', async (_evt: IpcMainInvokeEvent, raw: Partial<Armed>) => {
    const body = raw || {}
    if (!body.campaignId || !body.key || !body.backendUrl) return { ...snapshot(), error: 'Нет данных наблюдения' }
    if (!existsSync(app.getPath('userData'))) mkdirSync(app.getPath('userData'), { recursive: true })
    const purpose = String(body.purpose || '')
    // Запись для ИИ-агента не перебивает другую запись экрана на этом компьютере.
    if (purpose === 'agent' && armed && armed.campaignId !== body.campaignId) {
      return { ...snapshot(), error: 'На этом компьютере уже идёт запись экрана — остановите её, чтобы записать процесс' }
    }
    if (purpose === 'agent' && observeActive()) {
      return { ...snapshot(), error: 'Идёт запись процесса из карточки — остановите её, чтобы начать новую' }
    }
    if (armed && armed.campaignId !== body.campaignId) await closeRecorder()
    armed = {
      campaignId: String(body.campaignId),
      key: String(body.key),
      backendUrl: String(body.backendUrl).replace(/\/+$/, ''),
      purpose,
      daysTotal: Number(body.daysTotal) || 1,
      days: Array.isArray(body.days) ? body.days.map(String) : [],
      untilDay: String(body.untilDay || ''),
      restDay: '',
      restSync: null,
      paused: false,
      pausedAt: 0,
      pausedComment: '',
      pauseSync: null
    }
    saveArmed(armed)
    setAutostart(true)
    ensureTray()
    startWatchdog()
    status.error = ''
    await evaluate()
    return snapshot()
  })
  handle('screenWatch:pause', async (_evt: IpcMainInvokeEvent, on: boolean, comment?: string) =>
    setUserPause(Boolean(on), String(comment || ''))
  )
  handle('screenWatch:pausePrompt', (_evt: IpcMainInvokeEvent, open: boolean) => {
    if (!armed || armed.paused || !open) pausePrompt = false
    else {
      pausePrompt = true
      pausePromptFocused = false
    }
    updateBadge()
    return { ok: true }
  })
  handle('screenWatch:stop', async () => {
    await stopFromTray()
    return snapshot()
  })
  handle('screenWatch:rest', async (_evt: IpcMainInvokeEvent, on: boolean) => setRest(Boolean(on)))
  handle('screenWatch:finished', async (_evt: IpcMainInvokeEvent, campaignId: string) => {
    await finishHere(String(campaignId || ''))
    return snapshot()
  })
  handle('screenWatch:openMain', () => {
    hooks?.showMain()
    return { ok: true }
  })
  handle('screenWatch:bounds', (evt: IpcMainInvokeEvent) =>
    badge && !badge.isDestroyed() && evt.sender === badge.webContents ? badge.getBounds() : null
  )
  handle('screenWatch:moveTo', (evt: IpcMainInvokeEvent, x: number, y: number) => {
    if (!badge || badge.isDestroyed() || evt.sender !== badge.webContents) return { ok: false }
    const nx = Math.round(Number(x))
    const ny = Math.round(Number(y))
    if (!badgeVisible(nx, ny)) return { ok: false }
    badgePos = { x: nx, y: ny }
    badge.setBounds({ ...badge.getBounds(), x: nx, y: ny })
    return { ok: true }
  })
  handle('screenWatch:dragStart', (evt: IpcMainInvokeEvent) => {
    if (!badge || badge.isDestroyed() || evt.sender !== badge.webContents || pausePrompt) return { ok: false, id: 0 }
    const id = beginWindowDrag(badge, (x, y) => moveBadgeTo(x, y), endBadgeDrag)
    return { ok: true, id }
  })
  handle('screenWatch:dragEnd', (evt: IpcMainInvokeEvent, id: number) => {
    if (!badge || badge.isDestroyed() || evt.sender !== badge.webContents) return { moved: false }
    return endWindowDrag(badge, Number(id))
  })
  handle('screenWatch:disarm', async (_evt: IpcMainInvokeEvent, campaignId?: string) => {
    if (armed && (!campaignId || armed.campaignId === campaignId)) await disarm()
    return snapshot()
  })
  handle('screenWatch:status', () => snapshot())
  handle('screenWatch:recorderInit', async (evt: IpcMainInvokeEvent) => {
    if (!recorder || evt.sender !== recorder.webContents) return null
    const sources = await recordingSources()
    return {
      sourceId: sources.sourceId,
      screens: sources.screens,
      fps: RECORD_FPS,
      bitrate: BITRATE,
      fragmentMs: FRAGMENT_MS,
      maxWidth: MAX_WIDTH,
      maxHeight: MAX_HEIGHT,
      compositeMaxWidth: COMPOSITE_MAX_WIDTH,
      compositeMaxHeight: COMPOSITE_MAX_HEIGHT
    }
  })
  handle(
    'screenWatch:fragment',
    (evt: IpcMainInvokeEvent, data: ArrayBuffer, meta: { startedAt: number; durationMs: number; mime: string }) => {
      if (!recorder || evt.sender !== recorder.webContents || !(data instanceof ArrayBuffer || ArrayBuffer.isView(data))) {
        return { ok: false }
      }
      const buffer = data instanceof ArrayBuffer ? data : (data as ArrayBufferView).buffer
      enqueue(buffer as ArrayBuffer, meta || { startedAt: 0, durationMs: 0, mime: '' })
      return { ok: true }
    }
  )
  handle(
    'screenWatch:recorderState',
    (evt: IpcMainInvokeEvent, state: { recording?: boolean; error?: string; restart?: boolean }) => {
      if (!recorder || evt.sender !== recorder.webContents) return { ok: false }
      const value = state || {}
      if (value.restart) {
        restartRecorder(value.error || 'Запись экрана прервалась')
        return { ok: true }
      }
      status.recording = Boolean(value.recording)
      if (value.error) status.error = value.error
      else if (value.recording && !status.error.startsWith('Нет связи')) status.error = ''
      if (!value.recording) {
        for (const done of [...stoppedWaiters]) {
          stoppedWaiters.delete(done)
          done()
        }
      }
      broadcast()
      return { ok: true }
    }
  )
}
