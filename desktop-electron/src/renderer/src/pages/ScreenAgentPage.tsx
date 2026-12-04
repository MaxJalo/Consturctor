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

  const answer = (campaign: ScreenAgentCampaign, text: string, enough: boolean): Promise<void> =>
    run(
      enough ? 'enough' : 'answer',
      async () => void (await api.screenAgentAnswer(campaign.id, text, enough)),
      'Не удалось отправить ответ'
    )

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
                onAnswer={(text, enough) => void answer(campaign, text, enough)}
                onRetry={() => void retry(campaign)}
                onCreate={() => void createAgent(campaign)}
                onOpen={() => onOpenAgentSession(info.sessionId)}
                onNew={() => setFresh(true)}
              />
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
  onAnswer: (message: string, enough: boolean) => void
  onRetry: () => void
  onCreate: () => void
  onOpen: () => void
  onNew: () => void
}

function AgentPanel({ campaign, busy, onAnswer, onRetry, onCreate, onOpen, onNew }: AgentPanelProps): React.JSX.Element {
  const info = campaign.agent
  const [draft, setDraft] = useState('')
  const [showInstruction, setShowInstruction] = useState(false)
  const end = useRef<HTMLDivElement>(null)
  const asking = info.stage === 'questions'
  const upcoming = asking ? info.questions.slice(1) : []
  const finished = ['done', 'empty', 'error'].includes(info.stage) || campaign.status === 'stopped'

  useEffect(() => {
    setDraft('')
  }, [info.rounds])

  useEffect(() => {
    end.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [info.chat.length, info.stage])

  const send = (enough: boolean): void => {
    const text = draft.trim()
    if (!text && !enough) return
    onAnswer(text, enough)
  }

  return (
    <section className="bp-panel sa-chat-panel">
      <div className="bp-panel-head">
        <span className="bp-panel-title">Разговор с ИИ</span>
        {finished && (
          <button className="bp-btn secondary" type="button" disabled={busy !== ''} onClick={onNew}>
            Записать новый процесс
          </button>
        )}
      </div>

      <div className="sa-chat" role="log" aria-live="polite">
        {info.chat.map((item, index) =>
          item.role === 'user' ? (
            <div key={index} className="sa-msg user">
              <div className="sa-bubble">{item.text}</div>
            </div>
          ) : item.role === 'note' ? (
            <div key={index} className="sa-note">
              {item.text}
            </div>
          ) : (
            <AiMessage key={index}>
              {index === 0 && <ProcessCard process={info.process} />}
              {item.text && <p>{item.text}</p>}
              {item.questions.map((question, number) => (
                <div key={number} className="sa-msg-question">
                  {question.text}
                  {question.why && <span className="sa-msg-why">{question.why}</span>}
                </div>
              ))}
            </AiMessage>
          )
        )}

        <StageMessage
          campaign={campaign}
          busy={busy}
          showInstruction={showInstruction}
          onToggleInstruction={() => setShowInstruction((prev) => !prev)}
          onRetry={onRetry}
          onCreate={onCreate}
          onOpen={onOpen}
        />
        <div ref={end} />
      </div>

      {asking && (
        <form
          className="sa-composer"
          onSubmit={(event) => {
            event.preventDefault()
            send(false)
          }}
        >
          {upcoming.length > 0 && (
            <div className="sa-upcoming">
              <span className="sa-upcoming-title">Ещё хочу уточнить — список обновится после вашего ответа</span>
              <ul>
                {upcoming.map((item) => (
                  <li key={item.id}>{item.text}</li>
                ))}
              </ul>
            </div>
          )}
          <div className="sa-composer-box">
            <textarea
              rows={2}
              value={draft}
              maxLength={4000}
              disabled={busy !== ''}
              placeholder="Ваш ответ своими словами"
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  send(false)
                }
              }}
            />
            <button
              className="sa-send"
              type="submit"
              aria-label="Отправить ответ"
              disabled={busy !== '' || !draft.trim()}
            >
              {busy === 'answer' ? <span className="bp-spinner sw-spinner-light" /> : <SendIcon />}
            </button>
          </div>
          <div className="sa-composer-foot">
            <span className="bp-hint">
              Не знаете ответа — так и напишите. Хватит вопросов — формируйте агента по тому, что уже есть.
            </span>
            <button className="bp-btn" type="button" disabled={busy !== ''} onClick={() => send(true)}>
              {busy === 'enough' ? <span className="bp-spinner sw-spinner-light" /> : null}
              Сформировать агента
            </button>
          </div>
        </form>
      )}
    </section>
  )
}

