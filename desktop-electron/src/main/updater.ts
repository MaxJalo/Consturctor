import { app, BrowserWindow } from 'electron'
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { createReadStream, createWriteStream, existsSync, mkdirSync, readFileSync, renameSync, statSync, unlinkSync } from 'node:fs'
import { join } from 'node:path'
import { Readable, Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'

export type UpdateState = 'idle' | 'available' | 'downloading' | 'installing' | 'error'

export interface UpdateStatus {
  state: UpdateState
  currentVersion: string
  availableVersion: string
  percent: number
  error: string
}

export interface UpdaterOptions {
  owner: string
  repo: string
  token?: string
}

interface GithubAsset {
  name: string
  size: number
  /** API-адрес. Для закрытого репозитория только он отдаёт файл; browser_download_url отвечает 404. */
  url?: string
  browser_download_url: string
}

interface GithubRelease {
  tag_name: string
  assets?: GithubAsset[]
}

interface FoundUpdate {
  version: string
  assets: GithubAsset[]
  manifest: GithubAsset | null
  /** Установщик уже лежит на диске или в сетевой папке. */
  localInstaller?: string
  sha256?: string
}

/** Каталог выпусков Конструктора. Папка версии содержит Constructor-Setup.exe. */
const DEFAULT_UPDATE_SHARE =
  '\\\\192.168.1.198\\Files\\Электронный АРХИВ\\Мангасарян\\UpdateConstructor'

/** Контрольная сумма из latest.yml, который electron-builder кладёт рядом с установщиком. */
interface InstallerDigest {
  sha512: string
  size: number
}

const CHECK_INTERVAL_MS = 30 * 60 * 1000
const FIRST_CHECK_MS = 4_000
const USER_AGENT = 'ConstructorDesktop'
const QUIT_DEADLINE_MS = 10_000

let options: UpdaterOptions = { owner: '', repo: '' }
let timer: NodeJS.Timeout | null = null
let firstTimer: NodeJS.Timeout | null = null
let found: FoundUpdate | null = null
let busy = false

const status: UpdateStatus = {
  state: 'idle',
  currentVersion: '',
  availableVersion: '',
  percent: 0,
  error: ''
}

export function parseVersionParts(raw: string): number[] {
  const cleaned = String(raw || '')
    .trim()
    .replace(/^v/i, '')
    .split(/[+-]/)[0]
  if (!cleaned) return [0]
  return cleaned.split('.').map((part) => {
    const digits = part.replace(/\D/g, '')
    const value = parseInt(digits, 10)
    return Number.isFinite(value) ? value : 0
  })
}

export function compareVersions(left: string, right: string): number {
  const a = parseVersionParts(left)
  const b = parseVersionParts(right)
  const n = Math.max(a.length, b.length)
  for (let i = 0; i < n; i++) {
    const av = a[i] ?? 0
    const bv = b[i] ?? 0
    if (av > bv) return 1
    if (av < bv) return -1
  }
  return 0
}

function currentVersion(): string {
  return String(app.getVersion() || '0.0.0')
}

function snapshot(): UpdateStatus {
  return { ...status }
}

function broadcast(): void {
  const payload = snapshot()
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) win.webContents.send('updater:status', payload)
  }
}

function setStatus(patch: Partial<UpdateStatus>): UpdateStatus {
  Object.assign(status, patch)
  broadcast()
  return snapshot()
}

function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {
    Accept: 'application/vnd.github+json',
    'User-Agent': USER_AGENT,
    'X-GitHub-Api-Version': '2022-11-28'
  }
  if (options.token) headers.Authorization = `Bearer ${options.token}`
  return headers
}

function downloadHeaders(): Record<string, string> {
  return { ...authHeaders(), Accept: 'application/octet-stream' }
}

function releaseAssetUrl(asset: GithubAsset): string {
  const apiUrl = String(asset.url || '').trim()
  return apiUrl || asset.browser_download_url
}

