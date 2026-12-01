import type { DocflowKindId } from './docflowDocumentCreate'
import { requestProtocolFocus } from './protocolFocus'
import { openWorkplaceTab } from './workplaceNav'
import type { JournalId } from '../tabs/grid/docflowJournals'

export type TaskDocumentKind = 'protocol' | DocflowKindId

type PendingDocument = {
  kind: DocflowKindId
  refKey: string
}

let pending: PendingDocument | null = null

export function requestDocumentOpen(doc: PendingDocument): void {
  const refKey = doc.refKey.trim()
  if (!refKey) {
    pending = null
    return
  }
  pending = { kind: doc.kind, refKey }
}

export function peekDocumentOpen(): PendingDocument | null {
  return pending
}

export function clearDocumentOpen(): void {
  pending = null
}

const GUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

export function isDocumentRef(value: string | undefined): boolean {
  return GUID_RE.test(String(value || '').trim())
}

/** Журнал документооборота, в котором лежит карточка этого вида. */
export function journalForDocument(kind: DocflowKindId): JournalId {
  if (kind === 'memo') return 'memos'
  if (kind === 'order' || kind === 'directive') return 'orders'
  if (kind === 'incentive') return 'incentives'
  if (kind === 'assignment') return 'assignments'
  if (kind === 'payment') return 'payments'
  if (kind === 'forwarding') return 'forwarding'
  if (kind.startsWith('service_')) return 'requests'
  return 'correspondence'
}

export function documentKindLabel(kind: TaskDocumentKind): string {
  if (kind === 'protocol') return 'Протокол'
  if (kind === 'incentive') return 'Депремирование'
  if (kind === 'memo') return 'Служебная записка'
  if (kind === 'order') return 'Приказ'
  if (kind === 'directive') return 'Распоряжение'
  if (kind === 'incoming') return 'Входящее'
  if (kind === 'outgoing') return 'Исходящее'
  if (kind === 'assignment') return 'Поручение'
  return 'Документ'
}

/**
 * Виды, у которых на вкладке «Документооборот» есть свой журнал или форма.
 * Остальные открываются общей карточкой прямо из задачи.
 */
const JOURNAL_KINDS = new Set<TaskDocumentKind>([
  'protocol',
  'memo',
  'incoming',
  'outgoing',
  'order',
  'directive',
  'incentive',
  'assignment',
  'payment',
  'forwarding',
  'service_1c',
  'service_it',
  'service_exploitation',
  'service_development',
  'service_nomenclature',
  'service_market',
  'service_pr',
  'service_aho'
])

export function documentHasJournal(kind: TaskDocumentKind | null): boolean {
  return kind != null && JOURNAL_KINDS.has(kind)
}

/** Вид документа по названию предмета задачи. */
export function taskDocumentKind(title: string): TaskDocumentKind | null {
  const text = title.toLowerCase().replace(/ё/g, 'е')
  // «согласно протокола» — ссылка на основание приказа, сам документ про депремирование.
  if (
    text.includes('депрем') ||
    text.includes('стимулир') ||
    text.includes('неисполнение поставленной задачи')
  ) {
    return 'incentive'
  }
  if (text.includes('протокол')) return 'protocol'
  if (text.includes('служебн')) return 'memo'
  if (text.includes('распоряж')) return 'directive'
  if (text.includes('приказ')) return 'order'
  if (text.includes('входящ')) return 'incoming'
  if (text.includes('исходящ')) return 'outgoing'
  if (text.includes('экспедитор')) return 'forwarding'
  if (text.includes('расход')) return 'payment'
  if (text.includes('поручен')) return 'assignment'
  if (!text.includes('заявк')) return null
  if (text.includes('номенклатур')) return 'service_nomenclature'
  if (text.includes('рынк')) return 'service_market'
  if (text.includes('реклам') || text.includes(' pr')) return 'service_pr'
  if (text.includes('эксплуатац')) return 'service_exploitation'
  if (text.includes('развит')) return 'service_development'
  if (text.includes('ахо')) return 'service_aho'
  if (text.includes(' it')) return 'service_it'
  if (text.includes('сопровожден') || text.includes('1с')) return 'service_1c'
  return null
}

export function documentLabelFromTask(documentTitle: string, taskName: string, title: string): string {
  const direct = documentTitle.trim()
  if (direct) return direct
  const quoted = (taskName || title).match(/[«"]([^»"]+)[»"]/)
  const inner = (quoted?.[1] || '').replace(/\s*\([^)]*\)\s*$/, '').trim()
  return inner
}

function protocolDate(title: string): string {
  const match = title.match(/(\d{2})\.(\d{2})\.(\d{4})/)
  return match ? `${match[3]}-${match[2]}-${match[1]}` : ''
}

function protocolNumber(title: string): string {
  return title
    .replace(/^протокол\s+/i, '')
    .split(/\s+от\s+/i)[0]
    .trim()
}

export function openTaskDocument(kind: TaskDocumentKind, refKey: string, title: string): void {
  const id = refKey.trim()
  if (!id) return
  if (kind === 'protocol') {
    requestProtocolFocus({ id, date: protocolDate(title), number: protocolNumber(title) })
  } else {
    requestDocumentOpen({ kind, refKey: id })
  }
  openWorkplaceTab('docflow')
}
