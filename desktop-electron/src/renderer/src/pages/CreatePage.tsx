import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { ApiError, type BpDocument, type BpState } from '../api/types'
import uploadIcon from '../assets/create-upload.png'
import aiIcon from '../assets/create-ai.png'

const ALLOWED = ['.docx', '.doc', '.pdf', '.xlsx', '.md', '.txt']

const DOC_STATUS: Record<string, string> = {
  extracting: 'Читаем текст…',
  extracted: 'Загружен',
  analyzing: 'Анализируется…',
  ready: 'Проанализирован',
  error: 'Ошибка'
}

interface CreatePageProps {
  onAnalyzeStarted: () => void
  onOpenProcesses: () => void
  onStartRegulationChat: () => void
  /** «+» → «Чат»: агент по описанию задачи. */
  onCreateAgent: () => void
  /** «+» → «Видео экрана»: агент по записи процесса на экране. */
  onCreateAgentFromScreen: () => void
  hasRegulationDraft?: boolean
  regulationDraftBusy?: boolean
  onResumeRegulationDraft?: () => void
  onRestartRegulationDraft?: () => void
  onOpenRegulationHistory?: () => void
  onOpenScreenWatch: () => void
}

interface PendingUpload {
  key: string
  name: string
}

function fileName(path: string): string {
  return path.split(/[\\/]/).pop() ?? path
}

function displayName(name: string): string {
  let text = name
  for (let i = 0; i < 2 && text.includes('%'); i += 1) {
    try {
      const next = decodeURIComponent(text)
      if (next === text) break
      text = next
    } catch {
      break
    }
  }
  return text
}

