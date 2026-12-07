import { useEffect, useState } from 'react'
import { FileText, Paperclip } from 'lucide-react'
import type { UserProfile } from '../../api/types'
import { ATTACHED_FILES, PROTOCOL_FILES } from '../../workplace/docflowAttachments'
import {
  documentHasJournal,
  documentKindLabel,
  documentLabelFromTask,
  isDocumentRef,
  openTaskDocument,
  taskDocumentKind,
  type TaskDocumentKind
} from '../../workplace/documentOpen'
import { loadJournalDocumentText } from '../../workplace/fetchDocflowCorrespondence'
import { loadIncentiveOrderCard, type IncentiveOrderRow } from '../../workplace/fetchDocflowIncentiveOrders'
import { loadMemoCard } from '../../workplace/fetchDocflowMemos'
import {
  findProtocolByNumber,
  loadProtocolCard,
  protocolNumberFromTitle,
  type ProtocolFile,
  type ProtocolRef
} from '../../workplace/fetchDocflowProtocols'
import type { SpecTaskRow } from '../../workplace/specV04DemoData'
import { DocflowAttachments, DocflowFileOpenButton } from './DocflowAttachments'
import { TaskDocumentPreviewModal } from './TaskDocumentPreviewModal'
import './docflowGrid.css'

function attachmentEntity(kind: TaskDocumentKind): string | null {
  if (kind === 'memo') return ATTACHED_FILES.memo
  if (kind === 'order') return ATTACHED_FILES.order
  if (kind === 'directive') return ATTACHED_FILES.directive
  if (kind === 'incoming') return ATTACHED_FILES.incoming
  if (kind === 'outgoing') return ATTACHED_FILES.outgoing
  if (kind === 'payment') return ATTACHED_FILES.payment
  if (kind === 'forwarding') return ATTACHED_FILES.forwarding
  return null
}

function protocolDay(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!match || match[1] === '0001') return ''
  return `${match[3]}.${match[2]}.${match[1]}`
}

function ProtocolFiles({ files }: { files: ProtocolFile[] }): React.JSX.Element {
  const listed = files.filter((file) => file.id)
  return (
    <section className="docflow-card-block">
      <h4>
        <Paperclip size={14} aria-hidden /> Присоединенные файлы
        {listed.length ? <span>{listed.length}</span> : null}
      </h4>
      {listed.length ? (
        <ul className="docflow-files">
          {listed.map((file) => (
            <li key={file.id}>
              <DocflowFileOpenButton file={file} entity={PROTOCOL_FILES}>
                <Paperclip size={12} aria-hidden />
                {file.name || 'Файл'}
              </DocflowFileOpenButton>
            </li>
          ))}
        </ul>
      ) : (
        <p className="docflow-muted">Присоединенных файлов нет</p>
      )}
    </section>
  )
}

