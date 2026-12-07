import { MOTIVATION_DOCUMENT_TYPES, MOTIVATION_MAX_MB } from './salaryMotivation'

export type SalarySourceStatus = 'processing' | 'ready' | 'needs_input'

/** Документ-источник компании помимо 1С: агенты KPI учитывают его, пока его не открепят. */
export type SalarySource = {
  id: number
  company: string
  file_name: string
  size_bytes: number
  status: SalarySourceStatus
  /** Что это за документ и какие данные в нём хранятся. */
  description: string
  described_by: '' | 'agent' | 'user'
  /** Что агент не понял в документе — вопрос человеку при needs_input. */
  question: string
  error: string
  activity: string
  author: string
  created_at: string
  finished_at: string
}

/** Выбранный в окне файл, который ещё не прикреплён: уйдёт на сервер по «Применить». */
export type PendingSource = {
  key: string
  name: string
  path: string
  size: number
  description: string
  error: string
}

export type PickedFile = { name: string; path: string; size: number }

export const SOURCE_DOCUMENT_TYPES = [...MOTIVATION_DOCUMENT_TYPES, '.csv']
export const SOURCE_DESCRIPTION_MAX = 6000

export function acceptsSource(name: string): boolean {
  const lower = name.toLowerCase()
  return SOURCE_DOCUMENT_TYPES.some((suffix) => lower.endsWith(suffix))
}

export function pendingKey(path: string): string {
  return `pending:${path.toLowerCase()}`
}

/** Добавить выбранные файлы к ещё не прикреплённым. Повтор пути не добавляется, неподходящие — в rejected. */
export function addPending(
  pending: PendingSource[],
  files: PickedFile[]
): { pending: PendingSource[]; rejected: string[] } {
  const next = [...pending]
  const rejected: string[] = []
  for (const file of files) {
    if (!acceptsSource(file.name)) {
      rejected.push(`«${file.name}»: принимаются ${SOURCE_DOCUMENT_TYPES.join(', ')}`)
      continue
    }
    if (file.size > MOTIVATION_MAX_MB * 1024 * 1024) {
      rejected.push(`«${file.name}» больше ${MOTIVATION_MAX_MB} МБ`)
      continue
    }
    if (!file.path) {
      rejected.push(`«${file.name}»: файл загружается только из приложения Оркестратора`)
      continue
    }
    const key = pendingKey(file.path)
    if (next.some((item) => item.key === key)) continue
    next.push({ key, name: file.name, path: file.path, size: file.size, description: '', error: '' })
  }
  return { pending: next, rejected }
}

export function sourceStatusLabel(source: SalarySource): string {
  if (source.status === 'processing') return 'Агент составляет описание…'
  if (source.status === 'needs_input') return 'Нужно описание'
  return source.described_by === 'user' ? 'Описание ваше' : 'Описание агента'
}

/** Пока агент описывает хоть один документ, список надо обновлять. */
export function sourcesBusy(sources: SalarySource[]): boolean {
  return sources.some((source) => source.status === 'processing')
}

export function formatSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} КБ`
  return `${bytes} Б`
}