const OWN_INSTALLER = 'constructor-setup.exe'

export function pickInstallers(assets: GithubAsset[]): GithubAsset[] {
  const asset = assets.find((item) => {
    const name = String(item.name || '').toLowerCase()
    return name === OWN_INSTALLER
  })
  return asset ? [asset] : []
}

async function fetchLatestRelease(): Promise<GithubRelease | null> {
  const url = `https://api.github.com/repos/${options.owner}/${options.repo}/releases/latest`
  const response = await fetch(url, { headers: authHeaders() })
  if (response.status === 404) return null
  if (!response.ok) {
    throw new Error(`GitHub release check failed (${response.status})`)
  }
  return (await response.json()) as GithubRelease
}

function updateShareRoot(): string {
  return (process.env.UPDATE_SHARE_DIR || DEFAULT_UPDATE_SHARE).trim()
}

function resolveShareFile(root: string, relative: string): string | null {
  const parts = relative.replace(/\\/g, '/').split('/').filter(Boolean)
  if (!parts.length || parts.some((part) => part === '.' || part === '..')) return null
  return join(root, ...parts)
}

function readShareUpdate(): FoundUpdate | null {
  const root = updateShareRoot()
  if (!root) return null
  try {
    const catalogPath = join(root, 'latest.json')
    if (!existsSync(catalogPath)) return null
    const data = JSON.parse(readFileSync(catalogPath, 'utf8')) as {
      version?: string
      installer?: string
      sha256?: string
    }
    const version = String(data.version || '').trim()
    const installerPath = resolveShareFile(root, String(data.installer || '').trim())
    if (!version || !installerPath || !existsSync(installerPath)) return null
    return {
      version,
      assets: [],
      manifest: null,
      localInstaller: installerPath,
      sha256: String(data.sha256 || '').trim().toLowerCase()
    }
  } catch (err) {
    console.error(`Share update check failed: ${err instanceof Error ? err.message : err}`)
    return null
  }
}

async function checkForUpdate(): Promise<void> {
  if (busy) return
  status.currentVersion = currentVersion()
  try {
    const share = readShareUpdate()
    if (share && compareVersions(share.version, status.currentVersion) > 0) {
      found = share
      if (status.state === 'downloading' || status.state === 'installing') {
        status.availableVersion = share.version
        return
      }
      setStatus({ state: 'available', availableVersion: share.version, percent: 0, error: '' })
      console.log(`Desktop update on share: ${status.currentVersion} -> ${share.version}`)
      return
    }
    if (!options.owner || !options.repo) {
      found = null
      if (status.state === 'downloading' || status.state === 'installing') return
      setStatus({ state: 'idle', availableVersion: '', percent: 0, error: '' })
      return
    }
    const release = await fetchLatestRelease()
    const assets = pickInstallers(release?.assets || [])
    const version = String(release?.tag_name || '').trim()
    if (!release || !assets.length || !version || compareVersions(version, status.currentVersion) <= 0) {
      found = null
      if (status.state === 'downloading' || status.state === 'installing') return
      setStatus({
        state: 'idle',
        availableVersion: '',
        percent: 0,
        error: ''
      })
      return
    }
    const manifest = (release.assets || []).find((item) => String(item.name || '').toLowerCase() === 'latest.yml')
    found = { version, assets, manifest: manifest ?? null }
    if (status.state === 'downloading' || status.state === 'installing') {
      status.availableVersion = version
      return
    }
    setStatus({
      state: 'available',
      availableVersion: version,
      percent: 0,
      error: ''
    })
    console.log(`Desktop update available: ${status.currentVersion} -> ${version}`)
  } catch (err) {
    const message = err instanceof Error ? err.message : 'GitHub update check failed'
    console.error(message)
    if (status.state === 'idle' || status.state === 'error') {
      setStatus({ state: found ? 'available' : 'idle', error: found ? '' : message })
    }
  }
}

