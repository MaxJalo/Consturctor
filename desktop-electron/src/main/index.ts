import { app, shell, BrowserWindow, ipcMain, dialog, clipboard, type IpcMainInvokeEvent } from 'electron'
import { execFileSync } from 'node:child_process'
import { join, basename, dirname, extname } from 'node:path'
import { readFileSync, existsSync, mkdirSync, statSync, writeFileSync } from 'node:fs'
import {
  APP_PROTOCOL,
  consumeToastActivation,
  findConstructorUrl,
  findHandoffCode,
  focusAppWindows,
  installToastActivation,
  NotificationGuard,
  setToastHooks,
  showToast,
  type ToastPayload
} from './notifications'
import { AgentSidecar, type AgentSidecarMessage } from './agentSidecar'
import { handleBpSdk, setBpSdkContext, stopBpSdk } from './bpLocalSdk'
import { AgentPlatform } from './agentPlatform'
import { takeHandoffPassword, type HandoffPassword } from './handoffSecret'
import { readProfileCache, writeProfileCache } from './profileCache'
import { getUpdateStatus, installAvailableUpdate, startUpdater, stopUpdater } from './updater'
import { installDisplayMediaHandler, registerObserveIpc } from './observe'
import {
  AUTOSTART_ARG,
  bootScreenWatch,
  hasArmedScreenWatch,
  initScreenWatch,
  launchedForScreenWatch,
  notifyHiddenToTray,
  registerScreenWatchIpc,
  screenWatchKeepsRunning,
  shutdownScreenWatch
} from './screenWatch'

interface RequestOptions {
  method?: string
  path: string
  body?: unknown
  params?: Record<string, string | number | boolean | undefined | null>
  token?: string | null
  timeoutMs?: number
  filePaths?: string[]
  extraFields?: Record<string, string>
}

interface UploadOptions {
  endpoint: string
  filePath: string
  fieldName?: string
  token?: string | null
  extraFields?: Record<string, string>
  timeoutMs?: number
}

const DEFAULT_TIMEOUT = 600_000

function parseEnvFile(path: string): Record<string, string> {
  const out: Record<string, string> = {}
  if (!existsSync(path)) return out
  const text = readFileSync(path, 'utf-8')
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const eq = line.indexOf('=')
    if (eq < 0) continue
    const key = line.slice(0, eq).trim()
    let value = line.slice(eq + 1).trim()
    if (
      (value.startsWith('"') && value.endsWith('"')) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1)
    }
    out[key] = value
  }
  return out
}

const CURSOR_SYNC_KEYS = ['CURSOR_API_KEY', 'CURSOR_API_BASE_URL', 'CURSOR_SDK_MODEL'] as const

function upsertEnvKeys(path: string, updates: Record<string, string>): void {
  const lines = existsSync(path) ? readFileSync(path, 'utf-8').split(/\r?\n/) : []
  const pending = new Map(Object.entries(updates))
  const next: string[] = []
  for (const line of lines) {
    const trimmed = line.trim()
    const eq = trimmed.startsWith('#') ? -1 : trimmed.indexOf('=')
    const key = eq >= 0 ? trimmed.slice(0, eq).trim() : ''
    if (pending.has(key)) {
      next.push(`${key}=${pending.get(key)}`)
      pending.delete(key)
    } else {
      next.push(line)
    }
  }
  for (const [key, value] of pending) next.push(`${key}=${value}`)
  while (next.length > 0 && next[next.length - 1] === '') next.pop()
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, `${next.join('\n')}\n`, 'utf-8')
}

/** Старый профиль не должен хранить отозванный ключ после обновления установщика. */
function syncPackagedCursorEnv(userEnv: string, resourceEnv: string): void {
  if (!app.isPackaged || !existsSync(resourceEnv)) return
  const shipped = parseEnvFile(resourceEnv)
  const updates: Record<string, string> = {}
  for (const key of CURSOR_SYNC_KEYS) {
    const value = shipped[key]?.trim()
    if (value) updates[key] = value
  }
  if (!updates.CURSOR_API_KEY) return
  const current = parseEnvFile(userEnv)
  if (Object.entries(updates).every(([key, value]) => current[key]?.trim() === value)) return
  try {
    upsertEnvKeys(userEnv, updates)
  } catch (error) {
    console.warn(
      '[env] не удалось обновить CURSOR_API_KEY в профиле:',
      error instanceof Error ? error.message : error
    )
  }
}

const LAN_BACKEND = 'http://192.168.1.157:7812'

function isLoopbackUrl(url: string): boolean {
  return /127\.0\.0\.1|localhost|\[::1\]|^::1/i.test(url)
}

function normalizeBackendUrl(url: string): string {
  return url.trim().replace(/\/+$/, '')
}

