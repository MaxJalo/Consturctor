/**
 * BP discovery agent runs in this Constructor window, the same way Orchestrator
 * runs its agents: local node + desktop/sdk-agent, with the user's Cursor key.
 * The backend only ships the workspace zip and receives stdout events.
 */
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { cursorEnvFromDesktop } from './agentSidecar'

type LiveSession = {
  id: string
  mode: 'session' | 'run'
  turnId: string
  cwd: string
  child: ChildProcessWithoutNullStreams | null
  generation: number
  closed: boolean
  sawTerminal: boolean
  stderr: string[]
  chain: Promise<void>
  posts: Promise<void>
}

let authToken = ''
let backendUrl = ''
let desktopRoot = ''
const live = new Map<string, LiveSession>()

export function setBpSdkContext(token: string, url: string, root: string): void {
  authToken = token.trim()
  if (url.trim()) backendUrl = url.trim().replace(/\/$/, '')
  if (root.trim()) desktopRoot = root.trim()
}

export function stopBpSdk(): void {
  authToken = ''
  for (const id of [...live.keys()]) closeSession(id)
}

export function handleBpSdk(command: Record<string, unknown>): void {
  const kind = String(command.type || '')
  const sessionId = safeId(command.sessionId)
  if (!sessionId) return
  if (kind === 'bp_sdk_cancel') {
    cancelSession(sessionId, String(command.turnId || ''))
    return
  }
  if (kind === 'bp_sdk_close') {
    closeSession(sessionId)
    return
  }
  let session = live.get(sessionId)
  if (!session && (kind === 'bp_sdk_open' || kind === 'bp_sdk_run')) {
    session = createSession(sessionId, kind === 'bp_sdk_run' ? 'run' : 'session', String(command.turnId || ''))
    live.set(sessionId, session)
  }
  const run = () => dispatch(kind, command, sessionId).catch((error: unknown) => fail(sessionId, command, error))
  if (!session) {
    void run()
    return
  }
  session.chain = session.chain.then(run)
}

function dispatch(kind: string, command: Record<string, unknown>, sessionId: string): Promise<void> {
  if (kind === 'bp_sdk_open') return openSession(command, sessionId)
  if (kind === 'bp_sdk_send') return sendTurn(command, sessionId)
  if (kind === 'bp_sdk_run') return runOnce(command, sessionId)
  return Promise.resolve()
}

async function openSession(command: Record<string, unknown>, sessionId: string): Promise<void> {
  const session = live.get(sessionId)
  if (!session || session.child) return
  try {
    await syncWorkspace(session.cwd)
    if (session.generation !== 0 || session.closed) {
      await post(sessionId, session, { type: 'session', status: 'error', answer: 'Остановлено пользователем' })
      return
    }
    session.child = spawnRunner()
    bindChild(session)
    writeLine(session, {
      type: 'session',
      model: String(command.model || ''),
      modelParams: modelParams(command.modelParams),
      cwd: session.cwd,
      readFiles: command.readFiles !== false
    })
  } catch (error) {
    live.delete(sessionId)
    await post(sessionId, session, { type: 'session', status: 'error', answer: messageOf(error) })
  }
}

async function sendTurn(command: Record<string, unknown>, sessionId: string): Promise<void> {
  const session = live.get(sessionId)
  const turnId = String(command.turnId || '')
  if (!session || !session.child) {
    await post(sessionId, session, {
      type: 'done',
      id: turnId,
      status: 'error',
      error: 'Сессия агента на этом компьютере не найдена',
      answer: ''
    })
    return
  }
  const generation = session.generation
  await syncWorkspace(session.cwd)
  if (session.closed || session.generation !== generation) return
  writeLine(session, {
    type: 'send',
    id: turnId,
    prompt: String(command.prompt || ''),
    images: localImages(session.cwd, command.images)
  })
}

