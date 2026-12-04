import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { ApiError, type BpProcessView, type BpRecording, type BpSchemaField } from '../api/types'
import { apiPost } from '../agentPlatform/api/client'
import type { PlatformSession } from '../agentPlatform/api/types'
import { CREATE_CONFIG_ID } from '../agentPlatform/PlatformCreatePage'
import { ChevronLeft } from './BpProcessesPage'
import './bp.css'

interface BpProcessPageProps {
  processId: string
  title: string
  onBack: () => void
  /** Открыть формирование ИИ-агента — тот же экран, что после «+» в «Создать ИИ-агента». */
  onOpenAgentSession: (sessionId: string) => void
}

type Tab = 'gaps' | 'passport' | 'recordings' | 'knowledge' | 'instruction'

const TABS: { key: Tab; title: string }[] = [
  { key: 'gaps', title: 'Пробелы и вопросы' },
  { key: 'passport', title: 'Паспорт' },
  { key: 'recordings', title: 'Записи экрана' },
  { key: 'knowledge', title: 'Знания' },
  { key: 'instruction', title: 'Слои и согласование' }
]

const BASIS: Record<string, string> = {
  doc: 'Из документов',
  inferred: 'Выведено',
  missing: 'Нет данных',
  manual: 'Изменено вручную',
  observed: 'Из наблюдения'
}

const GAP_KINDS: Record<string, string> = {
  condition: 'Условие',
  decision: 'Кто решает',
  actor: 'Исполнитель',
  action: 'Как выполнить',
  reason: 'Зачем',
  input: 'Вход',
  output: 'Результат',
  system: 'Где, в какой системе',
  deadline: 'Срок',
  criteria: 'Критерий',
  exception: 'Исключение',
  alternative: 'Альтернативный маршрут'
}

const GAP_STATUS: Record<string, string> = {
  open: 'Не прояснён',
  answered: 'Есть ответ',
  closed: 'Закрыт',
  partial: 'Частично'
}

const DISCREPANCY_KINDS: Record<string, string> = {
  detail: 'Детализация',
  new_step: 'Новая операция',
  skip: 'Пропуск',
  contradiction: 'Противоречие',
  order: 'Смена порядка',
  branch: 'Ветвление',
  exception: 'Исключение',
  new_process: 'Новый процесс',
  responsibility: 'Смена ответственности',
  uncertainty: 'Неопределённость'
}

const CARD_STATUS: Record<string, string> = {
  from_regulation: 'По регламенту',
  awaiting_demo: 'Ждёт демонстрацию',
  observing: 'Идёт наблюдение',
  reconstructed: 'Факт собран',
  gaps_found: 'Есть расхождения',
  interview: 'Интервью',
  checking: 'Проверка веток',
  awaiting_approval: 'Ждёт утверждения',
  updated: 'Регламент обновлён',
  rejected: 'Предложение отклонено'
}

const PROPOSAL_STATUS: Record<string, string> = {
  pending: 'На согласовании',
  approved: 'Утверждено',
  applied: 'Внесено в регламент',
  rework: 'На доработку',
  rejected: 'Отклонено'
}

const BRANCH_COVERAGE: Record<string, string> = {
  shown: 'Показана',
  told: 'Рассказана',
  unexplored: 'Не исследована'
}

const ITEM_CATEGORIES: Record<string, string> = {
  fact: 'Наблюдаемый факт',
  explanation: 'Объяснение сотрудника',
  hypothesis: 'Предположение ИИ',
  rule: 'Подтверждённое правило'
}

let schemaCache: BpSchemaField[] | null = null

function formatDate(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit'
  }).format(date)
}

