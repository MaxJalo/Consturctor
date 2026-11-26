import { useEffect, useId, useState } from 'react'
import { createPortal } from 'react-dom'
import { FileText, Paperclip, X } from 'lucide-react'
import type { UserProfile } from '../../api/types'
import { api } from '../../api/client'
import {
  documentKindLabel,
  type TaskDocumentKind
} from '../../workplace/documentOpen'
import { attachmentFileName, openDocflowAttachment } from '../../workplace/docflowAttachments'
import {
  readDocflowDocument,
  type DocflowCard,
  type DocflowKindId
} from '../../workplace/docflowDocumentCreate'
import { onecGatewayInvokeArgs } from '../../workplace/userContext'
import { DocflowFileOpenButton } from './DocflowAttachments'

type PreviewField = { label: string; value: string }

type PreviewFile = {
  id: string
  name: string
  extension: string
  size: string
  source: 'erp' | 'docflow'
}

type Preview = {
  title: string
  number: string
  date: string
  status: string
  kind: string
  text: string
  fields: PreviewField[]
  files: PreviewFile[]
}

const TEXT_KEYS = new Set(['Содержание', 'ТекстСлужебнойЗаписки'])

const FIELD_LABELS: Record<string, string> = {
  Организация_Key: 'Организация',
  ТемаСлужебнойЗаписки: 'Тема',
  ГрифДоступа_Key: 'Гриф доступа',
  Проект_Key: 'Проект',
  Ответственный_Key: 'Ответственный',
  Комментарий: 'Комментарий',
  Подразделение_Key: 'Подразделение',
  Контрагент_Key: 'Контрагент',
  Партнер: 'Партнёр'
}

const GUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function shown(value: string): string {
  const text = value.trim()
  if (!text || text === '—' || text.startsWith('0001-01-01') || GUID_RE.test(text)) return ''
  return text
}

function formatDay(raw: string): string {
  const text = raw.trim()
  if (!text || text.startsWith('0001')) return ''
  const iso = text.match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (iso) return `${iso[3]}.${iso[2]}.${iso[1]}`
  return text
}

function fileSize(raw: string): string {
  const size = Number(raw)
  if (!Number.isFinite(size) || size <= 0) return ''
  if (size < 1024) return `${Math.round(size)} Б`
  if (size < 1024 * 1024) return `${Math.round(size / 1024)} КБ`
  return `${(size / (1024 * 1024)).toFixed(1)} МБ`
}

function isFormKind(kind: TaskDocumentKind | null): kind is DocflowKindId {
  return Boolean(kind && kind !== 'protocol')
}

function fieldLabel(key: string): string {
  if (FIELD_LABELS[key]) return FIELD_LABELS[key]
  if (key.includes('_')) return ''
  return key
}

