import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  ChevronDown,
  Copy,
  ExternalLink,
  FilePlus2,
  FileText,
  Lock,
  Paperclip,
  Plus,
  RefreshCw,
  Trash2,
  Upload,
  X
} from 'lucide-react'
import { api } from '../../api/client'
import type { UserProfile } from '../../api/types'
import {
  attachDocflowFiles,
  createDocflowDocument,
  displayValue,
  docflowBasisValues,
  formatFileSize,
  initialValues,
  lookupDocflowCatalog,
  postDocflowDocument,
  missingFields,
  readDocflowDocument,
  loadOutgoingPhones,
  readUploadFile,
  saveOutlookMessageFile,
  sendOutgoingLetter,
  recallLastValues,
  rememberLastValues,
  updateDocflowDocument,
  type DocflowCard,
  type DocflowField,
  type DocflowFormRequest,
  type DocflowKindId,
  type DocflowKindSchema,
  type DocflowTableRow,
  type DocflowUploadFile
} from '../../workplace/docflowDocumentCreate'
import { ATTACHED_FILES, openDocflowAttachment } from '../../workplace/docflowAttachments'
import { erpActorFio, TURBO_DON_MAIL_DOMAIN, turboNameMailSlug } from '../../workplace/userContext'
import { FioCombobox } from './FioCombobox'
import './docflowCreate.css'

const USERS_CATALOG = 'Catalog_Пользователи'
const LOOKUP_DELAY_MS = 300

/** keys — GUID ссылок из 1С; ячейку поменяли — её GUID забываем и 1С ищет по введённому тексту. */
type Row = DocflowTableRow & { id: string }
type Pending = 'save' | 'save-close' | 'post' | 'post-close' | 'attach' | 'close' | null