/** Profile .env often keeps stale 127.0.0.1; packaged builds stay on the LAN gateway. */
function resolveBackendUrl(env: Record<string, string>): string {
  const fromProcess = normalizeBackendUrl(process.env.BACKEND_URL || '')
  if (fromProcess && !(app.isPackaged && isLoopbackUrl(fromProcess))) return fromProcess

  const cwdEnvPath = join(process.cwd(), '.env')
  if (!app.isPackaged && existsSync(cwdEnvPath)) {
    const fromCwd = normalizeBackendUrl(parseEnvFile(cwdEnvPath).BACKEND_URL || '')
    if (fromCwd) return fromCwd
  }

  const fromProfile = normalizeBackendUrl(env.BACKEND_URL || '')
  if (fromProfile && !(app.isPackaged && isLoopbackUrl(fromProfile))) return fromProfile

  return LAN_BACKEND
}

function loadConfig(): {
  backendUrl: string
  testUser: boolean
  updateOwner: string
  updateRepo: string
  updateToken: string
} {
  const userEnv = join(app.getPath('userData'), '.env')
  const resourceEnv = join(process.resourcesPath, 'desktop', '.env')
  if (!existsSync(userEnv) && existsSync(resourceEnv)) {
    try {
      mkdirSync(dirname(userEnv), { recursive: true })
      writeFileSync(userEnv, readFileSync(resourceEnv))
    } catch {
      /* Keep resource .env as fallback. */
    }
  }
  syncPackagedCursorEnv(userEnv, resourceEnv)
  const candidates = [
    userEnv,
    join(dirname(app.getPath('exe')), '.env'),
    resourceEnv,
    join(app.getAppPath(), '.env'),
    join(process.cwd(), '.env'),
    join(app.getAppPath(), '..', '.env'),
    join(process.cwd(), '..', 'desktop', '.env'),
    join(app.getAppPath(), '..', 'desktop', '.env')
  ]
  let env: Record<string, string> = {}
  for (const candidate of candidates) {
    if (existsSync(candidate)) {
      env = { ...parseEnvFile(candidate), ...env }
    }
  }
  const backendUrl = resolveBackendUrl(env)
  const flag = (process.env.CONSTRUCTOR_TEST_USER || env.CONSTRUCTOR_TEST_USER || '')
    .trim()
    .toLowerCase()
  const testUser = ['1', 'true', 'yes', 'on'].includes(flag)
  const updateOwner = (
    process.env.UPDATE_GITHUB_OWNER ||
    env.UPDATE_GITHUB_OWNER ||
    'Turbulentnost'
  ).trim()
  const updateRepo = (
    process.env.UPDATE_GITHUB_REPO ||
    env.UPDATE_GITHUB_REPO ||
    'Consturctor'
  ).trim()
  const updateToken = (
    process.env.UPDATE_GITHUB_TOKEN ||
    process.env.GH_TOKEN ||
    process.env.GITHUB_TOKEN ||
    env.UPDATE_GITHUB_TOKEN ||
    env.GH_TOKEN ||
    env.GITHUB_TOKEN ||
    ''
  ).trim()
  return { backendUrl, testUser, updateOwner, updateRepo, updateToken }
}

const CONFIG = loadConfig()

function resolveAppIcon(): string {
  const candidates = [
    join(process.resourcesPath, 'icon.ico'),
    join(__dirname, '../../build/icon.ico'),
    join(process.cwd(), 'build/icon.ico'),
    join(process.cwd(), 'src/renderer/src/assets/logo.png')
  ]
  for (const item of candidates) {
    if (existsSync(item)) return item
  }
  return ''
}

const APP_ICON = resolveAppIcon()

const APP_USER_MODEL_ID = 'com.constructor.desktop'

app.setName('Constructor')
if (process.platform === 'win32') {
  app.setAppUserModelId(APP_USER_MODEL_ID)
}