function updateDir(): string {
  const dir = join(app.getPath('temp'), 'constructor-updates')
  mkdirSync(dir, { recursive: true })
  return dir
}

function removeFile(path: string): void {
  try {
    if (existsSync(path)) unlinkSync(path)
  } catch {
    /* overwritten on the next attempt */
  }
}

async function fetchDigest(manifest: GithubAsset | null): Promise<InstallerDigest | null> {
  if (!manifest) return null
  try {
    const response = await fetch(releaseAssetUrl(manifest), {
      headers: downloadHeaders(),
      redirect: 'follow'
    })
    if (!response.ok) return null
    const text = await response.text()
    const sha512 = /^sha512:\s*(\S+)/m.exec(text)?.[1] ?? ''
    const size = Number(/^\s+size:\s*(\d+)/m.exec(text)?.[1] ?? 0)
    return sha512 ? { sha512, size } : null
  } catch {
    return null
  }
}

async function fileSha512(path: string): Promise<string> {
  const hash = createHash('sha512')
  await pipeline(createReadStream(path), hash)
  return hash.digest('base64')
}

async function fileSha256(path: string): Promise<string> {
  const hash = createHash('sha256')
  await pipeline(createReadStream(path), hash)
  return hash.digest('hex')
}

async function copyLocalInstaller(source: string, dest: string, sha256: string): Promise<void> {
  const partial = `${dest}.part`
  removeFile(partial)
  removeFile(dest)
  const total = statSync(source).size
  const input = createReadStream(source)
  const file = createWriteStream(partial)
  let received = 0
  const progress = new Transform({
    transform(chunk, _encoding, callback) {
      received += chunk.length
      const percent = total > 0 ? Math.max(1, Math.min(99, Math.round((received / total) * 100))) : 0
      setStatus({ state: 'downloading', percent, error: '' })
      callback(null, chunk)
    }
  })
  try {
    await pipeline(input, progress, file)
  } catch (err) {
    if (!file.destroyed) file.destroy()
    removeFile(partial)
    throw new Error(`Обновление не скопировалось: ${err instanceof Error ? err.message : String(err)}`)
  }
  if (total && received !== total) {
    removeFile(partial)
    throw new Error(`Обновление скопировалось не полностью (${received} из ${total} байт). Попробуйте ещё раз`)
  }
  if (sha256 && (await fileSha256(partial)) !== sha256) {
    removeFile(partial)
    throw new Error('Файл обновления повреждён (не совпала контрольная сумма). Попробуйте ещё раз')
  }
  renameSync(partial, dest)
}

async function downloadInstaller(asset: GithubAsset, dest: string, digest: InstallerDigest | null): Promise<void> {
  const partial = `${dest}.part`
  removeFile(partial)
  removeFile(dest)
  const response = await fetch(releaseAssetUrl(asset), {
    headers: downloadHeaders(),
    redirect: 'follow'
  })
  if (!response.ok || !response.body) {
    throw new Error(`Installer download failed (${response.status})`)
  }
  const total = Number(response.headers.get('content-length') || asset.size || 0)
  const file = createWriteStream(partial)
  let received = 0
  const progress = new Transform({
    transform(chunk, _encoding, callback) {
      received += chunk.length
      const percent = total > 0 ? Math.max(1, Math.min(99, Math.round((received / total) * 100))) : 0
      setStatus({ state: 'downloading', percent, error: '' })
      callback(null, chunk)
    }
  })
  try {
    await pipeline(Readable.fromWeb(response.body as import('node:stream/web').ReadableStream), progress, file)
  } catch (err) {
    if (!file.destroyed) file.destroy()
    removeFile(partial)
    throw new Error(`Обновление не скачалось: ${err instanceof Error ? err.message : String(err)}`)
  }
  const expectedSize = digest?.size || asset.size || 0
  if (expectedSize && received !== expectedSize) {
    removeFile(partial)
    throw new Error(`Обновление скачалось не полностью (${received} из ${expectedSize} байт). Попробуйте ещё раз`)
  }
  if (digest?.sha512 && (await fileSha512(partial)) !== digest.sha512) {
    removeFile(partial)
    throw new Error('Файл обновления повреждён (не совпала контрольная сумма). Попробуйте ещё раз')
  }
  renameSync(partial, dest)
}

