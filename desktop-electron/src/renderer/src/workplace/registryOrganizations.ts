import { mapAssignmentFromApi } from './assignmentRegistryMappers'
import type { AssignmentRegistryRow } from './assignmentRegistryTypes'

export type RegistryOrgId = 'npo' | 'itc' | 'avion' | 'other'

export type FileRegistryOrgId = Exclude<RegistryOrgId, 'npo'>

export const REGISTRY_ORG_OPTIONS: { id: RegistryOrgId; label: string; title: string }[] = [
  { id: 'npo', label: 'НПО', title: 'Журнал АСТ00 из 1С' },
  { id: 'itc', label: 'ИТЦ', title: 'Серия ИЦЦБ из файла реестра' },
  { id: 'avion', label: 'Авион', title: 'Серия АВЦБ из файла реестра' },
  { id: 'other', label: 'Другие', title: 'Авион ГК и остальные серии файла реестра' }
]

export function isRegistryOrgId(value: string): value is RegistryOrgId {
  return value === 'npo' || value === 'itc' || value === 'avion' || value === 'other'
}

export function registryOrgOfSource(source: string): FileRegistryOrgId {
  if (source === 'itc') return 'itc'
  if (source === 'avion') return 'avion'
  return 'other'
}

export function emptyFileRegistryBuckets(): Record<FileRegistryOrgId, AssignmentRegistryRow[]> {
  return { itc: [], avion: [], other: [] }
}

export function groupPsdAssignments(
  items: Record<string, unknown>[]
): Record<FileRegistryOrgId, AssignmentRegistryRow[]> {
  const buckets = emptyFileRegistryBuckets()
  for (const item of items) {
    const row = mapAssignmentFromApi(item)
    buckets[registryOrgOfSource(String(item.source || ''))].push(row)
  }
  return buckets
}
