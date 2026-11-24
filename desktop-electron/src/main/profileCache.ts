import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { app } from 'electron'

export interface ProfileCache {
  userId: string
  fio: string
  department: string
  position: string
  cachedAt: string
}

export function profileCacheFile(): string {
  return join(app.getPath('userData'), 'profile-cache.json')
}

export function readProfileCache(): ProfileCache | null {
  const file = profileCacheFile()
  if (!existsSync(file)) return null
  try {
    const raw = JSON.parse(readFileSync(file, 'utf8')) as Partial<ProfileCache>
    const userId = String(raw.userId || '').trim()
    const fio = String(raw.fio || '').trim()
    const position = String(raw.position || '').trim()
    if (!userId || !fio || !position) return null
    return {
      userId,
      fio,
      department: String(raw.department || '').trim(),
      position,
      cachedAt: String(raw.cachedAt || '')
    }
  } catch {
    return null
  }
}

export function writeProfileCache(input: {
  userId: string
  fio: string
  department?: string
  position: string
}): ProfileCache {
  const profile: ProfileCache = {
    userId: input.userId.trim(),
    fio: input.fio.trim(),
    department: (input.department || '').trim(),
    position: input.position.trim(),
    cachedAt: new Date().toISOString()
  }
  if (!profile.userId || !profile.fio || !profile.position) {
    throw new Error('Нет должности для кэша')
  }
  const file = profileCacheFile()
  mkdirSync(dirname(file), { recursive: true })
  const tmp = `${file}.tmp`
  writeFileSync(tmp, JSON.stringify(profile, null, 2), 'utf8')
  renameSync(tmp, file)
  return profile
}