async function runOnce(command: Record<string, unknown>, sessionId: string): Promise<void> {
  const turnId = String(command.turnId || '')
  const session = live.get(sessionId)
  if (!session || session.child) return
  session.turnId = turnId || session.turnId
  try {
    await syncWorkspace(session.cwd)
    if (session.generation !== 0 || session.closed) {
      await post(sessionId, session, { type: 'done', id: turnId, status: 'cancelled', answer: '' })
      return
    }
    session.child = spawnRunner()
    bindChild(session)
    writeLine(session, {
      type: 'run',
      id: turnId,
      prompt: String(command.prompt || ''),
      model: String(command.model || ''),
      modelParams: modelParams(command.modelParams),
      cwd: session.cwd,
      readFiles: command.readFiles !== false,
      images: localImages(session.cwd, command.images)
    })
  } catch (error) {
    live.delete(sessionId)
    await post(sessionId, session, {
      type: 'done',
      id: turnId,
      status: 'error',
      error: messageOf(error),
      answer: messageOf(error)
    })
  }
}

function createSession(id: string, mode: 'session' | 'run', turnId: string): LiveSession {
  return {
    id,
    mode,
    turnId,
    cwd: workspacePath(id),
    child: null,
    generation: 0,
    closed: false,
    sawTerminal: false,
    stderr: [],
    chain: Promise.resolve(),
    posts: Promise.resolve()
  }
}

function bindChild(session: LiveSession): void {
  const child = session.child
  if (!child) return
  child.stdout.setEncoding('utf-8')
  child.stderr.setEncoding('utf-8')
  child.stderr.on('data', (chunk: string) => {
    for (const line of String(chunk).split(/\r?\n/)) {
      if (line.trim()) session.stderr.push(line)
    }
    if (session.stderr.length > 200) session.stderr.splice(0, session.stderr.length - 200)
  })
  const lines = createInterface({ input: child.stdout })
  lines.on('line', (line) => {
    const text = line.trim()
    if (!text) return
    try {
      const event = JSON.parse(text) as Record<string, unknown>
      if (event.type === 'session' || event.type === 'done') session.sawTerminal = true
      void post(session.id, session, event)
    } catch {
      // Runner logs are not protocol lines.
    }
  })
  child.on('exit', (code) => {
    if (!session.sawTerminal) {
      session.sawTerminal = true
      const tail = session.stderr.slice(-15).join('\n').trim()
      const answer = tail || `Агент завершился (${code ?? '?'})`
      const event =
        session.mode === 'run'
          ? { type: 'done', id: session.turnId, status: 'error', error: answer, answer }
          : { type: 'session', status: 'error', answer }
      void post(session.id, session, event)
    }
    live.delete(session.id)
  })
  child.on('error', (error) => {
    if (session.sawTerminal) return
    session.sawTerminal = true
    const answer = messageOf(error)
    const event =
      session.mode === 'run'
        ? { type: 'done', id: session.turnId, status: 'error', error: answer, answer }
        : { type: 'session', status: 'error', answer }
    void post(session.id, session, event)
    live.delete(session.id)
  })
}

function cancelSession(sessionId: string, turnId: string): void {
  const session = live.get(sessionId)
  if (!session) return
  session.generation += 1
  if (!writeLine(session, { type: 'cancel', id: turnId }) && session.child) {
    session.child.kill()
  }
}

function closeSession(sessionId: string): void {
  const session = live.get(sessionId)
  if (!session) return
  session.closed = true
  session.generation += 1
  if (!writeLine(session, { type: 'close' })) session.child?.kill()
  setTimeout(() => {
    if (session.child && session.child.exitCode === null) session.child.kill()
  }, 8000)
}

function writeLine(session: LiveSession, payload: Record<string, unknown>): boolean {
  const stdin = session.child?.stdin
  if (!stdin || stdin.destroyed) return false
  stdin.write(`${JSON.stringify(payload)}\n`)
  return true
}

function spawnRunner(): ChildProcessWithoutNullStreams {
  const sdkRoot = join(desktopRoot, 'sdk-agent')
  const tsx = join(sdkRoot, 'node_modules', 'tsx', 'dist', 'cli.mjs')
  const runner = join(sdkRoot, 'src', 'bp_runner.ts')
  if (!existsSync(tsx) || !existsSync(runner)) {
    throw new Error('Зависимости Cursor SDK не установлены: выполните npm install в desktop/sdk-agent')
  }
  const cursorEnv = cursorEnvFromDesktop(desktopRoot)
  if (!cursorEnv.CURSOR_API_KEY?.trim()) {
    throw new Error('CURSOR_API_KEY не задан в Constructor')
  }
  return spawn(process.env.BP_NODE || 'node', [tsx, runner], {
    cwd: sdkRoot,
    env: { ...process.env, ...cursorEnv, NODE_NO_WARNINGS: '1' },
    windowsHide: true,
    stdio: ['pipe', 'pipe', 'pipe']
  })
}

