import { join } from 'node:path'

/** Каталог выпусков Оркестратора. Папка версии содержит Orchestrator-Setup.exe. */
export const DEFAULT_UPDATE_SHARE =
  '\\\\192.168.1.198\\Files\\Электронный АРХИВ\\Мангасарян\\Update'

export interface ShareCatalog {
  version: string
  installer: string
  sha256: string
}

export function updateShareRoot(envValue = ''): string {
  return (envValue || DEFAULT_UPDATE_SHARE).trim()
}

export function resolveShareFile(root: string, relative: string): string | null {
  const parts = relative.replace(/\\/g, '/').split('/').filter(Boolean)
  if (!parts.length || parts.some((part) => part === '.' || part === '..')) return null
  return join(root, ...parts)
}

export function parseShareCatalog(raw: string): ShareCatalog | null {
  let data: { version?: unknown; installer?: unknown; sha256?: unknown }
  try {
    data = JSON.parse(raw) as { version?: unknown; installer?: unknown; sha256?: unknown }
  } catch {
    return null
  }
  if (!data || typeof data !== 'object') return null
  const version = String(data.version || '').trim()
  const installer = String(data.installer || '').trim()
  const sha256 = String(data.sha256 || '').trim().toLowerCase()
  if (!version || !installer || !/^[0-9a-f]{64}$/.test(sha256)) return null
  return { version, installer, sha256 }
}
