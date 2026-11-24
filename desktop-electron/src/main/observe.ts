import { BrowserWindow, desktopCapturer, screen, session, type IpcMainInvokeEvent } from 'electron'
import { join } from 'node:path'
import { startInputWatcher, stopInputWatcher } from './inputWatcher'

const OVERLAY_WIDTH = 384
const OVERLAY_HEIGHT = 72
const OVERLAY_MARGIN = 12
// Session start on the server plus the screen permission must finish within this time.
const OVERLAY_START_MS = 45_000

export interface ObserveRequest {
  processId: string
  title: string
  token: string
  backendUrl: string
}

interface ScreenInfo {
  id: string
  bounds: Electron.Rectangle
  scaleFactor: number
  primary: boolean
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Handle = (channel: string, handler: (evt: IpcMainInvokeEvent, ...args: any[]) => unknown) => void

let overlay: BrowserWindow | null = null
let owner: BrowserWindow | null = null
let request: ObserveRequest | null = null
let watchdog: NodeJS.Timeout | null = null
// Chosen before the panel asks for the screen, so the capture handler can answer at once.
let screenSource: Electron.DesktopCapturerSource | null = null

function restoreOwner(): void {
  if (!owner || owner.isDestroyed()) return
  if (owner.isMinimized()) owner.restore()
  owner.show()
  owner.focus()
}

// The widget sits at the lower-left of the primary screen and grows upward as popups appear.
function placeOverlay(height: number): void {
  if (!overlay || overlay.isDestroyed()) return
  const area = screen.getPrimaryDisplay().workArea
  const h = Math.max(OVERLAY_HEIGHT, Math.min(Math.round(height), area.height - 2 * OVERLAY_MARGIN))
  overlay.setBounds({
    x: Math.round(area.x + OVERLAY_MARGIN),
    y: Math.round(area.y + area.height - OVERLAY_MARGIN - h),
    width: OVERLAY_WIDTH,
    height: h
  })
}

// Every display as a capture source plus its virtual-desktop bounds, so the panel
// can stitch all monitors into one recording.
async function allScreenSources(): Promise<{ primary: string; list: ScreenInfo[] }> {
  const displays = screen.getAllDisplays()
  const primary = screen.getPrimaryDisplay()
  const sources = await desktopCapturer.getSources({ types: ['screen'], thumbnailSize: { width: 0, height: 0 } })
  const list = sources.map((source, index) => {
    const display =
      displays.find((item) => String(item.id) === String(source.display_id)) || displays[index] || primary
    return { id: source.id, bounds: display.bounds, scaleFactor: display.scaleFactor, primary: display.id === primary.id }
  })
  screenSource = sources.find((source) => String(source.display_id) === String(primary.id)) || sources[0] || null
  return { primary: screenSource ? screenSource.id : '', list }
}

function closeOverlay(error = ''): void {
  stopInputWatcher()
  if (watchdog) clearTimeout(watchdog)
  watchdog = null
  const win = overlay
  overlay = null
  request = null
  if (win && !win.isDestroyed()) win.destroy()
  restoreOwner()
  if (owner && !owner.isDestroyed()) owner.webContents.send('observe:closed', { error })
}

function openOverlay(): void {
  const win = new BrowserWindow({
    width: OVERLAY_WIDTH,
    height: OVERLAY_HEIGHT,
    frame: false,
    resizable: false,
    minimizable: true,
    maximizable: false,
    fullscreenable: false,
    alwaysOnTop: true,
    skipTaskbar: false,
    show: false,
    transparent: true,
    hasShadow: false,
    title: 'Наблюдение за процессом',
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true,
      backgroundThrottling: false
    }
  })
  overlay = win
  win.setAlwaysOnTop(true, 'floating')
  placeOverlay(OVERLAY_HEIGHT)
  const contents = win.webContents
  contents.on('will-navigate', (event) => event.preventDefault())
  contents.on('render-process-gone', (_event, details) =>
    closeOverlay(`Окно записи аварийно закрылось (${details.reason})`)
  )
  contents.on('did-fail-load', (_event, _code, description) => closeOverlay(`Окно записи не загрузилось: ${description}`))
  win.once('ready-to-show', () => win.showInactive())
  win.on('closed', () => {
    if (overlay === win) closeOverlay()
  })
  watchdog = setTimeout(() => {
    if (overlay === win) closeOverlay('Запись экрана не началась за 45 секунд')
  }, OVERLAY_START_MS)

  const devUrl = process.env['ELECTRON_RENDERER_URL']
  if (devUrl) win.loadURL(`${devUrl.replace(/\/+$/, '')}/overlay.html`)
  else win.loadFile(join(__dirname, '../renderer/overlay.html'))
}

export function registerObserveIpc(handle: Handle): void {
  handle('observe:open', (evt: IpcMainInvokeEvent, raw: Partial<ObserveRequest>) => {
    if (overlay) return { ok: false, error: 'Запись экрана уже идёт' }
    const body = raw || {}
    if (!body.processId || !body.token || !body.backendUrl) return { ok: false, error: 'Нет данных для записи' }
    owner = BrowserWindow.fromWebContents(evt.sender)
    request = {
      processId: String(body.processId),
      title: String(body.title || ''),
      token: String(body.token),
      backendUrl: String(body.backendUrl)
    }
    openOverlay()
    return { ok: true }
  })
  handle('observe:init', (evt: IpcMainInvokeEvent) => (overlay && evt.sender === overlay.webContents ? request : null))
  handle('observe:watch', (evt: IpcMainInvokeEvent, sessionId: string) => {
    if (!overlay || evt.sender !== overlay.webContents || !request) return { available: false, uia: false }
    return startInputWatcher({
      sessionId: String(sessionId || ''),
      token: request.token,
      backendUrl: request.backendUrl,
      ignoreExe: process.execPath
    })
  })
  handle('observe:sources', () => allScreenSources())
  // The main window gets out of the way only once the recording really runs.
  handle('observe:started', () => {
    if (watchdog) clearTimeout(watchdog)
    watchdog = null
    if (owner && !owner.isDestroyed()) owner.minimize()
    return { ok: true }
  })
  handle('observe:failed', (_evt: IpcMainInvokeEvent, reason: string) => {
    closeOverlay(`Запись не началась: ${String(reason || 'неизвестная ошибка')}`)
    return { ok: true }
  })
  handle('observe:close', () => {
    closeOverlay()
    return { ok: true }
  })
  handle('observe:resize', (_evt: IpcMainInvokeEvent, height: number) => {
    placeOverlay(Number(height) || OVERLAY_HEIGHT)
    return { ok: true }
  })
  handle('observe:showMain', () => {
    restoreOwner()
    return { ok: true }
  })
}

export function installDisplayMediaHandler(): void {
  session.defaultSession.setDisplayMediaRequestHandler((_request, callback) => {
    // Asking for sources again here deadlocks on Windows, so reuse the one picked for the panel.
    if (screenSource) {
      callback({ video: screenSource })
      return
    }
    allScreenSources()
      .then(() => callback(screenSource ? { video: screenSource } : {}))
      .catch(() => callback({}))
  })
}
