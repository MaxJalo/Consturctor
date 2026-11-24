import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { agentClient } from '../api/agent'
import { api } from '../api/client'
import type { AgentEvent, AgentRunHistoryItem, CalendarEvent } from '../api/types'
import { buildFeedItems, isTriggerCheckNoise, omitTriggerCheckNoise, settleOpenFeedTools } from '../components/agentfeed/build'
import {
  applyAgentEvent,
  createRunState,
  deriveLatestOutput,
  pushSystem,
  pushUserMessage as reducerPushUser,
  type RunState
} from '../components/agentfeed/runReducer'
import { windowFor } from '../utils/calendar'
import {
  eventBackendRunId,
  eventWorkflowId,
  isInFlightRunStatus,
  isLiveRunState,
  shouldTrackLiveRun
} from './liveRun'

const HUNG_STARTED_MS = 4 * 60 * 1000
const SDK_DEAD_ANSWER = 'Cursor SDK не отвечает'

export interface RunEntry {
  workflowId: string
  title: string
  /** Cursor SDK agent id to resume the same thread on the next message. */
  resumeAgentId: string
  /** Backend AgentRun id, when the sidecar reports it. */
  backendRunId: string
  state: RunState
}

interface StartRunOptions {
  workflowId: string
  title: string
  message: string
  /** Message text shown in the feed (may include attachment names). */
  shownMessage?: string
  filePaths?: string[]
  resumeAgentId?: string
  /** Cancel the live run and start a new one instead of focusing it. */
  forceRestart?: boolean
}

export interface RunStore {
  entries: Record<string, RunEntry>
  getRun: (workflowId: string) => RunEntry | undefined
  /** Running or waiting-for-user runs, for the top banner. */
  activeAgents: () => RunEntry[]
  startRun: (opts: StartRunOptions) => string
  answer: (workflowId: string, requestId: string, value: string, filePaths?: string[], ok?: boolean) => void
  respondHitl: (workflowId: string, requestId: string, approved: boolean) => void
  /** Apply a HITL decision that the main process already sent to the sidecar. */
  acknowledgeHitl: (workflowId: string, requestId: string, approved: boolean) => void
  skip: (workflowId: string) => void
  cancel: (workflowId: string) => void
  clear: (workflowId: string) => void
  /** Drop every run and stop sidecar workers. Used on logout / user switch. */
  clearAll: () => void
  /** Attach a scheduled/trigger run that the UI did not start itself. */
  noteRunning: (workflowId: string, title: string, backendRunId?: string) => void
  /** Load persisted events for a started run so the feed is not empty. */
  attachHistoryFeed: (workflowId: string) => Promise<void>
  /** Refresh banners from the board (running calendar events / lastRunStatus). */
  hydrateLive: () => Promise<void>
}

const RunContext = createContext<RunStore | null>(null)

function isEmptyTriggerCheckRun(item: AgentRunHistoryItem): boolean {
  if (isInFlightRunStatus(item.status)) return false
  const answer = (item.answer || item.summary || '').trim()
  if (isTriggerCheckNoise(answer)) return true
  return (item.source || '').toLowerCase() === 'trigger' && !answer
}

function isActive(entry: RunEntry): boolean {
  return isLiveRunState(entry.state)
}

function emptyLiveEntry(
  workflowId: string,
  title: string,
  backendRunId = '',
  runId: string | null = null
): RunEntry {
  return {
    workflowId,
    title: title || 'ИИ-агент',
    resumeAgentId: '',
    backendRunId,
    state: {
      ...createRunState(),
      running: true,
      status: 'Агент работает…',
      activeRunId: runId
    }
  }
}

