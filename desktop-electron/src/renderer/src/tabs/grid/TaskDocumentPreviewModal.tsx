import { useEffect, useId, useState } from 'react'
import { createPortal } from 'react-dom'
import { FileText, Paperclip, X } from 'lucide-react'
import type { UserProfile } from '../../api/types'
import { api } from '../../api/client'
import {
  documentKindLabel,
  type TaskDocumentKind
} from '../../workplace/documentOpen'
import { ATTACHED_FILES, PROTOCOL_FILES, attachmentFileName, openDocflowAttachment } from '../../workplace/docflowAttachments'
import {
  readDocflowDocument,
  type DocflowCard,
  type DocflowKindId
} from '../../workplace/docflowDocumentCreate'
import { onecGatewayInvokeArgs } from '../../workplace/userContext'
import { DocflowFileOpenButton } from './DocflowAttachments'

type PreviewField = { label: string; value: string }

type PreviewColumn = { key: string; label: string }

type PreviewTable = {
  title: string
  columns: PreviewColumn[]
  rows: string[][]
  more: number
}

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
  tables: PreviewTable[]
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
    tables: [],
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

function previewTables(payload: Record<string, unknown>): PreviewTable[] {
  const rawTables = Array.isArray(payload.tables) ? payload.tables : []
  return rawTables.flatMap((item) => {
    const table = asRecord(item)
    const columns = (Array.isArray(table.columns) ? table.columns : []).flatMap((column) => {
      const cell = asRecord(column)
      const label = shown(String(cell.label || cell.key || ''))
      return label ? [{ key: String(cell.key || label), label }] : []
    })
    const rows = (Array.isArray(table.rows) ? table.rows : []).flatMap((row) => {
      if (!Array.isArray(row)) return []
      const values = row.map((value) => shown(String(value ?? '')))
      return values.some(Boolean) ? [values] : []
    })
    const title = shown(String(table.title || '')) || 'Таблица'
    if (!columns.length || !rows.length) return []
    const more = Number(table.more)
    return [{ title, columns, rows, more: Number.isFinite(more) && more > 0 ? more : 0 }]
  })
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
    tables: previewTables(payload),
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

function FileButton({
  user,
  file,
  entity
}: {
  user: UserProfile
  file: PreviewFile
  entity: string
}): React.JSX.Element {
  const [opening, setOpening] = useState(false)
  const [error, setError] = useState('')
  const label = attachmentFileName(file)
  const size = fileSize(file.size)

  if (file.source === 'erp') {
    return (
      <li>
        <DocflowFileOpenButton file={file} entity={entity}>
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
                return openDocflowAttachment({ ...file, entity })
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
  const [tab, setTab] = useState('main')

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
    setTab('main')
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
              {preview.tables.length ? (
                <div className="task-document-tabs" role="tablist" aria-label="Разделы документа">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={tab === 'main'}
                    className={`task-document-tab${tab === 'main' ? ' is-active' : ''}`}
                    onClick={() => setTab('main')}
                  >
                    Основное
                  </button>
                  {preview.tables.map((table, index) => {
                    const id = `table-${index}`
                    return (
                      <button
                        key={id}
                        type="button"
                        role="tab"
                        aria-selected={tab === id}
                        className={`task-document-tab${tab === id ? ' is-active' : ''}`}
                        onClick={() => setTab(id)}
                      >
                        {table.title}
                        <span>{table.rows.length + table.more}</span>
                      </button>
                    )
                  })}
                </div>
              ) : null}
              {tab === 'main' || !preview.tables.length ? (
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
                </>
              ) : (
                preview.tables.map((table, index) =>
                  tab === `table-${index}` ? (
                    <section key={table.title} className="docflow-card-block">
                      <h4>
                        {table.title}
                        <span>
                          {table.rows.length}
                          {table.more ? ` + ${table.more}` : ''}
                        </span>
                      </h4>
                      <div className="task-document-table-wrap">
                        <table className="task-document-table">
                          <thead>
                            <tr>
                              {table.columns.map((column) => (
                                <th key={column.key} scope="col">
                                  {column.label}
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {table.rows.map((row, rowIndex) => (
                              <tr key={rowIndex}>
                                {table.columns.map((column, cellIndex) => (
                                  <td key={column.key}>{row[cellIndex] || '—'}</td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </section>
                  ) : null
                )
              )}
              <section className="docflow-card-block">
                <h4>
                  <Paperclip size={14} aria-hidden /> Присоединённые файлы
                  {preview.files.length ? <span>{preview.files.length}</span> : null}
                </h4>
                {preview.files.length ? (
                  <ul className="docflow-files">
                    {preview.files.map((file) => (
                      <FileButton
                        key={file.id}
                        user={user}
                        file={file}
                        entity={
                          kind === 'protocol'
                            ? PROTOCOL_FILES
                            : kind && kind in ATTACHED_FILES
                              ? ATTACHED_FILES[kind]
                              : ''
                        }
                      />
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
