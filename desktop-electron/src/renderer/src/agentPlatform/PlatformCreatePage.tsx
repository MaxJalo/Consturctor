import { useCallback, useEffect, useState } from 'react'
import { apiGet, apiList, apiRequest } from './api/client'
import type { AgentPassport, AgentSchedule, PlatformConfig, PlatformSession, PlatformSessionDetail } from './api/types'
import { BotIcon, ChevronRightIcon } from './components/Icons'
import { AgentSession } from './pages/AgentSession'
import { AgentIcon, AgentPassportView } from './pages/AgentPassportView'
import { ScheduleCard } from './pages/ScheduleCard'
import './styles/index.css'

/** Конфигурация 2: по задаче пользователя план, прогон по плану, затем паспорт и иконка. */
export const CREATE_CONFIG_ID = '02-plan-instruction'

const SHOW_PROGRESS_KEY = 'constructor.agentPlatform.showProgress'
const AGENT_POLL_MS = 4000

// Создание переживает уход со страницы: «+» вернёт к агенту, пока он формируется или ждёт публикации.
let openedSession: string | null = null
let openedStep: 'work' | 'passport' | 'schedule' = 'work'

/** Следующее открытие страницы покажет эту сессию создания, а не пустое поле задачи. */
export function showCreateSession(sessionId: string): void {
  openedSession = sessionId
  openedStep = 'work'
}

/** Расписание, которое человек задаёт сам, если облачный агент его не предложил. */
const BLANK_SCHEDULE: AgentSchedule = {
  kind: 'time',
  times: ['09:00'],
  every: 1,
  unit: 'hours',
  weekdays: [0, 1, 2, 3, 4],
  window_start: '',
  window_end: '',
  reason: '',
  confirmed: false
}

type CreateStep = 'work' | 'passport' | 'schedule'

type CreatedAgent = {
  id: string
  title: string
  instruction: string
  passport: AgentPassport | null
  icon_svg: string
  profile_status: '' | 'pending' | 'ready' | 'error'
  profile_error: string
  schedule: AgentSchedule | null
}

function readShowProgress(): boolean {
  try {
    return localStorage.getItem(SHOW_PROGRESS_KEY) === 'true'
  } catch {
    return false
  }
}

function agentStage(agent: CreatedAgent | null, session: PlatformSession | null): string {
  if (!agent || !agent.instruction) return 'Составляет план — он станет инструкцией агента'
  if (agent.profile_status === 'pending') return 'Облачный агент заполняет паспорт и предлагает расписание…'
  if (session?.status === 'running') return 'Выполняет план · затем можно назвать агента и опубликовать'
  if (agent.schedule?.confirmed) return 'Агент опубликован'
  if (session?.status === 'finished') {
    if (agent.profile_status === 'error') {
      return 'Прогон готов · паспорт не собрался — назовите агента и выставьте расписание сами'
    }
    if (agent.profile_status === 'ready') return 'Прогон готов · проверьте название и расписание, затем опубликуйте'
    return 'Прогон готов · назовите агента, выставьте расписание и опубликуйте'
  }
  return 'Название и расписание появятся после успешного прогона'
}

interface PlatformCreatePageProps {
  onBack: () => void
  onOpenAgent: (agentId: string, title: string) => void
}

