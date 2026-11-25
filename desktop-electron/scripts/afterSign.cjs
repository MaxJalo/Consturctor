const fs = require('node:fs')
const path = require('node:path')

const electronRoot = path.resolve(__dirname, '..')
const repoRoot = path.resolve(electronRoot, '..', '..')
const runtimeRoot = path.join(electronRoot, '.installer-runtime')

function resolveRepoResource(name) {
  const local = path.join(repoRoot, name)
  if (fs.existsSync(local)) return local
  const parent = path.resolve(repoRoot, '..', name)
  if (fs.existsSync(parent)) return parent
  return local
}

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
function skipAgentPlatform(rel) {
  if (!skipCommon(rel)) return false
  if (rel === 'platform/data' || rel.startsWith('platform/data/')) return false
  return rel !== 'backend/.env'
}

function skipBackend(rel) {
  if (!rel) return true
  if (!skipCommon(rel)) return false
  const norm = rel.replace(/\\/g, '/')
  if (norm === 'logs' || norm.startsWith('logs/')) return false
  if (norm === 'storage' || norm.startsWith('storage/')) return false
  if (norm === '.pytest_cache' || norm.startsWith('.pytest_cache/')) return false
  if (norm === '.env.my' || norm.endsWith('/.env.my')) return false
  const name = norm.split('/').pop() || ''
  if (name.startsWith('tmp_') || name.startsWith('_tmp')) return false
  if (name === '.env' || name === '.env.local' || name === '.env.my') return false
  return true
}

exports.default = async function afterSign(context) {
  const resources = path.join(context.appOutDir, 'resources')
  fs.mkdirSync(resources, { recursive: true })

  copyTree(resolveRepoResource('backend'), path.join(resources, 'backend'), skipBackend)
  copyTree(path.join(electronRoot, 'pybridge'), path.join(resources, 'pybridge'), skipCommon)
  copyTree(resolveRepoResource('desktop'), path.join(resources, 'desktop'), skipCommon)
  copyTree(resolveRepoResource('tools'), path.join(resources, 'tools'), skipTools)
  copyTree(path.join(electronRoot, '..', 'agent-platform'), path.join(resources, 'agent-platform'), skipAgentPlatform)
  copyTree(path.join(runtimeRoot, 'python'), path.join(resources, 'python'))
  copyTree(path.join(runtimeRoot, 'node'), path.join(resources, 'node'))

  const playwrightSource = path.join(runtimeRoot, 'ms-playwright')
  if (fs.existsSync(playwrightSource)) {
    copyTree(playwrightSource, path.join(resources, 'desktop', 'ms-playwright'))
  }

  console.log('installer runtime resources copied after signing')
}