function quoteArg(value: string): string {
  if (!/[\s"]/.test(value)) return value
  return `"${value.replace(/"/g, '\\"')}"`
}

function unpackagedAppEntry(): string {
  const fromCwd = process.cwd()
  if (existsSync(join(fromCwd, 'package.json'))) return fromCwd
  const fromMain = join(__dirname, '../..')
  if (existsSync(join(fromMain, 'package.json'))) return fromMain
  return __filename
}

function relaunchCommandLine(): string {
  if (app.isPackaged) return quoteArg(process.execPath)
  return `${quoteArg(process.execPath)} ${quoteArg(unpackagedAppEntry())}`
}

function registerProtocolCommand(command: string): void {
  const root = `HKCU\\Software\\Classes\\${APP_PROTOCOL}`
  execFileSync('reg.exe', ['add', root, '/ve', '/t', 'REG_SZ', '/d', `URL:${APP_PROTOCOL} Protocol`, '/f'], {
    windowsHide: true,
    timeout: 5000
  })
  execFileSync('reg.exe', ['add', root, '/v', 'URL Protocol', '/t', 'REG_SZ', '/d', '', '/f'], {
    windowsHide: true,
    timeout: 5000
  })
  execFileSync(
    'reg.exe',
    ['add', `${root}\\shell\\open\\command`, '/ve', '/t', 'REG_SZ', '/d', command, '/f'],
    { windowsHide: true, timeout: 5000 }
  )
}

function registerWindowsLaunchers(): void {
  const entry = unpackagedAppEntry()
  const protocolCommand = app.isPackaged
    ? `${quoteArg(process.execPath)} "%1"`
    : `${quoteArg(process.execPath)} ${quoteArg(entry)} "%1"`
  if (app.isPackaged) {
    app.setAsDefaultProtocolClient(APP_PROTOCOL)
  } else {
    app.setAsDefaultProtocolClient(APP_PROTOCOL, process.execPath, [entry])
  }
  if (process.platform !== 'win32') return
  try {
    registerProtocolCommand(protocolCommand)
    console.log(`Constructor protocol handler: ${protocolCommand}`)
  } catch (err) {
    console.error(
      `Failed to write constructor protocol: ${err instanceof Error ? err.message : String(err)}`
    )
  }
  if (app.isPackaged) return
  const programs = join(app.getPath('appData'), 'Microsoft', 'Windows', 'Start Menu', 'Programs')
  try {
    mkdirSync(programs, { recursive: true })
    const shortcutPath = join(programs, 'Constructor Dev.lnk')
    const icon = APP_ICON && /\.(ico|exe)$/i.test(APP_ICON) ? APP_ICON : process.execPath
    const shortcut = {
      target: process.execPath,
      args: quoteArg(entry),
      cwd: existsSync(join(entry, 'package.json')) ? entry : process.cwd(),
      appUserModelId: APP_USER_MODEL_ID,
      description: 'Constructor',
      icon,
      iconIndex: 0
    }
    const operation = existsSync(shortcutPath) ? 'replace' : 'create'
    let wrote = shell.writeShortcutLink(shortcutPath, operation, shortcut)
    if (!wrote || !existsSync(shortcutPath)) {
      wrote = shell.writeShortcutLink(shortcutPath, existsSync(shortcutPath) ? 'replace' : 'create', {
        ...shortcut,
        icon: process.execPath
      })
    }
    if (!wrote || !existsSync(shortcutPath)) {
      console.error(`Failed to write Constructor Dev toast shortcut at ${shortcutPath}`)
      return
    }
    console.log(`Constructor toast shortcut: ${shortcutPath}`)
  } catch (err) {
    console.error(
      `Failed to register toast shortcut: ${err instanceof Error ? err.message : String(err)}`
    )
  }
}

function isBenignStreamError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  const code = String((err as { code?: string }).code || '')
  return code === 'ERR_STREAM_DESTROYED' || code === 'EPIPE'
}

process.on('uncaughtException', (err) => {
  if (isBenignStreamError(err)) {
    console.error(
      `Constructor ignored stream error: ${err instanceof Error ? err.message : String(err)}`
    )
    return
  }
  console.error(err)
  dialog.showErrorBox('Error', err instanceof Error ? `${err.message}\n${err.stack || ''}` : String(err))
})

let pendingHandoffCode = ''
let pendingHandoffPassword: HandoffPassword | null = null

function deliverSessionHandoff(code: string): void {
  const value = (code || '').trim()
  if (!value) return
  pendingHandoffCode = value
  pendingHandoffPassword = takeHandoffPassword(value)
  focusAppWindows()
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) win.webContents.send('session:handoff', value)
  }
}

const isPrimaryInstance = app.requestSingleInstanceLock()
if (!isPrimaryInstance) {
  app.quit()
} else {
  app.on('second-instance', (_event, argv) => {
    const code = findHandoffCode(argv)
    if (code) {
      deliverSessionHandoff(code)
      return
    }
    const url = findConstructorUrl(argv)
    if (url) consumeToastActivation(url)
    else focusAppWindows()
  })
}

function broadcastAgentEvent(message: AgentSidecarMessage): void {
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) win.webContents.send('agent:event', message)
  }
}

const agentSidecar = new AgentSidecar(CONFIG.backendUrl, broadcastAgentEvent)
const agentPlatform = new AgentPlatform(CONFIG.backendUrl, () => agentSidecar.status().desktopRoot)

setToastHooks({
  onHitl: (decision) => {
    agentSidecar.send({
      type: 'hitl',
      requestId: decision.requestId,
      approved: decision.approved
    })
  }
})

// Scheduled agent start now belongs to Orchestrator. Keep the handlers, do not run them here.
const SCHEDULED_AGENT_AUTOSTART = false
const ORCHESTRATOR_DESKTOP_COMMANDS = false

