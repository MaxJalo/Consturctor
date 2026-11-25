import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { agentClient } from '../api/agent'
import { api } from '../api/client'
import type { WorkflowFileItem } from '../api/types'
import type { RunEntry } from '../store/runs'
import { useRuns } from '../store/runs'
import { meetingInstanceKey, type MeetingEvent } from '../utils/outlookMeetings'

export type ProtocolRunStatus = 'running' | 'done' | 'error'

export type MeetingProtocolRecord = {
  workflowId: string
  runId: string
  backendRunId: string
  status: ProtocolRunStatus
  audioPath: string
  audioName: string
  startedAt: string
  reportFileId: string
  reportName: string
  reportUrl: string
  /** transcribe — расшифровка, speakers — кому голос, review — автор правит ФИО, protocol — запись в 1С, assignments — карточки АСТ00. */
  stage?: 'transcribe' | 'speakers' | 'review' | 'protocol' | 'assignments'
  transcriptId?: string
  /** Агент протокола. Не затирается, когда карточка переключается на агента говорящих. */
  protocolWorkflowId?: string
  mode?: 'create' | 'supplement'
  refKey?: string
  nextMeetingStart?: string
  /** Сессия платформы агентов (конфигурация 2) текущего этапа: расшифровки или записи протокола в 1С. */
  platformSessionId?: string
}

/** Расшифровка и запись протокола идут платформой агентов: ход и статус берутся из её сессии, а не из runs. */
export function onPlatformRun(record: MeetingProtocolRecord | null | undefined): boolean {
  return (
    (record?.stage === 'protocol' || record?.stage === 'transcribe' || record?.stage === 'assignments') &&
    Boolean(record.platformSessionId)
  )
}

type ProtocolBucket = Record<string, MeetingProtocolRecord>

const STORAGE_PREFIX = 'orch-meeting-protocol-v1:'
export const MEETING_PROTOCOL_EVENT = 'orch-meeting-protocol-saved'

function storageKey(userId: string): string {
  return `${STORAGE_PREFIX}${(userId || '').trim() || 'default'}`
}

export function meetingProtocolKey(meeting: MeetingEvent): string {
  return meetingInstanceKey(meeting)
}

