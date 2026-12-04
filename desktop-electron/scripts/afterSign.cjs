const fs = require('node:fs')
const path = require('node:path')

const electronRoot = path.resolve(__dirname, '..')
const repoRoot = path.resolve(electronRoot, '..')
const runtimeRoot = path.join(electronRoot, '.installer-runtime')

function removeIfExists(target) {
  fs.rmSync(target, { recursive: true, force: true })
}

function copyTree(from, to, filter) {
  if (!fs.existsSync(from)) {
    throw new Error(`Missing installer resource: ${from}`)
  }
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
// backend/.env платформы не выкидываем: без него инструменты не видят ключи.
function skipAgentPlatform(rel) {
  if (!skipCommon(rel)) return false
  if (rel === 'platform/data' || rel.startsWith('platform/data/')) return false
  return true
}

function parseEnv(text) {
  const rows = []
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim()
    if (!line || line.startsWith('#') || !line.includes('=')) continue
    const eq = line.indexOf('=')
    const key = line.slice(0, eq).trim()
    if (!key) continue
    rows.push({ key, line: raw })
  }
  return rows
}

function readEnvRows(file) {
  if (!fs.existsSync(file)) return []
  return parseEnv(fs.readFileSync(file, 'utf8'))
}

function envValue(rows, key) {
  const row = rows.find((item) => item.key === key)
  if (!row) return ''
  return row.line.slice(row.line.indexOf('=') + 1).trim().replace(/^(['"])(.*)\1$/, '$2')
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]', '::1'])
const LOOPBACK_DB = /@(127\.0\.0\.1|localhost|\[::1\])(?=[:/?'"]|$)/i

// На сервере сборки база — 127.0.0.1, а у пользователя там своего Postgres нет: адрес базы
// в установщике — хост сервера из BACKEND_URL установщика, порт остаётся прежним.
function serverHost(desktopEnv) {
  const url = envValue(readEnvRows(desktopEnv), 'BACKEND_URL')
  let host = ''
  try {
    host = url ? new URL(url).hostname : ''
  } catch {
    host = ''
  }
  return host && !LOOPBACK_HOSTS.has(host.toLowerCase()) ? host : ''
}

function clientDatabaseRows(rows, host) {
  return rows.map((row) => {
    if (!/DATABASE_URL$/.test(row.key) || !LOOPBACK_DB.test(row.line)) return row
    if (!host) {
      throw new Error(`${row.key} points at this machine; set a LAN BACKEND_URL in desktop/.env before building the installer`)
    }
    const eq = row.line.indexOf('=')
    return { key: row.key, line: row.line.slice(0, eq + 1) + row.line.slice(eq + 1).replace(LOOPBACK_DB, `@${host}`) }
  })
}

// В установщик попадает .env, не дерево backend/. Платформа агентов читает
// resources/backend/.env и свой backend/.env; API_PORT сервера Constructor ей не нужен.
function placeInstallerEnv(repoRoot, resources) {
  const backendEnv = path.join(repoRoot, 'backend', '.env')
  if (!fs.existsSync(backendEnv)) {
    throw new Error(`Missing installer env: ${backendEnv}`)
  }
  const desktopEnv = path.join(repoRoot, 'desktop', '.env')
  if (!fs.existsSync(desktopEnv)) {
    throw new Error(`Missing installer env: ${desktopEnv}`)
  }
  const rows = readEnvRows(backendEnv)
  const seen = new Set(rows.map((row) => row.key))
  for (const row of readEnvRows(path.join(repoRoot, '.env'))) {
    if (seen.has(row.key)) continue
    seen.add(row.key)
    rows.push(row)
  }
  const merged = clientDatabaseRows(rows, serverHost(desktopEnv))
  const backendDir = path.join(resources, 'backend')
  fs.mkdirSync(backendDir, { recursive: true })
  fs.writeFileSync(path.join(backendDir, '.env'), merged.map((row) => row.line).join('\n') + '\n', 'utf8')
  assertNoConstructorBackend(resources)

  const platformRows = merged.filter((row) => row.key !== 'API_HOST' && row.key !== 'API_PORT')
  if (!platformRows.some((row) => row.key === 'CONSTRUCTOR_DATABASE_URL')) {
    const database = merged.find((row) => row.key === 'DATABASE_URL')
    if (database) {
      const raw = database.line.slice(database.line.indexOf('=') + 1).trim()
      platformRows.push({ key: 'CONSTRUCTOR_DATABASE_URL', line: `CONSTRUCTOR_DATABASE_URL=${raw}` })
    }
  }
  const platformEnv = path.join(resources, 'agent-platform', 'backend', '.env')
  fs.mkdirSync(path.dirname(platformEnv), { recursive: true })
  fs.writeFileSync(platformEnv, platformRows.map((row) => row.line).join('\n') + '\n', 'utf8')
}

function assertNoConstructorBackend(resources) {
  const backendDir = path.join(resources, 'backend')
  if (!fs.existsSync(backendDir)) return
  const extra = fs.readdirSync(backendDir).filter((name) => name !== '.env')
  if (extra.length) {
    throw new Error(`Installer must not contain the Constructor backend, found: ${extra.join(', ')}`)
  }
}

async function afterSign(context) {
  const resources = path.join(context.appOutDir, 'resources')
  fs.mkdirSync(resources, { recursive: true })

  copyTree(path.join(electronRoot, 'pybridge'), path.join(resources, 'pybridge'), skipCommon)
  copyTree(path.join(repoRoot, 'desktop'), path.join(resources, 'desktop'), skipCommon)
  copyTree(path.join(repoRoot, 'tools'), path.join(resources, 'tools'), skipTools)
  copyTree(
    path.join(repoRoot, 'orchestrator', 'agent-platform'),
    path.join(resources, 'agent-platform'),
    skipAgentPlatform
  )
  copyTree(path.join(runtimeRoot, 'python'), path.join(resources, 'python'))
  copyTree(path.join(runtimeRoot, 'node'), path.join(resources, 'node'))

  const playwrightSource = path.join(runtimeRoot, 'ms-playwright')
  if (fs.existsSync(playwrightSource)) {
    copyTree(playwrightSource, path.join(resources, 'desktop', 'ms-playwright'))
  }

  placeInstallerEnv(repoRoot, resources)
  const runner = path.join(resources, 'agent-platform', 'backend', 'run_platform.py')
  if (!fs.existsSync(runner)) {
    throw new Error(`Missing agent platform runner: ${runner}`)
  }
  const sdk = path.join(
    resources,
    'agent-platform',
    'platform',
    'internal',
    'onec-chat',
    'node_modules',
    '@cursor',
    'sdk'
  )
  if (!fs.existsSync(sdk)) {
    throw new Error(`Missing agent platform @cursor/sdk: ${sdk}`)
  }

  console.log('installer runtime resources copied after signing')
}

module.exports = afterSign
module.exports.default = afterSign
module.exports.placeInstallerEnv = placeInstallerEnv
module.exports.assertNoConstructorBackend = assertNoConstructorBackend
module.exports.skipAgentPlatform = skipAgentPlatform