export function CreatePage({
  onAnalyzeStarted,
  onOpenProcesses,
  onStartRegulationChat,
  onCreateAgent,
  onCreateAgentFromScreen,
  hasRegulationDraft = false,
  regulationDraftBusy = false,
  onResumeRegulationDraft,
  onRestartRegulationDraft,
  onOpenRegulationHistory,
  onOpenScreenWatch
}: CreatePageProps): React.JSX.Element {
  const [hover, setHover] = useState(false)
  const [status, setStatus] = useState('')
  const [state, setState] = useState<BpState | null>(null)
  const [pending, setPending] = useState<PendingUpload[]>([])
  const [starting, setStarting] = useState(false)
  const [aiChoice, setAiChoice] = useState(false)
  const [plusOpen, setPlusOpen] = useState(false)
  const plusRef = useRef<HTMLDivElement>(null)
  const alive = useRef(true)

  useEffect(() => {
    if (!plusOpen) return
    const close = (event: MouseEvent | KeyboardEvent): void => {
      if (event instanceof KeyboardEvent ? event.key === 'Escape' : !plusRef.current?.contains(event.target as Node)) {
        setPlusOpen(false)
      }
    }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', close)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', close)
    }
  }, [plusOpen])

  const refresh = useCallback(async (): Promise<void> => {
    try {
      const next = await api.bpState()
      if (alive.current) {
        setState(next)
        setStatus('')
      }
    } catch (err) {
      if (!alive.current) return
      const raw = err instanceof ApiError ? err.message : ''
      const missing =
        err instanceof ApiError && (err.status === 404 || raw === 'Not Found')
      setStatus(
        missing
          ? 'Бэкенд запущен без анализа процессов. Перезапустите его и обновите окно.'
          : raw || 'Не удалось получить список документов'
      )
    }
  }, [])

  useEffect(() => {
    alive.current = true
    void refresh()
    return () => {
      alive.current = false
    }
  }, [refresh])

  const documents = state?.documents ?? []
  const extracting = documents.some((doc) => doc.status === 'extracting')
  const analyzing = state?.status === 'analyzing'

  useEffect(() => {
    if (!extracting && !analyzing) return
    const timer = window.setInterval(() => void refresh(), 1500)
    return () => window.clearInterval(timer)
  }, [extracting, analyzing, refresh])

  async function pickFiles(): Promise<void> {
    const paths = await window.api.openFile({
      title: 'Выберите документы',
      filters: [{ name: 'Документы', extensions: ['docx', 'doc', 'pdf', 'xlsx', 'md', 'txt'] }],
      properties: ['openFile', 'multiSelections']
    })
    if (paths.length) await uploadFiles(paths)
  }

  function isAllowed(path: string): boolean {
    const lower = path.toLowerCase()
    return ALLOWED.some((ext) => lower.endsWith(ext))
  }

  async function uploadFiles(paths: string[]): Promise<void> {
    const allowed = paths.filter(isAllowed)
    const rejected = paths.filter((path) => !isAllowed(path))
    setStatus(rejected.length ? `Пропущены неподдерживаемые файлы: ${rejected.map(fileName).join(', ')}` : '')
    const queue = allowed.map((path) => ({ key: `${Date.now()}-${Math.random()}`, name: fileName(path), path }))
    setPending((prev) => [...prev, ...queue.map(({ key, name }) => ({ key, name }))])
    const failed: string[] = []
    for (const item of queue) {
      try {
        const next = await api.bpUploadDocument(item.path)
        if (alive.current) setState(next)
      } catch (err) {
        failed.push(`${item.name}: ${err instanceof ApiError ? err.message : 'ошибка загрузки'}`)
      } finally {
        if (alive.current) setPending((prev) => prev.filter((p) => p.key !== item.key))
      }
    }
    if (failed.length && alive.current) setStatus(failed.join('\n'))
  }

  async function removeDocument(doc: BpDocument): Promise<void> {
    try {
      setState(await api.bpDeleteDocument(doc.id))
    } catch (err) {
      setStatus(err instanceof ApiError ? err.message : 'Не удалось удалить документ')
    }
  }

  async function next(): Promise<void> {
    setStarting(true)
    setStatus('')
    try {
      await api.bpAnalyze()
      onAnalyzeStarted()
    } catch (err) {
      setStatus(err instanceof ApiError ? err.message : 'Не удалось запустить анализ')
    } finally {
      if (alive.current) setStarting(false)
    }
  }

  function onDrop(e: React.DragEvent): void {
    e.preventDefault()
    e.stopPropagation()
    setHover(false)
    const files = Array.from(e.dataTransfer.files ?? [])
    if (!files.length) {
      setStatus('Не удалось прочитать файлы')
      return
    }
    const paths = files.map((file) => window.api.getPathForFile(file)).filter(Boolean)
    if (!paths.length) {
      setStatus('Не удалось получить путь к файлам. Выберите их через «выберите на компьютере».')
      return
    }
    void uploadFiles(paths)
  }

  const usable = documents.filter((doc) => doc.status !== 'error')
  const uploading = pending.length > 0
  const processCount = state?.processes.length ?? 0
  const canNext = usable.length > 0 && !uploading && !extracting && !starting
  const empty = !documents.length && !pending.length

  return (
    <div className="create-page">
      <div>
        <div className="create-head-row">
          <h1 className="page-title">Создать ИИ-агента</h1>
          <div className="create-plus" ref={plusRef}>
            <button
              type="button"
              className="create-new-agent"
              onClick={() => setPlusOpen((open) => !open)}
              aria-label="Новый ИИ-агент"
              aria-haspopup="menu"
              aria-expanded={plusOpen}
              title="Новый ИИ-агент: по описанию в чате или по записи экрана"
            >
              <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
                <path d="M12 5v14M5 12h14" />
              </svg>
            </button>
            {plusOpen && (
              <div className="create-plus-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setPlusOpen(false)
                    onCreateAgent()
                  }}
                >
                  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" />
                  </svg>
                  <span>
                    <strong>Чат</strong>
                    <small>Опишите задачу — ИИ составит план и выполнит его</small>
                  </span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setPlusOpen(false)
                    onCreateAgentFromScreen()
                  }}
                >
                  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <rect x="3" y="4" width="18" height="12" rx="2" />
                    <path d="M8 20h8M12 16v4" />
                    <circle cx="12" cy="10" r="2" fill="currentColor" />
                  </svg>
                  <span>
                    <strong>Видео экрана</strong>
                    <small>Покажите процесс на экране — ИИ разберёт его и создаст агента</small>
                  </span>
                </button>
              </div>
            )}
          </div>
        </div>
        <p className="page-subtitle">
          Загрузите свои документы — ИИ найдёт в них ваши бизнес-процессы и предложит их автоматизировать
        </p>
      </div>

      <div className="create-cards">
        <div className="option-card bp-upload-card">
          <div className="option-badge-row">
            {processCount > 0 && (
              <button className="history-link" type="button" onClick={onOpenProcesses}>
                Мои процессы · {processCount}
              </button>
            )}
          </div>
          {empty && (
            <div className="option-icon">
              <img src={uploadIcon} alt="" />
            </div>
          )}
          <h3>Загрузить документы</h3>
          {empty && (
            <p>Регламенты, СТО, инструкции, положения, приказы — всё, по чему вы работаете</p>
          )}
          <div className="bp-upload-body">
          <div
            className={`dropzone bp-dropzone${hover ? ' hover' : ''}${empty ? '' : ' compact'}`}
            onClick={() => void pickFiles()}
            onDragOver={(e) => {
              e.preventDefault()
              setHover(true)
            }}
            onDragLeave={() => setHover(false)}
            onDrop={onDrop}
          >
            <div className="dz-title">Перетащите файлы сюда</div>
            <div className="dz-hint">
              или{' '}
              <a
                onClick={(e) => {
                  e.preventDefault()
                  e.stopPropagation()
                  void pickFiles()
                }}
              >
                выберите на компьютере
              </a>
            </div>
            <div className="dz-formats">DOC, DOCX, PDF, XLSX, MD, TXT · можно несколько</div>
          </div>

          {!empty && (
            <ul className="bp-doc-list">
              {documents.map((doc) => (
                <li key={doc.id} className={`bp-doc-row status-${doc.status}`}>
                  <div className="bp-doc-main">
                    <div className="bp-doc-name" title={displayName(doc.name)}>
                      {displayName(doc.name)}
                    </div>
                    <div className="bp-doc-meta">
                      {doc.typeLabel && <span className="bp-doc-type">{doc.typeLabel}</span>}
                      <span>{doc.status === 'error' && doc.error ? doc.error : DOC_STATUS[doc.status] || doc.status}</span>
                      {doc.pages ? <span>{doc.pages} стр.</span> : null}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="bp-doc-remove"
                    title="Убрать документ"
                    aria-label="Убрать документ"
                    disabled={analyzing || doc.status === 'extracting'}
                    onClick={() => void removeDocument(doc)}
                  >
                    ×
                  </button>
                </li>
              ))}
              {pending.map((item) => (
                <li key={item.key} className="bp-doc-row status-extracting">
                  <div className="bp-doc-main">
                    <div className="bp-doc-name" title={item.name}>
                      {item.name}
                    </div>
                    <div className="bp-doc-meta">
                      <span>Загружается…</span>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}

          <div className="bp-upload-footer">
            <span className="bp-upload-count">
              {usable.length ? `Документов: ${usable.length}` : 'Нет документов'}
            </span>
            <button className="btn-primary" type="button" disabled={!canNext} onClick={() => void next()}>
              {analyzing ? 'Идёт анализ →' : starting ? 'Запускаем…' : 'Далее'}
            </button>
          </div>
          </div>
        </div>

        <div className="option-card">
          <div className="option-badge-row">
            <div className="badge-pill">Нет регламента?</div>
            <button className="history-link" type="button" onClick={onOpenRegulationHistory}>
              История
            </button>
          </div>
          <div className="option-icon">
            <img src={aiIcon} alt="" />
          </div>
          <h3>Создать с помощью ИИ</h3>
          <div className="option-card-mid">
            <p>Ответьте на несколько вопросов — ИИ поможет оформить регламент и подготовить агента</p>
            {hasRegulationDraft ? (
              <div className="create-ai-actions">
                <p className="create-ai-hint">
                  Черновик и история вопросов сохранены. Можно продолжить с того же места.
                </p>
                <button className="btn-primary" onClick={onResumeRegulationDraft || onStartRegulationChat}>
                  Продолжить черновик
                </button>
                <button
                  className="btn-ghost-dark"
                  type="button"
                  onClick={onRestartRegulationDraft}
                  disabled={regulationDraftBusy}
                >
                  Начать заново
                </button>
              </div>
            ) : aiChoice ? (
              <div className="create-ai-choice">
                <button className="btn-primary" type="button" onClick={onStartRegulationChat}>
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z" />
                  </svg>
                  Чат-бот
                </button>
                <button className="btn-primary" type="button" onClick={onOpenScreenWatch}>
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <rect x="3" y="4" width="18" height="12" rx="2" />
                    <path d="M8 20h8M12 16v4" />
                    <circle cx="12" cy="10" r="2" fill="currentColor" />
                  </svg>
                  Видео экрана
                </button>
              </div>
            ) : (
              <button className="btn-primary" onClick={() => setAiChoice(true)}>
                Создать регламент
              </button>
            )}
            {hasRegulationDraft && (
              <button className="create-ai-link" type="button" onClick={onOpenScreenWatch}>
                Или по видео экрана
              </button>
            )}
          </div>
        </div>
      </div>

      {status && <div className="status-line bp-status">{status}</div>}

      <p className="create-footer">
        Результаты анализа сохраняются — к процессам можно вернуться в любой момент
      </p>
    </div>
  )
}