function readBucket(userId: string): ProtocolBucket {
  try {
    const raw = localStorage.getItem(storageKey(userId))
    if (!raw) return {}
    const parsed = JSON.parse(raw) as ProtocolBucket
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

function writeBucket(userId: string, bucket: ProtocolBucket): void {
  try {
    localStorage.setItem(storageKey(userId), JSON.stringify(bucket))
  } catch {
    /* ignore quota */
  }
}

function keyDay(key: string): string {
  const day = key.slice(key.lastIndexOf('|') + 1)
  return /^\d{4}-\d{2}-\d{2}$/.test(day) ? day : ''
}

function audioKey(name: string | undefined): string {
  return String(name || '').trim().toLowerCase()
}

/**
 * The same occurrence can be stored twice: Outlook EntryID on one launch and a
 * positional meeting-N id on the next. The card must follow the later launch,
 * otherwise «Ход работы» stays on a run that stopped before the protocol existed.
 */
export function loadMeetingProtocol(
  userId: string,
  meeting: MeetingEvent
): MeetingProtocolRecord | null {
  const bucket = readBucket(userId)
  const ownKey = meetingProtocolKey(meeting)
  const own = bucket[ownKey] || null
  if (own?.status === 'running') return own
  const day = keyDay(ownKey)
  const audio = audioKey(own?.audioName)
  if (!day || !audio) return own
  let best = own
  let bestAt = Date.parse(own?.startedAt || '') || 0
  for (const [key, item] of Object.entries(bucket)) {
    if (keyDay(key) !== day || audioKey(item?.audioName) !== audio) continue
    const at = Date.parse(item?.startedAt || '') || 0
    if (at > bestAt) {
      best = item
      bestAt = at
    }
  }
  return best
}

export function saveMeetingProtocol(
  userId: string,
  meeting: MeetingEvent,
  record: MeetingProtocolRecord
): void {
  const key = meetingProtocolKey(meeting)
  const bucket = readBucket(userId)
  bucket[key] = record
  writeBucket(userId, bucket)
  window.dispatchEvent(new CustomEvent(MEETING_PROTOCOL_EVENT, { detail: key }))
}

export function clearMeetingProtocol(userId: string, meeting: MeetingEvent): void {
  const bucket = readBucket(userId)
  delete bucket[meetingProtocolKey(meeting)]
  writeBucket(userId, bucket)
}

function isAgentProducedFile(item: WorkflowFileItem): boolean {
  const source = String(item.source || '').toLowerCase()
  const origin = String(item.origin || '').toLowerCase()
  const scope = String(item.scope || '').toLowerCase()
  return (
    source === 'agent' ||
    source === 'result' ||
    scope === 'run_output' ||
    origin.includes('agent') ||
    origin.includes('result')
  )
}

function parseTimestamp(value: string | undefined): number {
  const ms = Date.parse(String(value || '').trim())
  return Number.isFinite(ms) ? ms : NaN
}

/**
 * Untagged (no runId / 'local') docx may belong to any earlier run of the same agent,
 * so accept it only when its createdAt is known and not before this record's startedAt.
 */
function isCreatedAfterStart(item: WorkflowFileItem, startedAt: string): boolean {
  const created = parseTimestamp(item.createdAt)
  const started = parseTimestamp(startedAt)
  if (!Number.isFinite(created) || !Number.isFinite(started)) return false
  return created >= started
}

/**
 * Latest agent *.docx for this run.
 * - runId known: only files tagged with the same runId; untagged files only if created after startedAt.
 * - runId unknown: only files created after startedAt (any tag).
 * Files from other runs (different runId, or untagged but older than startedAt) are skipped —
 * otherwise a stale protocol-*.docx from a previous launch would be shown for a new meeting.
 */
function isTranscriptFile(item: { name?: string; origin?: string }): boolean {
  const name = String(item.name || '').trim()
  const origin = String(item.origin || '').trim().toLowerCase()
  return origin === 'transcript' || /^расшифровка/i.test(name)
}

function isProtocolFile(item: { name?: string }): boolean {
  const name = String(item.name || '').trim()
  return /^protocol[-_.]/i.test(name) || /^протокол/i.test(name)
}

function pickLatestDocx(
  files: WorkflowFileItem[],
  backendRunId = '',
  startedAt = ''
): WorkflowFileItem | null {
  const wanted = backendRunId.trim()
  const docx = files
    .filter(isAgentProducedFile)
    .filter((item) => /\.docx$/i.test(item.name || ''))
    .filter((item) => !isTranscriptFile(item))
    .filter((item) => {
      const rid = String(item.runId || '').trim()
      const untagged = !rid || rid === 'local'
      if (!wanted) return isCreatedAfterStart(item, startedAt)
      if (untagged) return isCreatedAfterStart(item, startedAt)
      return rid === wanted
    })
  const protocols = docx.filter(isProtocolFile)
  const pool = protocols.length ? protocols : docx
  pool.sort((left, right) => String(right.createdAt || '').localeCompare(String(left.createdAt || '')))
  return pool[0] || null
}

function hasSuccessfulResult(entry: RunEntry): boolean {
  return (entry.state.items || []).some((item) => item.kind === 'result')
}

/**
 * done only after a successful result event (or already done).
 * Cancel / stop without result must not become done (attach would show a false report).
 */
function deriveStatus(entry: RunEntry | undefined, prev: ProtocolRunStatus): ProtocolRunStatus {
  if (!entry) return prev
  const { state } = entry
  if (state.error) return 'error'
  if (state.running || state.pendingHitl || state.pendingQuestion) return 'running'
  if (hasSuccessfulResult(entry)) return 'done'
  if (prev === 'done') return 'done'
  // Stopped without result (e.g. user cancel) — unlock attach, do not enable report.
  if (prev === 'running' && !state.running) return 'error'
  return prev
}

/** Live agent feed is one slot per workflow. Show it only on the meeting that started it. */
export function runBelongsToMeeting(
  record: MeetingProtocolRecord | null,
  entry: RunEntry | undefined
): boolean {
  if (!record || !entry) return false
  const local = (record.runId || '').trim()
  const active = (entry.state.activeRunId || '').trim()
  return Boolean(local && active && local === active)
}

export type MeetingProtocolHook = {
  record: MeetingProtocolRecord | null
  runEntry: RunEntry | undefined
  rememberStart: (next: MeetingProtocolRecord) => void
  patchRecord: (partial: Partial<MeetingProtocolRecord>) => void
  forgetRecord: () => void
}

export function useMeetingProtocol(
  meeting: MeetingEvent | null,
  userId: string
): MeetingProtocolHook {
  const runs = useRuns()
  const startedRunIds = useRef(new Set<string>())
  const meetingKey = meeting ? meetingProtocolKey(meeting) : ''
  const [record, setRecord] = useState<MeetingProtocolRecord | null>(() =>
    meeting ? loadMeetingProtocol(userId, meeting) : null
  )

  useEffect(() => {
    if (!meeting) {
      setRecord(null)
      return
    }
    const next = loadMeetingProtocol(userId, meeting)
    setRecord(next)
    if (next) saveMeetingProtocol(userId, meeting, next)
  }, [meetingKey, userId, meeting])

  useEffect(() => {
    if (!meeting) return
    const onSaved = (event: Event): void => {
      const key = String((event as CustomEvent<string>).detail || '')
      if (key !== meetingProtocolKey(meeting)) return
      setRecord(loadMeetingProtocol(userId, meeting))
    }
    window.addEventListener(MEETING_PROTOCOL_EVENT, onSaved)
    return () => window.removeEventListener(MEETING_PROTOCOL_EVENT, onSaved)
  }, [meeting, userId])

  const workflowId = record?.workflowId || ''
  const sharedEntry = workflowId ? runs.entries[workflowId] : undefined
  const runEntry = runBelongsToMeeting(record, sharedEntry) ? sharedEntry : undefined

  const persist = useCallback(
    (next: MeetingProtocolRecord) => {
      if (!meeting) return
      saveMeetingProtocol(userId, meeting, next)
      setRecord(next)
    },
    [meeting, userId]
  )

  const rememberStart = useCallback(
    (next: MeetingProtocolRecord) => {
      const runId = (next.runId || '').trim()
      if (runId) startedRunIds.current.add(runId)
      persist(next)
    },
    [persist]
  )

  const patchRecord = useCallback(
    (partial: Partial<MeetingProtocolRecord>) => {
      setRecord((prev) => {
        if (!prev || !meeting) return prev
        let changed = false
        for (const key of Object.keys(partial) as (keyof MeetingProtocolRecord)[]) {
          if (partial[key] !== undefined && partial[key] !== prev[key]) {
            changed = true
            break
          }
        }
        if (!changed) return prev
        const next = { ...prev, ...partial }
        saveMeetingProtocol(userId, meeting, next)
        return next
      })
    },
    [meeting, userId]
  )

  const refreshReportFiles = useCallback(
    async (target: MeetingProtocolRecord) => {
      const wid = target.workflowId
      const rid = target.backendRunId || ''
      if (!wid) return
      try {
        // listWorkflowFiles flattens {user_files, agent_files, run_attachments};
        // pickLatestDocx keeps only agent/run_output *.docx of this run (latest by createdAt);
        // untagged files count only when created after target.startedAt.
        const files = await api.listWorkflowFiles(wid, rid)
        const docx = pickLatestDocx(files, rid, target.startedAt || '')
        if (!docx) {
          if (isTranscriptFile({ name: target.reportName })) {
            patchRecord({ reportFileId: '', reportName: '', reportUrl: '' })
          }
          return
        }
        patchRecord({
          reportFileId: docx.id,
          reportName: docx.name,
          reportUrl: docx.downloadUrl || '',
          // Docx from agent_files means the run produced a report (e.g. after restart).
          status: target.status === 'error' ? 'error' : 'done'
        })
      } catch {
        /* keep previous report fields */
      }
    },
    [patchRecord]
  )

  const finishingOwnRun =
    Boolean(record?.runId) &&
    record?.status === 'running' &&
    (startedRunIds.current.has(record.runId) || Boolean(record.runId)) &&
    Boolean(sharedEntry) &&
    !sharedEntry?.state.running &&
    !sharedEntry?.state.activeRunId

  // После перезапуска приложения startedRunIds пуст — снимаем залипший «running».
  useEffect(() => {
    if (!record || record.status !== 'running' || onPlatformRun(record)) return
    const sharedLive =
      Boolean(sharedEntry?.state.running) ||
      Boolean(sharedEntry?.state.pendingHitl) ||
      Boolean(sharedEntry?.state.pendingQuestion)
    const oursLive = sharedLive && Boolean(runEntry)
    if (oursLive) return
    if (sharedEntry && (finishingOwnRun || record.runId)) {
      const next = deriveStatus(sharedEntry, record.status)
      const settled = next === 'running' && !sharedEntry.state.running ? 'done' : next
      if (settled !== record.status) {
        patchRecord({ status: settled })
      }
      return
    }
    if (!sharedLive) {
      patchRecord({
        status: record.stage === 'transcribe' && !record.transcriptId ? 'error' : 'done'
      })
    }
  }, [
    record?.status,
    record?.runId,
    finishingOwnRun,
    runEntry,
    sharedEntry?.state.running,
    sharedEntry?.state.pendingHitl?.requestId,
    sharedEntry?.state.pendingQuestion?.requestId,
    patchRecord
  ])

  // Sync status / backendRunId only for the meeting that started this run.
  useEffect(() => {
    if (!record || !sharedEntry || (!runEntry && !finishingOwnRun)) return
    const source = runEntry || sharedEntry
    const nextBackend = source.backendRunId || record.backendRunId
    const nextStatus = deriveStatus(source, record.status)
    if (nextBackend === record.backendRunId && nextStatus === record.status) return
    const next = {
      ...record,
      backendRunId: nextBackend,
      status: nextStatus
    }
    patchRecord({
      backendRunId: nextBackend,
      status: nextStatus
    })
    if (nextStatus === 'done' && nextBackend) {
      void refreshReportFiles(next)
    }
  }, [
    record?.workflowId,
    record?.backendRunId,
    record?.status,
    finishingOwnRun,
    sharedEntry?.backendRunId,
    sharedEntry?.state.running,
    runEntry?.backendRunId,
    runEntry?.state.running,
    runEntry?.state.error,
    runEntry?.state.pendingHitl?.requestId,
    runEntry?.state.pendingQuestion?.requestId,
    patchRecord,
    refreshReportFiles
  ])

  // files_updated → re-list and remember latest agent *.docx (own workflow/run only)
  useEffect(() => {
    if (!workflowId) return
    return agentClient.onEvent((event) => {
      if (event.type !== 'files_updated') return
      // Require exact workflow match — empty/other ids must not overwrite this meeting's report.
      if ((event.workflowId || '').trim() !== workflowId) return
      const current = meeting ? loadMeetingProtocol(userId, meeting) : null
      if (!current?.workflowId || current.workflowId !== workflowId) return
      if (sharedEntry && !runBelongsToMeeting(current, sharedEntry)) return
      const eventRun = String(event.runId || '').trim()
      if (eventRun) {
        const ours = [current.backendRunId, current.runId].map((v) => String(v || '').trim()).filter(Boolean)
        // If we already know our run ids, ignore updates from a different run of the same agent.
        if (ours.length && !ours.includes(eventRun)) return
      }
      void refreshReportFiles(current)
    })
  }, [workflowId, meeting, userId, refreshReportFiles, sharedEntry])

  // Restore on mount / meeting change: status from runs + files list.
  useEffect(() => {
    if (!record?.workflowId) return
    let cancelled = false
    const snapshot = record
    void (async () => {
      if (cancelled) return
      if (sharedEntry && !runBelongsToMeeting(snapshot, sharedEntry)) return
      if (runEntry) {
        const nextStatus = deriveStatus(runEntry, snapshot.status)
        const nextBackend = runEntry.backendRunId || snapshot.backendRunId
        if (nextStatus !== snapshot.status || nextBackend !== snapshot.backendRunId) {
          patchRecord({ status: nextStatus, backendRunId: nextBackend })
        }
      }
      await refreshReportFiles(snapshot)
    })()
    return () => {
      cancelled = true
    }
    // Identity only — avoid re-fetching on every status tick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [meetingKey, record?.workflowId])

  const forgetRecord = useCallback(() => {
    if (!meeting) return
    clearMeetingProtocol(userId, meeting)
    setRecord(null)
  }, [meeting, userId])

  return useMemo(
    () => ({ record, runEntry, rememberStart, patchRecord, forgetRecord }),
    [record, runEntry, rememberStart, patchRecord, forgetRecord]
  )
}
