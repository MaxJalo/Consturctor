import type { SpecPillTone } from './specV04DemoData'

/** Зеркало backend/app/tools/onec/docflow_task_kinds.py. */
export type DocflowTaskKind =
  | 'execute'
  | 'check'
  | 'acquaint'
  | 'acquaint_result'
  | 'approve'
  | 'confirm'
  | 'consider'
  | 'question'
  | 'resolution'
  | 'postpone'
  | 'other'

export type DocflowActionId =
  | 'execute'
  | 'accept'
  | 'return'
  | 'acquaint'
  | 'approve'
  | 'approve_remarks'
  | 'decline'
  | 'confirm'
  | 'consider'
  | 'close_question'
  | 'process'
  | 'transfer'
  | 'refuse'
  | 'done'

export type DocflowActionSpec = {
  id: DocflowActionId
  label: string
  /** Подпись кнопки в строке таблицы. */
  shortLabel: string
  tone: 'primary' | 'outline' | 'danger'
  /** 1С не примет отрицательный результат без комментария. */
  needsComment?: boolean
  /** Возврат на доработку создаёт копию задачи с новым сроком. */
  needsDue?: boolean
}

const KINDS = new Set<string>([
  'execute',
  'check',
  'acquaint',
  'acquaint_result',
  'approve',
  'confirm',
  'consider',
  'question',
  'resolution',
  'postpone',
  'other'
])

export const DOCFLOW_KIND_LABEL: Record<DocflowTaskKind, string> = {
  execute: 'Исполнение',
  check: 'Проверка исполнения',
  acquaint: 'Ознакомление',
  acquaint_result: 'Ознакомление с результатом',
  approve: 'Согласование',
  confirm: 'Утверждение',
  consider: 'Рассмотрение',
  question: 'Вопрос',
  resolution: 'Резолюция',
  postpone: 'Перенос срока',
  other: 'Задача'
}

export const DOCFLOW_KIND_TONE: Record<DocflowTaskKind, SpecPillTone> = {
  execute: 'blue',
  check: 'orange',
  acquaint: 'gray',
  acquaint_result: 'gray',
  approve: 'purple',
  confirm: 'purple',
  consider: 'yellow',
  question: 'yellow',
  resolution: 'green',
  postpone: 'orange',
  other: 'gray'
}

const KIND_ACTIONS: Record<DocflowTaskKind, DocflowActionSpec[]> = {
  execute: [{ id: 'execute', label: 'Исполнено', shortLabel: 'Исполнено', tone: 'primary' }],
  check: [
    { id: 'accept', label: 'Принять исполнение', shortLabel: 'Принять', tone: 'primary' },
    {
      id: 'return',
      label: 'Вернуть на доработку',
      shortLabel: 'Вернуть',
      tone: 'danger',
      needsComment: true,
      needsDue: true
    }
  ],
  acquaint: [{ id: 'acquaint', label: 'Ознакомлен', shortLabel: 'Ознакомлен', tone: 'primary' }],
  acquaint_result: [{ id: 'acquaint', label: 'Ознакомлен', shortLabel: 'Ознакомлен', tone: 'primary' }],
  approve: [
    { id: 'approve', label: 'Согласовать', shortLabel: 'Согласовать', tone: 'primary' },
    {
      id: 'approve_remarks',
      label: 'Согласовать с замечаниями',
      shortLabel: 'С замечаниями',
      tone: 'outline',
      needsComment: true
    },
    { id: 'decline', label: 'Не согласовать', shortLabel: 'Не согласовать', tone: 'danger', needsComment: true }
  ],
  confirm: [
    { id: 'confirm', label: 'Утвердить', shortLabel: 'Утвердить', tone: 'primary' },
    { id: 'decline', label: 'Не утверждать', shortLabel: 'Не утверждать', tone: 'danger', needsComment: true }
  ],
  consider: [{ id: 'consider', label: 'Рассмотрено', shortLabel: 'Рассмотрено', tone: 'primary' }],
  question: [{ id: 'close_question', label: 'Закрыть вопрос', shortLabel: 'Закрыть вопрос', tone: 'primary' }],
  resolution: [{ id: 'process', label: 'Резолюция обработана', shortLabel: 'Обработано', tone: 'primary' }],
  postpone: [
    { id: 'transfer', label: 'Перенести срок', shortLabel: 'Перенести срок', tone: 'primary', needsDue: true },
    {
      id: 'refuse',
      label: 'Отказать в переносе',
      shortLabel: 'Отказать',
      tone: 'danger',
      needsComment: true
    }
  ],
  other: [{ id: 'done', label: 'Выполнено', shortLabel: 'Выполнено', tone: 'primary' }]
}

