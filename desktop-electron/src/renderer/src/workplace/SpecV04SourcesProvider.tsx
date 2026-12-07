import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode
} from 'react'
import { useReportError } from '../components/ErrorToast'
import { api } from '../api/client'
import { userFacingOneCError } from './onecSessionHints'
import { isTechnicalTurboMessage } from './turboSession'
import type { UserProfile } from '../api/types'
import { platformTaskToRow } from './platformTasks'
import {
  countMeetingsOnDay,
  dedupeMeetingEvents,
  ensureOutlookMeetings,
  useOutlookSyncTick,
  type MeetingEvent
} from '../utils/outlookMeetings'
import { hasComPassword } from '../store/session'
import { erpActorFio, outlookMailboxAddress } from './userContext'
import {
  agentToProcessRow,
  erpTaskToProcessRow,
  mailRowToProcessRow,
  meetingToProcessRow,
  turboProjectToProcessRow
} from './specV04Mappers'
import type { SpecMailRow, SpecProcessRow, SpecProjectRow, SpecTaskRow } from './specV04DemoData'
import { useWorkplaceData } from './WorkplaceBoard'
import { summarizeDayLaunches } from './todayKpiLaunches'
import { useGridDataRefreshContext } from './GridDataRefreshContext'
import { useTrackedCalendarsVersion } from '../utils/trackedCalendars'
import { useOwnMeetingsVersion } from './ownMeetings'
import {
  fetchOrchestratorCoreSources,
  loadOrchestratorErpTasks,
  ORCH_SOURCE_ID,
  type OrchestratorErpLoad
} from './orchestratorTaskSources'
import { loadOrchestratorMail } from './mailProbe'
import { OUTLOOK_MAIL_EPOCH } from '../utils/outlookMail'
import { useWorkplacePeriod } from './workplacePeriod'

function SourceErrorToast({
  erp,
  turbo,
  common,
  platform,
  mail
}: {
  erp: string
  turbo: string
  common: string
  platform: string
  mail: string
}): null {
  const turboText = isTechnicalTurboMessage(turbo) ? '' : turbo
  const text = [erp, turboText, common, platform, mail]
    .map((item) => userFacingOneCError(item))
    .map((item) => item.trim())
    .filter(Boolean)
    .join('\n')
  useReportError(text)
  return null
}
import type { SpecV04SourcesState } from './useSpecV04Data'
import { diffAndStoreOneCTaskSnapshot } from './onecTaskSnapshot'

const EMPTY: SpecV04SourcesState = {
  sourcesLoading: false,
  tableLoading: false,
  loading: false,
  error: '',
  outlookMailbox: '',
  erpFio: '',
  erpTasks: [],
  erpTaskCount: 0,
  turboTasks: [],
  turboTaskCount: 0,
  turboLoading: false,
  turboError: '',
  allTaskCount: 0,
  projects: [],
  projectCount: 0,
  mailRows: [],
  mailCount: 0,
  mailLoading: false,
  mailMailbox: '',
  mailImapPrimary: false,
  mailComError: '',
  mailImapError: '',
  mailImapStatus: '',
  processRows: [],
  todayProcessRows: [],
  boardEvents: [],
  boardAgents: [],
  allProcessRows: [],
  meetingCount: 0,
  meetingCountToday: 0,
  meetings: [],
  meetingsLoading: false,
  erpError: '',
  erpLoading: false,
  erpRefreshing: false,
  erpSecondaryHint: '',
  sources: { erp: '—', turbo: '—', mail: '—' },
  turboNoSession: false,
  comPasswordInSession: false,
  oneCAuthFailure: false,
  newOneCTaskKeys: new Set(),
  platformTasks: [],
  platformTaskCount: 0,
  platformLoading: false,
  platformError: '',
  user: null
}

const PLATFORM_POLL_MS = 60_000
/** Исполненные и отклонённые задачи платформы видны ещё неделю — чтобы постановщик увидел итог. */
const PLATFORM_CLOSED_KEEP_MS = 7 * 24 * 3600 * 1000

export const SpecV04SourcesContext = createContext<SpecV04SourcesState>(EMPTY)

