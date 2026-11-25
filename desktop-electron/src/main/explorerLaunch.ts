import { app, BrowserWindow } from 'electron'
import { execFile } from 'node:child_process'
import { existsSync, rmSync, statSync } from 'node:fs'
import { join } from 'node:path'

let pendingPath = ''

/** Путь файла из аргументов запуска: проводник Windows передаёт его последним. */
export function filePathFromArgv(argv: string[]): string {
  const ownRoots = [app.getAppPath(), process.resourcesPath, process.execPath]
    .filter(Boolean)
    .map((item) => item.replace(/\\/g, '/').toLowerCase())
  for (let index = argv.length - 1; index >= 1; index -= 1) {
    const arg = String(argv[index] || '')
      .trim()
      .replace(/^"|"$/g, '')
    if (!arg || arg.startsWith('-')) continue
    const normalized = arg.replace(/\\/g, '/').toLowerCase()
    if (/\.(js|mjs|cjs|json|html|asar)$/.test(normalized)) continue
    if (ownRoots.some((root) => normalized === root || normalized.startsWith(root.endsWith('/') ? root : `${root}/`))) {
      continue
    }
    try {
      if (existsSync(arg) && statSync(arg).isFile()) return arg
    } catch {
      continue
    }
  }
  return ''
}

export function peekPendingExplorerOpen(): string {
  return pendingPath
}

export function clearPendingExplorerOpen(filePath?: string): void {
  if (!filePath || filePath === pendingPath) pendingPath = ''
}

export function queueExplorerOpen(filePath: string): void {
  const path = filePath.trim()
  if (!path) return
  pendingPath = path
  for (const win of BrowserWindow.getAllWindows()) {
    if (win.isDestroyed()) continue
    if (win.isMinimized()) win.restore()
    win.show()
    win.focus()
    if (!win.webContents.isLoading()) win.webContents.send('explorer:open-path', path)
  }
}

const OPEN_WITH_EXTENSIONS = [
  '.png',
  '.jpg',
  '.jpeg',
  '.gif',
  '.webp',
  '.bmp',
  '.svg',
  '.txt',
  '.md',
  '.rtf',
  '.pdf',
  '.doc',
  '.docx',
  '.xls',
  '.xlsx',
  '.csv',
  '.ppt',
  '.pptx',
  '.odt',
  '.ods'
]

const STUB_EXE_NAME = 'Оркестратор.exe'
const INSTALLED_EXE_NAME = 'Orchestrator.exe'
const EXPLORER_PROG_ID = 'Orchestrator.File'

function stubLauncherPath(): string {
  const root = process.env.LOCALAPPDATA || ''
  return root ? join(root, 'Orchestrator', STUB_EXE_NAME) : ''
}

function regText(args: string[]): Promise<string> {
  return new Promise((resolve) => {
    execFile('reg.exe', args, { windowsHide: true, timeout: 8000 }, (error, stdout) => {
      resolve(error ? '' : String(stdout || ''))
    })
  })
}

function regDelete(key: string, valueName?: string): Promise<void> {
  const args = ['delete', key, '/f']
  if (valueName) args.splice(2, 0, '/v', valueName)
  return new Promise((resolve) => {
    execFile('reg.exe', args, { windowsHide: true, timeout: 8000 }, () => resolve())
  })
}

function regAdd(key: string, valueName: string, data: string): Promise<void> {
  return new Promise((resolve) => {
    execFile(
      'reg.exe',
      ['add', key, '/v', valueName, '/t', 'REG_SZ', '/d', data, '/f'],
      { windowsHide: true, timeout: 8000 },
      () => resolve()
    )
  })
}

/** Убирает из «Открыть с помощью» значение с именем неподписанного лаунчера. */
async function removeOpenWithName(key: string, exeName: string): Promise<void> {
  const dump = await regText(['query', key])
  if (!dump) return
  const wanted = exeName.toLowerCase()
  const dropped = new Set<string>()
  for (const line of dump.split(/\r?\n/)) {
    const match = line.match(/^\s+([a-z])\s+REG_SZ\s+(.*)$/i)
    if (!match || match[2].trim().toLowerCase() !== wanted) continue
    dropped.add(match[1].toLowerCase())
    await regDelete(key, match[1])
  }
  const mru = dump.match(/^\s+MRUList\s+REG_SZ\s+(\S+)/im)
  if (!mru || dropped.size === 0) return
  const next = [...mru[1].toLowerCase()].filter((letter) => !dropped.has(letter)).join('')
  if (!next) await regDelete(key, 'MRUList')
  else await regAdd(key, 'MRUList', next)
}

async function clearChoice(key: string): Promise<void> {
  const dump = await regText(['query', key, '/s'])
  if (dump.includes(EXPLORER_PROG_ID)) await regDelete(key)
}

/** Проводник больше не открывает документы Оркестратором и не ставит его значок. */
async function removeExplorerFileAssociation(): Promise<void> {
  const stub = stubLauncherPath()
  if (stub && existsSync(stub)) {
    try {
      rmSync(stub, { force: true })
    } catch {
      /* файл ещё удерживается */
    }
  }
  await regDelete(`HKCU\\Software\\Classes\\Applications\\${STUB_EXE_NAME}`)
  await regDelete(`HKCU\\Software\\Classes\\Applications\\${INSTALLED_EXE_NAME}`)
  for (const ext of OPEN_WITH_EXTENSIONS) {
    const base = `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\${ext}`
    await removeOpenWithName(`${base}\\OpenWithList`, STUB_EXE_NAME)
    await removeOpenWithName(`${base}\\OpenWithList`, INSTALLED_EXE_NAME)
    await regDelete(`${base}\\OpenWithProgids`, EXPLORER_PROG_ID)
    await clearChoice(`${base}\\UserChoice`)
    await clearChoice(`${base}\\UserChoiceLatest`)
  }
  await regDelete(`HKCU\\Software\\Classes\\${EXPLORER_PROG_ID}`)
  await new Promise<void>((resolve) => {
    execFile(
      'powershell.exe',
      [
        '-NoProfile',
        '-Command',
        "Add-Type -Namespace OrchWin32 -Name ShellNotify -MemberDefinition '[DllImport(\"shell32.dll\")] public static extern void SHChangeNotify(int eventId, uint flags, System.IntPtr item1, System.IntPtr item2);'; [OrchWin32.ShellNotify]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)"
      ],
      { windowsHide: true, timeout: 8000 },
      () => resolve()
    )
  })
}

let unsignedLauncherCleanup: Promise<void> | null = null

/** Снимает ассоциацию документов с Оркестратором, из-за которой проводник показывает его значок. */
export function forgetUnsignedExplorerLauncher(): Promise<void> {
  if (process.platform !== 'win32') return Promise.resolve()
  if (!unsignedLauncherCleanup) {
    unsignedLauncherCleanup = removeExplorerFileAssociation().catch(() => undefined)
  }
  return unsignedLauncherCleanup
}

/** При запуске только снимает старую пометку. Новую ассоциацию не записывает. */
export function registerExplorerContextMenu(): void {
  if (process.platform !== 'win32') return
  void forgetUnsignedExplorerLauncher()
}