function normalize(text: string | undefined): string {
  return String(text || '')
    .toLowerCase()
    .replace(/ё/g, 'е')
    .replace(/\s+/g, ' ')
    .trim()
}

/** Запрос переноса срока. Шаг часто «Рассмотреть вопрос», а в заголовке — текст просьбы. */
export function isDeadlineTransfer(step?: string, name?: string, title?: string): boolean {
  const text = normalize(`${step || ''} ${name || ''} ${title || ''}`)
  if (text.includes('ознаком')) return false
  if (text.includes('перенос срока') && text.includes('соглас')) return true
  const stepText = normalize(step)
  const body = normalize(`${name || ''} ${title || ''}`)
  const asks = body.includes('прошу перенести срок') || body.includes('перенести срок исполнения')
  const review = stepText.includes('вопрос') || stepText.includes('рассмотр')
  return asks && review
}

/** Тип по шагу процесса (businessProcessStep); имя и заголовок — запасные признаки. */
export function docflowTaskKind(
  step?: string,
  name?: string,
  serverKind?: string,
  title?: string
): DocflowTaskKind {
  if (isDeadlineTransfer(step, name, title)) return 'postpone'
  const fromServer = String(serverKind || '').trim()
  if (KINDS.has(fromServer) && fromServer !== 'other') return fromServer as DocflowTaskKind
  for (const raw of [step, name]) {
    const text = normalize(raw)
    if (!text) continue
    if (text.startsWith('ознакомиться с результатом') || text.startsWith('ознакомиться:')) return 'acquaint_result'
    if (text.includes('ознаком')) return 'acquaint'
    if (text.includes('проверить') || text.includes('контрол')) return 'check'
    if (text.includes('согласова')) return 'approve'
    if (text.includes('утверд') || text.includes('подписа')) return 'confirm'
    if (text.includes('резолюц')) return 'resolution'
    if (text.includes('вопрос')) return 'question'
    if (text.includes('рассмотр')) return 'consider'
    if (text.includes('исполн')) return 'execute'
  }
  return 'other'
}

/** Разделы списка задач: сначала то, что делает сам, ознакомление — в конце. */
export const DOCFLOW_GROUP_ORDER = [
  'execute',
  'approve',
  'confirm',
  'check',
  'postpone',
  'consider',
  'resolution',
  'question',
  'other',
  'acquaint'
] as const

export type DocflowGroupKey = (typeof DOCFLOW_GROUP_ORDER)[number]

/** Задачи без вида (платформа, TurboProject) попадают в «Прочие». */
export function docflowGroupKey(kind: DocflowTaskKind | null | undefined): DocflowGroupKey {
  if (!kind) return 'other'
  return kind === 'acquaint_result' ? 'acquaint' : kind
}

export function docflowGroupLabel(key: DocflowGroupKey): string {
  return key === 'other' ? 'Прочие задачи' : DOCFLOW_KIND_LABEL[key]
}

export function docflowKindActions(kind: DocflowTaskKind): DocflowActionSpec[] {
  return KIND_ACTIONS[kind] ?? KIND_ACTIONS.other
}

export function docflowPrimaryAction(kind: DocflowTaskKind): DocflowActionSpec {
  return docflowKindActions(kind)[0]
}