const notifyGuard = new NotificationGuard(CONFIG.backendUrl, (command) => {
  const kind = String(command.type || '')
  if (kind.startsWith('bp_sdk_')) {
    handleBpSdk(command)
    return
  }
  const triggerId = String(command.trigger_id || command.id || '')
  const workflowId = String(command.workflow_id || '')
  const message = String(command.message || '')
  if (kind === 'evaluate_trigger') {
    if (!SCHEDULED_AGENT_AUTOSTART) {
      console.log(`Constructor skips scheduled trigger ${triggerId}`)
      return
    }
    agentSidecar.send({
      type: 'check_trigger',
      id: `trg-${triggerId}-${Date.now()}`,
      triggerId,
      workflowId,
      message
    })
  } else if (kind === 'run_agent') {
    if (!SCHEDULED_AGENT_AUTOSTART) {
      console.log(`Constructor skips scheduled agent run ${workflowId}`)
      return
    }
    agentSidecar.send({
      type: 'run',
      id: `run-${Date.now()}`,
      workflowId,
      message,
      source: 'trigger',
      triggerId
    })
  } else if (kind === 'form_orchestrator') {
    if (!ORCHESTRATOR_DESKTOP_COMMANDS) {
      return
    }
    agentSidecar.send({
      type: 'form_orchestrator',
      id: `orch-form-${Date.now()}`
    })
  } else if (kind === 'calc_orchestrator') {
    if (!ORCHESTRATOR_DESKTOP_COMMANDS) {
      return
    }
    const tileIds = Array.isArray(command.tile_ids)
      ? command.tile_ids.map((item) => String(item))
      : []
    agentSidecar.send({
      type: 'calc_orchestrator',
      id: `orch-calc-${Date.now()}`,
      tileIds
    })
  }
})

const MIME_BY_EXT: Record<string, string> = {
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.doc': 'application/msword',
  '.pdf': 'application/pdf',
  '.md': 'text/markdown',
  '.txt': 'text/plain',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif'
}

function appendLocalFiles(form: FormData, filePaths: string[]): number {
  let count = 0
  for (const filePath of filePaths) {
    if (!filePath || !existsSync(filePath)) continue
    const buffer = readFileSync(filePath)
    const name = basename(filePath)
    const mime = MIME_BY_EXT[extname(filePath).toLowerCase()] || 'application/octet-stream'
    const bytes = new Uint8Array(buffer)
    if (typeof File === 'function') {
      form.append('files', new File([bytes], name, { type: mime }))
    } else {
      form.append('files', new Blob([bytes], { type: mime }), name)
    }
    count += 1
  }
  return count
}

function buildUrl(path: string, params?: RequestOptions['params']): string {
  const base = `${CONFIG.backendUrl}${path}`
  if (!params) return base
  const usp = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue
    usp.append(key, String(value))
  }
  const query = usp.toString()
  return query ? `${base}?${query}` : base
}

function connectionErrorMessage(err: unknown): string {
  const base = CONFIG.backendUrl
  if (err instanceof Error && err.name === 'AbortError') {
    return `Backend не ответил вовремя (${base}). Запустите orchestrator\\backend\\run_dev.bat и повторите вход.`
  }
  const cause = err instanceof Error ? err.message : String(err)
  if (/ECONNREFUSED|ECONNRESET|fetch failed|Failed to fetch|NetworkError/i.test(cause)) {
    return `Backend не запущен (${base}). Запустите orchestrator\\backend\\run_dev.bat и повторите вход.`
  }
  return `Не удалось подключиться к backend (${base})`
}

function extractDetail(status: number, data: unknown): string {
  if (data && typeof data === 'object') {
    const detail = (data as Record<string, unknown>).detail
    if (typeof detail === 'string' && detail.trim()) return detail
    if (Array.isArray(detail) && detail.length) {
      const first = detail[0] as Record<string, unknown>
      if (first && typeof first.msg === 'string') return first.msg
    }
    const message = (data as Record<string, unknown>).message
    if (typeof message === 'string' && message.trim()) return message
  }
  if (typeof data === 'string' && data.trim()) return data
  return `Ошибка backend (${status})`
}

async function handleRequest(_evt: unknown, opts: RequestOptions) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? DEFAULT_TIMEOUT)
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  let bodyInit: string | FormData | undefined
  const filePaths = Array.isArray(opts.filePaths) ? opts.filePaths : []
  if (filePaths.length > 0) {
    const form = new FormData()
    for (const [key, value] of Object.entries(opts.extraFields || {})) {
      form.append(key, value)
    }
    if (opts.body && typeof opts.body === 'object' && !Array.isArray(opts.body)) {
      for (const [key, value] of Object.entries(opts.body as Record<string, unknown>)) {
        if (value != null) form.append(key, String(value))
      }
    }
    const attached = appendLocalFiles(form, filePaths)
    if (attached === 0) {
      clearTimeout(timer)
      return { ok: false, status: 0, error: 'Файлы не найдены на диске' }
    }
    bodyInit = form
  } else if (opts.body !== undefined && opts.body !== null) {
    headers['Content-Type'] = 'application/json'
    bodyInit = JSON.stringify(opts.body)
  }
  try {
    const response = await fetch(buildUrl(opts.path, opts.params), {
      method: opts.method || 'GET',
      headers,
      body: bodyInit,
      signal: controller.signal
    })
    const text = await response.text()
    let data: unknown = null
    if (text) {
      try {
        data = JSON.parse(text)
      } catch {
        data = text
      }
    }
    if (!response.ok) {
      return { ok: false, status: response.status, error: extractDetail(response.status, data) }
    }
    return { ok: true, status: response.status, data }
  } catch (err) {
    const message = connectionErrorMessage(err)
    return { ok: false, status: 0, error: message }
  } finally {
    clearTimeout(timer)
  }
}

