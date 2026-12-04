import { forwardRef, useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import {
  ApiError,
  type ScreenWatchCampaign,
  type ScreenWatchDocument,
  type ScreenWatchDocuments,
  type ScreenWatchState
} from '../api/types'
import { ChevronLeft } from './BpProcessesPage'
import './bp.css'
import './screenwatch.css'

type ScreenWatchStatus = Awaited<ReturnType<Window['api']['screenWatch']['status']>>

interface ScreenWatchPageProps {
  onBack: () => void
}

const PERIODS = [
  { days: 1, title: '1 день', hint: 'Запись идёт сегодня до выключения компьютера' },
  { days: 2, title: '2 дня', hint: 'Два дня, когда вы работаете за компьютером — пропуски не считаются' },
  { days: 5, title: '1 неделя', hint: 'Пять рабочих дней за компьютером' }
]
/** «Прочее» — своя дата окончания. */
const CUSTOM = 0
// Как MAX_UNTIL_DAYS на сервере.
const MAX_UNTIL_DAYS = 90

function isoDay(at: Date): string {
  return `${at.getFullYear()}-${String(at.getMonth() + 1).padStart(2, '0')}-${String(at.getDate()).padStart(2, '0')}`
}

function addDays(days: number): string {
  const at = new Date()
  at.setDate(at.getDate() + days)
  return isoDay(at)
}

const FRAGMENT_STATUS: Record<string, string> = {
  pending: 'ждёт расшифровки',
  queued: 'ждёт расшифровки',
  processing: 'расшифровывается',
  done: 'расшифрован',
  error: 'повтор позже',
  lost: 'файл потерян'
}

function message(err: unknown, fallback: string): string {
  return err instanceof ApiError && err.message ? err.message : fallback
}

export function dayLabel(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  if (!y || !m || !d) return day
  return new Date(y, m - 1, d).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', weekday: 'short' })
}

function timeLabel(iso: string): string {
  if (!iso) return ''
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  return at.toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function minutesLabel(total: number): string {
  const minutes = Math.round(total)
  if (minutes < 60) return `${minutes} мин`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest ? `${hours} ч ${rest} мин` : `${hours} ч`
}

function daysWord(n: number): string {
  if (n === 1) return 'день'
  return n >= 2 && n <= 4 ? 'дня' : 'дней'
}

function clock(value: string | number): string {
  if (!value) return ''
  const at = new Date(value)
  return Number.isNaN(at.getTime()) ? '' : at.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}

/** На записывающем компьютере пауза видна сразу, даже если нажатие ещё не дошло до сервера. */
function pauseOf(
  campaign: ScreenWatchCampaign,
  local: ScreenWatchStatus | null
): { paused: boolean; since: string; comment: string } {
  if (local && local.campaignId === campaign.id) {
    return {
      paused: local.paused,
      since: local.paused ? clock(local.pausedAt) : '',
      comment: local.paused ? local.pausedComment || '' : ''
    }
  }
  const open = campaign.pauses.find((pause) => !pause.to)
  return {
    paused: campaign.paused,
    since: campaign.paused ? clock(campaign.pausedAt) : '',
    comment: campaign.paused ? open?.comment || '' : ''
  }
}

/** Запись остановлена до завтра. На записывающем компьютере — по нему, иначе по серверу. */
function restingOf(campaign: ScreenWatchCampaign, local: ScreenWatchStatus | null): boolean {
  const restDay = local && local.campaignId === campaign.id ? local.restDay : campaign.restDay
  return campaign.status === 'active' && Boolean(restDay) && restDay === isoDay(new Date())
}

function recorderLine(campaign: ScreenWatchCampaign, local: ScreenWatchStatus | null): { text: string; tone: string } {
  if (campaign.status !== 'active') return { text: 'Наблюдение завершено', tone: 'idle' }
  if (restingOf(campaign, local)) return { text: 'Запись остановлена до завтра — завтра начнётся сама', tone: 'idle' }
  const pause = pauseOf(campaign, local)
  if (pause.paused) {
    const note = pause.comment ? ` — ${pause.comment}` : ''
    return { text: `Запись на паузе${pause.since ? ` с ${pause.since}` : ''}${note}`, tone: 'pause' }
  }
  if (!local || local.campaignId !== campaign.id) return { text: 'На этом компьютере запись не включена', tone: 'warn' }
  if (local.recording) return { text: 'Идёт запись экрана', tone: 'live' }
  if (local.locked) return { text: 'Пауза — компьютер заблокирован', tone: 'idle' }
  if (local.error) return { text: local.error, tone: 'warn' }
  return { text: 'Запись готовится…', tone: 'idle' }
}

export function ScreenWatchPage({ onBack }: ScreenWatchPageProps): React.JSX.Element {
  const [state, setState] = useState<ScreenWatchState | null>(null)
  const [local, setLocal] = useState<ScreenWatchStatus | null>(null)
  const [days, setDays] = useState(1)
  const [until, setUntil] = useState(() => addDays(14))
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [choosing, setChoosing] = useState(false)
  const [openIds, setOpenIds] = useState<string[]>([])
  const alive = useRef(true)
  const docsRef = useRef<HTMLElement>(null)

  const load = useCallback(async (): Promise<void> => {
    try {
      const [next, status] = await Promise.all([api.screenWatchState(), window.api.screenWatch.status()])
      if (!alive.current) return
      setState(next)
      setLocal(status)
      setError('')
    } catch (err) {
      if (alive.current) setError(message(err, 'Не удалось получить состояние наблюдения'))
    }
  }, [])

  useEffect(() => {
    alive.current = true
    void load()
    const timer = window.setInterval(() => void load(), 10_000)
    const off = window.api.screenWatch.onStatus((status) => setLocal(status))
    return () => {
      alive.current = false
      window.clearInterval(timer)
      off()
    }
  }, [load])

  async function arm(campaign: ScreenWatchCampaign, key: string): Promise<void> {
    const status = await window.api.screenWatch.arm({
      campaignId: campaign.id,
      key,
      backendUrl: await api.bpBackendUrl(),
      daysTotal: campaign.daysTotal,
      days: campaign.days,
      untilDay: campaign.untilDay
    })
    setLocal(status)
    if (status.error && !status.armed) throw new ApiError(status.error)
  }

  async function run(label: string, action: () => Promise<void>, fallback: string): Promise<void> {
    setBusy(label)
    setError('')
    try {
      await action()
      await load()
    } catch (err) {
      setError(message(err, fallback))
    } finally {
      if (alive.current) setBusy('')
    }
  }

  const untilValid = until >= isoDay(new Date()) && until <= addDays(MAX_UNTIL_DAYS)

  const start = (): Promise<void> =>
    run(
      'start',
      async () => {
        if (days === CUSTOM && !untilValid) throw new ApiError('Укажите последний день записи — от сегодня до трёх месяцев')
        const res = await api.screenWatchStart(days === CUSTOM ? { until } : { days })
        if (!res.campaign) throw new ApiError('Сервер не создал наблюдение')
        await arm(res.campaign, res.key)
        setChoosing(false)
      },
      'Не удалось начать наблюдение'
    )

  const enableHere = (campaign: ScreenWatchCampaign): Promise<void> =>
    run(
      'key',
      async () => {
        const res = await api.screenWatchKey(campaign.id)
        await arm(res.campaign, res.key)
      },
      'Не удалось включить запись на этом компьютере'
    )

  const finish = (campaign: ScreenWatchCampaign): Promise<void> =>
    run(
      'stop',
      async () => {
        await api.screenWatchFinish(campaign.id)
        if (local?.campaignId === campaign.id) setLocal(await window.api.screenWatch.finished(campaign.id))
      },
      'Не удалось завершить наблюдение'
    )

  const setResting = (campaign: ScreenWatchCampaign, on: boolean): Promise<void> =>
    run(
      on ? 'stop' : 'pause',
      async () => {
        if (local?.campaignId === campaign.id) setLocal(await window.api.screenWatch.rest(on))
        else await api.screenWatchRest(campaign.id, on, isoDay(new Date()))
      },
      on ? 'Не удалось остановить запись' : 'Не удалось продолжить запись'
    )

  const setPaused = (campaign: ScreenWatchCampaign, on: boolean, comment = ''): Promise<void> =>
    run(
      'pause',
      async () => {
        const note = comment.trim()
        if (local?.campaignId === campaign.id) setLocal(await window.api.screenWatch.pause(on, note))
        else await api.screenWatchPause(campaign.id, on, note)
      },
      on ? 'Не удалось поставить запись на паузу' : 'Не удалось продолжить запись'
    )

  const analyze = (campaign: ScreenWatchCampaign): Promise<void> =>
    run('analyze', async () => void (await api.screenWatchAnalyze(campaign.id)), 'Не удалось запустить разбор')

  const buildDocuments = (campaign: ScreenWatchCampaign): Promise<void> =>
    run(
      'documents',
      async () => {
        await api.screenWatchBuildDocuments(campaign.id)
        window.setTimeout(() => docsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
      },
      'Не удалось начать формирование документов'
    )

  const download = (campaign: ScreenWatchCampaign, doc: ScreenWatchDocument): Promise<void> =>
    run(
      `download:${doc.id}`,
      () => api.screenWatchDownload(campaign.id, doc.id, `${doc.title}.docx`),
      'Не удалось сохранить документ'
    )

  function toggle(id: string): void {
    setOpenIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const campaign = state?.campaign ?? null
  const active = campaign?.status === 'active'
  const showPicker = state !== null && (!campaign || choosing)
  const ready = state?.ready
  const analysisRunning = campaign?.analysis.status === 'running'
  const docs = campaign?.documents
  const showDocs = Boolean(docs && (docs.items.length > 0 || docs.stage !== 'recording' || !active))
  const showNext = Boolean(
    docs && !docs.requested && !docs.items.length && (docs.stage === 'ready' || docs.stage === 'settling')
  )

  return (
    <div className="bp-page sw-page">
      <div className="bp-container">
        <button className="bp-back" type="button" onClick={onBack}>
          <ChevronLeft /> Создать агента
        </button>
        <header className="bp-header">
          <h1 className="bp-title">Видео экрана</h1>
          <p className="bp-subtitle">
            Работайте как обычно — Конструктор записывает экран и без вопросов разбирает, что вы делаете. Каждые
            полчаса ИИ раскладывает действия по бизнес-процессам.
          </p>
        </header>

        {error && <div className="bp-alert">{error}</div>}
        {ready && !ready.gemini && (
          <div className="bp-alert">На сервере не настроен Gemini — видео будет копиться и расшифруется позже.</div>
        )}
        {ready && ready.agent && <div className="bp-alert">Разбор по процессам пока недоступен: {ready.agent}</div>}

        {showPicker && (
          <section className="bp-panel">
            <div className="bp-panel-head">
              <span className="bp-panel-title">Сколько дней наблюдать</span>
              {campaign && (
                <button className="bp-btn secondary" type="button" onClick={() => setChoosing(false)}>
                  Отмена
                </button>
              )}
            </div>
            <div className="sw-periods" role="radiogroup" aria-label="Период наблюдения">
              {PERIODS.map((period) => (
                <button
                  key={period.days}
                  type="button"
                  role="radio"
                  aria-checked={days === period.days}
                  className={`sw-period${days === period.days ? ' selected' : ''}`}
                  onClick={() => setDays(period.days)}
                >
                  <span className="sw-period-title">{period.title}</span>
                  <span className="sw-period-hint">{period.hint}</span>
                </button>
              ))}
              <button
                type="button"
                role="radio"
                aria-checked={days === CUSTOM}
                className={`sw-period${days === CUSTOM ? ' selected' : ''}`}
                onClick={() => setDays(CUSTOM)}
              >
                <span className="sw-period-title">Прочее</span>
                <span className="sw-period-hint">Запись идёт каждый день, пока не наступит выбранная дата</span>
              </button>
            </div>
            {days === CUSTOM && (
              <label className="sw-away-label sw-until">
                Последний день записи
                <input
                  type="date"
                  value={until}
                  min={isoDay(new Date())}
                  max={addDays(MAX_UNTIL_DAYS)}
                  disabled={busy !== ''}
                  onChange={(event) => setUntil(event.target.value)}
                />
              </label>
            )}
            <p className="bp-hint sw-note">
              {days === CUSTOM
                ? 'Запись идёт по выбранный день включительно — в те дни, когда вы включаете компьютер.'
                : 'Считаются только дни, когда вы включали компьютер.'}{' '}
              После перезагрузки запись продолжится сама. Видео кусками по 30 секунд уходит на сервер; если сеть
              пропала — копится на компьютере и отправится позже.
              {active ? ' Текущее наблюдение будет остановлено.' : ''}
            </p>
            <div className="sw-actions">
              <button
                className="bp-btn"
                type="button"
                disabled={busy !== '' || (days === CUSTOM && !untilValid)}
                onClick={() => void start()}
              >
                {busy === 'start' ? <span className="bp-spinner sw-spinner-light" /> : null}
                Начать наблюдение
              </button>
            </div>
          </section>
        )}

        {campaign && !choosing && (
          <CampaignPanel
            campaign={campaign}
            local={local}
            busy={busy}
            analysisRunning={analysisRunning}
            canAnalyze={!ready?.agent}
            onEnableHere={() => void enableHere(campaign)}
            onAnalyze={() => void analyze(campaign)}
            onNew={() => setChoosing(true)}
          />
        )}

        {campaign && docs && showDocs && !choosing && (
          <DocumentsPanel
            ref={docsRef}
            docs={docs}
            processes={campaign.processes.length}
            busy={busy}
            onRetry={() => void buildDocuments(campaign)}
            onDownload={(doc) => void download(campaign, doc)}
          />
        )}

        {campaign && !choosing && (
          <>
            <div className="bp-section-bar">
              <div className="bp-section-title">
                Бизнес-процессы<span>{campaign.processes.length || ''}</span>
              </div>
            </div>
            {campaign.summary && <p className="bp-summary">{campaign.summary}</p>}
            {campaign.processes.length ? (
              <div className="sw-processes">
                {campaign.processes.map((process) => {
                  const open = openIds.includes(process.id)
                  return (
                    <article key={process.id} className={`bp-card sw-process${open ? ' open' : ''}`} onClick={() => toggle(process.id)}>
                      <div className="bp-card-top">
                        <h3 className="bp-card-title">{process.name}</h3>
                        <span className="bp-chip">{minutesLabel(process.minutes)}</span>
                      </div>
                      {process.description && <p className="bp-card-summary">{process.description}</p>}
                      {process.apps.length > 0 && (
                        <div className="bp-chips">
                          {process.apps.map((app) => (
                            <span key={app} className="bp-chip">
                              {app}
                            </span>
                          ))}
                        </div>
                      )}
                      {open && (
                        <div className="sw-process-details" onClick={(e) => e.stopPropagation()}>
                          {process.steps.length > 0 && (
                            <>
                              <div className="sw-detail-title">Что делает пользователь</div>
                              <ol className="sw-steps">
                                {process.steps.map((step, index) => (
                                  <li key={index}>{step}</li>
                                ))}
                              </ol>
                            </>
                          )}
                          {process.intervals.length > 0 && (
                            <>
                              <div className="sw-detail-title">Когда</div>
                              <ul className="sw-intervals">
                                {process.intervals.map((interval, index) => (
                                  <li key={index}>
                                    <span className="sw-interval-time">
                                      {dayLabel(interval.day)}, {interval.from}–{interval.to}
                                    </span>
                                    <span>{interval.what}</span>
                                  </li>
                                ))}
                              </ul>
                            </>
                          )}
                        </div>
                      )}
                      <button className="bp-toggle" type="button">
                        {open ? 'Свернуть' : 'Подробнее'}
                      </button>
                    </article>
                  )
                })}
              </div>
            ) : (
              <div className="bp-empty">
                {campaign.fragments.total
                  ? 'Процессы появятся после ближайшего разбора — он идёт каждые полчаса'
                  : 'Пока нет записей. Процессы появятся через полчаса работы'}
              </div>
            )}

            {campaign.recent.length > 0 && (
              <>
                <div className="bp-section-title">Последние фрагменты</div>
                <ul className="sw-recent">
                  {campaign.recent.map((item) => (
                    <li key={item.id} className={`sw-recent-row status-${item.status}`}>
                      <span className="sw-recent-time">
                        {dayLabel(item.day)}, {item.time}
                      </span>
                      <span className="sw-recent-text">
                        {item.summary || item.error || FRAGMENT_STATUS[item.status] || item.status}
                      </span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </>
        )}

        {!state && !error && (
          <div className="bp-loading">
            <span className="bp-spinner" />
          </div>
        )}

        {campaign && active && !choosing && (
          <ControlBar
            line={recorderLine(campaign, local)}
            paused={pauseOf(campaign, local).paused}
            resting={restingOf(campaign, local)}
            busy={busy}
            onPause={(on, comment) => void setPaused(campaign, on, comment)}
            onRest={(on) => void setResting(campaign, on)}
            onFinish={() => void finish(campaign)}
          />
        )}

        {campaign && docs && showNext && !active && !choosing && (
          <div className="sw-controls" role="toolbar" aria-label="Переход к документам">
            <span className={`sw-state ${docs.ready ? '' : 'idle'}`}>
              {docs.ready ? (
                `Найдено бизнес-процессов: ${campaign.processes.length}`
              ) : (
                <>
                  {docs.stage === 'settling' && <span className="bp-spinner sw-spinner-inline" />}
                  {docs.reason}
                </>
              )}
            </span>
            <button
              className="bp-btn"
              type="button"
              disabled={busy !== '' || !docs.ready}
              onClick={() => void buildDocuments(campaign)}
            >
              {busy === 'documents' ? <span className="bp-spinner sw-spinner-light" /> : null}
              Далее
              <ChevronRight />
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

const DOC_STATE: Record<ScreenWatchDocument['status'], string> = {
  pending: 'в очереди',
  running: 'формируется…',
  done: 'готово',
  error: 'не удалось'
}

interface DocumentsPanelProps {
  docs: ScreenWatchDocuments
  processes: number
  busy: string
  onRetry: () => void
  onDownload: (doc: ScreenWatchDocument) => void
}

const DocumentsPanel = forwardRef<HTMLElement, DocumentsPanelProps>(function DocumentsPanel(
  { docs, processes, busy, onRetry, onDownload },
  ref
) {
  const done = docs.items.filter((item) => item.status === 'done').length
  return (
    <section ref={ref} className="bp-panel sw-docs">
      <div className="bp-panel-head">
        <span className="bp-panel-title">Регламент и инструкции</span>
        {docs.items.length > 0 && (
          <span className={`bp-chip${docs.status === 'done' ? ' ok' : ''}`}>
            готово {done} из {docs.items.length}
          </span>
        )}
      </div>

      {docs.items.length === 0 ? (
        <p className="bp-hint sw-note">
          {docs.stage === 'ready' && docs.ready && docs.requested
            ? `ИИ нашёл бизнес-процессов: ${processes}. Инструкции и регламент сейчас начнут формироваться.`
            : docs.stage === 'ready' && docs.ready
              ? `Период наблюдения закончился. ИИ нашёл бизнес-процессов: ${processes} — они перечислены ниже. ` +
                'Нажмите «Далее»: по каждому процессу сформируется инструкция лично для вас и общий регламент по всем ' +
                'процессам — в формате Word.'
              : docs.stage === 'settling'
                ? docs.requested
                  ? `${docs.reason}. Как только закончится, инструкции и регламент начнут формироваться сами.`
                  : `${docs.reason}. Как только закончится, появится кнопка «Далее».`
                : docs.reason}
        </p>
      ) : (
        <ul className="sw-doc-list">
          {docs.items.map((item) => (
            <li key={item.id} className={`sw-doc status-${item.status}`}>
              <DocIcon />
              <div className="sw-doc-main">
                <span className="sw-doc-title">{item.title}</span>
                <span className="sw-doc-state">
                  {item.status === 'running' && <span className="bp-spinner sw-spinner-inline" />}
                  {item.kind === 'regulation' ? 'по всем процессам · ' : ''}
                  {DOC_STATE[item.status]}
                  {item.status === 'done' && item.finishedAt ? ` · ${timeLabel(item.finishedAt)}` : ''}
                  {item.status === 'error' && item.error ? `: ${item.error}` : ''}
                </span>
              </div>
              {item.file && (
                <button
                  className="bp-btn secondary"
                  type="button"
                  disabled={busy !== ''}
                  onClick={() => onDownload(item)}
                >
                  {busy === `download:${item.id}` ? 'Сохраняем…' : 'Скачать .docx'}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {docs.status === 'running' && (
        <p className="bp-hint sw-note">
          Документы пишет ИИ по записи вашей работы — по несколько минут на каждый. Страницу можно закрыть: формирование
          продолжится на сервере.
        </p>
      )}
      {docs.status === 'error' && (
        <div className="sw-actions">
          <button className="bp-btn" type="button" disabled={busy !== ''} onClick={onRetry}>
            {busy === 'documents' ? <span className="bp-spinner sw-spinner-light" /> : null}
            Повторить неудавшиеся
          </button>
        </div>
      )}
    </section>
  )
})

export function ChevronRight(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
      <path d="M9 6l6 6-6 6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

function DocIcon(): React.JSX.Element {
  return (
    <svg className="sw-doc-icon" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
      <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" strokeLinejoin="round" />
      <path d="M14 3v5h5M9 13h6M9 17h6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

interface ControlBarProps {
  line: { text: string; tone: string }
  paused: boolean
  /** Запись остановлена до завтра. */
  resting: boolean
  busy: string
  onPause: (on: boolean, comment?: string) => void
  onRest: (on: boolean) => void
  onFinish: () => void
}

function ControlBar({ line, paused, resting, busy, onPause, onRest, onFinish }: ControlBarProps): React.JSX.Element {
  const [asking, setAsking] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [comment, setComment] = useState('')
  const field = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (paused) {
      setAsking(false)
      setComment('')
    }
  }, [paused])

  useEffect(() => {
    if (asking) field.current?.focus()
  }, [asking])

  const onStop = (): void => {
    setAsking(false)
    setComment('')
    setConfirming(true)
  }

  if (confirming) {
    return (
      <div className="sw-controls sw-away" role="group" aria-label="Остановить запись">
        <div className="sw-away-label">
          Создать регламент сейчас?
          <span className="sw-confirm-hint">
            {resting
              ? 'Запись завершится, ИИ разберёт бизнес-процессы по уже записанному и сформирует инструкции и регламент.'
              : 'Да — запись завершится, ИИ разберёт бизнес-процессы по уже записанному и сформирует инструкции и ' +
                'регламент. Нет — запись остановится ' +
                'до завтра, а завтра после включения компьютера начнётся сама.'}
          </span>
        </div>
        <div className="sw-actions">
          <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={() => setConfirming(false)}>
            Отмена
          </button>
          {!resting && (
            <button
              className="bp-btn secondary"
              type="button"
              disabled={busy !== ''}
              onClick={() => {
                setConfirming(false)
                onRest(true)
              }}
            >
              Нет, остановить до завтра
            </button>
          )}
          <button
            className="bp-btn"
            type="button"
            disabled={busy !== ''}
            onClick={() => {
              setConfirming(false)
              onFinish()
            }}
          >
            Да, создать регламент
          </button>
        </div>
      </div>
    )
  }

  if (asking && !paused && !resting) {
    return (
      <form
        className="sw-controls sw-away"
        onSubmit={(event) => {
          event.preventDefault()
          onPause(true, comment.trim())
        }}
      >
        <label className="sw-away-label">
          Куда отлучаетесь?
          <input
            ref={field}
            value={comment}
            maxLength={300}
            placeholder="На обед, к коллеге, в другой кабинет"
            autoComplete="off"
            disabled={busy !== ''}
            onChange={(event) => setComment(event.target.value)}
          />
        </label>
        <div className="sw-actions">
          <button
            className="bp-btn secondary"
            type="button"
            disabled={busy !== ''}
            onClick={() => {
              setAsking(false)
              setComment('')
            }}
          >
            Отмена
          </button>
          <button className="bp-btn" type="submit" disabled={busy !== ''}>
            {busy === 'pause' ? 'Ставим на паузу…' : 'На паузу'}
          </button>
          <button className="bp-btn secondary sw-stop" type="button" disabled={busy !== ''} onClick={onStop}>
            <StopIcon />
            {busy === 'stop' ? 'Останавливаем…' : 'Остановить'}
          </button>
        </div>
      </form>
    )
  }

  return (
    <div className="sw-controls" role="toolbar" aria-label="Управление записью">
      <span className={`sw-state ${line.tone}`}>
        {line.tone === 'live' && <span className="bp-rec-dot" />}
        {line.tone === 'pause' && <PauseIcon />}
        {line.text}
      </span>
      <div className="sw-actions">
        {resting ? (
          <button className="bp-btn" type="button" disabled={busy !== ''} onClick={() => onRest(false)}>
            <PlayIcon />
            {busy === 'pause' ? 'Продолжаем…' : 'Продолжить сегодня'}
          </button>
        ) : paused ? (
          <button className="bp-btn" type="button" disabled={busy !== ''} onClick={() => onPause(false)}>
            <PlayIcon />
            {busy === 'pause' ? 'Продолжаем…' : 'Продолжить запись'}
          </button>
        ) : (
          <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={() => setAsking(true)}>
            <PauseIcon />
            {busy === 'pause' ? 'Ставим на паузу…' : 'Пауза'}
          </button>
        )}
        <button className="bp-btn secondary sw-stop" type="button" disabled={busy !== ''} onClick={onStop}>
          <StopIcon />
          {busy === 'stop' ? 'Останавливаем…' : 'Остановить'}
        </button>
      </div>
    </div>
  )
}

export function PauseIcon(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" aria-hidden="true">
      <rect x="6" y="5" width="4" height="14" rx="1" />
      <rect x="14" y="5" width="4" height="14" rx="1" />
    </svg>
  )
}

export function PlayIcon(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" aria-hidden="true">
      <path d="M7 5.5v13a1 1 0 0 0 1.5.86l11-6.5a1 1 0 0 0 0-1.72l-11-6.5A1 1 0 0 0 7 5.5z" />
    </svg>
  )
}

export function StopIcon(): React.JSX.Element {
  return (
    <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" aria-hidden="true">
      <rect x="5" y="5" width="14" height="14" rx="2" />
    </svg>
  )
}

interface CampaignPanelProps {
  campaign: ScreenWatchCampaign
  local: ScreenWatchStatus | null
  busy: string
  analysisRunning: boolean
  canAnalyze: boolean
  onEnableHere: () => void
  onAnalyze: () => void
  onNew: () => void
}

function CampaignPanel({
  campaign,
  local,
  busy,
  analysisRunning,
  canAnalyze,
  onEnableHere,
  onAnalyze,
  onNew
}: CampaignPanelProps): React.JSX.Element {
  const active = campaign.status === 'active'
  const here = local?.campaignId === campaign.id
  const line = recorderLine(campaign, local)
  const fragments = campaign.fragments
  const todayIndex = campaign.days.indexOf(campaign.today)
  const dayNo = todayIndex >= 0 ? todayIndex + 1 : campaign.days.length
  const analysis = campaign.analysis
  // Кнопка всегда пересобирает документы; новых фрагментов нет — разбирает и процессы заново.
  const again = !fragments.waitingAnalysis && fragments.done > 0
  const docItems = campaign.documents.items
  const hasDocs = docItems.length > 0
  const docsBusy = docItems.some((item) => item.status === 'pending' || item.status === 'running')

  return (
    <section className="bp-panel">
      <div className="bp-panel-head">
        <span className={`sw-state ${line.tone}`}>
          {line.tone === 'live' && <span className="bp-rec-dot" />}
          {line.tone === 'pause' && <PauseIcon />}
          {line.text}
        </span>
        <div className="sw-actions">
          {active && !here && (
            <button className="bp-btn" type="button" disabled={busy !== ''} onClick={onEnableHere}>
              Включить запись здесь
            </button>
          )}
          {!active && (
            <button className="bp-btn" type="button" onClick={onNew}>
              Новое наблюдение
            </button>
          )}
        </div>
      </div>

      <div className="sw-stats">
        {campaign.untilDay ? (
          <div className="sw-stat">
            <span className="sw-stat-value">
              {active ? dayLabel(campaign.untilDay) : `${campaign.days.length} ${daysWord(campaign.days.length)}`}
            </span>
            <span className="sw-stat-label">
              {active ? 'последний день записи' : `записи, срок — по ${dayLabel(campaign.untilDay)}`}
            </span>
          </div>
        ) : (
          <div className="sw-stat">
            <span className="sw-stat-value">
              {active ? `${Math.max(1, dayNo)} из ${campaign.daysTotal}` : `${campaign.days.length} ${daysWord(campaign.days.length)}`}
            </span>
            <span className="sw-stat-label">{active ? 'день наблюдения' : `из ${campaign.daysTotal} запланированных`}</span>
          </div>
        )}
        <div className="sw-stat">
          <span className="sw-stat-value">{minutesLabel(campaign.recordedMinutes)}</span>
          <span className="sw-stat-label">записано</span>
        </div>
        <div className="sw-stat">
          <span className="sw-stat-value">
            {fragments.done} / {fragments.total}
          </span>
          <span className="sw-stat-label">
            расшифровано{fragments.pending ? ` · в очереди ${fragments.pending}` : ''}
            {fragments.failed ? ` · повтор ${fragments.failed}` : ''}
          </span>
        </div>
        {here && local && (
          <div className="sw-stat">
            <span className="sw-stat-value">{local.queued}</span>
            <span className="sw-stat-label">ждут отправки с компьютера</span>
          </div>
        )}
      </div>

      {campaign.days.length > 0 && (
        <div className="bp-chips">
          {campaign.days.map((day) => (
            <span key={day} className={`bp-chip${day === campaign.today && active ? ' ok' : ''}`}>
              {dayLabel(day)}
            </span>
          ))}
        </div>
      )}

      {campaign.pauses.length > 0 && (
        <div className="sw-pauses">
          <div className="sw-detail-title">
            Паузы: {campaign.pauses.length} · {minutesLabel(campaign.pausedMinutes)}
          </div>
          <ul>
            {campaign.pauses.map((pause) => (
              <li key={pause.id}>
                <span className="sw-interval-time">
                  {dayLabel(pause.day)}, {(pause.timeFrom || clock(pause.from)).slice(0, 5)}–
                  {pause.to ? (pause.timeTo || clock(pause.to)).slice(0, 5) : 'сейчас'}
                </span>
                <span className="sw-pause-text">
                  {pause.comment ? <span className="sw-pause-note">{pause.comment}</span> : null}
                  <span>
                    {minutesLabel(pause.minutes)}
                    {pause.endedBy === 'stop' ? ' · наблюдение остановлено на паузе' : ''}
                    {pause.endedBy === 'rest' ? ' · запись остановлена до завтра' : ''}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="sw-analysis">
        <span>
          {analysisRunning ? (
            <>
              <span className="bp-spinner sw-spinner-inline" /> ИИ разбирает действия по процессам…
            </>
          ) : analysis.error ? (
            `Разбор не удался: ${analysis.error}`
          ) : analysis.analyzedAt ? (
            `Последний разбор: ${timeLabel(analysis.analyzedAt)}${analysis.nextAt && active ? ` · следующий ≈ ${timeLabel(analysis.nextAt)}` : ''}`
          ) : (
            'Первый разбор — примерно через полчаса записи'
          )}
        </span>
        <button
          className="bp-btn secondary"
          type="button"
          disabled={busy !== '' || analysisRunning || !canAnalyze || (!fragments.waitingAnalysis && !fragments.done) || docsBusy}
          onClick={() => {
            const question = again
              ? 'Процессы, инструкции и регламент будут собраны заново. Продолжить?'
              : 'Инструкции и регламент будут собраны заново с учётом новых записей. Продолжить?'
            if (!hasDocs || window.confirm(question)) onAnalyze()
          }}
          title={
            docsBusy
              ? 'Инструкции и регламент ещё формируются'
              : again
                ? 'Разобрать все расшифровки заново и собрать инструкции и регламент'
                : 'Разобрать бизнес-процессы и собрать инструкции и регламент по тому, что уже записано'
          }
        >
          {again ? 'Разобрать заново' : 'Разобрать сейчас'}
        </button>
      </div>
    </section>
  )
}
