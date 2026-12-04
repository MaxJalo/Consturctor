import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import { ApiError, type ScreenAgentCampaign, type ScreenAgentState } from '../api/types'
import { apiPost } from '../agentPlatform/api/client'
import type { PlatformSession } from '../agentPlatform/api/types'
import { CREATE_CONFIG_ID } from '../agentPlatform/PlatformCreatePage'
import { ChevronLeft } from './BpProcessesPage'
import { ChevronRight, PauseIcon, PlayIcon, StopIcon, dayLabel, minutesLabel } from './ScreenWatchPage'
import './bp.css'
import './screenwatch.css'

type ScreenWatchStatus = Awaited<ReturnType<Window['api']['screenWatch']['status']>>

interface ScreenAgentPageProps {
  onBack: () => void
  /** Агент создаётся в «Создать ИИ-агента» — та же сессия, что после «+» → «Чат». */
  onOpenAgentSession: (sessionId: string) => void
}

const POLL_MS = 5_000

const FRAGMENT_STATUS: Record<string, string> = {
  pending: 'ждёт расшифровки',
  processing: 'расшифровывается…',
  done: 'расшифрован',
  error: 'повтор позже',
  lost: 'файл потерян'
}

function message(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

function clock(value: number): string {
  if (!value) return ''
  const at = new Date(value)
  return Number.isNaN(at.getTime()) ? '' : at.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}

function recorderLine(campaign: ScreenAgentCampaign, local: ScreenWatchStatus | null): { text: string; tone: string } {
  const here = local?.campaignId === campaign.id
  const paused = here ? local.paused : campaign.paused
  if (paused) {
    const since = here ? clock(local.pausedAt) : ''
    return { text: `Запись на паузе${since ? ` с ${since}` : ''}`, tone: 'pause' }
  }
  if (!here) return { text: 'Запись идёт на другом компьютере', tone: 'warn' }
  if (local.recording) return { text: 'Идёт запись экрана — покажите процесс от начала до результата', tone: 'live' }
  if (local.locked) return { text: 'Пауза — компьютер заблокирован', tone: 'idle' }
  if (local.error) return { text: local.error, tone: 'warn' }
  return { text: 'Запись готовится…', tone: 'idle' }
}

export function ScreenAgentPage({ onBack, onOpenAgentSession }: ScreenAgentPageProps): React.JSX.Element {
  const [state, setState] = useState<ScreenAgentState | null>(null)
  const [local, setLocal] = useState<ScreenWatchStatus | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [fresh, setFresh] = useState(false)
  const alive = useRef(true)
  const creating = useRef(false)

  const load = useCallback(async (): Promise<void> => {
    try {
      const [next, status] = await Promise.all([api.screenAgentState(), window.api.screenWatch.status()])
      if (!alive.current) return
      setState(next)
      setLocal(status)
    } catch (err) {
      if (alive.current) setError(message(err, 'Не удалось получить состояние записи'))
    }
  }, [])

  useEffect(() => {
    alive.current = true
    void load()
    const timer = window.setInterval(() => void load(), POLL_MS)
    const off = window.api.screenWatch.onStatus((status) => setLocal(status))
    return () => {
      alive.current = false
      window.clearInterval(timer)
      off()
    }
  }, [load])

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

  async function arm(campaign: ScreenAgentCampaign, key: string): Promise<void> {
    const status = await window.api.screenWatch.arm({
      campaignId: campaign.id,
      key,
      backendUrl: await api.bpBackendUrl(),
      daysTotal: 0,
      days: campaign.days,
      purpose: 'agent'
    })
    setLocal(status)
    if (status.campaignId !== campaign.id) throw new ApiError(status.error || 'Запись экрана не включилась')
  }

  const start = (): Promise<void> =>
    run(
      'start',
      async () => {
        const status = await window.api.screenWatch.status()
        if (status.armed) {
          throw new ApiError(
            status.purpose === 'agent'
              ? 'На этом компьютере уже идёт запись процесса'
              : 'На этом компьютере идёт наблюдение для регламента — остановите его на странице «Видео экрана»'
          )
        }
        const res = await api.screenAgentStart()
        try {
          await arm(res.campaign, res.key)
        } catch (err) {
          // Запись не включилась — наблюдение на сервере не должно мешать следующей попытке.
          await api.screenWatchStop(res.campaign.id).catch(() => undefined)
          throw err
        }
        setFresh(false)
      },
      'Не удалось начать запись'
    )

  const enableHere = (campaign: ScreenAgentCampaign): Promise<void> =>
    run(
      'key',
      async () => {
        const res = await api.screenWatchKey(campaign.id)
        await arm(campaign, res.key)
      },
      'Не удалось включить запись на этом компьютере'
    )

  const setPaused = (campaign: ScreenAgentCampaign, on: boolean): Promise<void> =>
    run(
      'pause',
      async () => {
        if (local?.campaignId === campaign.id) setLocal(await window.api.screenWatch.pause(on, ''))
        else await api.screenWatchPause(campaign.id, on)
      },
      on ? 'Не удалось поставить запись на паузу' : 'Не удалось продолжить запись'
    )

  const finish = (campaign: ScreenAgentCampaign): Promise<void> =>
    run(
      'stop',
      async () => {
        await api.screenWatchFinish(campaign.id)
        if (local?.campaignId === campaign.id) setLocal(await window.api.screenWatch.finished(campaign.id))
      },
      'Не удалось остановить запись'
    )

  const answer = (campaign: ScreenAgentCampaign, answers: { id: string; answer: string }[], enough: boolean): Promise<void> =>
    run('answer', async () => void (await api.screenAgentAnswer(campaign.id, answers, enough)), 'Не удалось отправить ответы')

  const retry = (campaign: ScreenAgentCampaign): Promise<void> =>
    run('retry', async () => void (await api.screenAgentRetry(campaign.id)), 'Не удалось повторить разбор')

  // Инструкция готова — создание агента начинается само, как будто её вписали в «+» → «Чат».
  const createAgent = useCallback(
    async (campaign: ScreenAgentCampaign): Promise<void> => {
      if (creating.current) return
      creating.current = true
      setBusy('agent')
      setError('')
      try {
        const task = await api.screenAgentClaim(campaign.id)
        let session: PlatformSession
        try {
          session = await apiPost<PlatformSession>('/api/v1/platform/sessions', {
            source: 'custom',
            config_id: CREATE_CONFIG_ID,
            title: task.title,
            prompt: task.prompt,
            attachments: []
          })
        } catch (err) {
          await api
            .screenAgentLink(campaign.id, { error: message(err, 'Платформа агентов не создала агента') })
            .catch(() => undefined)
          throw err
        }
        await api.screenAgentLink(campaign.id, { sessionId: session.id, agentId: session.agent_id })
        if (alive.current) onOpenAgentSession(session.id)
      } catch (err) {
        if (alive.current) {
          setError(message(err, 'Не удалось начать создание агента'))
          await load()
        }
      } finally {
        creating.current = false
        if (alive.current) setBusy('')
      }
    },
    [load, onOpenAgentSession]
  )

  const campaign = state?.campaign ?? null
  const info = campaign?.agent
  const active = campaign?.status === 'active'
  const autoCreate = Boolean(campaign && info?.stage === 'ready' && !info.createError && !fresh)

  useEffect(() => {
    if (autoCreate && campaign) void createAgent(campaign)
  }, [autoCreate, campaign, createAgent])

  const ready = state?.ready
  const blocked = state?.blocked || ''
  const showStart = state !== null && (!campaign || fresh)

  return (
    <div className="bp-page sw-page">
      <div className="bp-container">
        <button className="bp-back" type="button" onClick={onBack}>
          <ChevronLeft /> Создать агента
        </button>
        <header className="bp-header">
          <h1 className="bp-title">ИИ-агент по видео экрана</h1>
          <p className="bp-subtitle">
            Покажите на экране, как вы выполняете один процесс — от начала до результата. Запись идёт, пока вы её не
            остановите, и расшифровывается по ходу. Потом ИИ задаст вопросы, если что-то останется непонятным, составит
            инструкцию и по ней создаст агента.
          </p>
        </header>

        {error && <div className="bp-alert">{error}</div>}
        {ready && !ready.gemini && (
          <div className="bp-alert">На сервере не настроен Gemini — запись не расшифруется, пока его не настроят.</div>
        )}
        {ready && ready.agent && <div className="bp-alert">Разбор записи пока недоступен: {ready.agent}</div>}

        {showStart && (
          <section className="bp-panel">
            <div className="bp-panel-head">
              <span className="bp-panel-title">Новая запись</span>
              {campaign && fresh && (
                <button className="bp-btn secondary" type="button" onClick={() => setFresh(false)}>
                  Отмена
                </button>
              )}
            </div>
            <ol className="sw-steps sa-howto">
              <li>Нажмите «Начать запись» и откройте программы, в которых работаете.</li>
              <li>Выполните процесс как обычно — один процесс от начала до результата. Можно ставить паузу.</li>
              <li>Нажмите «Остановить и создать агента» здесь, в окошке записи слева внизу или в значке у часов.</li>
            </ol>
            {blocked && <p className="bp-hint sw-note">{blocked}</p>}
            <div className="sw-actions">
              <button
                className="bp-btn"
                type="button"
                disabled={busy !== '' || Boolean(blocked) || Boolean(ready?.agent)}
                onClick={() => void start()}
              >
                {busy === 'start' ? <span className="bp-spinner sw-spinner-light" /> : null}
                Начать запись
              </button>
            </div>
          </section>
        )}

        {campaign && info && !fresh && (
          <>
            {active ? (
              <RecordingPanel
                campaign={campaign}
                local={local}
                busy={busy}
                onEnableHere={() => void enableHere(campaign)}
                onPause={(on) => void setPaused(campaign, on)}
                onFinish={() => void finish(campaign)}
              />
            ) : (
              <AgentPanel
                campaign={campaign}
                busy={busy}
                onAnswer={(answers, enough) => void answer(campaign, answers, enough)}
                onRetry={() => void retry(campaign)}
                onCreate={() => void createAgent(campaign)}
                onOpen={() => onOpenAgentSession(info.sessionId)}
                onNew={() => setFresh(true)}
              />
            )}

            {info.answers.length > 0 && (
              <section className="bp-panel">
                <span className="bp-panel-title">Ваши ответы</span>
                <ul className="sa-answers">
                  {info.answers.map((item, index) => (
                    <li key={index}>
                      <span className="sa-question">{item.question}</span>
                      <span>{item.answer}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {campaign.recent.length > 0 && (
              <>
                <div className="bp-section-title">Расшифровка записи</div>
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
      </div>
    </div>
  )
}

interface RecordingPanelProps {
  campaign: ScreenAgentCampaign
  local: ScreenWatchStatus | null
  busy: string
  onEnableHere: () => void
  onPause: (on: boolean) => void
  onFinish: () => void
}

function RecordingPanel({ campaign, local, busy, onEnableHere, onPause, onFinish }: RecordingPanelProps): React.JSX.Element {
  const here = local?.campaignId === campaign.id
  const line = recorderLine(campaign, local)
  const paused = here ? Boolean(local?.paused) : campaign.paused
  const fragments = campaign.fragments
  return (
    <section className="bp-panel">
      <div className="sw-controls" role="toolbar" aria-label="Управление записью">
        <span className={`sw-state ${line.tone}`}>
          {line.tone === 'live' && <span className="bp-rec-dot" />}
          {line.tone === 'pause' && <PauseIcon />}
          {line.text}
        </span>
        <div className="sw-actions">
          {!here && (
            <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={onEnableHere}>
              Включить запись здесь
            </button>
          )}
          {paused ? (
            <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={() => onPause(false)}>
              <PlayIcon />
              {busy === 'pause' ? 'Продолжаем…' : 'Продолжить'}
            </button>
          ) : (
            <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={() => onPause(true)}>
              <PauseIcon />
              {busy === 'pause' ? 'Ставим на паузу…' : 'Пауза'}
            </button>
          )}
          <button className="bp-btn sw-stop" type="button" disabled={busy !== ''} onClick={onFinish}>
            {busy === 'stop' ? <span className="bp-spinner sw-spinner-light" /> : <StopIcon />}
            Остановить и создать агента
          </button>
        </div>
      </div>
      <div className="sw-stats">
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
          </span>
        </div>
        {here && local && local.queued > 0 && (
          <div className="sw-stat">
            <span className="sw-stat-value">{local.queued}</span>
            <span className="sw-stat-label">ждут отправки с компьютера</span>
          </div>
        )}
      </div>
    </section>
  )
}

interface AgentPanelProps {
  campaign: ScreenAgentCampaign
  busy: string
  onAnswer: (answers: { id: string; answer: string }[], enough: boolean) => void
  onRetry: () => void
  onCreate: () => void
  onOpen: () => void
  onNew: () => void
}

function AgentPanel({ campaign, busy, onAnswer, onRetry, onCreate, onOpen, onNew }: AgentPanelProps): React.JSX.Element {
  const info = campaign.agent
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const [showInstruction, setShowInstruction] = useState(false)
  const questionKey = info.questions.map((item) => item.id).join('|')

  useEffect(() => {
    setAnswers({})
  }, [questionKey])

  const send = (enough: boolean): void =>
    onAnswer(
      info.questions.map((item) => ({ id: item.id, answer: (answers[item.id] || '').trim() })),
      enough
    )

  let status: React.ReactNode
  if (campaign.status === 'stopped' && !info.stage) {
    status = 'Запись остановлена без создания агента.'
  } else if (info.stage === 'transcribing') {
    status = (
      <>
        <span className="bp-spinner sw-spinner-inline" /> Расшифровываются последние фрагменты записи
        {campaign.fragments.pending ? `: ${campaign.fragments.pending}` : '…'}
      </>
    )
  } else if (info.stage === 'thinking') {
    status = (
      <>
        <span className="bp-spinner sw-spinner-inline" />
        {info.rounds ? ' ИИ учитывает ваши ответы…' : ' ИИ разбирается, что это за процесс…'}
      </>
    )
  } else if (info.stage === 'questions') {
    status = `У ИИ есть вопросы · круг ${info.rounds} из ${info.maxRounds}`
  } else if (info.stage === 'ready' || info.stage === 'creating') {
    status = info.createError ? (
      `Агент не создался: ${info.createError}`
    ) : (
      <>
        <span className="bp-spinner sw-spinner-inline" /> Инструкция готова — создаём агента…
      </>
    )
  } else if (info.stage === 'done') {
    status = 'Агент создаётся по инструкции из записи.'
  } else if (info.stage === 'empty') {
    status = info.error || 'В записи нечего разбирать.'
  } else if (info.stage === 'error') {
    status = `Разбор не удался: ${info.error}`
  } else {
    status = 'Запись остановлена.'
  }

  return (
    <section className="bp-panel">
      <div className="bp-panel-head">
        <span className="sw-state idle">{status}</span>
        <div className="sw-actions">
          {info.stage === 'error' && (
            <button className="bp-btn" type="button" disabled={busy !== ''} onClick={onRetry}>
              Повторить
            </button>
          )}
          {info.stage === 'ready' && info.createError && (
            <button className="bp-btn" type="button" disabled={busy !== ''} onClick={onCreate}>
              {busy === 'agent' ? <span className="bp-spinner sw-spinner-light" /> : null}
              Создать агента
            </button>
          )}
          {info.stage === 'done' && info.sessionId && (
            <button className="bp-btn" type="button" onClick={onOpen}>
              Открыть агента
              <ChevronRight />
            </button>
          )}
          {['done', 'empty', 'error'].includes(info.stage) || campaign.status === 'stopped' ? (
            <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={onNew}>
              Записать новый процесс
            </button>
          ) : null}
        </div>
      </div>

      {info.process.name && (
        <div className="sa-process">
          <h3 className="bp-card-title">{info.process.name}</h3>
          {info.process.description && <p className="bp-card-summary">{info.process.description}</p>}
          {info.process.apps.length > 0 && (
            <div className="bp-chips">
              {info.process.apps.map((app) => (
                <span key={app} className="bp-chip">
                  {app}
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {info.stage === 'questions' && (
        <form
          className="sa-questions"
          onSubmit={(event) => {
            event.preventDefault()
            send(false)
          }}
        >
          <p className="bp-hint sw-note">
            Ответьте своими словами. Если не знаете — оставьте поле пустым. Ответы уходят ИИ: он может закрыть ими и
            другие пробелы или уточнить ещё.
          </p>
          {info.questions.map((item, index) => (
            <label key={item.id} className="sw-away-label sa-question-field">
              <span>
                {index + 1}. {item.text}
              </span>
              {item.why && <span className="sw-confirm-hint">{item.why}</span>}
              <textarea
                rows={3}
                value={answers[item.id] || ''}
                maxLength={2000}
                disabled={busy !== ''}
                onChange={(event) => setAnswers((prev) => ({ ...prev, [item.id]: event.target.value }))}
              />
            </label>
          ))}
          <div className="sw-actions">
            <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={() => send(true)}>
              Хватит вопросов — составить инструкцию
            </button>
            <button className="bp-btn" type="submit" disabled={busy !== ''}>
              {busy === 'answer' ? <span className="bp-spinner sw-spinner-light" /> : null}
              Отправить ответы
            </button>
          </div>
        </form>
      )}

      {info.instruction && (
        <div className="sa-instruction">
          <button className="bp-toggle" type="button" onClick={() => setShowInstruction((prev) => !prev)}>
            {showInstruction ? 'Скрыть инструкцию' : 'Показать инструкцию для агента'}
          </button>
          {showInstruction && <pre className="sa-instruction-text">{info.instruction}</pre>}
        </div>
      )}
    </section>
  )
}
