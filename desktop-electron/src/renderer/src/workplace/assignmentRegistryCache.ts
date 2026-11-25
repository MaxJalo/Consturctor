import type { AssignmentRegistryRow } from './assignmentRegistryTypes'

export type AssignmentRegistryCacheEntry = {
  rows: AssignmentRegistryRow[]
  fetchedAt: number
  complete?: boolean
  dateFrom?: string
  dateTo?: string
}

const memory = new Map<string, AssignmentRegistryCacheEntry>()
const poolByUser = new Map<string, AssignmentRegistryRow[]>()
const listeners = new Set<() => void>()

function emitRegistry(): void {
  for (const listener of [...listeners]) listener()
}

/** Плитка «Сегодня» и реестр подписаны на один снимок. */
export function subscribeRegistry(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function userKey(userId: string): string {
  return (userId || 'default').trim() || 'default'
}

export function registryCacheKey(userId: string, dateFrom: string, dateTo: string): string {
  return `${userKey(userId)}:${dateFrom.trim()}:${dateTo.trim()}`
}

export function readRegistryCache(key: string): AssignmentRegistryCacheEntry | null {
  return memory.get(key) ?? null
}

export function writeRegistryCache(
  key: string,
  rows: AssignmentRegistryRow[],
  meta?: { complete?: boolean; dateFrom?: string; dateTo?: string; notify?: boolean }
): void {
  memory.set(key, {
    rows,
    fetchedAt: Date.now(),
    complete: meta?.complete,
    dateFrom: meta?.dateFrom,
    dateTo: meta?.dateTo
  })
  if (meta?.notify !== false) emitRegistry()
}

function mergeRowsById(
  current: AssignmentRegistryRow[],
  batch: AssignmentRegistryRow[]
): AssignmentRegistryRow[] {
  if (!batch.length) return current
  const index = new Map(current.map((row, position) => [row.id, position]))
  const next = current.slice()
  for (const row of batch) {
    const at = index.get(row.id)
    if (at == null) {
      index.set(row.id, next.length)
      next.push(row)
      continue
    }
    const previous = next[at]
    next[at] = row.lines.length ? row : { ...row, lines: previous.lines }
  }
  return next
}

export function readRegistryPool(userId: string): AssignmentRegistryRow[] {
  return poolByUser.get(userKey(userId)) ?? []
}

export function mergeRegistryPool(userId: string, batch: AssignmentRegistryRow[]): AssignmentRegistryRow[] {
  const merged = mergeRowsById(readRegistryPool(userId), batch)
  poolByUser.set(userKey(userId), merged)
  return merged
}

export function clearRegistryPool(userId: string): void {
  poolByUser.delete(userKey(userId))
}