export function SpecV04SourcesProvider({
  user,
  comCredsRevision = 0,
  children
}: {
  user: UserProfile
  /** From getComCredentialsRevision() — refetch 1C after password re-entry. */
  comCredsRevision?: number
  children: ReactNode
}): React.JSX.Element {
  const erpFio = erpActorFio(user)
  const outlookMailbox = outlookMailboxAddress(user)
  const { from: mailPeriodFrom, to: mailPeriodTo } = useWorkplacePeriod()
  const mailPeriodKey = `${mailPeriodFrom}:${mailPeriodTo}`
  const mailPeriodKeyRef = useRef('')
  const { generation, takeHardRefresh } = useGridDataRefreshContext()
  const trackedVersion = useTrackedCalendarsVersion()
  const ownMeetingsVersion = useOwnMeetingsVersion()
  const outlookSync = useOutlookSyncTick()
  const meetingsGeneration = useRef(generation)
  const { agents, board, loading: agentsLoading } = useWorkplaceData({
    userId: user.id || '',
    fio: erpFio
  })

  const [sourcesLoading, setSourcesLoading] = useState(true)
  const [erpRefreshing, setErpRefreshing] = useState(false)
  const [turboNoSession, setTurboNoSession] = useState(false)
  const [error, setError] = useState('')
  const [erpTasks, setErpTasks] = useState<SpecTaskRow[]>([])
  const [turboTasks, setTurboTasks] = useState<SpecTaskRow[]>([])
  const [turboTasksError, setTurboTasksError] = useState('')
  const [erpSource, setErpSource] = useState('—')
  const [erpError, setErpError] = useState('')
  const [erpSecondaryHint, setErpSecondaryHint] = useState('')
  const [projects, setProjects] = useState<SpecProjectRow[]>([])
  const [turboSource, setTurboSource] = useState('—')
  const [mailRows, setMailRows] = useState<SpecMailRow[]>([])
  const [mailSource, setMailSource] = useState('—')
  const [mailMailbox, setMailMailbox] = useState('')
  const [mailComError, setMailComError] = useState('')
  const [mailImapError, setMailImapError] = useState('')
  const [mailImapPrimary, setMailImapPrimary] = useState(false)
  const [mailImapStatus, setMailImapStatus] = useState('')
  const [meetings, setMeetings] = useState<MeetingEvent[]>([])
  const [meetingsLoading, setMeetingsLoading] = useState(true)
  const meetingsCountRef = useRef(0)
  meetingsCountRef.current = meetings.length
  const [oneCAuthFailure, setOneCAuthFailure] = useState(false)
  const [newOneCTaskKeys, setNewOneCTaskKeys] = useState<ReadonlySet<string>>(() => new Set())
  const snapshotUserRef = useRef('')
  const hasLoadedSourcesRef = useRef(false)
  const erpRefreshToken = useRef(0)
  const liveOneCSessionRef = useRef('')
  /** Выгрузка с диска: показываем её только если живая не дошла. */
  const cachedErpRef = useRef<OrchestratorErpLoad | null>(null)
  const [erpLivePending, setErpLivePending] = useState(false)

  const publishErpLoad = useCallback(
    (load: OrchestratorErpLoad, userId: string): void => {
      setErpTasks(load.tasks)
      setErpSource(load.sourceLabel)
      const erpLoaded =
        !load.oneCAuthFailure &&
        load.sourceLabel !== 'stub' &&
        (load.tasks.length > 0 || !load.error?.trim())
      if (erpLoaded && userId && snapshotUserRef.current !== userId) {
        snapshotUserRef.current = userId
        setNewOneCTaskKeys(diffAndStoreOneCTaskSnapshot(userId, load.tasks))
      }
    },
    []
  )

  useEffect(() => {
    if (!user.id) {
      setSourcesLoading(false)
      setTurboNoSession(false)
      setErpLivePending(false)
      setErpRefreshing(false)
      return
    }
    let alive = true
    const refreshToken = ++erpRefreshToken.current
    ;(async () => {
      if (!hasLoadedSourcesRef.current) setSourcesLoading(true)
      setError('')
      setTurboTasksError('')
      setOneCAuthFailure(false)
      const forced = takeHardRefresh()
      if (forced) setErpRefreshing(true)
      try {
        const bundle = await fetchOrchestratorCoreSources(user, erpFio, {
          forceRefresh: forced
        })
        if (!alive) return

        setErpError(bundle.erp.error)
        setErpSecondaryHint(bundle.erp.erpSecondaryHint || '')
        setOneCAuthFailure(bundle.erp.oneCAuthFailure)
        // Список с диска показываем сразу. Живая выгрузка ДО идёт несколько минут
        // и подменяет строки, когда дойдёт; до этого таблица не стоит на «Загружаем…».
        const liveRefreshPlanned = !forced && Boolean(erpFio) && !bundle.erp.oneCAuthFailure
        publishErpLoad(bundle.erp, user.id)
        if (liveRefreshPlanned) {
          cachedErpRef.current = bundle.erp
          liveOneCSessionRef.current = ''
          setErpLivePending(true)
        } else {
          cachedErpRef.current = null
          setErpLivePending(false)
        }
        const blockingErp = bundle.erp.error?.trim() || ''
        if (blockingErp) {
          setError((prev) => (prev && prev.includes(blockingErp) ? prev : blockingErp))
        }

        setProjects(bundle.turbo.projects)
        setTurboSource(bundle.turbo.sourceLabel)
        setTurboNoSession(bundle.turbo.turboNoSession)
        setTurboTasks(bundle.turboTasks.tasks)
        setTurboTasksError(bundle.turboTasks.error || '')
        if (bundle.turbo.hint?.trim() && !bundle.turbo.projects.length) {
          setTurboTasksError((prev) =>
            prev ? `${prev} · ${bundle.turbo.hint}` : bundle.turbo.hint
          )
        }
        if (bundle.turboTasks.error?.trim() && bundle.turboTasks.tasks.length) {
          setErpSecondaryHint((prev) =>
            prev ? `${prev} · Turbo: ${bundle.turboTasks.error}` : `Turbo: ${bundle.turboTasks.error}`
          )
        }

      } catch (err) {
        if (alive) {
          setError(err instanceof Error ? err.message : 'Не удалось загрузить данные')
          setErpLivePending(false)
        }
      } finally {
        if (alive) {
          hasLoadedSourcesRef.current = true
          setSourcesLoading(false)
        }
        if (erpRefreshToken.current === refreshToken) setErpRefreshing(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [user.id, erpFio, outlookMailbox, generation, comCredsRevision])

  // Живая выгрузка ДО идёт следом. Пока её нет, в таблице уже лежит список с диска.
  // Один обрыв (перезапуск backend) не оставляем насовсем: пробуем ещё раз.
  useEffect(() => {
    if (!user.id || !erpFio || sourcesLoading || !erpLivePending) return
    const sessionKey = `${user.id}:${erpFio}`
    if (
      liveOneCSessionRef.current === `${sessionKey}:done` ||
      liveOneCSessionRef.current === `${sessionKey}:run`
    ) {
      return
    }
    liveOneCSessionRef.current = `${sessionKey}:run`
    const diskNote = 'Живая выгрузка 1С не дошла — список из последней выгрузки на диске'
    let alive = true
    const dropDiskNote = (prev: string): string =>
      prev
        .split(' · ')
        .map((part) => part.trim())
        .filter((part) => part && part !== diskNote)
        .join(' · ')
    void (async () => {
      let fresh: Awaited<ReturnType<typeof loadOrchestratorErpTasks>> | null = null
      for (let attempt = 0; attempt < 3 && alive; attempt += 1) {
        if (attempt > 0) await new Promise((resolve) => setTimeout(resolve, 2000 * attempt))
        if (!alive) return
        try {
          fresh = await loadOrchestratorErpTasks(user, erpFio, { forceRefresh: true })
        } catch {
          fresh = null
          continue
        }
        if (fresh.oneCAuthFailure) break
        if (fresh.tasks.length) {
          publishErpLoad(fresh, user.id)
          setErpError('')
          setOneCAuthFailure(false)
          setErpSecondaryHint((prev) => {
            const rest = dropDiskNote(prev)
            const warning = fresh?.error.trim() || ''
            if (!warning) return rest
            return rest ? `${rest} · ${warning}` : warning
          })
          return
        }
      }
      if (!alive) return
      const fallback = cachedErpRef.current
      if (fallback) {
        publishErpLoad(fallback, user.id)
        setErpSecondaryHint((prev) => (prev.includes(diskNote) ? prev : prev ? `${prev} · ${diskNote}` : diskNote))
      } else if (fresh?.error) {
        setErpError((prev) => prev || fresh.error)
      }
      if (fresh?.oneCAuthFailure) setOneCAuthFailure(true)
    })().finally(() => {
      if (alive) {
        liveOneCSessionRef.current = `${sessionKey}:done`
        setErpLivePending(false)
      } else if (liveOneCSessionRef.current === `${sessionKey}:run`) {
        liveOneCSessionRef.current = ''
      }
    })
    return () => {
      alive = false
    }
  }, [user.id, erpFio, sourcesLoading, erpLivePending, publishErpLoad])

  useEffect(() => {
    if (!user.id) return
    let alive = true
    void loadOrchestratorMail(
      { dateFrom: mailPeriodFrom, dateTo: mailPeriodTo },
      { forceOutlook: takeHardRefresh() }
    ).then((mail) => {
      if (!alive) return
      setMailRows(mail.rows)
      setMailSource(mail.sourceLabel)
      setMailMailbox(mail.mailbox)
      setMailComError(mail.comError || '')
      setMailImapError(mail.imapError || '')
      setMailImapPrimary(Boolean(mail.imapPrimary))
      setMailImapStatus(mail.imapStatus || '')
      mailPeriodKeyRef.current = mailPeriodKey
    })
    return () => {
      alive = false
    }
  }, [user.id, mailPeriodFrom, mailPeriodTo, mailPeriodKey, generation, OUTLOOK_MAIL_EPOCH])

  useEffect(() => {
    if (!user.id) {
      setMeetingsLoading(false)
      return
    }
    let alive = true
    if (meetingsCountRef.current === 0) setMeetingsLoading(true)
    const today = new Date()
    const force = outlookSync > 0 || meetingsGeneration.current !== generation
    meetingsGeneration.current = generation
    void ensureOutlookMeetings('week', today, { owner: erpFio, force })
      .then((cal) => {
        if (alive) setMeetings(dedupeMeetingEvents(cal.meetings || []))
      })
      .catch(() => {
        if (alive) setMeetings([])
      })
      .finally(() => {
        if (alive) setMeetingsLoading(false)
      })
    return () => {
      alive = false
    }
  }, [user.id, erpFio, generation, trackedVersion, ownMeetingsVersion, outlookSync])

  const regRows = useMemo(() => {
    return agents.filter((a) => !a.standalone).map(agentToProcessRow)
  }, [agents])

  const todayLaunch = useMemo(
    () => summarizeDayLaunches(board.events, board.agents, new Date()),
    [board.agents, board.events]
  )

  const todayProcessRows = useMemo(() => {
    const due = new Set(todayLaunch.agentIds)
    const done = new Set(todayLaunch.agentDoneIds)
    return agents
      .filter((agent) => !agent.standalone && due.has(agent.workflowId))
      .map((agent) => {
        const row = agentToProcessRow(agent)
        if (done.has(agent.workflowId)) {
          return { ...row, status: 'Выполнен', statusTone: 'green' as const, progress: 100 }
        }
        return { ...row, status: 'В работе', statusTone: 'blue' as const }
      })
  }, [agents, todayLaunch.agentDoneIds, todayLaunch.agentIds])

  const allTaskCount = useMemo(
    () => erpTasks.length + turboTasks.length + regRows.length,
    [erpTasks.length, turboTasks.length, regRows.length]
  )

  const [platformTasks, setPlatformTasks] = useState<SpecTaskRow[]>([])
  const [platformLoading, setPlatformLoading] = useState(true)
  const [platformError, setPlatformError] = useState('')

  // Задачи от коллег приходят без действий пользователя, поэтому список ещё и опрашиваем.
  useEffect(() => {
    if (!user.id) return
    let alive = true
    const load = (): void => {
      void api
        .listPlatformTasks()
        .then((items) => {
          if (!alive) return
          const keepSince = Date.now() - PLATFORM_CLOSED_KEEP_MS
          setPlatformTasks(
            items
              .filter((task) => task.status === 'open' || new Date(task.statusAt || 0).getTime() >= keepSince)
              .map(platformTaskToRow)
          )
          setPlatformError('')
        })
        .catch((err: unknown) => {
          if (alive) setPlatformError(err instanceof Error ? err.message : 'Задачи платформы не загрузились')
        })
        .finally(() => {
          if (alive) setPlatformLoading(false)
        })
    }
    load()
    const timer = window.setInterval(load, PLATFORM_POLL_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [user.id, generation])

  const allProcessRows = useMemo(() => {
    const erpRows = erpTasks.map(erpTaskToProcessRow)
    const projRows = projects.map(turboProjectToProcessRow)
    const mailProcessRows = mailRows.map((m, index) => mailRowToProcessRow(m, index))
    const meetRows = meetings.map(meetingToProcessRow)
    return [...regRows, ...erpRows, ...projRows, ...mailProcessRows, ...meetRows]
  }, [regRows, erpTasks, projects, mailRows, meetings])

  const meetingCountToday = useMemo(() => countMeetingsOnDay(meetings), [meetings])

  const tableLoading = agentsLoading
  const erpLoading = (sourcesLoading || erpLivePending) && erpTasks.length === 0
  const value = useMemo(
    (): SpecV04SourcesState => ({
      sourcesLoading,
      tableLoading,
      loading: erpLoading || tableLoading,
      error,
      outlookMailbox,
      erpFio,
      erpError,
      erpLoading,
      erpRefreshing,
      erpSecondaryHint,
      erpTasks,
      erpTaskCount: erpTasks.length,
      turboTasks,
      turboTaskCount: turboTasks.length,
      turboLoading: sourcesLoading,
      turboError: turboTasksError,
      allTaskCount: allTaskCount + platformTasks.length,
      projects,
      projectCount: projects.length,
      mailRows,
      mailCount: mailRows.length,
      mailLoading: sourcesLoading,
      mailMailbox,
      mailImapPrimary,
      mailComError,
      mailImapError,
      mailImapStatus,
      processRows: regRows,
      todayProcessRows,
      boardEvents: board.events,
      boardAgents: board.agents,
      allProcessRows,
      meetingCount: meetings.length,
      meetingCountToday,
      meetings,
      meetingsLoading,
      sources: {
        erp: erpSource || ORCH_SOURCE_ID.erpPm,
        turbo: turboSource || ORCH_SOURCE_ID.turboProject,
        mail: mailSource
      },
      turboNoSession,
      comPasswordInSession: hasComPassword(),
      oneCAuthFailure,
      newOneCTaskKeys,
      platformTasks,
      platformTaskCount: platformTasks.length,
      platformLoading,
      platformError,
      user
    }),
    [
      platformTasks,
      platformLoading,
      platformError,
      sourcesLoading,
      erpLoading,
      tableLoading,
      error,
      outlookMailbox,
      erpFio,
      erpError,
      erpRefreshing,
      erpSecondaryHint,
      erpTasks,
      turboTasks,
      allTaskCount,
      turboTasksError,
      projects,
      mailRows,
      mailMailbox,
      mailComError,
      mailImapError,
      mailImapPrimary,
      mailImapStatus,
      regRows,
      todayProcessRows,
      board.events,
      board.agents,
      allProcessRows,
      meetings,
      meetingsLoading,
      meetingCountToday,
      erpSource,
      turboSource,
      mailSource,
      turboNoSession,
      comCredsRevision,
      oneCAuthFailure,
      newOneCTaskKeys,
      user
    ]
  )

  return (
    <SpecV04SourcesContext.Provider value={value}>
      <SourceErrorToast
        erp={erpError}
        turbo={turboTasksError}
        common={error}
        platform={platformError}
        mail={[mailComError, mailImapError].filter(Boolean).join('\n')}
      />
      {children}
    </SpecV04SourcesContext.Provider>
  )
}

export function useSpecV04SourcesContext(): SpecV04SourcesState {
  return useContext(SpecV04SourcesContext)
}