function AiMessage({ children }: { children: React.ReactNode }): React.JSX.Element {
  return (
    <div className="sa-msg ai">
      <span className="sa-avatar" aria-hidden="true">
        ИИ
      </span>
      <div className="sa-bubble">{children}</div>
    </div>
  )
}

function ProcessCard({ process }: { process: ScreenAgentCampaign['agent']['process'] }): React.JSX.Element | null {
  if (!process.name) return null
  return (
    <div className="sa-process">
      <h3 className="bp-card-title">{process.name}</h3>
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
    </div>
  )
}

interface StageMessageProps {
  campaign: ScreenAgentCampaign
  busy: string
  showInstruction: boolean
  onToggleInstruction: () => void
  onRetry: () => void
  onCreate: () => void
  onOpen: () => void
}

function StageMessage(props: StageMessageProps): React.JSX.Element | null {
  const { campaign, busy, showInstruction, onToggleInstruction, onRetry, onCreate, onOpen } = props
  const info = campaign.agent
  const typing = (text: string): React.JSX.Element => (
    <AiMessage>
      <p className="sa-typing">
        <span className="bp-spinner sw-spinner-inline" /> {text}
      </p>
    </AiMessage>
  )
  const instruction = info.instruction ? (
    <div className="sa-instruction">
      <button className="bp-toggle" type="button" onClick={onToggleInstruction}>
        {showInstruction ? 'Скрыть инструкцию' : 'Показать инструкцию для агента'}
      </button>
      {showInstruction && <pre className="sa-instruction-text">{info.instruction}</pre>}
    </div>
  ) : null

  if (campaign.status === 'stopped' && !info.stage) {
    return <div className="sa-note">Запись остановлена без создания агента.</div>
  }
  if (info.stage === 'transcribing') {
    const left = campaign.fragments.pending
    return typing(`Расшифровываю последние фрагменты записи${left ? `: осталось ${left}` : '…'}`)
  }
  if (info.stage === 'thinking') {
    return typing(
      info.rounds ? 'Учитываю ваш ответ и пересобираю вопросы…' : 'Смотрю запись и разбираюсь, что это за процесс…'
    )
  }
  if (info.stage === 'ready' || info.stage === 'creating') {
    if (!info.createError) {
      return (
        <AiMessage>
          <p className="sa-typing">
            <span className="bp-spinner sw-spinner-inline" /> Инструкция готова — формирую агента…
          </p>
          {instruction}
        </AiMessage>
      )
    }
    return (
      <AiMessage>
        <p>Агент не сформировался: {info.createError}</p>
        {instruction}
        <div className="sw-actions">
          <button className="bp-btn" type="button" disabled={busy !== ''} onClick={onCreate}>
            {busy === 'agent' ? <span className="bp-spinner sw-spinner-light" /> : null}
            Сформировать агента
          </button>
        </div>
      </AiMessage>
    )
  }
  if (info.stage === 'done') {
    return (
      <AiMessage>
        <p>Агент формируется по инструкции из записи.</p>
        {instruction}
        {info.sessionId && (
          <div className="sw-actions">
            <button className="bp-btn" type="button" onClick={onOpen}>
              Открыть агента
              <ChevronRight />
            </button>
          </div>
        )}
      </AiMessage>
    )
  }
  if (info.stage === 'empty') {
    return (
      <AiMessage>
        <p>{info.error || 'В записи нечего разбирать.'}</p>
      </AiMessage>
    )
  }
  if (info.stage === 'error') {
    return (
      <AiMessage>
        <p>Разбор не удался: {info.error}</p>
        <div className="sw-actions">
          <button className="bp-btn" type="button" disabled={busy !== ''} onClick={onRetry}>
            Повторить
          </button>
        </div>
      </AiMessage>
    )
  }
  return null
}

function SendIcon(): React.JSX.Element {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 19V5M5 12l7-7 7 7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}