async function syncWorkspace(dest: string): Promise<void> {
  if (!authToken || !backendUrl) throw new Error('Constructor не авторизован на сервере')
  const response = await fetch(`${backendUrl}/api/v1/bp/sdk/workspace`, {
    headers: { Authorization: `Bearer ${authToken}` }
  })
  if (!response.ok) throw new Error(`Не удалось скачать материалы (${response.status})`)
  const bytes = Buffer.from(await response.arrayBuffer())
  mkdirSync(dest, { recursive: true })
  for (const name of readdirSync(dest)) {
    rmSync(join(dest, name), { recursive: true, force: true })
  }
  // Пустой архив — в папке ещё нет файлов. Expand-Archive на нём падает.
  if (bytes.length <= 22) return
  const zipPath = join(tmpdir(), `bp-workspace-${randomUUID()}.zip`)
  writeFileSync(zipPath, bytes)
  try {
    await expandZip(zipPath, dest)
  } finally {
    rmSync(zipPath, { force: true })
  }
}

function expandZip(zipPath: string, dest: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(
      'powershell.exe',
      [
        '-NoProfile',
        '-NonInteractive',
        '-Command',
        'Expand-Archive -LiteralPath $env:BP_ZIP -DestinationPath $env:BP_DEST -Force'
      ],
      { windowsHide: true, env: { ...process.env, BP_ZIP: zipPath, BP_DEST: dest } }
    )
    let err = ''
    child.stderr?.setEncoding('utf-8')
    child.stderr?.on('data', (chunk: string) => {
      err += chunk
    })
    child.on('error', reject)
    child.on('exit', (code) => {
      if (code === 0) resolve()
      else reject(new Error(err.trim() || `Не удалось распаковать материалы (${code})`))
    })
  })
}

function post(
  sessionId: string,
  session: LiveSession | undefined,
  event: Record<string, unknown>
): Promise<void> {
  const send = async () => {
    if (!authToken || !backendUrl || !sessionId) return
    const response = await fetch(`${backendUrl}/api/v1/bp/sdk/events`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${authToken}`,
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({ sessionId, event })
    })
    if (!response.ok) {
      console.error(`bp sdk event ${String(event.type || '')} -> ${response.status}`)
    }
  }
  if (!session) return send()
  session.posts = session.posts.then(send).catch((error: unknown) => {
    console.error(`bp sdk event failed: ${messageOf(error)}`)
  })
  return session.posts
}

async function fail(sessionId: string, command: Record<string, unknown>, error: unknown): Promise<void> {
  const answer = messageOf(error)
  console.error(`bp sdk ${String(command.type || '')} ${sessionId}: ${answer}`)
  const session = live.get(sessionId)
  if (String(command.type || '') === 'bp_sdk_open') {
    await post(sessionId, session, { type: 'session', status: 'error', answer })
    return
  }
  await post(sessionId, session, {
    type: 'done',
    id: String(command.turnId || ''),
    status: 'error',
    error: answer,
    answer
  })
}

function localImages(cwd: string, images: unknown): Array<{ path: string }> {
  if (!Array.isArray(images)) return []
  const out: Array<{ path: string }> = []
  for (const item of images) {
    const rel = String(item || '').replace(/\\/g, '/')
    const parts = rel.split('/').filter((part) => part && part !== '.')
    if (!parts.length || parts.some((part) => part === '..')) continue
    out.push({ path: join(cwd, ...parts) })
  }
  return out
}

function modelParams(value: unknown): Array<{ id: string; value: string }> {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => {
      const row = item && typeof item === 'object' ? (item as Record<string, unknown>) : {}
      return { id: String(row.id || ''), value: String(row.value || '') }
    })
    .filter((item) => item.id)
}

function workspacePath(sessionId: string): string {
  const id = sessionId.replace(/[^a-zA-Z0-9]/g, '').slice(0, 32)
  return join(process.env.LOCALAPPDATA || tmpdir(), 'bpw', id || 'session')
}

function safeId(value: unknown): string {
  const text = String(value || '').trim()
  return /^[0-9a-fA-F-]{8,64}$/.test(text) ? text : ''
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error || 'Не удалось запустить агента')
}
