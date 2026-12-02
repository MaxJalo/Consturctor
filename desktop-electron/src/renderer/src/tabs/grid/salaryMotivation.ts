import type { PositionMark } from './salaryKpi'

export type MotivationUploadStatus = 'processing' | 'current' | 'archived' | 'error' | 'cancelled'

export type MotivationKpi = {
  no: number
  name: string
  weight_pct: number
  formula: string
  source: string
}

export type MotivationPosition = {
  card_no: number
  code: string
  position: string
  department: string
  service: string
  group: string
  unit: string
  kpis: MotivationKpi[]
  analysis?: PositionMark | null
}

/** Одна загрузка положения о премировании. */
export type MotivationUpload = {
  id: number
  company: string
  file_name: string
  document_title: string
  calculation_rule: string
  status: MotivationUploadStatus
  error: string
  author: string
  /** Чем агент занят прямо сейчас; есть только у идущего разбора. */
  activity: string
  created_at: string
  published_at: string
  archived_at: string
  positions: number
  kpis: number
}

export type MotivationResponse = {
  company: string
  upload: MotivationUpload | null
  positions: MotivationPosition[]
  processing: MotivationUpload | null
  uploads: MotivationUpload[]
}

export type PositionFilter = {
  service: string
  group: string
  query: string
}

export const MOTIVATION_DOCUMENT_TYPES = ['.docx', '.pdf', '.xlsx', '.txt', '.md', '.png', '.jpg', '.jpeg']
export const MOTIVATION_MAX_MB = 30

function normalize(value: string): string {
  return value.trim().toLowerCase().replace(/ё/g, 'е')
}

function byName(left: string, right: string): number {
  return left.localeCompare(right, 'ru')
}

export function servicesOf(positions: MotivationPosition[]): string[] {
  return [...new Set(positions.map((position) => position.service).filter(Boolean))].sort(byName)
}

export function groupsOf(positions: MotivationPosition[], service: string): string[] {
  return [
    ...new Set(
      positions
        .filter((position) => !service || position.service === service)
        .map((position) => position.group)
        .filter(Boolean)
    )
  ].sort(byName)
}

export function filterPositions(positions: MotivationPosition[], filter: PositionFilter): MotivationPosition[] {
  const needle = normalize(filter.query)
  return positions.filter((position) => {
    if (filter.service && position.service !== filter.service) return false
    if (filter.group && position.group !== filter.group) return false
    if (!needle) return true
    const haystack = normalize(
      `${position.position} ${position.department} ${position.service} ${position.group} ${position.unit} ${position.kpis.map((kpi) => kpi.name).join(' ')}`
    )
    return haystack.includes(needle)
  })
}

export function placeLine(position: MotivationPosition): string {
  const parts = [position.service, position.group, position.unit].filter(Boolean)
  return parts.length ? parts.join(' · ') : position.department
}

/** Версии, которые можно открыть: текущая и архивные, новые сверху. */
export function motivationVersions(uploads: MotivationUpload[]): MotivationUpload[] {
  return uploads.filter((upload) => upload.status === 'current' || upload.status === 'archived')
}

/** Самая свежая загрузка не разобралась: список остался прежним, и человеку надо сказать почему. */
export function failedUpload(uploads: MotivationUpload[]): MotivationUpload | null {
  const latest = uploads[0]
  return latest && (latest.status === 'error' || latest.status === 'cancelled') ? latest : null
}

export function acceptsDocument(name: string): boolean {
  const lower = name.toLowerCase()
  return MOTIVATION_DOCUMENT_TYPES.some((suffix) => lower.endsWith(suffix))
}
