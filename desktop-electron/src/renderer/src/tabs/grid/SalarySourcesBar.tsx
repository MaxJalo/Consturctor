import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Check, Database, FileText, Pencil, Plus, X } from 'lucide-react'
import { api } from '../../api/client'
import { SalaryNotice } from './SalaryNotice'
import {
  SOURCE_DESCRIPTION_MAX,
  SOURCE_DOCUMENT_TYPES,
  addPending,
  formatSize,
  sourceStatusLabel,
  sourcesBusy,
  type PendingSource,
  type PickedFile,
  type SalarySource
} from './salarySources'

const POLL_MS = 3000
const PLACEHOLDER =
  'Что это за документ и какие данные в нём хранятся: таблицы и колонки, период, к каким сотрудникам, ' +
  'должностям или подразделениям относятся строки, какие показатели из него брать для KPI'

function message(reason: unknown, fallback: string): string {
  return reason instanceof Error && reason.message ? reason.message : fallback
}

function sourceKey(id: number): string {
  return `source:${id}`
}

function picked(files: FileList | null): PickedFile[] {
  return Array.from(files ?? []).map((file) => ({
    name: file.name,
    path: window.api.getPathForFile(file),
    size: file.size
  }))
}

/** «Источники» под заголовком положения: 1С компании всегда, документы — пока их не открепят. */
export function SalarySourcesBar({ company }: { company: string }): React.JSX.Element {
  const [sources, setSources] = useState<SalarySource[]>([])
  const [loadError, setLoadError] = useState('')
  const [wake, setWake] = useState(0)
  // null — окно закрыто; '' — открыто без редактора; иначе ключ документа, у которого сразу открыт редактор.
  const [dialog, setDialog] = useState<string | null>(null)
  const refresh = useCallback(() => setWake((value) => value + 1), [])

  useEffect(() => {
    let alive = true
    let timer = 0
    const tick = async (): Promise<void> => {
      try {
        const next = await api.getSalarySources(company)
        if (!alive) return
        setSources(next)
        setLoadError('')
        if (sourcesBusy(next)) timer = window.setTimeout(() => void tick(), POLL_MS)
      } catch (reason) {
        if (alive) setLoadError(message(reason, 'Не удалось прочитать источники'))
      }
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [company, wake])

  async function detach(source: SalarySource): Promise<void> {
    if (!window.confirm(`Открепить «${source.file_name}»? Агенты KPI перестанут его учитывать.`)) return
    try {
      await api.detachSalarySource(company, source.id)
      setSources((list) => list.filter((item) => item.id !== source.id))
    } catch (reason) {
      setLoadError(message(reason, 'Не удалось открепить документ'))
    }
    refresh()
  }

  return (
    <>
      <div className="salary-sources" aria-label="Источники данных для расчёта KPI">
        <span className="salary-sources-label">Источники</span>
        <ul>
          <li className="salary-source-chip is-base" title="Основной источник: агенты KPI берут план и факт из 1С">
            <span className="salary-source-chip-name">
              <Database size={14} aria-hidden />
              1С {company}
            </span>
          </li>
          {sources.map((source) => (
            <li
              key={source.id}
              className={`salary-source-chip is-${source.status}`}
              title={source.description || source.question || source.activity || source.file_name}
            >
              <button
                type="button"
                className="salary-source-chip-name"
                onClick={() => setDialog(source.status === 'needs_input' ? sourceKey(source.id) : '')}
              >
                {source.status === 'processing' ? (
                  <span className="salary-agent-pulse" aria-hidden />
                ) : (
                  <FileText size={14} aria-hidden />
                )}
                {source.file_name}
                {source.status === 'needs_input' ? <em>нужно описание</em> : null}
              </button>
              <button
                type="button"
                className="salary-source-chip-remove"
                aria-label={`Открепить «${source.file_name}»`}
                title="Открепить"
                onClick={() => void detach(source)}
              >
                <X size={12} aria-hidden />
              </button>
            </li>
          ))}
        </ul>
        <button
          type="button"
          className="salary-sources-add"
          aria-label="Добавить документы-источники"
          title="Добавить документы-источники"
          onClick={() => setDialog('')}
        >
          <Plus size={16} aria-hidden />
        </button>
      </div>
      {loadError ? <SalaryNotice onClose={() => setLoadError('')}>{loadError}</SalaryNotice> : null}
      {dialog !== null ? (
        <SourcesDialog
          company={company}
          sources={sources}
          initialEditor={dialog}
          onChanged={refresh}
          onClose={() => setDialog(null)}
        />
      ) : null}
    </>
  )
}

type Row = {
  key: string
  name: string
  size: number
  state: string
  stateClass: string
  description: string
  question: string
  error: string
  onRemove: () => void
  removeLabel: string
}

function SourcesDialog({
  company,
  sources,
  initialEditor,
  onChanged,
  onClose
}: {
  company: string
  sources: SalarySource[]
  initialEditor: string
  onChanged: () => void
  onClose: () => void
}): React.JSX.Element {
  const titleId = useId()
  const [pending, setPending] = useState<PendingSource[]>([])
  const initial = sources.find((source) => sourceKey(source.id) === initialEditor)
  const [editing, setEditing] = useState<string | null>(initial ? initialEditor : null)
  const [draft, setDraft] = useState(initial?.description ?? '')
  const [saving, setSaving] = useState(false)
  const [applying, setApplying] = useState(false)
  const [notice, setNotice] = useState('')
  const [dragOver, setDragOver] = useState(false)
  const pickerRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape' && !applying) onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [applying, onClose])

  function add(files: PickedFile[]): void {
    const result = addPending(pending, files)
    setPending(result.pending)
    setNotice(result.rejected.join('; '))
  }

  function toggleEditor(key: string, description: string): void {
    if (editing === key) {
      setEditing(null)
      return
    }
    // Открыли описание у другого файла — несохранённый текст прежнего пропадает.
    setEditing(key)
    setDraft(description)
  }

  async function saveDraft(): Promise<void> {
    if (!editing) return
    const text = draft.trim()
    const item = pending.find((entry) => entry.key === editing)
    if (item) {
      setPending((list) => list.map((entry) => (entry.key === editing ? { ...entry, description: text } : entry)))
      setEditing(null)
      return
    }
    const source = sources.find((entry) => sourceKey(entry.id) === editing)
    if (!source || !text) return
    setSaving(true)
    try {
      await api.describeSalarySource(company, source.id, text)
      setEditing(null)
      setNotice('')
      onChanged()
    } catch (reason) {
      setNotice(message(reason, 'Не удалось сохранить описание'))
    } finally {
      setSaving(false)
    }
  }

  async function detach(source: SalarySource): Promise<void> {
    if (!window.confirm(`Открепить «${source.file_name}»? Агенты KPI перестанут его учитывать.`)) return
    try {
      await api.detachSalarySource(company, source.id)
      if (editing === sourceKey(source.id)) setEditing(null)
      onChanged()
    } catch (reason) {
      setNotice(message(reason, 'Не удалось открепить документ'))
    }
  }

  async function apply(): Promise<void> {
    if (!pending.length || applying) return
    setApplying(true)
    setNotice('')
    setEditing(null)
    const failed: PendingSource[] = []
    for (const item of pending) {
      try {
        await api.attachSalarySource(company, item.path, item.description)
      } catch (reason) {
        failed.push({ ...item, error: message(reason, 'Не удалось прикрепить документ') })
      }
    }
    setPending(failed)
    setApplying(false)
    onChanged()
    if (!failed.length) onClose()
  }

  const rows: Row[] = [
    ...sources.map((source) => ({
      key: sourceKey(source.id),
      name: source.file_name,
      size: source.size_bytes,
      state: source.status === 'processing' && source.activity ? source.activity : sourceStatusLabel(source),
      stateClass: `is-${source.status}`,
      description: source.description,
      question: source.status === 'needs_input' ? source.question : '',
      error: source.status === 'needs_input' ? source.error : '',
      onRemove: () => void detach(source),
      removeLabel: 'Открепить'
    })),
    ...pending.map((item) => ({
      key: item.key,
      name: item.name,
      size: item.size,
      state: item.description
        ? 'Новый · описание ваше, агент не нужен'
        : 'Новый · агент составит описание после «Применить»',
      stateClass: 'is-pending',
      description: item.description,
      question: '',
      error: item.error,
      onRemove: () => {
        setPending((list) => list.filter((entry) => entry.key !== item.key))
        if (editing === item.key) setEditing(null)
      },
      removeLabel: 'Убрать'
    }))
  ]
  const editingSaved = sources.some((source) => sourceKey(source.id) === editing)

  return createPortal(
    <div className="modal-overlay" onClick={() => !applying && onClose()} role="presentation">
      <div
        className="modal-card salary-sources-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="salary-sources-dialog-head">
          <h4 className="modal-title" id={titleId}>
            Источники данных
          </h4>
          <button type="button" className="salary-source-icon" aria-label="Закрыть" onClick={onClose} disabled={applying}>
            <X size={16} aria-hidden />
          </button>
        </header>
        <p className="modal-note">
          Кроме 1С {company} агенты KPI учитывают эти документы. Без вашего описания агент сам разберёт документ и
          напишет, что в нём; не поймёт — попросит описание.
        </p>
        <div
          className={`salary-sources-drop${dragOver ? ' is-over' : ''}`}
          onDragOver={(event) => {
            event.preventDefault()
            setDragOver(true)
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(event) => {
            event.preventDefault()
            setDragOver(false)
            add(picked(event.dataTransfer.files))
          }}
        >
          <span>Перетащите файлы сюда или</span>
          <button type="button" onClick={() => pickerRef.current?.click()} disabled={applying}>
            выберите документы
          </button>
          <small>{SOURCE_DOCUMENT_TYPES.join(', ')}</small>
          <input
            ref={pickerRef}
            type="file"
            hidden
            multiple
            accept={SOURCE_DOCUMENT_TYPES.join(',')}
            onChange={(event) => {
              const files = picked(event.target.files)
              event.target.value = ''
              add(files)
            }}
          />
        </div>
        {notice ? <SalaryNotice onClose={() => setNotice('')}>{notice}</SalaryNotice> : null}
        {rows.length ? (
          <ul className="salary-source-list">
            {rows.map((row) => (
              <li key={row.key} className={`salary-source-row ${row.stateClass}`}>
                <div className="salary-source-row-main">
                  <FileText size={18} aria-hidden className="salary-source-row-icon" />
                  <div className="salary-source-row-text">
                    <strong>{row.name}</strong>
                    <span className="salary-source-state">
                      {row.state} · {formatSize(row.size)}
                    </span>
                    {row.description && editing !== row.key ? (
                      <p className="salary-source-desc">{row.description}</p>
                    ) : null}
                    {row.question ? <p className="salary-source-question">{row.question}</p> : null}
                    {row.error ? <p className="salary-source-error">{row.error}</p> : null}
                  </div>
                  <button
                    type="button"
                    className={`salary-source-icon${editing === row.key ? ' is-active' : ''}`}
                    aria-label={`Описание «${row.name}»`}
                    title="Описание"
                    disabled={applying}
                    onClick={() => toggleEditor(row.key, row.description)}
                  >
                    <Pencil size={15} aria-hidden />
                  </button>
                  <button
                    type="button"
                    className="salary-source-icon"
                    aria-label={`${row.removeLabel} «${row.name}»`}
                    title={row.removeLabel}
                    disabled={applying}
                    onClick={row.onRemove}
                  >
                    <X size={15} aria-hidden />
                  </button>
                </div>
                {editing === row.key ? (
                  <div className="salary-source-editor">
                    <textarea
                      autoFocus
                      value={draft}
                      maxLength={SOURCE_DESCRIPTION_MAX}
                      placeholder={PLACEHOLDER}
                      onChange={(event) => setDraft(event.target.value)}
                    />
                    <button
                      type="button"
                      className="salary-source-save"
                      aria-label="Сохранить описание"
                      title="Сохранить описание"
                      disabled={saving || (editingSaved && !draft.trim())}
                      onClick={() => void saveDraft()}
                    >
                      <Check size={16} aria-hidden />
                    </button>
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="salary-note">Документов пока нет — источник только 1С {company}.</p>
        )}
        <div className="modal-actions">
          <button type="button" className="salary-sources-close" onClick={onClose} disabled={applying}>
            Закрыть
          </button>
          <button
            type="button"
            className="salary-upload"
            disabled={!pending.length || applying}
            onClick={() => void apply()}
          >
            {applying ? 'Прикрепляю…' : 'Применить'}
          </button>
        </div>
      </div>
    </div>,
    document.body
  )
}