export function TaskDocumentPane({
  user,
  row
}: {
  user: UserProfile
  row: SpecTaskRow
}): React.JSX.Element | null {
  const label = documentLabelFromTask(row.documentTitle || '', row.taskName || '', row.title)
  const kind = taskDocumentKind(label) || taskDocumentKind(`${row.taskName || ''} ${row.title}`)
  const refKey = isDocumentRef(row.targetId) ? String(row.targetId) : ''
  const inJournal = documentHasJournal(kind)
  const [cardOpen, setCardOpen] = useState(false)
  const [content, setContent] = useState('')
  const [incentive, setIncentive] = useState<IncentiveOrderRow | null>(null)
  const [basis, setBasis] = useState<ProtocolRef | null>(null)
  const [basisLookup, setBasisLookup] = useState<'idle' | 'loading' | 'done'>('idle')
  const [protocolFiles, setProtocolFiles] = useState<ProtocolFile[]>([])
  const readsJournalBody =
    kind === 'order' || kind === 'directive' || kind === 'incoming' || kind === 'outgoing'
  const readsCard = kind === 'protocol' || kind === 'memo' || kind === 'incentive' || readsJournalBody
  const [loading, setLoading] = useState(Boolean(refKey && readsCard))
  const [error, setError] = useState('')

  useEffect(() => {
    setCardOpen(false)
  }, [refKey])

  useEffect(() => {
    if (!refKey || !readsCard) {
      setContent('')
      setIncentive(null)
      setProtocolFiles([])
      setLoading(false)
      setError('')
      return
    }
    let alive = true
    setLoading(true)
    setError('')
    setContent('')
    setIncentive(null)
    setProtocolFiles([])
    const load =
      kind === 'protocol'
        ? loadProtocolCard(user, refKey).then((card) => {
            if (!alive) return
            const text = [card.protocol.topic, card.protocol.comment].filter((part) => part.trim()).join('\n\n')
            setContent(text)
            setProtocolFiles(card.files)
          })
        : kind === 'incentive'
          ? loadIncentiveOrderCard(user, refKey).then((card) => {
              if (!alive) return
              setIncentive(card)
              const text = [card.summary, card.task, card.comment].filter((part) => part.trim()).join('\n\n')
              setContent(text)
            })
          : kind === 'memo'
            ? loadMemoCard(user, refKey).then((card) => {
                if (!alive) return
                const text = [card.memo.subject, card.memo.text].filter((part) => part.trim()).join('\n\n')
                setContent(text)
              })
            : loadJournalDocumentText(
                user,
                kind === 'order' || kind === 'incoming' || kind === 'outgoing' ? kind : 'directive',
                refKey,
                row.targetType || ''
              ).then((text) => {
                if (!alive) return
                setContent(text)
              })
    void load
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось прочитать документ')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [user, refKey, kind, row.targetType])

  const basisNumber = protocolNumberFromTitle(`${label} ${row.taskName || ''} ${row.title}`)
  useEffect(() => {
    if (kind !== 'incentive' || !basisNumber) {
      setBasis(null)
      setBasisLookup('idle')
      return
    }
    let alive = true
    setBasis(null)
    setBasisLookup('loading')
    void findProtocolByNumber(user, basisNumber)
      .then((found) => {
        if (!alive) return
        setBasis(found)
        setBasisLookup('done')
      })
      .catch(() => {
        if (!alive) return
        setBasis(null)
        setBasisLookup('done')
      })
    return () => {
      alive = false
    }
  }, [user, kind, basisNumber])

  if (!kind && !label && !refKey) return null
  const entity = inJournal && kind && kind !== 'protocol' ? attachmentEntity(kind) : null
  const shownContent = content.trim()
  const openLabel =
    kind === 'protocol'
      ? 'протокол'
      : kind === 'memo'
        ? 'служебную записку'
        : kind === 'assignment'
          ? 'поручение'
          : kind === 'incentive'
            ? 'приказ'
            : 'карточку документа'

  return (
    <div className="task-document-pane">
      {label ? (
        <p className="task-document-title">
          <FileText size={14} aria-hidden />
          {kind ? `${documentKindLabel(kind)}: ` : ''}
          {label}
        </p>
      ) : null}
      {refKey ? (
        <button
          type="button"
          className="spec-btn-outline spec-btn-outline-block"
          onClick={() => {
            if (inJournal && kind) {
              openTaskDocument(kind, refKey, label || row.title)
              return
            }
            setCardOpen(true)
          }}
        >
          Открыть {inJournal ? openLabel : 'карточку'}
        </button>
      ) : null}
      {kind === 'incentive' && basisNumber ? (
        <>
          <p className="task-document-title">
            <FileText size={14} aria-hidden />
            Протокол: {basis?.number || basisNumber}
            {basis && protocolDay(basis.date) ? ` от ${protocolDay(basis.date)}` : ''}
          </p>
          {basis ? (
            <button
              type="button"
              className="spec-btn-outline spec-btn-outline-block"
              onClick={() => {
                const day = protocolDay(basis.date)
                openTaskDocument('protocol', basis.id, `Протокол ${basis.number}${day ? ` от ${day}` : ''}`)
              }}
            >
              Открыть протокол
            </button>
          ) : (
            <p className="docflow-muted">
              {basisLookup === 'loading'
                ? `Ищем протокол ${basisNumber}…`
                : `Протокол ${basisNumber} в журнале не найден`}
            </p>
          )}
        </>
      ) : null}
      {inJournal ? (
        <section className="docflow-card-block">
          <h4>Содержание документа</h4>
          {loading ? <p className="docflow-muted">Читаем документ из 1С…</p> : null}
          {error ? <p className="docflow-muted">{error}</p> : null}
          {kind === 'incentive' && !loading && !error ? (
            <div className="tasks-check-report">
              <span className="tasks-check-report-label">Депремируемый сотрудник</span>
              <p>{incentive?.employee.trim() || 'В приказе сотрудник не указан'}</p>
              {incentive?.employeeDepartment.trim() ? (
                <p className="docflow-muted">{incentive.employeeDepartment.trim()}</p>
              ) : null}
              {incentive?.percent ? (
                <p className="docflow-muted">Процент депремирования: {incentive.percent}%</p>
              ) : null}
            </div>
          ) : null}
          {!loading && shownContent ? <p className="docflow-card-text">{shownContent}</p> : null}
          {!loading && !error && !shownContent && readsJournalBody ? (
            <p className="docflow-muted">В документе содержание не заполнено</p>
          ) : null}
        </section>
      ) : refKey ? (
        <p className="docflow-muted">Карточка и прикреплённые файлы открываются в окне задачи.</p>
      ) : null}
      {kind === 'protocol' && refKey && !loading ? <ProtocolFiles files={protocolFiles} /> : null}
      {entity && refKey ? (
        <DocflowAttachments user={user} entity={entity} ownerId={refKey} title="Присоединенные файлы" />
      ) : null}
      {cardOpen && refKey ? (
        <TaskDocumentPreviewModal
          user={user}
          kind={kind}
          refKey={refKey}
          title={label || row.title}
          targetType={row.targetType || ''}
          onClose={() => setCardOpen(false)}
        />
      ) : null}
    </div>
  )
}