function newRow(source?: DocflowTableRow): Row {
  return {
    cells: { ...(source?.cells || {}) },
    keys: { ...(source?.keys || {}) },
    id: `row-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
  }
}

function assignmentRow(actor: string, source?: DocflowTableRow): Row {
  const row = newRow(source)
  if (!(row.cells['Проверяющий_Key'] || '').trim() && !row.keys['Проверяющий_Key']) {
    row.cells['Проверяющий_Key'] = actor
  }
  return row
}

function columnClass(column: DocflowField): string {
  const person = column.key === 'ОтветственноеЛицо_Key' || column.key === 'Проверяющий_Key'
  return `df1c-col-${column.type}${column.key === 'Мероприятие' ? ' df1c-col-measure' : ''}${person ? ' df1c-col-executor' : ''}`
}

function nowLabel(): string {
  return new Date().toLocaleString('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  })
}

function dateLabel(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(iso || '')
  if (!match) return iso || ''
  const [, y, m, d, hh, mm] = match
  return `${d}.${m}.${y}${hh && `${hh}:${mm}` !== '00:00' ? ` ${hh}:${mm}` : ''}`
}

function RefInput({
  user,
  kind,
  field,
  value,
  userHints,
  onChange
}: {
  user: UserProfile
  kind: DocflowKindId
  field: DocflowField
  value: string
  userHints: string[]
  onChange: (value: string) => void
}): React.JSX.Element {
  const boxRef = useRef<HTMLDivElement | null>(null)
  const [hints, setHints] = useState<string[]>([])
  const [active, setActive] = useState(false)
  const isUsers = field.catalog === USERS_CATALOG
  const lastQuery = useRef<string | null>(null)

  useEffect(() => {
    if (!active || !field.catalog || (isUsers && userHints.length)) return
    const query = value.trim()
    if (lastQuery.current === query) return
    const timer = window.setTimeout(() => {
      lastQuery.current = query
      void lookupDocflowCatalog(user, kind, field.catalog || '', query).then((items) => {
        if (lastQuery.current !== query) return
        setHints(items.map((item) => item.name))
      })
    }, LOOKUP_DELAY_MS)
    return () => window.clearTimeout(timer)
  }, [active, user, kind, field.catalog, isUsers, userHints.length, value])

  return (
    <div className="df1c-ref" ref={boxRef} onFocusCapture={() => setActive(true)}>
      <FioCombobox
        value={value}
        hints={isUsers ? userHints : hints}
        placeholder={field.hint || (isUsers ? 'ФИО' : 'Начните вводить…')}
        onChange={onChange}
      />
      {value ? (
        <button type="button" className="df1c-ref-btn" title="Очистить" tabIndex={-1} onClick={() => onChange('')}>
          <X size={13} aria-hidden />
        </button>
      ) : null}
      <button
        type="button"
        className="df1c-ref-btn"
        title="Выбрать из списка 1С"
        tabIndex={-1}
        onClick={() => boxRef.current?.querySelector('input')?.focus()}
      >
        <ChevronDown size={14} aria-hidden />
      </button>
    </div>
  )
}

function GrowText({
  value,
  placeholder,
  onChange
}: {
  value: string
  placeholder?: string
  onChange: (value: string) => void
}): React.JSX.Element {
  const ref = useRef<HTMLTextAreaElement | null>(null)
  useEffect(() => {
    const node = ref.current
    if (!node) return
    node.style.height = '0px'
    node.style.height = `${node.scrollHeight}px`
  }, [value])
  return (
    <textarea
      ref={ref}
      className="df1c-input df1c-textarea df1c-grow"
      rows={1}
      value={value}
      placeholder={placeholder}
      onChange={(event) => onChange(event.target.value)}
    />
  )
}

const ASSIGNMENT_PRIORITIES = [
  { value: 'Критический', label: 'Критический' },
  { value: 'Высокий', label: 'Высокий' }
]

const ASSIGNMENT_STATUS_FIELD: DocflowField = {
  key: 'Статус',
  label: 'Статус',
  type: 'enum',
  side: 'right',
  options: [
    { value: 'Создано', label: 'Создано, владелец назначен' },
    { value: 'ВРаботе', label: 'В работе' },
    { value: 'Приостановлено', label: 'Приостановлено (с причиной и решением)' },
    { value: 'Выполнено', label: 'Выполнено (ожидает приемки)' },
    { value: 'Принято', label: 'Принято и закрыто' },
    { value: 'Отменено', label: 'Отменено решением СЕО/комитета' }
  ]
}

function FieldInput({
  user,
  kind,
  field,
  value,
  userHints,
  usersReady,
  emailHints,
  readOnly,
  onChange
}: {
  user: UserProfile
  kind: DocflowKindId
  field: DocflowField
  value: string
  userHints: string[]
  usersReady: boolean
  emailHints: string[]
  readOnly: boolean
  onChange: (value: string) => void
}): React.JSX.Element {
  const wraps = field.type === 'textarea' || field.key === 'Мероприятие'
  if (field.type === 'bool') {
    const checked = value === 'true' || value === '1' || value === 'да'
    return (
      <label className="df1c-check">
        <input
          type="checkbox"
          checked={checked}
          onChange={(event) => onChange(event.target.checked ? 'true' : '')}
        />
        <span>{checked ? 'Да' : 'Нет'}</span>
      </label>
    )
  }
  if (field.type === 'enum') {
    const statusOnCard = readOnly && kind === 'assignment' && field.key === 'Статус'
    if (readOnly && !statusOnCard) {
      const shown = displayValue(field, value)
      return <input className="df1c-input df1c-readonly" value={shown} readOnly title={shown} />
    }
    const known = !value || (field.options || []).some((item) => item.value === value)
    return (
      <select
        className="df1c-input"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        {statusOnCard ? null : <option value="" />}
        {known ? null : <option value={value}>{displayValue(field, value)}</option>}
        {(field.options || []).map((item) => (
          <option key={item.value} value={item.value}>
            {item.label}
          </option>
        ))}
      </select>
    )
  }
  if (readOnly) {
    const shown = field.type === 'date' ? dateLabel(value) : displayValue(field, value)
    if (wraps) {
      return <div className="df1c-input df1c-readonly df1c-textarea df1c-static">{shown}</div>
    }
    return <input className="df1c-input df1c-readonly" value={shown} readOnly title={shown} />
  }
  if (field.type === 'ref' && field.key === 'ОтветственноеЛицо_Key') {
    if (userHints.length) {
      const known = userHints.includes(value)
      return (
        <select
          className="df1c-input"
          value={value}
          title={value || 'Выберите исполнителя'}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">Выберите исполнителя</option>
          {known || !value ? null : <option value={value}>{value}</option>}
          {userHints.map((fio) => (
            <option key={fio} value={fio}>
              {fio}
            </option>
          ))}
        </select>
      )
    }
    if (!usersReady) {
      return (
        <select className="df1c-input" value={value} disabled title="Загрузка списка сотрудников">
          <option value={value}>{value || 'Загрузка списка…'}</option>
        </select>
      )
    }
  }
  if (field.type === 'ref') {
    return <RefInput user={user} kind={kind} field={field} value={value} userHints={userHints} onChange={onChange} />
  }
  if (wraps) {
    return <GrowText value={value} placeholder={field.hint} onChange={onChange} />
  }
  const emailList = field.key === 'EmailПолучателяПисьма' && emailHints.length ? 'df1c-outgoing-emails' : undefined
  return (
    <input
      className={`df1c-input${field.type === 'number' ? ' df1c-number' : ''}${field.type === 'date' ? ' df1c-date' : ''}`}
      type={field.type === 'date' ? 'date' : 'text'}
      inputMode={field.type === 'number' ? 'decimal' : undefined}
      list={emailList}
      value={value}
      placeholder={field.hint}
      onChange={(event) => onChange(event.target.value)}
    />
  )
}

/**
 * Форма документа как в 1С: создание, создание на основании, копия и открытие записанного.
 * Записанный черновик меняется только в тронутых полях; проведённый открывается на просмотр —
 * с него можно создать новый документ на основании, скопировать и прикрепить файлы.
 */
export function DocflowCreateDialog({
  user,
  request,
  schemas,
  onClose,
  onRequest,
  onSaved
}: {
  user: UserProfile
  request: DocflowFormRequest | null
  schemas: DocflowKindSchema[]
  onClose: () => void
  onRequest: (next: DocflowFormRequest) => void
  onSaved: (message: string) => void
}): React.JSX.Element | null {
  const titleId = useId()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const fileTargetRow = useRef('')
  const [rowFiles, setRowFiles] = useState<Record<string, string[]>>({})
  const schema = request ? schemas.find((item) => item.id === request.kind) || null : null
  const editing = request?.mode === 'edit'
  const prefill = request?.mode === 'create' ? request.prefill : undefined
  const fields = schema ? (editing ? schema.edit_fields || schema.fields : schema.fields) : []

  const [card, setCard] = useState<DocflowCard | null>(null)
  const [cardLoading, setCardLoading] = useState(false)
  const [reload, setReload] = useState(0)
  const [values, setValues] = useState<Record<string, string>>({})
  const [keys, setKeys] = useState<Record<string, string>>({})
  const [changed, setChanged] = useState<string[]>([])
  const [autofilled, setAutofilled] = useState<string[]>([])
  const [tables, setTables] = useState<Record<string, Row[]>>({})
  const [files, setFiles] = useState<DocflowUploadFile[]>([])
  const [tab, setTab] = useState<'main' | 'files'>('main')
  const [pending, setPending] = useState<Pending>(null)
  const [showMissing, setShowMissing] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [busy, setBusy] = useState(false)
  const [basisOpen, setBasisOpen] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [userHints, setUserHints] = useState<string[]>([])
  const [usersReady, setUsersReady] = useState(false)
  const [emailHints, setEmailHints] = useState<string[]>([])
  const [letterhead, setLetterhead] = useState(true)
  const [openedAt, setOpenedAt] = useState(nowLabel)

  const resetState = (): void => {
    setChanged([])
    setFiles([])
    setRowFiles({})
    setPending(null)
    setShowMissing(false)
    setBusy(false)
    setBasisOpen(false)
    setError('')
  }

  useEffect(() => {
    if (!request || !schema) return
    resetState()
    setTab('main')
    setNotice('')
    setOpenedAt(nowLabel())
    setCard(null)
    if (request.mode === 'create') {
      setCardLoading(false)
      setLetterhead(schema.id === 'outgoing')
      if (schema.id === 'outgoing') {
        const fromSchema = schema.recipient_emails || []
        const seeded = 'zhalibin.max@gmail.com'
        setEmailHints(
          fromSchema.some((item) => item.toLowerCase() === seeded) ? fromSchema : [seeded, ...fromSchema]
        )
      }
      const base = initialValues(schema, erpActorFio(user))
      const last = request.prefill ? {} : recallLastValues(user.id, schema)
      const given = request.prefill?.values || {}
      setValues({ ...base, ...last, ...given })
      setKeys({ ...(request.prefill?.keys || {}) })
      setAutofilled(request.prefill ? Object.keys(given) : Object.keys(last))
      setTables(
        Object.fromEntries(
          schema.tables.map((table) => {
            const preset = request.prefill?.tables[table.key] || []
            const rows = preset.length
              ? preset.map((row) => (schema.id === 'assignment' ? assignmentRow(erpActorFio(user), row) : newRow(row)))
              : schema.id === 'assignment'
                ? [assignmentRow(erpActorFio(user))]
                : []
            return [table.key, rows]
          })
        )
      )
    }
  }, [request, schema, user])

  useEffect(() => {
    if (!request || request.mode !== 'edit' || !schema) return
    let alive = true
    setCardLoading(true)
    setError('')
    void readDocflowDocument(user, request.kind, request.refKey)
      .then((loaded) => {
        if (!alive) return
        setCard(loaded)
        setValues(loaded.values)
        setKeys(loaded.keys)
        setAutofilled([])
        setChanged([])
        setTables(
          Object.fromEntries(schema.tables.map((table) => [table.key, (loaded.tables[table.key] || []).map((row) => newRow(row))]))
        )
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось открыть документ')
      })
      .finally(() => {
        if (alive) setCardLoading(false)
      })
    return () => {
      alive = false
    }
  }, [request, schema, user, reload])

  useEffect(() => {
    const needUsers =
      fields.some((field) => field.catalog === USERS_CATALOG) ||
      schema?.tables.some((table) => table.columns.some((column) => column.catalog === USERS_CATALOG))
    if (!request || !needUsers) return
    if (userHints.length) {
      setUsersReady(true)
      return
    }
    let cancelled = false
    void api
      .searchUsers('', 20000, true)
      .then((items) => (items.length ? items : api.searchUsers('', undefined, true)))
      .then((items) => {
        if (cancelled) return
        const unique = [...new Set(items.map((item) => item.trim()).filter(Boolean))]
        unique.sort((left, right) => left.localeCompare(right, 'ru'))
        setUserHints(unique)
        setUsersReady(true)
      })
    return () => {
      cancelled = true
    }
  }, [request, fields, schema, userHints.length])

  const dirty = changed.length > 0 || (!editing && files.length > 0)

  useEffect(() => {
    if (!request) return
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape' || busy) return
      if (basisOpen) setBasisOpen(false)
      else if (dirty && editing) setPending('close')
      else onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [request, busy, basisOpen, dirty, editing, onClose])

  if (!request || !schema) return null

  const readOnly = editing && (!card || !card.editable)
  const maxFiles = schema.max_files || 10
  const maxBytes = (schema.max_file_mb || 20) * 1024 * 1024
  const kindField = fields.find((item) => item.key === 'ВидЗаявки_Key')
  const selectedKind = kindField ? keys[kindField.key] || values[kindField.key] || '' : ''
  const kindLabel = kindField?.options?.find((item) => item.value === selectedKind)?.label || ''
  const visibleFields = (() => {
    const shown = fields.filter(
      (field) => !field.for_kinds?.length || field.for_kinds.some((part) => kindLabel.includes(part))
    )
    if (schema.id === 'assignment' && !shown.some((field) => field.key === 'Статус')) {
      return [ASSIGNMENT_STATUS_FIELD, ...shown]
    }
    return shown
  })()
  const missing = missingFields(visibleFields, values)
  const missingKeys = new Set(missing.map((field) => field.key))
  const existingFiles = card?.files || []
  const basisTargets = (schema.basis_targets || []).filter((target) => schemas.some((item) => item.id === target.id))

  const markChanged = (key: string): void => {
    setChanged((current) => (current.includes(key) ? current : [...current, key]))
    setPending(null)
    setNotice('')
  }

  const setValue = (key: string, value: string): void => {
    setValues((current) => ({ ...current, [key]: value }))
    setKeys((current) => {
      if (!(key in current)) return current
      const next = { ...current }
      delete next[key]
      return next
    })
    setAutofilled((current) => current.filter((item) => item !== key))
    markChanged(key)
  }

  const clearAutofill = (): void => {
    const base = initialValues(schema, erpActorFio(user))
    setValues((current) => {
      const next = { ...current }
      for (const key of autofilled) next[key] = base[key] || ''
      return next
    })
    setKeys((current) => Object.fromEntries(Object.entries(current).filter(([key]) => !autofilled.includes(key))))
    setAutofilled([])
  }

  const updateTable = (tableKey: string, update: (rows: Row[]) => Row[]): void => {
    setTables((current) => ({ ...current, [tableKey]: update(current[tableKey] || []) }))
    markChanged(tableKey)
  }

  const patchRow = (tableKey: string, rowKey: string, column: string, value: string): void => {
    updateTable(tableKey, (rows) =>
      rows.map((row) => {
        if (row.id !== rowKey) return row
        const refs = { ...row.keys }
        delete refs[column]
        return { ...row, cells: { ...row.cells, [column]: value }, keys: refs }
      })
    )
  }

  const addFiles = async (list: FileList | File[], rowId = ''): Promise<void> => {
    if (!schema.files) return
    const problems: string[] = []
    const accepted: DocflowUploadFile[] = []
    for (const file of Array.from(list)) {
      if (file.size > maxBytes) problems.push(`«${file.name}» больше ${schema.max_file_mb || 20} МБ`)
      else if (!file.size) problems.push(`«${file.name}» пустой`)
      else {
        try {
          accepted.push(await readUploadFile(file))
        } catch (err) {
          problems.push(err instanceof Error ? err.message : `«${file.name}» не прочитан`)
        }
      }
    }
    const names = new Set(files.map((file) => file.name))
    const merged = [...files, ...accepted.filter((file) => !names.has(file.name))]
    if (merged.length > maxFiles) problems.push(`Не больше ${maxFiles} файлов за раз`)
    const kept = merged.slice(0, maxFiles)
    setFiles(kept)
    if (rowId && accepted.length) {
      const added = accepted.map((file) => file.name).filter((name) => kept.some((file) => file.name === name))
      setRowFiles((current) => ({
        ...current,
        [rowId]: [...new Set([...(current[rowId] || []), ...added])]
      }))
    }
    setError(problems.join('; '))
    setNotice('')
    if (!accepted.length) return
    if (rowId && !editing) return
    if (!rowId) setTab('files')
    if (editing) setPending('attach')
  }

  const payloadValues = (): Record<string, string> =>
    Object.fromEntries(
      visibleFields.map((field) => [
        field.key,
        keys[field.key] || values[field.key] || (field.key === 'Статус' ? card?.status || '' : '')
      ])
    )

  const payloadTables = (): Record<string, Record<string, string>[]> =>
    Object.fromEntries(
      schema.tables.map((table) => [
        table.key,
        (tables[table.key] || [])
          .map((row) =>
            Object.fromEntries(table.columns.map((column) => [column.key, row.keys[column.key] || row.cells[column.key] || '']))
          )
          .filter((row) => Object.values(row).some((value) => value.trim()))
      ])
    )

  const askSave = (close: boolean): void => {
    if (editing && !changed.length) {
      if (close) onClose()
      else setNotice('Изменений нет — записывать нечего')
      return
    }
    if (missing.length) {
      setShowMissing(true)
      setTab('main')
      setError(`Заполните: ${missing.map((field) => field.label).join(', ')}`)
      return
    }
    setError('')
    setPending(close ? 'save-close' : 'save')
  }

  async function save(close: boolean, post = false): Promise<void> {
    if (!request || !schema) return
    setBusy(true)
    setError('')
    try {
      if (request.mode === 'create') {
        let uploadFiles = files
        if (schema.id === 'outgoing') {
          const subject = (values.ТемаСлужебнойЗаписки || '').trim()
          const letterBody = (values.Содержание || '').trim()
          const draft: Record<string, string> = {
            ...payloadValues(),
            ТемаСлужебнойЗаписки: subject,
            Содержание: letterBody
          }
          const email = (draft.EmailПолучателяПисьма || '').trim()
          if (!email.includes('@')) {
            setError('Укажите email получателя — на него уйдёт письмо, и оно прикрепится к документу')
            setPending(null)
            return
          }
          if (!letterBody) {
            setError('Укажите содержание — этот текст будет в письме')
            setPending(null)
            return
          }
          const phones = await loadOutgoingPhones(user)
          const mailSlug = turboNameMailSlug(user)
          const sender = {
            fio: erpActorFio(user),
            position: (user?.position || '').trim(),
            from_email: mailSlug ? `${mailSlug}@${TURBO_DON_MAIL_DOMAIN}` : '',
            work_phone: phones.work_phone,
            mobile_phone: phones.mobile_phone
          }
          const existing = request.outgoingMail
          if (existing) {
            if (!existing.entryId) {
              setError('У этого письма нет карточки Outlook, файл .msg прикрепить нельзя')
              setPending(null)
              return
            }
            const saved = await saveOutlookMessageFile(user, existing.entryId)
            if (!saved.ok) {
              setError(saved.error)
              setPending(null)
              return
            }
            uploadFiles = [...files.filter((file) => file.name !== saved.file.name), saved.file]
          } else {
            const sent = await sendOutgoingLetter(user, { to: email, subject, body: letterBody, sender })
            if (!sent.ok) {
              setError(sent.error)
              setPending(null)
              return
            }
            if (sent.fromEmail.includes('@')) sender.from_email = sent.fromEmail
            uploadFiles = [...files.filter((file) => file.name !== sent.file.name), sent.file]
          }
          const result = await createDocflowDocument(
            user,
            schema.id,
            draft,
            payloadTables(),
            uploadFiles,
            request.prefill?.basis || null,
            post,
            letterhead,
            sender
          )
          if (result.ok) {
            setEmailHints((current) => (current.some((item) => item.toLowerCase() === email.toLowerCase()) ? current : [...current, email]))
          }
          if (!result.ok) {
            setError(result.error)
            setPending(null)
            return
          }
          if (!request.prefill) rememberLastValues(user.id, schema, values)
          onSaved(result.summary)
          if (close) onClose()
          else onRequest({ mode: 'edit', kind: schema.id, refKey: result.refKey })
          return
        }
        const result = await createDocflowDocument(
          user,
          schema.id,
          payloadValues(),
          payloadTables(),
          uploadFiles,
          request.prefill?.basis || null,
          post,
          false
        )
        if (result.ok && schema.id === 'outgoing') {
          const email = (payloadValues().EmailПолучателяПисьма || '').trim()
          if (email.includes('@')) {
            setEmailHints((current) => (current.some((item) => item.toLowerCase() === email.toLowerCase()) ? current : [...current, email]))
          }
        }
        if (!result.ok) {
          setError(result.error)
          setPending(null)
          return
        }
        if (!request.prefill) rememberLastValues(user.id, schema, values)
        onSaved(result.summary)
        if (close) onClose()
        else onRequest({ mode: 'edit', kind: schema.id, refKey: result.refKey })
        return
      }
      const result = await updateDocflowDocument(
        user,
        schema.id,
        request.refKey,
        payloadValues(),
        changed,
        payloadTables()
      )
      if (!result.ok) {
        setError(result.error)
        setPending(null)
        return
      }
      if (post) {
        const posted = await postDocflowDocument(user, schema.id, request.refKey)
        if (!posted.ok) {
          setError(posted.error)
          setPending(null)
          setReload((value) => value + 1)
          return
        }
        onSaved(posted.summary)
        if (close) onClose()
        else {
          setNotice(posted.summary)
          setPending(null)
          setReload((value) => value + 1)
        }
        return
      }
      onSaved(result.summary)
      if (close) onClose()
      else {
        setNotice(result.summary)
        setPending(null)
        setReload((value) => value + 1)
      }
    } finally {
      setBusy(false)
    }
  }

  async function attach(): Promise<void> {
    if (request?.mode !== 'edit' || !files.length) return
    setBusy(true)
    setError('')
    try {
      const result = await attachDocflowFiles(user, request.kind, request.refKey, files)
      if (!result.ok) {
        setError(result.error)
        setPending(null)
        return
      }
      setFiles((current) => current.filter((file) => result.failedFiles.includes(file.name)))
      setNotice(result.summary)
      setPending(null)
      setReload((value) => value + 1)
    } finally {
      setBusy(false)
    }
  }

  async function createFrom(target: DocflowKindId): Promise<void> {
    if (request?.mode !== 'edit') return
    setBasisOpen(false)
    setBusy(true)
    setError('')
    try {
      const filled = await docflowBasisValues(user, request.kind, request.refKey, target)
      onRequest({ mode: 'create', kind: target, prefill: filled })
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось заполнить документ')
    } finally {
      setBusy(false)
    }
  }

  const tryClose = (): void => {
    if (busy) return
    if (dirty && editing) setPending('close')
    else onClose()
  }

  const renderField = (field: DocflowField, wide = false): React.JSX.Element => {
    const invalid = showMissing && missingKeys.has(field.key)
    return (
      <div
        key={field.key}
        className={`df1c-row${wide ? ' df1c-row--wide' : ''}${invalid ? ' is-invalid' : ''}${
          field.required && !readOnly ? ' is-required' : ''
        }${autofilled.includes(field.key) ? ' is-autofilled' : ''}${changed.includes(field.key) && editing ? ' is-changed' : ''}`}
      >
        <label className="df1c-label" title={field.required ? 'Обязательное поле' : undefined}>
          {field.label}:
        </label>
        <div className="df1c-control">
          <FieldInput
            user={user}
            kind={schema.id}
            field={field}
            value={values[field.key] || (field.key === 'Статус' ? card?.status || '' : '')}
            userHints={userHints}
            usersReady={usersReady}
            emailHints={emailHints}
            readOnly={readOnly}
            onChange={(value) => setValue(field.key, value)}
          />
        </div>
      </div>
    )
  }

  const left = visibleFields.filter((field) => (field.side || 'left') === 'left')
  const right = visibleFields.filter((field) => field.side === 'right')
  const wide = visibleFields.filter((field) => field.side === 'wide')
  const topic =
    values.ТемаСлужебнойЗаписки || values.theme || values.Заголовок || values.ОЧем || values.НазначениеПлатежа || ''
  const basisLabel = prefill?.label || card?.basisLabel || ''
  const statusOnly = readOnly && schema.id === 'assignment' && changed.length === 1 && changed[0] === 'Статус'
  const statusField = visibleFields.find((field) => field.key === 'Статус')
  const statusText = statusField
    ? displayValue(statusField, values.Статус || card?.status || '')
    : card?.status || ''
  const changedLabels = visibleFields.filter((field) => changed.includes(field.key)).map((field) => field.label)
  changedLabels.push(...schema.tables.filter((table) => changed.includes(table.key)).map((table) => table.label))

  const title = editing
    ? card
      ? `${schema.title} ${card.number}${card.date ? ` от ${dateLabel(card.date)}` : ''}`
      : schema.title
    : `${schema.title} (${prefill ? (prefill.copy ? 'копия' : 'создание на основании') : 'создание'})`

  const confirmText =
    pending === 'attach'
      ? `Прикрепить к документу ${card?.number || ''} файлов: ${files.length}?`
      : pending === 'close'
        ? 'Данные были изменены. Закрыть без записи?'
        : pending === 'post' || pending === 'post-close'
          ? `Провести документ${pending === 'post-close' ? ' и закрыть форму' : ''}${
              files.length && !editing ? `, файлов: ${files.length}` : ''
            }?`
          : editing
            ? statusOnly
              ? `Записать статус «${statusText}»? Проведение поручения не меняется.`
              : `Записать изменения (${changedLabels.slice(0, 4).join(', ')}${changedLabels.length > 4 ? '…' : ''})${
                  card?.posted ? '. Документ будет перепроведён, согласование может запуститься заново' : ''
                }?`
            : `Записать черновик${topic ? ` «${topic.trim().slice(0, 60)}»` : ''}${
                schema.id === 'outgoing' && letterhead ? ', с фирменным бланком' : ''
              }${files.length ? `, файлов: ${files.length}` : ''}${
                schema.id === 'outgoing' ? '. Письмо уйдёт на email получателя и прикрепится файлом .msg' : ''
              }?`

  return createPortal(
    <div className="modal-overlay df1c-overlay" onClick={tryClose} role="presentation">
      <div
        className={`df1c-window${dragging ? ' is-dragging' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(event) => {
          event.stopPropagation()
          if (basisOpen) setBasisOpen(false)
        }}
        onDragOver={(event) => {
          if (!schema.files || !event.dataTransfer.types.includes('Files') || (editing && !card)) return
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={(event) => {
          if (event.currentTarget.contains(event.relatedTarget as Node | null)) return
          setDragging(false)
        }}
        onDrop={(event) => {
          if (!schema.files || (editing && !card)) return
          event.preventDefault()
          setDragging(false)
          void addFiles(event.dataTransfer.files)
        }}
      >
        <header className="df1c-title">
          <h2 id={titleId}>
            {title}
            {card?.deleted ? <span className="df1c-badge is-deleted">помечен на удаление</span> : null}
            {card && !card.deleted && card.posted ? <span className="df1c-badge is-posted">проведён</span> : null}
            {card && !card.deleted && !card.posted ? <span className="df1c-badge">черновик</span> : null}
            {statusText ? <span className="df1c-badge is-status">{statusText}</span> : null}
          </h2>
          <button type="button" className="df1c-close" title="Закрыть" disabled={busy} onClick={tryClose}>
            <X size={18} aria-hidden />
          </button>
        </header>

        <nav className="df1c-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'main'}
            className={tab === 'main' ? 'is-active' : ''}
            onClick={() => setTab('main')}
          >
            Основное
          </button>
          {schema.files ? (
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'files'}
              className={tab === 'files' ? 'is-active' : ''}
              onClick={() => setTab('files')}
            >
              Файлы{existingFiles.length + files.length ? ` (${existingFiles.length + files.length})` : ''}
            </button>
          ) : null}
        </nav>

        <div className="df1c-toolbar">
          {pending ? (
            <div className="df1c-confirm">
              <span>{confirmText}</span>
              <button
                type="button"
                className="df1c-btn df1c-btn--primary"
                disabled={busy}
                onClick={() => {
                  if (pending === 'attach') void attach()
                  else if (pending === 'close') onClose()
                  else void save(pending === 'save-close' || pending === 'post-close', pending === 'post' || pending === 'post-close')
                }}
              >
                {busy
                  ? pending === 'post' || pending === 'post-close'
                    ? 'Проводим…'
                    : 'Записываем…'
                  : pending === 'close'
                    ? 'Закрыть без записи'
                    : pending === 'attach'
                      ? 'Прикрепить'
                      : pending === 'post'
                        ? 'Провести'
                        : pending === 'post-close'
                          ? 'Провести и закрыть'
                          : 'Записать'}
              </button>
              <button
                type="button"
                className="df1c-btn"
                disabled={busy}
                onClick={() => {
                  if (pending === 'attach') setFiles([])
                  setPending(null)
                }}
              >
                {pending === 'attach' ? 'Не прикреплять' : 'Вернуться'}
              </button>
            </div>
          ) : (
            <>
              {!readOnly || statusOnly ? (
                <button type="button" className="df1c-btn df1c-btn--primary" disabled={busy || cardLoading} onClick={() => askSave(false)}>
                  Записать
                </button>
              ) : null}
              {!readOnly ? (
                schema.base === 'erp' ? (
                    <>
                      <button
                        type="button"
                        className="df1c-btn"
                        disabled={busy || cardLoading}
                        onClick={() => {
                          if (editing && !changed.length) {
                            setPending('post')
                            return
                          }
                          if (missing.length) {
                            setShowMissing(true)
                            setTab('main')
                            setError(`Заполните: ${missing.map((field) => field.label).join(', ')}`)
                            return
                          }
                          setError('')
                          setPending('post')
                        }}
                      >
                        Провести
                      </button>
                      <button
                        type="button"
                        className="df1c-btn"
                        disabled={busy || cardLoading}
                        onClick={() => {
                          if (missing.length) {
                            setShowMissing(true)
                            setTab('main')
                            setError(`Заполните: ${missing.map((field) => field.label).join(', ')}`)
                            return
                          }
                          setError('')
                          setPending('post-close')
                        }}
                      >
                        Провести и закрыть
                      </button>
                    </>
                  ) : (
                    <button type="button" className="df1c-btn" disabled={busy || cardLoading} onClick={() => askSave(true)}>
                      Записать и закрыть
                    </button>
                  )
              ) : null}
              {editing && card && basisTargets.length ? (
                <div className="df1c-menu-wrap">
                  <button
                    type="button"
                    className="df1c-btn"
                    disabled={busy || changed.length > 0}
                    title={changed.length ? 'Сначала запишите изменения' : 'Создать новый документ, заполненный из этого'}
                    onClick={(event) => {
                      event.stopPropagation()
                      setBasisOpen((value) => !value)
                    }}
                  >
                    <FilePlus2 size={14} aria-hidden /> Создать на основании <ChevronDown size={13} aria-hidden />
                  </button>
                  {basisOpen ? (
                    <ul className="df1c-menu" role="menu">
                      {basisTargets.map((target) => (
                        <li key={target.id}>
                          <button type="button" role="menuitem" onClick={() => void createFrom(target.id)}>
                            {target.title}
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              ) : null}
              {editing && card && schema.copy ? (
                <button
                  type="button"
                  className="df1c-btn"
                  disabled={busy || changed.length > 0}
                  title={changed.length ? 'Сначала запишите изменения' : 'Новый документ с теми же реквизитами'}
                  onClick={() => void createFrom(schema.id)}
                >
                  <Copy size={14} aria-hidden /> Скопировать
                </button>
              ) : null}
              {schema.files && (!editing || (card && !card.deleted)) ? (
                <button type="button" className="df1c-btn" disabled={busy} onClick={() => { fileTargetRow.current = ''; fileInputRef.current?.click() }}>
                  <Paperclip size={14} aria-hidden /> Прикрепить файл
                </button>
              ) : null}
              {card?.webUrl ? (
                <button
                  type="button"
                  className="df1c-btn"
                  title="Открыть этот документ в веб-клиенте 1С"
                  onClick={() => window.open(card.webUrl, '_blank', 'noopener,noreferrer')}
                >
                  <ExternalLink size={14} aria-hidden /> Открыть в 1С
                </button>
              ) : null}
              {editing ? (
                <button
                  type="button"
                  className="df1c-icon-btn df1c-refresh"
                  title="Перечитать из 1С"
                  disabled={busy || cardLoading}
                  onClick={() => (changed.length ? setPending('close') : setReload((value) => value + 1))}
                >
                  <RefreshCw size={14} aria-hidden />
                </button>
              ) : null}
              <button type="button" className="df1c-btn" disabled={busy} onClick={tryClose}>
                {editing ? 'Закрыть' : 'Отмена'}
              </button>
              {autofilled.length && !editing ? (
                <span className="df1c-autofill-note">
                  {prefill ? (prefill.copy ? 'Скопировано из документа' : 'Заполнено из основания') : 'Заполнено как в прошлом документе'}
                  <button type="button" onClick={clearAutofill}>
                    очистить
                  </button>
                </span>
              ) : null}
            </>
          )}
        </div>

        <input
          ref={fileInputRef}
          type="file"
          multiple
          hidden
          onChange={(event) => {
            if (event.target.files?.length) void addFiles(event.target.files, fileTargetRow.current)
            fileTargetRow.current = ''
            event.target.value = ''
          }}
        />

        {error ? <p className="df1c-error">{error}</p> : null}
        {notice && !error ? <p className="df1c-notice">{notice}</p> : null}
        {readOnly && card?.readonlyReason ? (
          <p className="df1c-readonly-banner">
            <Lock size={14} aria-hidden /> {card.readonlyReason}
          </p>
        ) : null}
        {!readOnly && card?.editWarning ? <p className="df1c-readonly-banner">{card.editWarning}</p> : null}

        <div className="df1c-body">
          {editing && cardLoading && !card ? (
            <p className="df1c-muted df1c-loading">Открываем документ из 1С…</p>
          ) : editing && !card ? (
            <p className="df1c-muted df1c-loading">
              Документ не открылся.{' '}
              <button type="button" className="df1c-link" onClick={() => setReload((value) => value + 1)}>
                Повторить
              </button>
            </p>
          ) : tab === 'main' ? (
            <>
              <div className="df1c-columns">
                <div className="df1c-col">
                  <div className="df1c-row">
                    <label className="df1c-label">Номер:</label>
                    <div className="df1c-control df1c-inline">
                      <input
                        className="df1c-input df1c-readonly"
                        value={card ? card.number || '—' : 'присвоит 1С'}
                        readOnly
                        tabIndex={-1}
                      />
                      <span className="df1c-inline-label">от:</span>
                      <input
                        className="df1c-input df1c-readonly"
                        value={card ? dateLabel(card.date) : openedAt}
                        readOnly
                        tabIndex={-1}
                      />
                    </div>
                  </div>
                  {basisLabel ? (
                    <div className="df1c-row">
                      <label className="df1c-label">Документ-основание:</label>
                      <div className="df1c-control">
                        <input className="df1c-input df1c-readonly" value={basisLabel} readOnly tabIndex={-1} />
                      </div>
                    </div>
                  ) : null}
                  {left.map((field) => renderField(field))}
                </div>
                <div className="df1c-col">{right.map((field) => renderField(field))}</div>
              </div>
              {wide.map((field) => renderField(field, true))}

              {schema.tables.map((table) => (
                <section
                  key={table.key}
                  className={`df1c-table${schema.id === 'assignment' && table.key === 'Поручения' ? ' is-assignment' : ''}${changed.includes(table.key) && editing ? ' is-changed' : ''}`}
                >
                  <div className="df1c-table-head">
                    <h3>{table.label}</h3>
                    {!readOnly ? (
                      <button
                        type="button"
                        className="df1c-btn"
                        onClick={() =>
                          updateTable(table.key, (rows) => [
                            ...rows,
                            schema.id === 'assignment' ? assignmentRow(erpActorFio(user)) : newRow()
                          ])
                        }
                      >
                        <Plus size={14} aria-hidden /> Добавить
                      </button>
                    ) : null}
                  </div>
                  {(tables[table.key] || []).length ? (
                    <table>
                      <thead>
                        <tr>
                          <th className="df1c-num">N</th>
                          {table.columns.map((column) => (
                            <th
                              key={column.key}
                              className={columnClass(column)}
                            >
                              {column.label}
                            </th>
                          ))}
                          {schema.files && table.key === 'Поручения' ? <th className="df1c-col-file">Файл</th> : null}
                          {!readOnly ? <th className="df1c-col-delete" /> : null}
                        </tr>
                      </thead>
                      <tbody>
                        {(tables[table.key] || []).map((row, index) => (
                          <tr key={row.id}>
                            <td className="df1c-num">{index + 1}</td>
                            {table.columns.map((column) => (
                              <td
                                key={column.key}
                                className={columnClass(column)}
                              >
                                <FieldInput
                                  user={user}
                                  kind={schema.id}
                                  field={
                                    schema.id === 'assignment' && column.key === 'Приоритет'
                                      ? { ...column, type: 'enum', options: ASSIGNMENT_PRIORITIES }
                                      : column
                                  }
                                  value={row.cells[column.key] || ''}
                                  userHints={userHints}
                                  usersReady={usersReady}
                                  emailHints={emailHints}
                                  readOnly={readOnly}
                                  onChange={(value) => patchRow(table.key, row.id, column.key, value)}
                                />
                              </td>
                            ))}
                            {schema.files && table.key === 'Поручения' ? (
                              <td className="df1c-col-file">
                                <div className="df1c-task-files">
                                  {(rowFiles[row.id] || []).map((name) => (
                                    <span key={name} className="df1c-file-name" title={name}>
                                      {name}
                                    </span>
                                  ))}
                                  {readOnly ? null : (
                                    <button
                                      type="button"
                                      className="df1c-btn df1c-btn--tiny"
                                      title="Файл запишется в поручение — его можно прикрепить к задаче исполнителя"
                                      onClick={() => {
                                        fileTargetRow.current = row.id
                                        fileInputRef.current?.click()
                                      }}
                                    >
                                      <Paperclip size={13} aria-hidden /> Файл
                                    </button>
                                  )}
                                </div>
                              </td>
                            ) : null}
                            {!readOnly ? (
                              <td className="df1c-col-delete">
                                <button
                                  type="button"
                                  className="df1c-icon-btn"
                                  title="Удалить строку"
                                  onClick={() => {
                                    setRowFiles((current) => {
                                      const next = { ...current }
                                      delete next[row.id]
                                      return next
                                    })
                                    updateTable(table.key, (rows) => rows.filter((item) => item.id !== row.id))
                                  }}
                                >
                                  <Trash2 size={14} aria-hidden />
                                </button>
                              </td>
                            ) : null}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    <p className="df1c-muted">
                      {editing
                        ? 'Строк нет.'
                        : schema.id === 'assignment'
                          ? 'Строк нет — 1С получит одно мероприятие с темой поручения.'
                          : 'Строк нет — 1С получит одну строку на всю сумму документа.'}
                    </p>
                  )}
                  {schema.id === 'assignment' && table.key === 'Поручения' && !readOnly ? (
                    <p className="df1c-muted">
                      Исполнитель и проверяющий выбираются из тех же ФИО, что и при входе. У каждого мероприятия свой
                      проверяющий: от его имени уходит задача «Исполнить», и он же её проверяет. Пустое поле оставляет
                      прежнее: задачу отправляет вошедший, проверяет руководитель поручения.
                    </p>
                  ) : null}
                </section>
              ))}

              {schema.base === 'do' ? (
                <p className="df1c-muted">
                  Документ Документооборота записывается под вашей учёткой. Файлы и маршрут согласования — в самой 1С.
                </p>
              ) : editing ? (
                <p className="df1c-muted">
                  {card?.editable
                    ? '«Записать» сохраняет черновик. «Провести» проводит документ и оставляет форму. «Провести и закрыть» проводит и закрывает форму.'
                    : schema.id === 'assignment'
                      ? 'Реквизиты и мероприятия здесь только для просмотра. Статус меняется в списке справа, затем «Записать».'
                      : 'Проведённый документ здесь только для просмотра. Новый документ можно создать на основании или копированием.'}
                </p>
              ) : schema.id === 'outgoing' ? (
                <>
                  <label className="df1c-letterhead">
                    <input type="checkbox" checked={letterhead} onChange={(event) => setLetterhead(event.target.checked)} />
                    Приложить фирменный бланк: текст, email, подпись и логотип
                  </label>
                  {emailHints.length ? (
                    <datalist id="df1c-outgoing-emails">
                      {emailHints.map((email) => (
                        <option key={email} value={email} />
                      ))}
                    </datalist>
                  ) : null}
                  <p className="df1c-muted">
                    {request.mode === 'create' && request.outgoingMail
                      ? '«Записать» регистрирует это письмо исходящей в 1С и прикрепляет его файл .msg. Повторно оно не отправляется. На бланк попадает текст из «Содержание».'
                      : '«Записать» отправляет письмо: в текст попадает «Содержание», затем подпись и логотип. Тема остаётся темой. Письмо прикрепляется файлом .msg, документ сохраняется черновиком. «Провести» проводит его в 1С.'}
                  </p>
                </>
              ) : (
                <p className="df1c-muted">
                  «Записать» сохраняет черновик. «Провести» проводит документ и оставляет форму. «Провести и закрыть»
                  проводит и закрывает форму.
                </p>
              )}
            </>
          ) : (
            <div className="df1c-files">
              {!editing || (card && !card.deleted) ? (
                <button type="button" className="df1c-drop" onClick={() => { fileTargetRow.current = ''; fileInputRef.current?.click() }}>
                  <Upload size={22} aria-hidden />
                  <strong>Перетащите файлы сюда или нажмите, чтобы выбрать</strong>
                  <span>
                    До {maxFiles} файлов за раз, каждый до {schema.max_file_mb || 20} МБ.{' '}
                    {editing ? 'Прикрепятся к документу в 1С после подтверждения.' : 'Прикрепятся сразу после записи документа.'}{' '}
                    Этот файл потом можно прикрепить к задачам документа.
                  </span>
                </button>
              ) : null}
              {existingFiles.length ? (
                <>
                  <h3 className="df1c-files-head">В 1С</h3>
                  <ul className="df1c-file-list">
                    {existingFiles.map((file) => (
                      <li key={file.id}>
                        <FileText size={16} aria-hidden />
                        <button
                          type="button"
                          className="df1c-file-name df1c-link"
                          title="Открыть файл"
                          onClick={() =>
                            void openDocflowAttachment({
                              ...file,
                              entity: ATTACHED_FILES[schema.id as keyof typeof ATTACHED_FILES] || ''
                            }).catch((err: unknown) =>
                              setError(err instanceof Error ? err.message : 'Файл не открылся')
                            )
                          }
                        >
                          {file.extension && !file.name.toLowerCase().endsWith(`.${file.extension.toLowerCase()}`)
                            ? `${file.name}.${file.extension}`
                            : file.name}
                        </button>
                        {Number(file.size) ? <span className="df1c-muted">{formatFileSize(Number(file.size))}</span> : null}
                      </li>
                    ))}
                  </ul>
                </>
              ) : editing ? (
                <p className="df1c-muted">К документу в 1С файлы не прикреплены.</p>
              ) : null}
              {files.length ? (
                <>
                  {editing ? <h3 className="df1c-files-head">Новые — ещё не в 1С</h3> : null}
                  <ul className="df1c-file-list">
                    {files.map((file) => (
                      <li key={file.name} className="is-pending">
                        <FileText size={16} aria-hidden />
                        <span className="df1c-file-name" title={file.name}>
                          {file.name}
                        </span>
                        <span className="df1c-muted">{formatFileSize(file.size)}</span>
                        <button
                          type="button"
                          className="df1c-icon-btn"
                          title="Убрать файл"
                          onClick={() => {
                            const rest = files.filter((item) => item.name !== file.name)
                            setFiles(rest)
                            if (!rest.length && pending === 'attach') setPending(null)
                          }}
                        >
                          <Trash2 size={14} aria-hidden />
                        </button>
                      </li>
                    ))}
                  </ul>
                  {editing && pending !== 'attach' ? (
                    <button type="button" className="df1c-btn df1c-btn--primary" onClick={() => setPending('attach')}>
                      <Paperclip size={14} aria-hidden /> Прикрепить к документу ({files.length})
                    </button>
                  ) : null}
                </>
              ) : null}
            </div>
          )}
        </div>

        {pending === 'save' || pending === 'save-close' || pending === 'post' || pending === 'post-close' ? (
          <footer className="df1c-summary">
            {fields
              .filter((field) => (editing ? changed.includes(field.key) : (values[field.key] || '').trim()))
              .slice(0, 8)
              .map((field) => (
                <span key={field.key}>
                  <b>{field.label}:</b> {displayValue(field, values[field.key] || '').slice(0, 80) || '(очистить)'}
                </span>
              ))}
          </footer>
        ) : null}

        {dragging ? (
          <div className="df1c-drag-cover" aria-hidden>
            <Upload size={28} />
            Отпустите, чтобы прикрепить
          </div>
        ) : null}
      </div>
    </div>,
    document.body
  )
}