async function handleUpload(_evt: unknown, opts: UploadOptions) {
  if (!existsSync(opts.filePath)) {
    return { ok: false, status: 0, error: 'Файл не найден' }
  }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? DEFAULT_TIMEOUT)
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  try {
    const buffer = readFileSync(opts.filePath)
    const name = basename(opts.filePath)
    const mime = MIME_BY_EXT[extname(opts.filePath).toLowerCase()] || 'application/octet-stream'
    const form = new FormData()
    const blob = new Blob([new Uint8Array(buffer)], { type: mime })
    form.append(opts.fieldName || 'file', blob, name)
    for (const [key, value] of Object.entries(opts.extraFields || {})) {
      form.append(key, value)
    }
    const response = await fetch(`${CONFIG.backendUrl}${opts.endpoint}`, {
      method: 'POST',
      headers,
      body: form,
      signal: controller.signal
    })
    const text = await response.text()
    let data: unknown = null
    if (text) {
      try {
        data = JSON.parse(text)
      } catch {
        data = text
      }
    }
    if (!response.ok) {
      return { ok: false, status: response.status, error: extractDetail(response.status, data) }
    }
    return { ok: true, status: response.status, data }
  } catch (err) {
    const message = connectionErrorMessage(err)
    return { ok: false, status: 0, error: message }
  } finally {
    clearTimeout(timer)
  }
}

function toAbsoluteBackendUrl(pathOrUrl: string): string {
  if (pathOrUrl.startsWith('http://') || pathOrUrl.startsWith('https://')) {
    return pathOrUrl
  }
  const path = pathOrUrl.startsWith('/') ? pathOrUrl : `/${pathOrUrl}`
  return `${CONFIG.backendUrl}${path}`
}

function sniffImageMime(buffer: Buffer, headerType: string): string | null {
  if (buffer.length >= 3 && buffer[0] === 0xff && buffer[1] === 0xd8 && buffer[2] === 0xff) {
    return 'image/jpeg'
  }
  if (
    buffer.length >= 8 &&
    buffer[0] === 0x89 &&
    buffer[1] === 0x50 &&
    buffer[2] === 0x4e &&
    buffer[3] === 0x47
  ) {
    return 'image/png'
  }
  if (buffer.length >= 6) {
    const sig = buffer.subarray(0, 6).toString('ascii')
    if (sig === 'GIF87a' || sig === 'GIF89a') return 'image/gif'
  }
  if (
    buffer.length >= 12 &&
    buffer.subarray(0, 4).toString('ascii') === 'RIFF' &&
    buffer.subarray(8, 12).toString('ascii') === 'WEBP'
  ) {
    return 'image/webp'
  }
  const clean = headerType.split(';')[0].trim().toLowerCase()
  return clean.startsWith('image/') ? clean : null
}

async function handleFetchDataUrl(
  _evt: unknown,
  opts: { url: string; token?: string | null }
) {
  const url = toAbsoluteBackendUrl(opts.url)
  const headers: Record<string, string> = {}
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  try {
    const response = await fetch(url, { headers })
    if (!response.ok) return { ok: false, error: `Ошибка загрузки (${response.status})` }
    const buffer = Buffer.from(await response.arrayBuffer())
    const mime = sniffImageMime(buffer, response.headers.get('content-type') || '')
    if (!mime) return { ok: false, error: 'Ответ backend не является изображением' }
    return { ok: true, dataUrl: `data:${mime};base64,${buffer.toString('base64')}` }
  } catch {
    return { ok: false, error: 'Не удалось загрузить изображение' }
  }
}

