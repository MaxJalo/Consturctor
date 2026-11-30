const fs = require('node:fs')
const path = require('node:path')

const electronRoot = path.resolve(__dirname, '..')
const repoRoot = path.resolve(electronRoot, '..')
const runtimeRoot = path.join(electronRoot, '.installer-runtime')

function removeIfExists(target) {
  fs.rmSync(target, { recursive: true, force: true })
}

function requireResource(target) {
  if (!fs.existsSync(target)) {
    throw new Error(`Missing installer resource: ${target}`)
  }
}

function copyTree(from, to, filter) {
  const resolved = path.resolve(from)
  if (resolved === path.join(repoRoot, 'backend')) {
    throw new Error(`Constructor backend must not be packed: ${from}`)
  }
  requireResource(from)
  removeIfExists(to)
  fs.cpSync(from, to, {
    recursive: true,
    dereference: true,
    filter: (src) => {
      const rel = path.relative(from, src).replace(/\\/g, '/')
      return filter ? filter(rel, src) : true
    }
  })
}

function skipCommon(rel) {
  if (!rel) return true
  const parts = rel.split('/')
  const top = parts[0]
  if (parts.includes('__pycache__')) return false
  if (parts.includes('tests')) return false
  if (parts.includes('.pytest_cache')) return false
  if (parts.includes('.mypy_cache')) return false
  if (parts.includes('.ruff_cache')) return false
  // Собранные dist/release отсекаются только на верхнем уровне: в node_modules/<пакет>/dist лежит
  // сам код пакетов (@cursor/sdk). .env остаётся: его нет в git, агентам он нужен.
  if (['build', 'dist', 'release', 'installer', '.venv', 'venv'].includes(top)) return false
  if (rel.endsWith('.pyc')) return false
  if (rel.endsWith('.pyo')) return false
  if (rel.endsWith('.spec')) return false
  return true
}

function skipTools(rel) {
  if (!skipCommon(rel)) return false
  return !rel.split('/').includes('node_modules')
}

// node_modules конфигураций нужны раннеру Cursor SDK; сессии и рабочие папки живут в %LOCALAPPDATA%.
// backend/.env платформы агентов входит в поставку. Бэкенд Конструктора сюда не копируется.
function skipAgentPlatform(rel) {
  if (!skipCommon(rel)) return false
  if (rel === 'platform/data' || rel.startsWith('platform/data/')) return false
  return true
}

// tools и agent-platform необязательны: без них поставка собирается без веб-поиска и платформы агентов.
function copyOptionalTree(from, to, filter) {
  if (!fs.existsSync(from)) {
    console.warn(`installer resource not in repository, skipped: ${path.relative(repoRoot, from)}`)
    return
  }
  copyTree(from, to, filter)
}

exports.default = async function afterSign(context) {
  const resources = path.join(context.appOutDir, 'resources')
  const runtime = context.runtimeRoot ? path.resolve(context.runtimeRoot) : runtimeRoot
  fs.mkdirSync(resources, { recursive: true })

  copyTree(path.join(electronRoot, 'pybridge'), path.join(resources, 'pybridge'), skipCommon)
  copyTree(path.join(repoRoot, 'desktop'), path.join(resources, 'desktop'), skipCommon)
  copyOptionalTree(path.join(repoRoot, 'tools'), path.join(resources, 'tools'), skipTools)
  copyOptionalTree(path.join(repoRoot, 'agent-platform'), path.join(resources, 'agent-platform'), skipAgentPlatform)
  // Каталога мало: пустые python/ и node/ тоже нельзя класть в поставку.
  // Оба файла готовит build_installer.py до запуска electron-builder.
  const pythonDir = path.join(runtime, 'python')
  const nodeDir = path.join(runtime, 'node')
  requireResource(path.join(pythonDir, 'python.exe'))
  requireResource(path.join(nodeDir, 'node.exe'))
  copyTree(pythonDir, path.join(resources, 'python'))
  copyTree(nodeDir, path.join(resources, 'node'))

  const playwrightSource = path.join(runtime, 'ms-playwright')
  if (fs.existsSync(playwrightSource)) {
    copyTree(playwrightSource, path.join(resources, 'desktop', 'ms-playwright'))
  }

  console.log('installer runtime resources copied after signing')
}

exports.shouldPackResource = skipCommon
exports.shouldPackAgentPlatform = skipAgentPlatform