function formatDuration(ms: number): string {
  const total = Math.round((ms || 0) / 1000)
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

function formatClock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds || 0))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (hours) return `${hours}:${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
  return `${minutes}:${String(secs).padStart(2, '0')}`
}

function RecordingPlayer({ src, durationMs }: { src: string; durationMs: number }): React.JSX.Element {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [duration, setDuration] = useState(Math.max(0, durationMs / 1000))

  useEffect(() => {
    setPlaying(false)
    setTime(0)
    setDuration(Math.max(0, durationMs / 1000))
  }, [src, durationMs])

  function knownDuration(video: HTMLVideoElement): number {
    const fromFile = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0
    const fromSession = durationMs > 0 ? durationMs / 1000 : 0
    return Math.max(fromFile, fromSession, duration)
  }

  function toggle(): void {
    const video = videoRef.current
    if (!video) return
    if (video.paused) void video.play()
    else video.pause()
  }

  function seek(next: number): void {
    const video = videoRef.current
    if (!video) return
    const limit = knownDuration(video) || next
    const value = Math.min(Math.max(0, next), limit)
    video.currentTime = value
    setTime(value)
  }

  const length = Math.max(duration, 0.1)
  const progress = Math.min(100, (time / length) * 100)

  return (
    <div className="bp-player">
      <video
        key={src}
        ref={videoRef}
        className="bp-video"
        src={src}
        preload="metadata"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onTimeUpdate={(event) => setTime(event.currentTarget.currentTime || 0)}
        onLoadedMetadata={(event) => setDuration(knownDuration(event.currentTarget))}
        onDurationChange={(event) => setDuration(knownDuration(event.currentTarget))}
        onClick={toggle}
      />
      <div className="bp-player-bar">
        <button type="button" className="bp-player-play" onClick={toggle} aria-label={playing ? 'Пауза' : 'Смотреть'}>
          {playing ? '❚❚' : '▶'}
        </button>
        <span className="bp-player-time">{formatClock(time)}</span>
        <input
          className="bp-player-range"
          type="range"
          min={0}
          max={length}
          step={0.1}
          value={Math.min(time, length)}
          style={{ ['--p' as string]: `${progress}%` }}
          onChange={(event) => seek(Number(event.target.value))}
          aria-label="Прогресс просмотра"
        />
        <span className="bp-player-time">{formatClock(length === 0.1 && duration === 0 ? 0 : duration)}</span>
      </div>
    </div>
  )
}

function LayerColumn({ title, steps, empty }: { title: string; steps: { id: string; n: string; title: string; actor: string }[]; empty: string }): React.JSX.Element {
  return (
    <section className="bp-layer">
      <h3>{title}</h3>
      {steps.length ? (
        <ol>
          {steps.map((step) => (
            <li key={step.id}>
              {step.title}
              {step.actor ? ` — ${step.actor}` : ''}
            </li>
          ))}
        </ol>
      ) : (
        <p>{empty}</p>
      )}
    </section>
  )
}

function formatBytes(bytes: number): string {
  if (bytes > 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} МБ`
  if (bytes > 1024) return `${Math.round(bytes / 1024)} КБ`
  return `${bytes} Б`
}

