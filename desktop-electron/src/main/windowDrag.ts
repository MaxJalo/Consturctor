import { app, screen, type BrowserWindow } from 'electron'
import type { ChildProcessWithoutNullStreams } from 'node:child_process'
import { spawnHidden } from './spawnHidden'

// While a desktop capture is running, MouseEvent.screenX in that renderer (and a
// non-focusable plaque) stops tracking the cursor, so a drag that trusts those
// coordinates never moves. Follow screen.getCursorScreenPoint() from the main
// process instead, and watch the left button from the OS so the drag still ends
// when the pointer leaves the window.

const VK_LBUTTON = 1
const DRAG_MS = 16

type Drag = {
  id: number
  win: BrowserWindow
  dx: number
  dy: number
  originX: number
  originY: number
  moved: boolean
  timer: NodeJS.Timeout
  onEnd?: () => void
}

let drag: Drag | null = null
let dragSeq = 0
let lastEnded: { id: number; win: BrowserWindow; moved: boolean } | null = null

let mouseProc: ChildProcessWithoutNullStreams | null = null
let mouseReady = false
let mouseStopped = false
let goSent = false
let pendingGo: number | null = null
let mouseBuffer = ''

const MOUSE_SCRIPT = `
$ProgressPreference = 'SilentlyContinue'
Add-Type -Namespace ConOrch -Name DragMouse -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern short GetAsyncKeyState(int vKey);
'@
$stdout = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput())
$stdout.AutoFlush = $true
$stdout.WriteLine('ready')
while ($true) {
  $cmd = [Console]::In.ReadLine()
  if ([string]::IsNullOrEmpty($cmd)) { break }
  if ($cmd -eq 'quit') { break }
  if (-not $cmd.StartsWith('go ')) { continue }
  $id = $cmd.Substring(3).Trim()
  while (([ConOrch.DragMouse]::GetAsyncKeyState(${VK_LBUTTON}) -band 0x8000) -ne 0) {
    Start-Sleep -Milliseconds 8
  }
  $stdout.WriteLine("up $id")
}
`.trim()

function encodeCommand(script: string): string {
  return Buffer.from(script, 'utf16le').toString('base64')
}

function flushGo(): void {
  if (!mouseReady || goSent || pendingGo === null || !mouseProc?.stdin.writable) return
  const id = pendingGo
  pendingGo = null
  goSent = true
  mouseProc.stdin.write(`go ${id}\n`)
}

function onMouseLine(line: string): void {
  const text = line.trim()
  if (!text) return
  if (text === 'ready') {
    mouseReady = true
    flushGo()
    return
  }
  if (!text.startsWith('up ')) return
  goSent = false
  const id = Number(text.slice(3))
  flushGo()
  if (drag && drag.id === id) endWindowDrag(drag.win)
}

function ensureMouseWatch(): void {
  if (process.platform !== 'win32' || mouseProc || mouseStopped) return
  const proc = spawnHidden('powershell.exe', ['-NoProfile', '-NonInteractive', '-EncodedCommand', encodeCommand(MOUSE_SCRIPT)], {
    stdio: ['pipe', 'pipe', 'ignore']
  }) as ChildProcessWithoutNullStreams
  mouseProc = proc
  mouseBuffer = ''
  proc.stdout.setEncoding('utf8')
  proc.stdout.on('data', (chunk: string) => {
    mouseBuffer += chunk
    const lines = mouseBuffer.split(/\r?\n/)
    mouseBuffer = lines.pop() || ''
    for (const line of lines) onMouseLine(line)
  })
  const drop = (): void => {
    if (mouseProc !== proc) return
    mouseProc = null
    mouseReady = false
    goSent = false
  }
  proc.on('exit', drop)
  proc.on('error', drop)
}

function armMouseWatch(id: number): void {
  if (process.platform !== 'win32' || mouseStopped) return
  pendingGo = id
  ensureMouseWatch()
  flushGo()
}

export function prewarmWindowDrag(): void {
  ensureMouseWatch()
}

export function isWindowDragging(win: BrowserWindow): boolean {
  return Boolean(drag && drag.win === win)
}

export function beginWindowDrag(win: BrowserWindow, apply: (x: number, y: number) => void, onEnd?: () => void): number {
  if (drag) endWindowDrag(drag.win)
  const cursor = screen.getCursorScreenPoint()
  const bounds = win.getBounds()
  const id = ++dragSeq
  lastEnded = null
  const state: Drag = {
    id,
    win,
    dx: cursor.x - bounds.x,
    dy: cursor.y - bounds.y,
    originX: bounds.x,
    originY: bounds.y,
    moved: false,
    timer: setInterval(() => stepDrag(state, apply), DRAG_MS),
    onEnd
  }
  drag = state
  armMouseWatch(id)
  return id
}

function stepDrag(state: Drag, apply: (x: number, y: number) => void): void {
  if (drag !== state) return
  if (state.win.isDestroyed()) {
    endWindowDrag(state.win)
    return
  }
  const cursor = screen.getCursorScreenPoint()
  const x = Math.round(cursor.x - state.dx)
  const y = Math.round(cursor.y - state.dy)
  const distance = Math.abs(x - state.originX) + Math.abs(y - state.originY)
  if (distance > 4) state.moved = true
  if (distance === 0) return
  apply(x, y)
}

export function endWindowDrag(win: BrowserWindow, id?: number): { moved: boolean } {
  if (!drag || drag.win !== win || (id !== undefined && drag.id !== id)) {
    if (lastEnded && lastEnded.win === win && (id === undefined || lastEnded.id === id)) return { moved: lastEnded.moved }
    return { moved: false }
  }
  clearInterval(drag.timer)
  const ended = drag
  drag = null
  lastEnded = { id: ended.id, win, moved: ended.moved }
  ended.onEnd?.()
  return { moved: ended.moved }
}

app.on('will-quit', () => {
  mouseStopped = true
  if (drag) {
    clearInterval(drag.timer)
    drag = null
  }
  const proc = mouseProc
  mouseProc = null
  if (!proc) return
  try {
    proc.stdin.write('quit\n')
  } catch {
    /* already closed */
  }
  proc.kill()
})