function ensureDocxPath(filePath: string): string {
  const dir = dirname(filePath)
  let name = basename(filePath)
    .replace(/[<>:"/\\|?*]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/g, '')
  if (!name) name = 'Reglament'
  if (extname(name).toLowerCase() !== '.docx') name = `${name}.docx`
  return join(dir, name)
}

async function handleDownload(
  evt: IpcMainInvokeEvent,
  opts: { url: string; defaultName?: string; token?: string | null }
) {
  const win = BrowserWindow.fromWebContents(evt.sender) || BrowserWindow.getFocusedWindow()
  const suggested = ensureDocxPath(join(app.getPath('downloads'), opts.defaultName || 'Reglament.docx'))
  const saveOptions = {
    defaultPath: suggested,
    filters: [{ name: 'Word', extensions: ['docx'] }]
  }
  const result = win
    ? await dialog.showSaveDialog(win, saveOptions)
    : await dialog.showSaveDialog(saveOptions)
  if (result.canceled || !result.filePath) return { ok: false, canceled: true }
  const target = ensureDocxPath(result.filePath)
  const url = toAbsoluteBackendUrl(opts.url)
  const headers: Record<string, string> = {}
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  try {
    const response = await fetch(url, { headers })
    if (!response.ok) {
      let detail = `Ошибка загрузки (${response.status})`
      try {
        const payload = JSON.parse(await response.text()) as { detail?: unknown }
        if (typeof payload.detail === 'string' && payload.detail.trim()) {
          detail = payload.detail
        }
      } catch {
        /* keep status text */
      }
      return { ok: false, error: detail }
    }
    const buffer = Buffer.from(await response.arrayBuffer())
    if (buffer.length < 4 || buffer[0] !== 0x50 || buffer[1] !== 0x4b) {
      return { ok: false, error: 'Сервер вернул не документ Word' }
    }
    mkdirSync(dirname(target), { recursive: true })
    writeFileSync(target, buffer)
    if (!existsSync(target)) {
      return { ok: false, error: 'Файл не записался на диск' }
    }
    shell.showItemInFolder(target)
    return { ok: true, path: target }
  } catch (err) {
    const reason = err instanceof Error ? err.message : 'Не удалось скачать файл'
    return { ok: false, error: reason }
  }
}

async function handleCreateWorkflow(
  _evt: unknown,
  opts: { notes: string; draftId?: string; token?: string | null }
) {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  try {
    const form = new FormData()
    const notes = opts.notes || ''
    form.append('notes', notes)
    if (opts.draftId) form.append('draftId', opts.draftId)
    const blob = new Blob([notes], { type: 'text/plain' })
    form.append('files', blob, 'notes.txt')
    const response = await fetch(`${CONFIG.backendUrl}/api/v1/workflows`, {
      method: 'POST',
      headers,
      body: form
    })
    const text = await response.text()
    let data: unknown = null
    if (text) {
      try {
        data = JSON.parse(text)
      } catch {
        data = text
      }
    }
    if (!response.ok) {
      return { ok: false, status: response.status, error: extractDetail(response.status, data) }
    }
    return { ok: true, status: response.status, data }
  } catch (err) {
    return { ok: false, status: 0, error: connectionErrorMessage(err) }
  }
}

async function handleStream(
  event: Electron.IpcMainInvokeEvent,
  opts: {
    method?: string
    path: string
    body?: unknown
    token?: string | null
    filePaths?: string[]
    extraFields?: Record<string, string>
  }
) {
  const headers: Record<string, string> = { Accept: 'text/event-stream' }
  if (opts.token) headers.Authorization = `Bearer ${opts.token}`
  let bodyInit: string | FormData | undefined
  if (Array.isArray(opts.filePaths) && opts.filePaths.length > 0) {
    const form = new FormData()
    for (const [key, value] of Object.entries(opts.extraFields || {})) {
      form.append(key, value)
    }
    if (appendLocalFiles(form, opts.filePaths) === 0) {
      return { ok: false, status: 0, error: 'Файлы не найдены на диске' }
    }
    bodyInit = form
  } else if (opts.body !== undefined && opts.body !== null) {
    headers['Content-Type'] = 'application/json'
    bodyInit = JSON.stringify(opts.body)
  }
  try {
    const response = await fetch(buildUrl(opts.path), {
      method: opts.method || 'POST',
      headers,
      body: bodyInit
    })
    if (!response.ok) {
      const text = await response.text()
      let data: unknown = text
      try {
        data = JSON.parse(text)
      } catch {
        /* keep text */
      }
      return { ok: false, status: response.status, error: extractDetail(response.status, data) }
    }
    if (!response.body) {
      return { ok: false, status: response.status, error: 'Backend не вернул поток' }
    }
    const reader = response.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''
    let eventName = 'message'
    let dataLines: string[] = []
    let finalPayload: unknown = null

    const flush = (): void => {
      if (!dataLines.length) return
      const raw = dataLines.join('\n')
      dataLines = []
      let payload: Record<string, unknown> = {}
      try {
        payload = JSON.parse(raw) as Record<string, unknown>
      } catch {
        payload = { type: eventName, text: raw }
      }
      const payloadType = String(payload.type || eventName)
      event.sender.send('api:stream-event', payload)
      if (payloadType === 'workflow' && payload.workflow && typeof payload.workflow === 'object') {
        finalPayload = payload.workflow
      }
      if (payloadType === 'session' && payload.session && typeof payload.session === 'object') {
        finalPayload = payload.session
      }
      eventName = 'message'
    }

    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split(/\r?\n/)
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        if (line === '') {
          flush()
          continue
        }
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim()
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trim())
        }
      }
    }
    if (dataLines.length) flush()
    if (!finalPayload) {
      return { ok: false, status: 0, error: 'Backend не вернул итоговый результат потока' }
    }
    return { ok: true, status: 200, data: finalPayload }
  } catch (err) {
    return { ok: false, status: 0, error: connectionErrorMessage(err) }
  }
}

type IpcHandler = (...args: Parameters<Parameters<typeof ipcMain.handle>[1]>) => unknown