/** «Создать» → «+»: новый ИИ-агент конфигурацией 2, так же как в TurboTester. */
export function PlatformCreatePage({ onBack, onOpenAgent }: PlatformCreatePageProps): React.JSX.Element {
  const [configs, setConfigs] = useState<PlatformConfig[]>([])
  const [loadError, setLoadError] = useState('')
  const [sessionId, setSessionId] = useState<string | null>(() => openedSession)
  const [session, setSession] = useState<PlatformSession | null>(null)
  const [agent, setAgent] = useState<CreatedAgent | null>(null)
  const [step, setStepState] = useState<CreateStep>(() => (openedSession ? openedStep : 'work'))
  const [showProgress, setShowProgressState] = useState(readShowProgress)
  const [name, setName] = useState('')
  const [nameTouched, setNameTouched] = useState(false)

  const setStep = useCallback((value: CreateStep) => {
    openedStep = value
    setStepState(value)
  }, [])

  const setShowProgress = useCallback((value: boolean) => {
    setShowProgressState(value)
    try {
      localStorage.setItem(SHOW_PROGRESS_KEY, String(value))
    } catch {
      /* настройка остаётся только в этом окне */
    }
  }, [])

  const openSession = useCallback((id: string | null) => {
    openedSession = id
    openedStep = 'work'
    setSessionId(id)
    setSession(null)
    setAgent(null)
    setName('')
    setNameTouched(false)
    setStepState('work')
  }, [])

  useEffect(() => {
    let alive = true
    apiGet<{ items: PlatformConfig[] }>('/api/v1/platform/configs').then(
      (data) => {
        if (!alive) return
        setConfigs(data.items)
        setLoadError(data.items.some((item) => item.id === CREATE_CONFIG_ID) ? '' : 'Конфигурация 2 не найдена')
      },
      (reason: unknown) => {
        if (alive) setLoadError(reason instanceof Error ? reason.message : 'Платформа агентов недоступна')
      }
    )
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    if (!sessionId) return
    let alive = true
    const load = async (): Promise<void> => {
      try {
        const detail = await apiGet<PlatformSessionDetail>(
          `/api/v1/platform/sessions/${encodeURIComponent(sessionId)}?since=${Number.MAX_SAFE_INTEGER}`
        )
        if (!alive) return
        setSession(detail.session)
        const agents = await apiList<CreatedAgent>('/api/v1/platform/agents')
        if (alive) setAgent(agents.find((item) => item.id === detail.session.agent_id) ?? null)
      } catch {
        /* ошибку сессии показывает лента */
      }
    }
    void load()
    const timer = window.setInterval(() => void load(), AGENT_POLL_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [sessionId])

  const hasPlan = Boolean(agent?.instruction.trim())
  const profilePending = agent?.profile_status === 'pending'
  const runFinished = session?.status === 'finished'
  const scheduleConfirmed = Boolean(agent?.schedule?.confirmed)
  const canAdvance = Boolean(runFinished && hasPlan && !profilePending && !scheduleConfirmed)
  const agentTitle = name.trim() || agent?.passport?.name || agent?.title || session?.agent_title || 'Новый ИИ-агент'
  const nameReady = name.trim().length >= 2

  useEffect(() => {
    if (nameTouched) return
    const suggested = agent?.passport?.name.trim()
    if (suggested) setName(suggested)
  }, [agent?.passport?.name, nameTouched])

  const saveTitle = useCallback(async (): Promise<void> => {
    const title = name.trim()
    if (!agent || title.length < 2) throw new Error('Назовите агента')
    await apiRequest<{ title: string }>(
      'PUT',
      `/api/v1/platform/agents/${encodeURIComponent(agent.id)}/title`,
      { title }
    )
    setAgent((current) =>
      current
        ? { ...current, title, passport: current.passport ? { ...current.passport, name: title } : current.passport }
        : current
    )
  }, [agent, name])

  const finishPublish = useCallback(
    (schedule: AgentSchedule) => {
      setAgent((current) => (current ? { ...current, schedule } : current))
      openedSession = null
      openedStep = 'work'
      onOpenAgent(agent?.id || '', name.trim() || agentTitle)
    },
    [agent?.id, agentTitle, name, onOpenAgent]
  )

  return (
    <div className="tt-root pcreate" data-theme="light">
      {loadError ? <p className="agent-error pcreate-error">{loadError}</p> : null}
      <div className="pcreate-step" hidden={step !== 'work'}>
        {sessionId ? (
          <div className="pcreate-agent">
            <span className={agent?.profile_status === 'pending' ? 'pagent-avatar profiling' : 'pagent-avatar'}>
              {agent?.icon_svg ? <AgentIcon svg={agent.icon_svg} size={22} /> : <BotIcon size={22} />}
            </span>
            <div className="pagent-title">
              <strong title={agent?.title || session?.agent_title}>{agentTitle}</strong>
              <span>{agentStage(agent, session)}</span>
            </div>
            {scheduleConfirmed && agent ? (
              <button
                type="button"
                className="send tt-agent-run"
                onClick={() => onOpenAgent(agent.id, agentTitle)}
              >
                <span>Открыть агента</span>
                <ChevronRightIcon size={14} />
              </button>
            ) : canAdvance ? (
              <button type="button" className="send tt-agent-run" onClick={() => setStep('passport')}>
                <span>Назвать и опубликовать</span>
                <ChevronRightIcon size={14} />
              </button>
            ) : null}
          </div>
        ) : null}
        <AgentSession
          target={sessionId ? { kind: 'session', sessionId } : { kind: 'create', configId: CREATE_CONFIG_ID }}
          configs={configs}
          backLabel="Создать"
          showProgress={showProgress}
          onShowProgress={setShowProgress}
          onBack={() => {
            const keep =
              session?.status === 'running' ||
              Boolean(agent?.instruction.trim() && !agent.schedule?.confirmed && session?.status === 'finished')
            if (!keep) {
              openedSession = null
              openedStep = 'work'
            }
            onBack()
          }}
          onOpened={openSession}
        />
      </div>
      {step === 'passport' ? (
        <section className="pcreate-panel" aria-label="Название агента">
          <div className="pcreate-panel-bar">
            <button type="button" className="agent-back" onClick={() => setStep('work')}>
              Назад
            </button>
            <h2>Название агента</h2>
          </div>
          <label className="pcreate-name">
            <span>Как агент будет называться в списке</span>
            <input
              value={name}
              maxLength={120}
              placeholder="Например, Приказы по протоколу"
              onChange={(event) => {
                setNameTouched(true)
                setName(event.target.value)
              }}
            />
          </label>
          {agent?.profile_status === 'error' ? (
            <p className="pcreate-note">Паспорт не собрался автоматически. Название и расписание можно задать здесь.</p>
          ) : null}
          {agent?.passport ? <AgentPassportView passport={{ ...agent.passport, name: name.trim() || agent.passport.name }} /> : null}
          <div className="pcreate-next">
            <button
              type="button"
              className="send tt-agent-run"
              disabled={!nameReady}
              onClick={() => setStep('schedule')}
            >
              <span>Далее к расписанию</span>
              <ChevronRightIcon size={14} />
            </button>
          </div>
        </section>
      ) : null}
      {step === 'schedule' && agent ? (
        <section className="pcreate-panel" aria-label="Расписание">
          <div className="pcreate-panel-bar">
            <button type="button" className="agent-back" onClick={() => setStep('passport')}>
              Назад
            </button>
            <h2>Расписание</h2>
          </div>
          <p className="pcreate-note">
            {name.trim() ? `Агент «${name.trim()}». ` : ''}
            После публикации он появится в «Моих агентах» и будет запускаться по этому расписанию.
          </p>
          <ScheduleCard
            key={agent.schedule ? 'proposed' : 'blank'}
            agentId={agent.id}
            schedule={agent.schedule ?? BLANK_SCHEDULE}
            initiallyEditing={!agent.schedule}
            saveLabel="Опубликовать"
            onBeforeSave={saveTitle}
            onSaved={finishPublish}
          />
        </section>
      ) : null}
    </div>
  )
}
