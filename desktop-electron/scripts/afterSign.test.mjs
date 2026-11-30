import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const electronRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const repoRoot = path.resolve(electronRoot, '..')

function inside(parent, child) {
  const rel = path.relative(parent, child)
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))
}

// Копирование подменено: тест проверяет, откуда установщик берёт ресурсы, и ничего не копирует.
// existsSync настоящий: без python.exe и node.exe хук обязан остановиться.
async function runHook(runtime) {
  const copies = []
  const original = { cpSync: fs.cpSync, rmSync: fs.rmSync }
  fs.cpSync = (from, to) => copies.push({ from: path.resolve(from), to: path.resolve(to) })
  fs.rmSync = () => {}
  const appOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'orchestrator-aftersign-'))
  try {
    delete require.cache[require.resolve('./afterSign.cjs')]
    await require('./afterSign.cjs').default({ appOutDir, runtimeRoot: runtime })
    return copies
  } finally {
    Object.assign(fs, original)
    fs.rmSync(appOutDir, { recursive: true, force: true })
  }
}

function writeRuntimeFile(runtime, parts) {
  const target = path.join(runtime, ...parts)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, '')
}

async function plannedCopies() {
  const runtime = fs.mkdtempSync(path.join(electronRoot, '.aftersign-fixture-'))
  try {
    writeRuntimeFile(runtime, ['python', 'python.exe'])
    writeRuntimeFile(runtime, ['node', 'node.exe'])
    return await runHook(runtime)
  } finally {
    fs.rmSync(runtime, { recursive: true, force: true })
  }
}

test('installer takes every resource from this repository', async () => {
  const copies = await plannedCopies()
  const outside = copies.filter(({ from }) => !inside(repoRoot, from))
  assert.deepEqual(outside, [], `ресурсы вне репозитория ${repoRoot}`)
})

test('installer ships the desktop part with the agent list client', async () => {
  const copies = await plannedCopies()
  const desktop = copies.find(({ to }) => to.endsWith(path.join('resources', 'desktop')))
  assert.ok(desktop, 'desktop не копируется в resources')
  assert.equal(desktop.from, path.join(repoRoot, 'desktop'))
  assert.ok(fs.existsSync(path.join(desktop.from, 'app', 'agent_list.py')))
})

test('installer does not ship the Constructor backend', async () => {
  const copies = await plannedCopies()
  const backend = copies.filter(({ to }) => to.endsWith(path.join('resources', 'backend')))
  assert.deepEqual(backend, [], 'бэкенд Конструктора не входит в Оркестратор')
  const hook = require('./afterSign.cjs')
  assert.equal(hook.shouldPackResource('dist/Orchestrator-Setup.exe'), false)
  assert.equal(hook.shouldPackResource('release/win-unpacked'), false)
  assert.equal(hook.shouldPackResource('.env'), true)
  assert.equal(hook.shouldPackResource('sdk-agent/node_modules/@cursor/sdk/dist/esm/index.js'), true)
  assert.equal(hook.shouldPackAgentPlatform('backend/.env'), true)
  assert.equal(hook.shouldPackAgentPlatform('backend/run_platform.py'), true)
  assert.equal(
    hook.shouldPackAgentPlatform('platform/configs/02-plan-instruction/node_modules/@cursor/sdk/dist/esm/index.js'),
    true,
  )
  assert.equal(hook.shouldPackAgentPlatform('platform/data/session'), false)
})

test('installer ships python and node only when both runtimes are prepared', async () => {
  const copies = await plannedCopies()
  const python = copies.find(({ to }) => to.endsWith(path.join('resources', 'python')))
  const node = copies.find(({ to }) => to.endsWith(path.join('resources', 'node')))
  assert.ok(python, 'python не копируется в resources')
  assert.ok(node, 'node не копируется в resources')
  assert.equal(path.basename(python.from), 'python')
  assert.equal(path.basename(node.from), 'node')
  assert.ok(inside(repoRoot, python.from))
  assert.ok(inside(repoRoot, node.from))
})

test('installer stops when python or node was not prepared', async () => {
  const runtime = fs.mkdtempSync(path.join(electronRoot, '.aftersign-fixture-'))
  try {
    await assert.rejects(() => runHook(runtime), /Missing installer resource:.*python\.exe/)
    writeRuntimeFile(runtime, ['python', 'python.exe'])
    await assert.rejects(() => runHook(runtime), /Missing installer resource:.*node\.exe/)
    writeRuntimeFile(runtime, ['node', 'node.exe'])
    const copies = await runHook(runtime)
    assert.ok(copies.some(({ to }) => to.endsWith(path.join('resources', 'python'))))
    assert.ok(copies.some(({ to }) => to.endsWith(path.join('resources', 'node'))))
  } finally {
    fs.rmSync(runtime, { recursive: true, force: true })
  }
})