/** Re-register safely on electron-vite main HMR (avoid partial handler sets). */
function ipcHandle(channel: string, handler: IpcHandler): void {
  ipcMain.removeHandler(channel)
  ipcMain.handle(channel, handler)
}

function registerMainIpcHandlers(): void {
  ipcHandle('app:getConfig', () => ({
    backendUrl: CONFIG.backendUrl,
    testUser: CONFIG.testUser
  }))
  ipcHandle('profile:load', () => readProfileCache())
  ipcHandle('profile:save', (_evt, raw: unknown) => {
    const body = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
    return writeProfileCache({
      userId: String(body.userId || ''),
      fio: String(body.fio || ''),
      department: String(body.department || ''),
      position: String(body.position || '')
    })
  })
  ipcHandle('session:consumeHandoff', () => pendingHandoffCode)
  ipcHandle('session:takeHandoffPassword', () => {
    const secret = pendingHandoffPassword
    pendingHandoffPassword = null
    return secret
  })
  ipcHandle('session:ackHandoff', (_evt, code: unknown) => {
    if (typeof code === 'string' && code && pendingHandoffCode === code) pendingHandoffCode = ''
    return { ok: true }
  })
  ipcHandle('api:request', handleRequest)
  ipcHandle('api:upload', handleUpload)
  ipcHandle('api:fetchDataUrl', handleFetchDataUrl)
  ipcHandle('api:download', handleDownload)
  ipcHandle('api:createWorkflow', handleCreateWorkflow)
  ipcHandle('api:stream', handleStream)
  ipcHandle(
    'agent:ready',
    (_evt, token: string | null, credentials?: { login?: string; password?: string }) => {
      agentSidecar.ready(token ?? null, credentials)
      agentPlatform.setUser({ token, erpLogin: credentials?.login, erpPassword: credentials?.password })
      return { ok: true }
    }
  )
  ipcHandle('agent:status', () => agentSidecar.status())
  ipcHandle('platform:ensure', () => agentPlatform.ensure())
  ipcHandle('platform:status', () => agentPlatform.status())
  ipcHandle('agent:start', (_evt, command: AgentSidecarMessage) => agentSidecar.send(command))
  ipcHandle('agent:answer', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'answer' })
  )
  ipcHandle('agent:hitl', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'hitl' })
  )
  ipcHandle('agent:skip', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'skip' })
  )
  ipcHandle('agent:cancel', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'cancel' })
  )
  ipcHandle('agent:read-calendar', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'read_calendar' })
  )
  ipcHandle('agent:search-mail', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'search_mail' })
  )
  ipcHandle('agent:invoke-ac-tool', (_evt, command: AgentSidecarMessage) =>
    agentSidecar.send({ ...command, type: 'invoke_ac_tool' })
  )
  ipcHandle('notifications:start', (_evt, token: string) => {
    if (typeof token === 'string' && token.trim()) {
      setBpSdkContext(token.trim(), CONFIG.backendUrl, agentSidecar.status().desktopRoot)
      notifyGuard.start(token.trim())
    }
    return { ok: true }
  })
  ipcHandle('notifications:stop', () => {
    stopBpSdk()
    notifyGuard.stop()
    return { ok: true }
  })
  ipcHandle('notify:show', (_evt, payload: ToastPayload) => {
    showToast(payload || { title: '' })
    return { ok: true }
  })
  ipcHandle('dialog:openFile', async (evt, options: Electron.OpenDialogOptions) => {
    const win = BrowserWindow.fromWebContents(evt.sender) || BrowserWindow.getFocusedWindow()
    const filters = (options?.filters || [])
      .map((item) => ({
        name: item.name || 'Files',
        extensions: (item.extensions || [])
          .map((ext) => String(ext || '').replace(/^\./, ''))
          .filter(Boolean)
      }))
      .filter((item) => item.extensions.length)
    const dialogOptions: Electron.OpenDialogOptions = {
      ...options,
      filters: filters.length ? filters : undefined
    }
    const result = win
      ? await dialog.showOpenDialog(win, dialogOptions)
      : await dialog.showOpenDialog(dialogOptions)
    return result.canceled ? [] : result.filePaths
  })
  ipcHandle('clipboard:saveImage', async () => {
    try {
      const image = clipboard.readImage()
      if (image && !image.isEmpty()) {
        const buffer = image.toPNG()
        if (buffer.length) {
          const dir = join(app.getPath('temp'), 'constructor-pastes')
          mkdirSync(dir, { recursive: true })
          const file = join(dir, `screenshot-${Date.now()}.png`)
          writeFileSync(file, buffer)
          return file
        }
      }
    } catch {
      /* снимок может лежать в другом формате буфера */
    }
    try {
      const items = await clipboard.read()
      for (const item of items) {
        const mime = item.types.find((type) => type.toLowerCase().startsWith('image/'))
        if (!mime) continue
        const payload = await item.getType(mime)
        if (!(payload instanceof Blob)) continue
        const buffer = Buffer.from(await payload.arrayBuffer())
        if (!buffer.length) continue
        const subtype = mime.split('/')[1]?.split(';')[0] || 'png'
        const ext = subtype === 'jpeg' ? 'jpg' : subtype.replace(/[^a-z0-9]/g, '') || 'png'
        const dir = join(app.getPath('temp'), 'constructor-pastes')
        mkdirSync(dir, { recursive: true })
        const file = join(dir, `screenshot-${Date.now()}.${ext}`)
        writeFileSync(file, buffer)
        return file
      }
    } catch {
      return ''
    }
    return ''
  })
  ipcHandle('local:imageDataUrl', (_evt, filePath: string) => localImageDataUrl(String(filePath || '')))
  ipcHandle('updater:getStatus', () => getUpdateStatus())
  ipcHandle('updater:install', () => installAvailableUpdate())
  registerObserveIpc(ipcHandle)
  registerScreenWatchIpc(ipcHandle)
}