export function BpProcessPage({ processId, title, onBack, onOpenAgentSession }: BpProcessPageProps): React.JSX.Element {
  const [view, setView] = useState<BpProcessView | null>(null)
  const [schema, setSchema] = useState<BpSchemaField[]>(schemaCache ?? [])
  const [tab, setTab] = useState<Tab>('gaps')
  const [error, setError] = useState('')
  const [action, setAction] = useState('')
  const [activity, setActivity] = useState('')
  const [recordingId, setRecordingId] = useState('')
  const [presentResult, setPresentResult] = useState(false)
  const [videoUrl, setVideoUrl] = useState('')
  const version = useRef(-1)
  const latestRecording = view?.recordings?.[0]?.id || ''

  useEffect(() => {
    if (tab !== 'recordings' || recordingId || !latestRecording) return
    setRecordingId(latestRecording)
  }, [tab, recordingId, latestRecording])

  const apply = useCallback((next: BpProcessView): void => {
    version.current = next.version
    setView(next)
    setActivity(next.activity)
  }, [])

  const load = useCallback(async (): Promise<void> => {
    try {
      apply(await api.bpProcess(processId))
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось открыть процесс')
    }
  }, [processId, apply])

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const opened = await api.bpOpenProcess(processId)
        if (!cancelled) apply(opened)
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : 'Не удалось подготовить процесс')
          void load()
        }
      }
    })()
    if (!schemaCache) {
      void api
        .bpSchema()
        .then((res) => {
          schemaCache = res.fields
          if (!cancelled) setSchema(res.fields)
        })
        .catch(() => undefined)
    }
    const timer = window.setInterval(async () => {
      try {
        const res = await api.bpVersion()
        setActivity(res.activity?.[processId] ?? '')
        if (res.version !== version.current) await load()
      } catch {
        /* keep the last known state while the backend is unreachable */
      }
    }, 1500)
    const offClosed = window.api.observe?.onClosed((payload) => {
      if (payload.error) setError(payload.error)
      setPresentResult(true)
      setTab('instruction')
      void load()
    }) ?? (() => undefined)
    return () => {
      cancelled = true
      window.clearInterval(timer)
      offClosed()
    }
  }, [processId, apply, load])

  useEffect(() => {
    if (!recordingId) {
      setVideoUrl('')
      return
    }
    void api.bpRecordingUrl(recordingId).then(setVideoUrl)
  }, [recordingId])

  async function run(label: string, fn: () => Promise<BpProcessView>): Promise<void> {
    setAction(label)
    setError('')
    try {
      apply(await fn())
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Не удалось выполнить действие')
    } finally {
      setAction('')
    }
  }

  async function startRecording(): Promise<void> {
    setError('')
    if (!window.api.observe) {
      setError('Запись экрана доступна только в настольном приложении')
      return
    }
    try {
      const res = await window.api.observe.open({
        processId,
        title: view?.card.name || title,
        token: api.getToken() || '',
        backendUrl: await api.bpBackendUrl()
      })
      if (!res.ok) setError(res.error || 'Не удалось открыть окно записи')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось открыть окно записи')
    }
  }

  // «Далее» после инструкции: агент платформы формирует ИИ-агента по паспорту, инструкции и снимкам экрана.
  async function createAgent(): Promise<void> {
    const linked = view?.discovery.agent?.sessionId
    if (linked) {
      onOpenAgentSession(linked)
      return
    }
    setAction('agent')
    setError('')
    try {
      const task = await api.bpAgentTask(processId)
      const created = await apiPost<PlatformSession>('/api/v1/platform/sessions', {
        source: 'custom',
        config_id: CREATE_CONFIG_ID,
        title: task.title,
        prompt: task.prompt,
        attachments: task.attachments
      })
      apply(await api.bpLinkAgent(processId, created.id, created.agent_id))
      onOpenAgentSession(created.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось запустить формирование агента')
    } finally {
      setAction('')
    }
  }

  async function download(kind: 'instruction' | 'passport'): Promise<void> {
    const code = view?.card.code || ''
    const ok =
      kind === 'instruction'
        ? await api.bpDownloadInstruction(processId, code)
        : await api.bpDownloadPassport(processId, code)
    if (!ok) setError('Файл не сохранён')
  }

  if (!view) {
    return (
      <div className="bp-page">
        <div className="bp-container">
          <button className="bp-back" type="button" onClick={onBack}>
            <ChevronLeft /> Процессы
          </button>
          <header className="bp-header">
            <h1 className="bp-title">{title}</h1>
          </header>
          {error ? (
            <div className="bp-alert">{error}</div>
          ) : (
            <div className="bp-loading">
              <span className="bp-spinner" />
            </div>
          )}
        </div>
      </div>
    )
  }

  const { card, passport, discovery } = view
  const recordings = view.recordings ?? []
  const passportBusy = card.passportStatus === 'running' || card.passportStatus === 'queued'
  const gapsBusy = discovery.gapsStatus === 'running'
  const openGaps = discovery.gaps.filter((gap) => gap.status === 'open' || gap.status === 'partial')
  const recording = recordings.find((item) => item.id === recordingId) || null
  const busy = card.busy || passportBusy || gapsBusy || Boolean(action)
  const hasPassport = Object.values(passport.fields || {}).some((item) => item.basis !== 'missing' && item.value.trim())
  const hasInstruction = Boolean(discovery.instruction?.markdown) && discovery.instruction?.approved !== false
  // Агента можно сформировать по одному паспорту; инструкция и снимки экрана добавятся, если есть запись.
  const canCreateAgent = (hasInstruction || hasPassport) && !passportBusy && discovery.instructionStatus !== 'running'
  const agentHint = discovery.agent
    ? 'Открыть ИИ-агента, сформированного по этому процессу'
    : hasInstruction
      ? 'Агент сформирует ИИ-агента по паспорту, инструкции и снимкам экрана — как при создании через «+»'
      : 'Агент сформирует ИИ-агента по паспорту. Порядок шагов, которого нет в паспорте, он уточнит у вас'

  function renderAgentButton(label: string): React.JSX.Element {
    return (
      <button className="bp-btn bp-instruction-go" type="button" disabled={busy} title={agentHint} onClick={() => void createAgent()}>
        {action === 'agent' ? 'Запускаем…' : discovery.agent ? 'К ИИ-агенту →' : label}
      </button>
    )
  }

  function renderFlow(): React.JSX.Element {
    if (passportBusy) {
      return (
        <div className="bp-flow run">
          <span className="bp-spinner" />
          <div>
            <div className="bp-flow-title">Заполняем паспорт процесса</div>
            <div className="bp-flow-hint">{activity || 'Агент собирает сведения из ваших документов'}</div>
          </div>
        </div>
      )
    }
    if (gapsBusy) {
      return (
        <div className="bp-flow run">
          <span className="bp-spinner" />
          <div>
            <div className="bp-flow-title">Ищем пробелы в инструкции</div>
            <div className="bp-flow-hint">{activity || 'Чего не хватает, чтобы выполнить процесс без вопросов'}</div>
          </div>
        </div>
      )
    }
    if (discovery.instructionStatus === 'running' || (presentResult && !discovery.instruction?.markdown && !discovery.instructionError)) {
      return (
        <div className="bp-flow run">
          <span className="bp-spinner" />
          <div>
            <div className="bp-flow-title">Собираем итоговый вариант</div>
            <div className="bp-flow-hint">{activity || 'Порядок из записи переносится в регламент'}</div>
          </div>
        </div>
      )
    }
    if (card.liveSession) {
      return (
        <div className="bp-flow live">
          <span className="bp-rec-dot" />
          <div>
            <div className="bp-flow-title">Идёт запись экрана</div>
            <div className="bp-flow-hint">ИИ смотрит, как вы выполняете процесс, и задаёт вопросы в окне записи</div>
          </div>
        </div>
      )
    }
    const failure = passport.status === 'error' ? passport.error : discovery.gapsError
    return (
      <div className="bp-flow">
        <div className="bp-flow-text">
          <div className="bp-flow-title">
            {openGaps.length
              ? `Осталось вопросов: ${openGaps.length}. Покажите процесс на экране`
              : discovery.gaps.length
                ? 'Все пробелы прояснены — можно собрать модель и инструкцию'
                : card.hasPassport
                  ? 'Покажите процесс на экране — ИИ задаст вопросы по ходу'
                  : 'Паспорт ещё не заполнен'}
          </div>
          <div className="bp-flow-hint">
            {failure ||
              (view?.hasGemini
                ? 'Во время записи ИИ видит экран, слышит вас и уточняет то, чего нет в документах. Видео сохранится — его можно будет пересмотреть.'
                : 'Для записи с ИИ на сервере не задан GEMINI_API_KEY.')}
          </div>
        </div>
        <div className="bp-flow-actions">
          {!card.hasPassport && (
            <button className="bp-btn secondary" type="button" disabled={busy} onClick={() => void run('passport', () => api.bpRefillPassport(processId))}>
              Заполнить паспорт
            </button>
          )}
          {card.hasPassport && !discovery.gaps.length && (
            <button className="bp-btn secondary" type="button" disabled={busy} onClick={() => void run('gaps', () => api.bpFindGaps(processId))}>
              Найти пробелы
            </button>
          )}
          <button
            className="bp-btn"
            type="button"
            disabled={busy || !view?.hasGemini || !card.hasPassport}
            onClick={() => void startRecording()}
          >
            Запустить запись экрана
          </button>
        </div>
      </div>
    )
  }

  function renderGaps(): React.JSX.Element {
    if (!discovery.gaps.length) {
      return <div className="bp-empty">{gapsBusy ? 'Агент ищет пробелы…' : 'Пробелы ещё не искали'}</div>
    }
    const questionByGap = new Map(discovery.questions.filter((q) => q.gap_id).map((q) => [q.gap_id as string, q]))
    return (
      <div className="bp-gap-list">
        {discovery.summary && <p className="bp-summary">{discovery.summary}</p>}
        {discovery.gaps.map((gap) => {
          const question = questionByGap.get(gap.id)
          return (
            <div key={gap.id} className={`bp-gap status-${gap.status}`}>
              <div className="bp-gap-top">
                <span className={`bp-gap-priority p-${gap.priority}`}>{gap.priority === 'high' ? 'Важно' : gap.priority === 'low' ? 'Мелочь' : 'Средне'}</span>
                <span className="bp-gap-kind">{GAP_KINDS[gap.kind] || gap.kind}</span>
                {gap.discrepancy && <span className="bp-gap-kind">{DISCREPANCY_KINDS[gap.discrepancy] || gap.discrepancy}</span>}
                {gap.step && <span className="bp-gap-step">{gap.step}</span>}
                <select
                  className="bp-gap-status"
                  value={gap.status}
                  disabled={busy}
                  onChange={(e) => void run('gap', () => api.bpSetGapStatus(processId, gap.id, e.target.value))}
                >
                  {Object.entries(GAP_STATUS).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="bp-gap-question">{gap.question || question?.text}</div>
              {gap.problem && <div className="bp-gap-problem">{gap.problem}</div>}
              {gap.quote && (
                <blockquote className="bp-gap-quote">
                  «{gap.quote}»{gap.source ? <span> — {gap.source}</span> : null}
                </blockquote>
              )}
              {gap.observe && <div className="bp-gap-observe">Что показать: {gap.observe}</div>}
              {(gap.resolution || question?.answer?.text) && (
                <div className="bp-gap-answer">{gap.resolution || question?.answer?.text}</div>
              )}
            </div>
          )
        })}
      </div>
    )
  }

  function renderPassport(): React.JSX.Element {
    const fields = passport.fields || {}
    if (!Object.keys(fields).length) {
      return <div className="bp-empty">{passportBusy ? 'Агент заполняет паспорт…' : 'Паспорт не заполнен'}</div>
    }
    const order = schema.length ? schema : Object.keys(fields).map((key) => ({ key, title: key, hint: '' }))
    return (
      <div className="bp-passport">
        <div className="bp-passport-actions">
          {passport.updated && <span>Обновлён {formatDate(passport.updated)}</span>}
          <button className="bp-btn secondary" type="button" disabled={busy} onClick={() => void run('passport', () => api.bpRefillPassport(processId))}>
            Перезаполнить
          </button>
          <button className="bp-btn secondary" type="button" onClick={() => void download('passport')}>
            Скачать DOCX
          </button>
          {canCreateAgent && renderAgentButton('Создать ИИ-агента →')}
        </div>
        <div className="bp-fields">
          {order.map((field) => {
            const item = fields[field.key]
            if (!item) return null
            return (
              <div key={field.key} className={`bp-field basis-${item.basis}`}>
                <div className="bp-field-title" title={field.hint}>
                  {field.title}
                </div>
                <div className="bp-field-value">{item.value}</div>
                <div className="bp-field-meta">
                  <span>{BASIS[item.basis] || item.basis}</span>
                  {item.source && <span>{item.source}</span>}
                </div>
              </div>
            )
          })}
        </div>
      </div>
    )
  }

  function renderRecording(item: BpRecording): React.JSX.Element {
    return (
      <div className="bp-recording-view">
        {item.hasVideo && videoUrl ? (
          <RecordingPlayer src={videoUrl} durationMs={item.durationMs} />
        ) : (
          <div className="bp-empty">{item.status === 'recording' ? 'Запись ещё идёт' : 'Видео не сохранилось'}</div>
        )}
        {item.dialog.length > 0 && (
          <div className="bp-dialog">
            {item.dialog.map((turn, index) => (
              <div key={index} className={`bp-turn ${turn.who === 'ai' ? 'ai' : 'me'}`}>
                <span className="bp-turn-who">{turn.who === 'ai' ? 'ИИ' : item.author || 'Вы'}</span>
                <span className="bp-turn-text">{turn.text}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    )
  }

  function renderRecordings(): React.JSX.Element {
    if (!recordings.length) return <div className="bp-empty">Записей пока нет</div>
    return (
      <div className="bp-recordings">
        <ul className="bp-recording-list">
          {recordings.map((item) => (
            <li key={item.id}>
              <button
                type="button"
                className={item.id === recordingId ? 'bp-recording-item active' : 'bp-recording-item'}
                onClick={() => setRecordingId(item.id)}
              >
                <span className="bp-recording-date">{formatDate(item.started)}</span>
                <span className="bp-recording-meta">
                  {item.status === 'recording' ? 'идёт запись' : formatDuration(item.durationMs)}
                  {item.bytes ? ` · ${formatBytes(item.bytes)}` : ''}
                </span>
              </button>
            </li>
          ))}
        </ul>
        {recording ? renderRecording(recording) : <div className="bp-empty">Выберите запись, чтобы пересмотреть</div>}
      </div>
    )
  }

  function renderKnowledge(): React.JSX.Element {
    if (!discovery.items.length) return <div className="bp-empty">Знания появятся после записи экрана</div>
    return (
      <div className="bp-items">
        {discovery.items.map((item) => (
          <div key={item.id} className={`bp-item cat-${item.category} status-${item.status}`}>
            <div className="bp-item-top">
              <span className="bp-item-cat">{ITEM_CATEGORIES[item.category] || item.category}</span>
              {item.author && <span>{item.author}</span>}
            </div>
            <div className="bp-item-text">{item.text}</div>
            <div className="bp-item-actions">
              {item.status !== 'confirmed' && (
                <button type="button" disabled={busy} onClick={() => void run('item', () => api.bpReviewItem(processId, item.id, 'confirm'))}>
                  Подтвердить
                </button>
              )}
              {item.status !== 'rejected' ? (
                <button type="button" disabled={busy} onClick={() => void run('item', () => api.bpReviewItem(processId, item.id, 'reject'))}>
                  Отклонить
                </button>
              ) : (
                <button type="button" disabled={busy} onClick={() => void run('item', () => api.bpReviewItem(processId, item.id, 'restore'))}>
                  Вернуть
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
    )
  }

  function renderOutcome(): React.JSX.Element | null {
    const instruction = discovery.instruction
    const text = instruction?.markdown || ''
    const writing =
      discovery.instructionStatus === 'running' ||
      (presentResult && discovery.instructionStatus !== 'done' && discovery.instructionStatus !== 'error' && !text)
    if (!writing && !text && !discovery.instructionError) return null
    return (
      <section className="bp-outcome">
        <h2>Итоговый вариант</h2>
        {writing ? (
          <p>Собираем порядок по вашей записи. Он появится здесь, когда регламент будет переписан.</p>
        ) : discovery.instructionError && !text ? (
          <p>{discovery.instructionError}</p>
        ) : (
          <>
            {instruction?.title && <h3>{instruction.title}</h3>}
            <pre>{text}</pre>
          </>
        )}
      </section>
    )
  }

  function renderInstruction(): React.JSX.Element {
    const instruction = discovery.instruction
    const approved = hasInstruction
    const documented = discovery.documented ?? []
    const actual = discovery.actual ?? []
    const proposed = discovery.proposed ?? []
    const branches = discovery.branches ?? []
    const proposals = discovery.proposals ?? []
    const schemeSteps = proposed.length ? proposed : actual
    const model = (discovery.model || {}) as {
      gateways?: { id?: string; after?: string; question?: string; branches?: { condition?: string; to?: string; outcome?: string }[] }[]
    }
    const gateways = model.gateways ?? []
    return (
      <div className="bp-instruction">
        <div className="bp-passport-actions bp-instruction-bar">
          <span className="bp-card-status">{CARD_STATUS[discovery.cardStatus] || 'По регламенту'}</span>
          <button className="bp-btn secondary" type="button" disabled={busy} onClick={() => void run('model', () => api.bpSynthesize(processId))}>
            {discovery.modelStatus === 'running' ? 'Собираем модель…' : 'Собрать модель процесса'}
          </button>
          <button
            className={proposals.length ? 'bp-btn secondary' : 'bp-btn'}
            type="button"
            disabled={busy}
            title="Собирает показанный порядок и переписывает им бизнес-процесс в регламенте"
            onClick={() => void run('instruction', () => api.bpBuildInstruction(processId))}
          >
            {discovery.instructionStatus === 'running' ? 'Переписываем регламент…' : 'Переписать регламент по записи'}
          </button>
          {approved && (
            <button className="bp-btn secondary" type="button" onClick={() => void download('instruction')}>
              Скачать DOCX
            </button>
          )}
          {canCreateAgent && renderAgentButton('Далее →')}
        </div>
        {(discovery.modelError || discovery.instructionError) && (
          <div className="bp-alert">{discovery.modelError || discovery.instructionError}</div>
        )}
        <div className="bp-layers">
          <LayerColumn title="Как было" steps={documented} empty="В регламенте нет этапов" />
          <LayerColumn title="Как есть" steps={actual} empty="Наблюдение ещё не собрано в шаги" />
          <LayerColumn title="Предложение" steps={proposed} empty="Появится, когда по записи соберётся новый порядок" />
        </div>
        {schemeSteps.length > 0 && (
          <div className="bp-scheme">
            <h3>Схема</h3>
            <ol>
              {schemeSteps.map((step) => {
                const gates = gateways.filter((gate) => gate.after === step.id)
                return (
                  <li key={step.id}>
                    <div>{step.title}{step.actor ? ` — ${step.actor}` : ''}</div>
                    {gates.map((gate) => (
                      <ul key={gate.id || gate.question}>
                        <li>{gate.question || 'Развилка'}</li>
                        {(gate.branches ?? []).map((branch, index) => (
                          <li key={`${gate.id}-${index}`}>
                            {branch.condition || 'Условие'}
                            {branch.to ? ` → ${branch.to}` : ''}
                            {branch.outcome ? ` — ${branch.outcome}` : ''}
                          </li>
                        ))}
                      </ul>
                    ))}
                  </li>
                )
              })}
            </ol>
          </div>
        )}
        {branches.length > 0 && (
          <ul className="bp-branches">
            {branches.map((branch) => (
              <li key={branch.id}>
                <span>{BRANCH_COVERAGE[branch.coverage] || branch.coverage}</span>
                {branch.condition}
              </li>
            ))}
          </ul>
        )}
        {proposals.length > 0 && (
          <div className="bp-proposals">
            {proposals.map((proposal) => (
              <article key={proposal.id} className="bp-proposal">
                <header>
                  <strong>{proposal.id}</strong>
                  <span>{DISCREPANCY_KINDS[proposal.kind] || proposal.kind}</span>
                  <span>{PROPOSAL_STATUS[proposal.status] || proposal.status}</span>
                </header>
                {proposal.current && <p>Сейчас: {proposal.current}</p>}
                {proposal.proposed && <p>Предлагается: {proposal.proposed}</p>}
                {proposal.reason && <p>{proposal.reason}</p>}
                {(proposal.timecode || proposal.evidence?.length > 0) && (
                  <p className="bp-proposal-evidence">
                    {proposal.timecode ? `Таймкод ${proposal.timecode} с` : ''}
                    {proposal.evidence?.length ? ` ${proposal.evidence.join(', ')}` : ''}
                  </p>
                )}
                {proposal.status === 'pending' && (
                  <div className="bp-proposal-actions">
                    <button type="button" disabled={busy} onClick={() => void run('proposal', () => api.bpDecideProposal(processId, proposal.id, 'approve'))}>
                      Утвердить
                    </button>
                    <button type="button" disabled={busy} onClick={() => void run('proposal', () => api.bpDecideProposal(processId, proposal.id, 'rework'))}>
                      На доработку
                    </button>
                    <button type="button" disabled={busy} onClick={() => void run('proposal', () => api.bpDecideProposal(processId, proposal.id, 'reject'))}>
                      Отклонить
                    </button>
                  </div>
                )}
              </article>
            ))}
          </div>
        )}
        {(discovery.compliance ?? []).map((note) => (
          <div key={`${note.proposal_id}-${note.time}`} className="bp-compliance">{note.text}</div>
        ))}
        {(discovery.journal ?? []).length > 0 && (
          <ol className="bp-journal">
            {(discovery.journal ?? []).map((entry, index) => (
              <li key={`${entry.ts}-${index}`}>
                {entry.offset_s} с{entry.step ? ` · ${entry.step}` : ''} — {entry.text}
              </li>
            ))}
          </ol>
        )}
        {approved && instruction ? (
          <div className="bp-instruction-text">
            <h3>{instruction.title}</h3>
            <pre>{instruction.markdown}</pre>
          </div>
        ) : (
          <div className="bp-empty">После окончания записи порядок в регламенте переписывается по тому, что показали.</div>
        )}
      </div>
    )
  }

  const counts: Partial<Record<Tab, number>> = {
    gaps: openGaps.length,
    recordings: recordings.length,
    knowledge: discovery.items.length
  }

  return (
    <div className="bp-page">
      <div className="bp-container">
        <button className="bp-back" type="button" onClick={onBack}>
          <ChevronLeft /> Процессы
        </button>
        <header className="bp-header">
          {(card.code || card.category) && <div className="bp-card-meta">{[card.code, card.category].filter(Boolean).join(' · ')}</div>}
          <h1 className="bp-title">{card.name || title}</h1>
          {card.summary && <p className="bp-subtitle">{card.summary}</p>}
        </header>

        {renderFlow()}
        {renderOutcome()}
        {error && <div className="bp-alert">{error}</div>}

        <div className="bp-tabs">
          {TABS.map((item) => (
            <button
              key={item.key}
              type="button"
              className={item.key === tab ? 'bp-tab active' : 'bp-tab'}
              onClick={() => setTab(item.key)}
            >
              {item.title}
              {counts[item.key] ? <span className="bp-tab-count">{counts[item.key]}</span> : null}
            </button>
          ))}
        </div>

        <div className="bp-tab-body">
          {tab === 'gaps' && renderGaps()}
          {tab === 'passport' && renderPassport()}
          {tab === 'recordings' && renderRecordings()}
          {tab === 'knowledge' && renderKnowledge()}
          {tab === 'instruction' && renderInstruction()}
        </div>
      </div>
    </div>
  )
}