function quoteCmd(value: string): string {
  return `"${value.replace(/"/g, '""')}"`
}

function launchInstaller(installerPath: string): void {
  // Как в Dashboard: после 100% стартует сам установщик, без отдельного PowerShell.
  // RunAs здесь не используем: Constructor ставится текущему пользователю, и повышение
  // записывало программу в профиль администратора.
  const command = `start "" ${quoteCmd(installerPath)} --updated --force-run`
  const child = spawn('cmd.exe', ['/d', '/s', '/c', command], {
    detached: true,
    stdio: 'ignore',
    windowsHide: true,
    windowsVerbatimArguments: true
  })
  child.on('error', (err) => {
    console.error(`Installer launch failed: ${err.message}`)
  })
  child.unref()
}

export function getUpdateStatus(): UpdateStatus {
  status.currentVersion = currentVersion()
  return snapshot()
}

export async function installAvailableUpdate(): Promise<{ ok: boolean; error?: string }> {
  if (busy) return { ok: false, error: 'Update already in progress' }
  if (!found) {
    await checkForUpdate()
  }
  if (!found) {
    return { ok: false, error: 'No desktop update is available' }
  }
  busy = true
  const target = found
  setStatus({
    state: 'downloading',
    availableVersion: target.version,
    percent: 1,
    error: ''
  })
  const dir = updateDir()
  try {
    const digest = await fetchDigest(target.manifest)
    const paths: string[] = []
    if (target.localInstaller) {
      const dest = join(dir, 'Constructor-Setup.exe')
      await copyLocalInstaller(target.localInstaller, dest, target.sha256 || '')
      paths.push(dest)
    }
    for (const [index, asset] of target.assets.entries()) {
      const name = String(asset.name || '').toLowerCase().includes('orchestrator')
        ? 'Orchestrator-Setup.exe'
        : 'Constructor-Setup.exe'
      const dest = join(dir, name)
      const base = Math.round((index / target.assets.length) * 90)
      setStatus({
        state: 'downloading',
        availableVersion: target.version,
        percent: Math.max(1, base),
        error: ''
      })
      await downloadInstaller(asset, dest, name === 'Constructor-Setup.exe' ? digest : null)
      paths.push(dest)
    }
    setStatus({ state: 'installing', percent: 100, error: '' })
    for (const dest of paths) launchInstaller(dest)
    // Установщик уже запущен отдельно. Закрываем программу, чтобы он смог заменить файлы.
    setTimeout(() => app.quit(), 800)
    setTimeout(() => app.exit(0), QUIT_DEADLINE_MS)
    return { ok: true }
  } catch (err) {
    const message = err instanceof Error ? err.message : 'Failed to install update'
    console.error(message)
    setStatus({
      state: 'available',
      availableVersion: target.version,
      percent: 0,
      error: message
    })
    return { ok: false, error: message }
  } finally {
    busy = false
  }
}

export function startUpdater(next: UpdaterOptions): void {
  options = {
    owner: next.owner.trim(),
    repo: next.repo.trim(),
    token: next.token?.trim() || undefined
  }
  status.currentVersion = currentVersion()
  if (firstTimer) clearTimeout(firstTimer)
  if (timer) clearInterval(timer)
  firstTimer = setTimeout(() => {
    void checkForUpdate()
  }, FIRST_CHECK_MS)
  timer = setInterval(() => {
    void checkForUpdate()
  }, CHECK_INTERVAL_MS)
}

export function stopUpdater(): void {
  if (firstTimer) clearTimeout(firstTimer)
  if (timer) clearInterval(timer)
  firstTimer = null
  timer = null
}