function localImageDataUrl(filePath: string): string {
  const ext = extname(filePath).toLowerCase()
  const mime =
    ext === '.png'
      ? 'image/png'
      : ext === '.jpg' || ext === '.jpeg'
        ? 'image/jpeg'
        : ext === '.gif'
          ? 'image/gif'
          : ext === '.webp'
            ? 'image/webp'
            : ext === '.bmp'
              ? 'image/bmp'
              : ''
  if (!mime || !existsSync(filePath)) return ''
  const stat = statSync(filePath)
  if (!stat.isFile() || stat.size <= 0 || stat.size > 12 * 1024 * 1024) return ''
  return `data:${mime};base64,${readFileSync(filePath).toString('base64')}`
}

if (isPrimaryInstance) {
  registerMainIpcHandlers()
}

let quitting = false

function createWindow(showOnReady = true): void {
  const mainWindow = new BrowserWindow({
    width: 1480,
    height: 940,
    minWidth: 1120,
    minHeight: 720,
    show: false,
    autoHideMenuBar: true,
    backgroundColor: '#06483D',
    title: 'Constructor',
    icon: APP_ICON || undefined,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      sandbox: false,
      contextIsolation: true
    }
  })

  if (process.platform === 'win32') {
    mainWindow.setAppDetails({
      appId: APP_USER_MODEL_ID,
      appIconPath: APP_ICON || undefined,
      relaunchCommand: relaunchCommandLine(),
      relaunchDisplayName: 'Constructor'
    })
  }

  mainWindow.on('ready-to-show', () => {
    if (showOnReady) mainWindow.show()
  })
  // Пока идёт «Видео экрана», крестик прячет окно в трей: запись продолжается до выключения компьютера.
  mainWindow.on('close', (event) => {
    if (quitting || !screenWatchKeepsRunning()) return
    event.preventDefault()
    mainWindow.hide()
    notifyHiddenToTray()
  })
  mainWindow.on('query-session-end', () => {
    quitting = true
  })
  mainWindow.on('session-end', () => {
    quitting = true
  })
  mainWindow.webContents.on('did-fail-load', (_event, code, desc, url) => {
    console.error(`Renderer failed to load: ${code} ${desc} ${url}`)
  })

  mainWindow.webContents.setWindowOpenHandler((details) => {
    shell.openExternal(details.url)
    return { action: 'deny' }
  })

  const devUrl = process.env['ELECTRON_RENDERER_URL']
  if (devUrl) {
    mainWindow.loadURL(devUrl)
  } else {
    mainWindow.loadFile(join(__dirname, '../renderer/index.html'))
  }
}

app.whenReady().then(() => {
  if (!isPrimaryInstance) return
  const watchLaunch = launchedForScreenWatch()
  if (watchLaunch && !hasArmedScreenWatch()) {
    // Автозапуск остался от законченного наблюдения: снять его и не открывать приложение.
    if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: false, path: process.execPath, args: [AUTOSTART_ARG] })
    app.quit()
    return
  }
  registerWindowsLaunchers()
  installToastActivation()
  console.log(`Constructor backend: ${CONFIG.backendUrl}`)
  registerMainIpcHandlers()
  installDisplayMediaHandler()
  agentSidecar.warmup()
  startUpdater({
    owner: CONFIG.updateOwner,
    repo: CONFIG.updateRepo,
    token: CONFIG.updateToken
  })

  initScreenWatch({ iconPath: APP_ICON || '', showMain: focusAppWindows })
  createWindow(!watchLaunch)
  void bootScreenWatch()
  const handoffCode = findHandoffCode(process.argv)
  if (handoffCode) deliverSessionHandoff(handoffCode)
  const launchUrl = findConstructorUrl(process.argv)
  if (launchUrl && !handoffCode) consumeToastActivation(launchUrl)

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow()
  })
})

app.on('before-quit', () => {
  quitting = true
  shutdownScreenWatch()
  notifyGuard.stop()
  agentSidecar.stop()
  agentPlatform.stop()
  stopUpdater()
})

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit()
})