function previewFromErp(card: DocflowCard, fallbackTitle: string, kind: DocflowKindId): Preview {
  const fields: PreviewField[] = []
  let text = ''
  for (const [key, raw] of Object.entries(card.values)) {
    const value = shown(raw)
    if (!value) continue
    if (TEXT_KEYS.has(key)) {
      if (!text) text = value
      continue
    }
    const label = fieldLabel(key)
    if (!label || value === fallbackTitle) continue
    fields.push({ label, value })
  }
  return {
    title: shown(card.values.ТемаСлужебнойЗаписки) || fallbackTitle || documentKindLabel(kind),
    number: shown(card.number),
    date: formatDay(card.date),
    status: shown(card.status),
    kind: documentKindLabel(kind),
    text,
    fields,
    files: card.files
      .filter((file) => GUID_RE.test(file.id))
      .map((file) => ({
        id: file.id,
        name: file.name || 'Файл',
        extension: file.extension || '',
        size: file.size || '',
        source: 'erp'
      }))
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function previewFromDocflow(payload: Record<string, unknown>, fallbackTitle: string): Preview {
  const rawFields = Array.isArray(payload.fields) ? payload.fields : []
  const rawFiles = Array.isArray(payload.files) ? payload.files : []
  return {
    title: shown(String(payload.title || '')) || fallbackTitle || 'Документ',
    number: shown(String(payload.number || '')),
    date: formatDay(String(payload.date || '')),
    status: shown(String(payload.status || '')),
    kind: shown(String(payload.kind || '')),
    text: shown(String(payload.text || '')),
    fields: rawFields
      .map((item) => {
        const field = asRecord(item)
        return { label: shown(String(field.label || '')), value: shown(String(field.value || '')) }
      })
      .filter((field) => field.label && field.value),
    files: rawFiles
      .map((item) => {
        const file = asRecord(item)
        return {
          id: String(file.id || ''),
          name: String(file.name || 'Файл'),
          extension: String(file.extension || ''),
          size: String(file.size || ''),
          source: 'docflow' as const
        }
      })
      .filter((file) => GUID_RE.test(file.id))
  }
}

async function loadPreview(
  user: UserProfile,
  kind: TaskDocumentKind | null,
  refKey: string,
  title: string,
  targetType: string
): Promise<Preview> {
  if (isFormKind(kind)) {
    try {
      const card = await readDocflowDocument(user, kind, refKey)
      return previewFromErp(card, title, kind)
    } catch {
      // Ссылка задачи ведёт в документ документооборота, а не в журнал ERP.
    }
  }
  const response = await api.invokeServerTool(
    'onec.docflow_target_card',
    onecGatewayInvokeArgs(user, {
      action: 'card',
      target_id: refKey,
      target_type: targetType
    }),
    90_000
  )
  if (!response.ok) throw new Error(response.error || 'Не удалось открыть карточку документа')
  return previewFromDocflow(asRecord(response.result), title)
}

function FileButton({ user, file }: { user: UserProfile; file: PreviewFile }): React.JSX.Element {
  const [opening, setOpening] = useState(false)
  const [error, setError] = useState('')
  const label = attachmentFileName(file)
  const size = fileSize(file.size)

  if (file.source === 'erp') {
    return (
      <li>
        <DocflowFileOpenButton file={file}>
          <Paperclip size={12} aria-hidden />
          {label}
          {size ? <span className="docflow-muted"> · {size}</span> : null}
        </DocflowFileOpenButton>
      </li>
    )
  }

  return (
    <li>
      <span className="docflow-file-open-wrap">
        <button
          type="button"
          className="docflow-file-open"
          disabled={opening}
          onClick={() => {
            if (opening) return
            setOpening(true)
            setError('')
            void api
              .invokeServerTool(
                'onec.docflow_target_card',
                onecGatewayInvokeArgs(user, {
                  action: 'file',
                  file_id: file.id,
                  name: file.name,
                  extension: file.extension
                }),
                120_000
              )
              .then((ready) => {
                if (!ready.ok) throw new Error(ready.error || 'Не удалось получить файл из 1С')
                return openDocflowAttachment(file)
              })
              .catch((err: unknown) => {
                setError(err instanceof Error ? err.message : 'Не удалось открыть файл')
              })
              .finally(() => setOpening(false))
          }}
        >
          <Paperclip size={12} aria-hidden />
          {opening ? 'Открываем…' : label}
          {size && !opening ? <span className="docflow-muted"> · {size}</span> : null}
        </button>
        {error ? <em className="docflow-file-error">{error}</em> : null}
      </span>
    </li>
  )
}

export function TaskDocumentPreviewModal({
  user,
  kind,
  refKey,
  title,
  targetType,
  onClose
}: {
  user: UserProfile
  kind: TaskDocumentKind | null
  refKey: string
  title: string
  targetType: string
  onClose: () => void
}): React.JSX.Element {
  const titleId = useId()
  const [preview, setPreview] = useState<Preview | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    setPreview(null)
    void loadPreview(user, kind, refKey, title, targetType)
      .then((next) => {
        if (alive) setPreview(next)
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось открыть карточку документа')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [user, kind, refKey, title, targetType])

  const heading = preview?.title || title || 'Документ'
  const kindLabel = preview?.kind || (kind ? documentKindLabel(kind) : '')

  return createPortal(
    <div className="modal-overlay" onClick={onClose} role="presentation">
      <div
        className="modal-card task-document-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="task-document-modal-head">
          <div>
            <h4 className="modal-title" id={titleId}>
              <FileText size={18} aria-hidden /> {heading}
            </h4>
            <p className="modal-note">
              {[kindLabel, preview?.number ? `№ ${preview.number}` : '', preview?.date, preview?.status]
                .filter(Boolean)
                .join(' · ') || 'Карточка документа из 1С'}
            </p>
          </div>
          <button type="button" className="today-plan-detail-close" onClick={onClose} aria-label="Закрыть">
            <X size={16} aria-hidden />
          </button>
        </header>
        <div className="task-document-modal-body">
          {loading ? <p className="docflow-muted">Читаем карточку из 1С…</p> : null}
          {error ? <p className="docflow-edit-notice is-error">{error}</p> : null}
          {preview ? (
            <>
              {preview.text ? (
                <section className="docflow-card-block">
                  <h4>Содержание</h4>
                  <p className="docflow-card-text">{preview.text}</p>
                </section>
              ) : null}
              {preview.fields.length ? (
                <section className="docflow-card-block">
                  <h4>Реквизиты</h4>
                  <dl className="docflow-detail-list">
                    {preview.fields.map((field) => (
                      <div key={`${field.label}-${field.value}`}>
                        <dt>{field.label}</dt>
                        <dd>{field.value}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              ) : null}
              <section className="docflow-card-block">
                <h4>
                  <Paperclip size={14} aria-hidden /> Присоединённые файлы
                  {preview.files.length ? <span>{preview.files.length}</span> : null}
                </h4>
                {preview.files.length ? (
                  <ul className="docflow-files">
                    {preview.files.map((file) => (
                      <FileButton key={file.id} user={user} file={file} />
                    ))}
                  </ul>
                ) : (
                  <p className="docflow-muted">Присоединённых файлов нет</p>
                )}
              </section>
            </>
          ) : null}
        </div>
      </div>
    </div>,
    document.body
  )
}