export function RunProvider({ children }: { children: React.ReactNode }): React.JSX.Element {
  const [entries, setEntries] = useState<Record<string, RunEntry>>({})
  const entriesRef = useRef(entries)
  entriesRef.current = entries
  const indexRef = useRef<Record<string, string>>({})

  const fillTitle = useCallback((workflowId: string) => {
    void api
      .getWorkflow(workflowId)
      .then((record) => {
        const title = String(record.title || '').trim()
        if (!title) return
        setEntries((prev) => {
          const entry = prev[workflowId]
          if (!entry || entry.title === title) return prev
          return { ...prev, [workflowId]: { ...entry, title } }
        })
      })
      .catch(() => undefined)
  }, [])

  useEffect(() => {
    const unsubscribe = agentClient.onEvent((event: AgentEvent) => {
      const kind = String(event.kind || '')
      if (kind === 'design' || kind === 'demo' || kind === 'readiness') return
      const runId = event.runId
      if (!runId) return
      let workflowId = indexRef.current[runId]
      if (!workflowId) {
        workflowId = eventWorkflowId(event)
        if (!workflowId) return
        if (!shouldTrackLiveRun(event)) return
        indexRef.current[runId] = workflowId
        if (!entriesRef.current[workflowId]?.title) fillTitle(workflowId)
      }
      const backendRunId = eventBackendRunId(event)
      setEntries((prev) => {
        const entry = prev[workflowId] ?? emptyLiveEntry(workflowId, '', backendRunId, runId)
        const outcome = applyAgentEvent(entry.state, event)
        let state = outcome.state
        if (!state.activeRunId && event.type !== 'result' && event.type !== 'error') {
          state = { ...state, activeRunId: runId }
        }
        const next: RunEntry = {
          ...entry,
          backendRunId: backendRunId || entry.backendRunId,
          resumeAgentId: outcome.result?.agentId || entry.resumeAgentId,
          state
        }
        return { ...prev, [workflowId]: next }
      })
      if (event.type === 'result' || event.type === 'error') {
        delete indexRef.current[runId]
      }
    })
    return unsubscribe
  }, [fillTitle])

  const startRun = useCallback((opts: StartRunOptions): string => {
    const { workflowId, title, message, shownMessage, filePaths, resumeAgentId, forceRestart } = opts
    const existing = entriesRef.current[workflowId]
    if (existing && existing.state.running) {
      if (!forceRestart) {
        // The same agent cannot run twice at once - focus the live run instead.
        return existing.state.activeRunId || ''
      }
      if (existing.state.activeRunId) {
        agentClient.cancel(existing.state.activeRunId)
      }
    }
    const resume = resumeAgentId || existing?.resumeAgentId || ''
    const runId = agentClient.start({
      kind: 'run',
      workflowId,
      message,
      resumeAgentId: resume || undefined,
      filePaths: filePaths && filePaths.length ? filePaths : undefined
    })
    indexRef.current[runId] = workflowId
    setEntries((prev) => {
      const prevEntry = prev[workflowId]
      const baseState = prevEntry?.state ?? createRunState()
      const items = shownMessage ? reducerPushUser(baseState.items, shownMessage) : baseState.items
      const state: RunState = {
        ...baseState,
        items,
        error: '',
        pendingQuestion: null,
        pendingHitl: null,
        running: true,
        status: forceRestart ? 'Перезапускаю агент…' : 'Агент запускается…',
        activeRunId: runId
      }
      return {
        ...prev,
        [workflowId]: {
          workflowId,
          title: title || prevEntry?.title || 'ИИ-агент',
          resumeAgentId: resume,
          backendRunId: prevEntry?.backendRunId || '',
          state
        }
      }
    })
    return runId
  }, [])

  const answer = useCallback(
    (workflowId: string, requestId: string, value: string, filePaths?: string[], ok = true) => {
      agentClient.answer(requestId, value, ok, filePaths || [])
      setEntries((prev) => {
        const entry = prev[workflowId]
        if (!entry) return prev
        return {
          ...prev,
          [workflowId]: {
            ...entry,
            state: { ...entry.state, pendingQuestion: null, status: 'Агент работает…' }
          }
        }
      })
    },
    []
  )

  const applyHitlDecision = useCallback((workflowId: string, approved: boolean, allowAll = false) => {
    setEntries((prev) => {
      const entry = prev[workflowId]
      if (!entry) return prev
      return {
        ...prev,
        [workflowId]: {
          ...entry,
          state: {
            ...entry.state,
            pendingHitl: null,
            status: allowAll
              ? 'Операции этого прогона без запроса'
              : approved
                ? 'Выполняю действие…'
                : 'Действие отклонено'
          }
        }
      }
    })
  }, [])

  const respondHitl = useCallback((workflowId: string, requestId: string, approved: boolean, allowAll = false) => {
    agentClient.hitl(requestId, approved, allowAll)
    applyHitlDecision(workflowId, approved, allowAll)
  }, [applyHitlDecision])

  const acknowledgeHitl = useCallback((workflowId: string, requestId: string, approved: boolean) => {
    const pending = entriesRef.current[workflowId]?.state.pendingHitl
    if (pending && pending.requestId && pending.requestId !== requestId) return
    applyHitlDecision(workflowId, approved)
  }, [applyHitlDecision])

  const skip = useCallback((workflowId: string) => {
    agentClient.skip('')
    setEntries((prev) => {
      const entry = prev[workflowId]
      if (!entry) return prev
      return {
        ...prev,
        [workflowId]: { ...entry, state: { ...entry.state, pendingHitl: null, status: 'Пропускаю инструмент…' } }
      }
    })
  }, [])

  const cancel = useCallback((workflowId: string) => {
    const entry = entriesRef.current[workflowId]
    const runId = entry?.state.activeRunId
    if (runId) agentClient.cancel(runId)
    const backendRunId = entry?.backendRunId || ''
    if (backendRunId) {
      void api
        .finishLocalAgentRun(workflowId, backendRunId, {
          status: 'canceled',
          answer: 'Остановлено пользователем'
        })
        .catch(() => undefined)
    }
    setEntries((prev) => {
      const current = prev[workflowId]
      if (!current) return prev
      return {
        ...prev,
        [workflowId]: {
          ...current,
          state: {
            ...current.state,
            running: false,
            status: '',
            pendingQuestion: null,
            pendingHitl: null,
            activeRunId: null,
            items: pushSystem(current.state.items, 'Запуск остановлен.', 'info')
          }
        }
      }
    })
  }, [])

  const clear = useCallback((workflowId: string) => {
    setEntries((prev) => {
      if (!prev[workflowId]) return prev
      const next = { ...prev }
      delete next[workflowId]
      return next
    })
  }, [])

  const clearAll = useCallback(() => {
    agentClient.cancel('')
    indexRef.current = {}
    setEntries({})
  }, [])

  const attachHistoryFeed = useCallback(async (workflowId: string) => {
    const wid = workflowId.trim()
    if (!wid) return
    const current = entriesRef.current[wid]
    if (current?.state.activeRunId && omitTriggerCheckNoise(current.state.items || []).length > 0) return
    try {
      let runId = current?.backendRunId || ''
      if (!runId) {
        const list = await api.listAgentRuns(wid)
        runId =
          list.find((item) => isInFlightRunStatus(item.status))?.runId ||
          list.find((item) => !isEmptyTriggerCheckRun(item))?.runId ||
          ''
      }
      if (!runId) {
        if (current && current.state.running && !current.state.activeRunId && (current.state.items?.length ?? 0) === 0) {
          setEntries((prev) => {
            const entry = prev[wid]
            if (!entry || entry.state.activeRunId) return prev
            return {
              ...prev,
              [wid]: {
                ...entry,
                state: {
                  ...entry.state,
                  running: false,
                  status: '',
                  items: pushSystem(entry.state.items, 'Локальный агент не запустил этот слот.', 'error')
                }
              }
            }
          })
        }
        return
      }
      const detail = await api.getAgentRunDetail(wid, runId)
      const inFlight = isInFlightRunStatus(detail.item.status)
      const historyItems = omitTriggerCheckNoise(buildFeedItems(detail.events, { live: inFlight }))
      const startedAt = Date.parse(detail.item.startedAt || '')
      const hung =
        inFlight &&
        !current?.state.activeRunId &&
        historyItems.length === 0 &&
        Number.isFinite(startedAt) &&
        Date.now() - startedAt > HUNG_STARTED_MS
      if (hung) {
        await api
          .finishLocalAgentRun(wid, runId, { status: 'error', answer: SDK_DEAD_ANSWER })
          .catch(() => undefined)
      }
      setEntries((prev) => {
        const entry = prev[wid] ?? emptyLiveEntry(wid, '', runId)
        if (entry.state.activeRunId && (entry.state.items?.length ?? 0) > 0) return prev
        const liveItems = omitTriggerCheckNoise(entry.state.items || [])
        const items =
          liveItems.length >= historyItems.length
            ? liveItems
            : historyItems
        const answer = (detail.item.answer || detail.item.summary || '').trim()
        let nextItems = items
        if (
          !inFlight &&
          answer &&
          !isTriggerCheckNoise(answer) &&
          !nextItems.some((item) => item.kind === 'result')
        ) {
          nextItems = [...nextItems, { kind: 'result', id: `hist-res-${runId}`, text: answer }]
        }
        if (hung) {
          nextItems = pushSystem(nextItems, SDK_DEAD_ANSWER, 'error')
        } else if (inFlight && nextItems.length === 0) {
          nextItems = pushSystem(
            nextItems,
            'Запуск по расписанию. Ход появится, когда локальный агент начнёт работу.'
          )
        }
        const live = inFlight && !hung
        if (!live) {
          nextItems = settleOpenFeedTools(nextItems)
        }
        return {
          ...prev,
          [wid]: {
            ...entry,
            backendRunId: runId || entry.backendRunId,
            state: {
              ...entry.state,
              items: nextItems,
              running: live,
              status: live ? entry.state.status || 'Агент работает…' : '',
              error: hung ? SDK_DEAD_ANSWER : entry.state.error,
              pendingQuestion: live ? entry.state.pendingQuestion : null,
              pendingHitl: live ? entry.state.pendingHitl : null
            }
          }
        }
      })
    } catch {
      /* board/history attach is best-effort */
    }
  }, [])

  const noteRunning = useCallback((workflowId: string, title: string, backendRunId = '') => {
    const wid = workflowId.trim()
    if (!wid) return
    setEntries((prev) => {
      const existing = prev[wid]
      if (existing) {
        if (isActive(existing)) {
          if (title && existing.title === title && (!backendRunId || existing.backendRunId === backendRunId)) {
            return prev
          }
          return {
            ...prev,
            [wid]: {
              ...existing,
              title: title || existing.title,
              backendRunId: backendRunId || existing.backendRunId
            }
          }
        }
        return {
          ...prev,
          [wid]: {
            ...existing,
            title: title || existing.title,
            backendRunId: backendRunId || existing.backendRunId,
            state: {
              ...existing.state,
              running: true,
              status: existing.state.status || 'Агент работает…'
            }
          }
        }
      }
      return { ...prev, [wid]: emptyLiveEntry(wid, title, backendRunId) }
    })
    if (!title) fillTitle(wid)
  }, [fillTitle])

  const hydrateLive = useCallback(async () => {
    try {
      const win = windowFor('week', new Date())
      const board = await api.getWorkflowBoard({ window_from: win.from, window_to: win.to })
      const running = new Map<string, { title: string; backendRunId: string }>()
      for (const ev of board.events as CalendarEvent[]) {
        if (ev.status !== 'running' || !ev.workflowId) continue
        running.set(ev.workflowId, { title: ev.title || '', backendRunId: ev.runId || '' })
      }
      for (const agent of board.agents) {
        if (!isInFlightRunStatus(agent.lastRunStatus) || !agent.id) continue
        if (!running.has(agent.id)) {
          running.set(agent.id, { title: agent.title || '', backendRunId: '' })
        }
      }
      setEntries((prev) => {
        let changed = false
        const next = { ...prev }
        for (const [wid, info] of running) {
          const existing = next[wid]
          if (!existing) {
            next[wid] = emptyLiveEntry(wid, info.title, info.backendRunId)
            changed = true
            continue
          }
          const finishedLocally =
            !existing.state.activeRunId &&
            !isActive(existing) &&
            existing.state.items.length > 0
          if (finishedLocally) continue
          if (!isActive(existing)) {
            next[wid] = {
              ...existing,
              title: existing.title || info.title,
              backendRunId: info.backendRunId || existing.backendRunId,
              state: {
                ...existing.state,
                running: true,
                status: existing.state.status || 'Агент работает…'
              }
            }
            changed = true
          }
        }
        for (const [wid, entry] of Object.entries(next)) {
          if (running.has(wid)) continue
          if (entry.state.activeRunId) continue
          if (entry.state.running || entry.state.pendingHitl || entry.state.pendingQuestion) {
            if ((entry.state.items?.length ?? 0) === 0) {
              delete next[wid]
            } else {
              next[wid] = {
                ...entry,
                state: {
                  ...entry.state,
                  running: false,
                  pendingHitl: null,
                  pendingQuestion: null
                }
              }
            }
            changed = true
          }
        }
        return changed ? next : prev
      })
      for (const [wid, info] of running) {
        const entry = entriesRef.current[wid]
        if (!entry) continue
        if ((entry.state.items?.length ?? 0) > 0) continue
        if (entry.state.activeRunId) continue
        void attachHistoryFeed(wid)
      }
    } catch {
      /* board refresh is best-effort */
    }
  }, [attachHistoryFeed])

  const getRun = useCallback((workflowId: string) => entriesRef.current[workflowId], [])

  const activeAgents = useCallback(
    () => Object.values(entriesRef.current).filter(isActive),
    []
  )

  const value = useMemo<RunStore>(
    () => ({
      entries,
      getRun,
      activeAgents,
      startRun,
      answer,
      respondHitl,
      acknowledgeHitl,
      skip,
      cancel,
      clear,
      clearAll,
      noteRunning,
      attachHistoryFeed,
      hydrateLive
    }),
    [
      entries,
      getRun,
      activeAgents,
      startRun,
      answer,
      respondHitl,
      acknowledgeHitl,
      skip,
      cancel,
      clear,
      clearAll,
      noteRunning,
      attachHistoryFeed,
      hydrateLive
    ]
  )

  return <RunContext.Provider value={value}>{children}</RunContext.Provider>
}

export function useRuns(): RunStore {
  const ctx = useContext(RunContext)
  if (!ctx) throw new Error('useRuns must be used within a RunProvider')
  return ctx
}

export { deriveLatestOutput }
