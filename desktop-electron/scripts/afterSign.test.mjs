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
const runtimeRoot = path.join(electronRoot, '.installer-runtime')

function inside(parent, child) {
  const rel = path.relative(parent, child)
  return rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))
}

// Копирование подменено: тест проверяет, откуда установщик берёт ресурсы, и ничего не копирует.
// Python и Node в .installer-runtime готовит build_installer.py перед сборкой, здесь их считаем готовыми.
async function plannedCopies() {
  const copies = []
  const original = { cpSync: fs.cpSync, rmSync: fs.rmSync, existsSync: fs.existsSync }
  fs.cpSync = (from, to) => copies.push({ from: path.resolve(from), to: path.resolve(to) })
  fs.rmSync = () => {}
  fs.existsSync = (target) => inside(runtimeRoot, path.resolve(String(target))) || original.existsSync(target)
  const appOutDir = fs.mkdtempSync(path.join(os.tmpdir(), 'orchestrator-aftersign-'))
  try {
    delete require.cache[require.resolve('./afterSign.cjs')]
    await require('./afterSign.cjs').default({ appOutDir })
    return copies
  } finally {
    Object.assign(fs, original)
    fs.rmSync(appOutDir, { recursive: true, force: true })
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
})
