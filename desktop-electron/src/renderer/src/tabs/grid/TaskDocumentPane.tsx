import { useEffect, useState } from 'react'
import { FileText, Paperclip } from 'lucide-react'
import type { UserProfile } from '../../api/types'
import { ATTACHED_FILES } from '../../workplace/docflowAttachments'
import {
  documentKindLabel,
  documentLabelFromTask,
  isDocumentRef,
  openTaskDocument,
  taskDocumentKind,
  type TaskDocumentKind
} from '../../workplace/documentOpen'
import { loadMemoCard } from '../../workplace/fetchDocflowMemos'
import { loadProtocolCard, type ProtocolFile } from '../../workplace/fetchDocflowProtocols'
import type { SpecTaskRow } from '../../workplace/specV04DemoData'
import { DocflowAttachments, DocflowFileOpenButton } from './DocflowAttachments'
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
              <DocflowFileOpenButton file={file}>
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
  const kind = taskDocumentKind(`${label} ${row.taskName || ''} ${row.title}`)
  const refKey = isDocumentRef(row.targetId) ? String(row.targetId) : ''
  const [content, setContent] = useState('')
  const [protocolFiles, setProtocolFiles] = useState<ProtocolFile[]>([])
  const [loading, setLoading] = useState(Boolean(refKey && (kind === 'protocol' || kind === 'memo')))
  const [error, setError] = useState('')

  useEffect(() => {
    if (!refKey || (kind !== 'protocol' && kind !== 'memo')) {
      setContent('')
      setProtocolFiles([])
      setLoading(false)
      setError('')
      return
    }
    let alive = true
    setLoading(true)
    setError('')
    setContent('')
    setProtocolFiles([])
    const load =
      kind === 'protocol'
        ? loadProtocolCard(user, refKey).then((card) => {
            if (!alive) return
            const text = [card.protocol.topic, card.protocol.comment].filter((part) => part.trim()).join('\n\n')
            setContent(text)
            setProtocolFiles(card.files)
          })
        : loadMemoCard(user, refKey).then((card) => {
            if (!alive) return
            const text = [card.memo.subject, card.memo.text].filter((part) => part.trim()).join('\n\n')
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
  }, [user, refKey, kind])

  if (!kind && !label) return null
  const entity = kind && kind !== 'protocol' ? attachmentEntity(kind) : null
  const shownContent = content.trim()

  return (
    <div className="task-document-pane">
      {label ? (
        <p className="task-document-title">
          <FileText size={14} aria-hidden />
          {kind ? `${documentKindLabel(kind)}: ` : ''}
          {label}
        </p>
      ) : null}
      {refKey && kind ? (
        <button
          type="button"
          className="spec-btn-outline spec-btn-outline-block"
          onClick={() => openTaskDocument(kind, refKey, label || row.title)}
        >
          Открыть {kind === 'protocol' ? 'протокол' : kind === 'memo' ? 'служебную записку' : 'карточку документа'}
        </button>
      ) : null}
      <section className="docflow-card-block">
        <h4>Содержание документа</h4>
        {loading ? <p className="docflow-muted">Читаем документ из 1С…</p> : null}
        {error ? <p className="docflow-muted">{error}</p> : null}
        {!loading ? <p className="docflow-card-text">{shownContent || row.title}</p> : null}
      </section>
      {kind === 'protocol' && refKey && !loading ? <ProtocolFiles files={protocolFiles} /> : null}
      {entity && refKey ? (
        <DocflowAttachments user={user} entity={entity} ownerId={refKey} title="Присоединенные файлы" />
      ) : null}
    </div>
  )
}
