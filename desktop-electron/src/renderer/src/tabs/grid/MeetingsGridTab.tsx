import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { api } from '../../api/client'
import { createPortal } from 'react-dom'
import { Bot, CopyPlus, Mic, PenLine, Search } from 'lucide-react'
import type { UserProfile } from '../../api/types'
import { toolLabel } from '../../components/agentfeed/labels'
import { useRuns } from '../../store/runs'
import { StandardTabChrome, type ChromeTileSpec } from './TabChromeGrid'
import { DEFAULT_MEETINGS_LAYOUT, STANDARD_TAB_LABELS } from './useTabChromeLayout'
import type { SpecSummaryTile } from '../../workplace/specV04Shell'
import { erpActorFio } from '../../workplace/userContext'
import {
  buildAssignmentMessage,
  buildProtocolMessage,
  buildSupplementMessage,
  PROTOCOL_AUDIO_EXTENSIONS as AUDIO_EXTENSIONS,
  resolveAssignmentAgentWorkflowId,
  resolveProtocolAgentWorkflowId,
  transcriptHasDictatedAssignment
} from '../../workplace/meetingProtocolAgent'
import { beginMeetingProtocolFromAudio } from '../../workplace/launchMeetingAudioProtocol'
import { onPlatformRun, useMeetingProtocol } from '../../workplace/meetingProtocolStore'
import {
  decidePlatformApproval,
  lastPlatformResult,
  startPlatformProtocolRun,
  uploadRunAudio,
  usePlatformRun
} from '../../workplace/platformProtocolRun'
import { PlatformRunDialog } from './PlatformRunDialog'
import {
  ensureOutlookMeetings,
  useOutlookSyncTick,
  findNextMeetingOccurrence,
  formatMeetingStamp,
  isCanceledMeeting,
  isOutlookFolderOwner,
  meetingFormatHint,
  meetingInstanceKey,
  type MeetingEvent
} from '../../utils/outlookMeetings'
import { addDays, mondayOf, type CalendarView } from '../../utils/calendar'
import {
  countMeetingTiles,
  formatSurnameInitials,
  meetingMatchesTile,
  toggleSimpleTile
} from '../../workplace/tileFilters'
import { MeetingsCalendar, type DayRowSpec } from '../../components/agents/MeetingsCalendar'
import { FioCombobox } from './FioCombobox'
import { GridFilterBar } from './gridFilters'
import { MeetingPopover } from './MeetingPopover'
import { MeetingsSidePanel, type MeetingCalendarRow } from './MeetingsSidePanel'
import { MeetingTileBreakdown } from './MeetingTileBreakdown'
import {
  applyMeetingQuickFilters,
  calendarColor,
  calendarPalette,
  EMPTY_MEETING_QUICK_FILTERS,
  meetingCalendarOwners,
  meetingOwnerCounts,
  meetingOwnerName,
  meetingSelfLabel,
  samePersonName,
  type MeetingQuickFilters
} from '../../workplace/meetingCalendars'
import {
  calendarStatusFor,
  useTrackedCalendars,
  useTrackedCalendarsVersion
} from '../../utils/trackedCalendars'
import { usePageSearch } from '../../layout/pageSearchContext'
import { useSpecV04Sources } from '../../workplace/useSpecV04Data'
import { MeetingAudioControls } from './MeetingAudioControls'
import { MeetingReportModal } from './MeetingReportModal'
import { MeetingProtocolForm } from './MeetingProtocolForm'
import { confirmDeleteMeeting, deleteOutlookMeeting, MeetingEditorDialog } from './MeetingEditorDialog'
import { isMeetingPlannerUser } from '../../workplace/meetingPlannerAgent'
import './meetingPlanner.css'
import { MEETING_PLANNER_AGENT, launchPlatformAgent } from '../../workplace/workplaceNav'
import { isIlchenkoAccount } from '../../workplace/boardReportReadiness'
import { clearRequestedMeetingsDay, peekRequestedMeetingsDay } from '../../workplace/meetingsFocus'
import { isSelfCalendarMeeting, ownMeetingsHidden, useShowOwnMeetings } from '../../workplace/ownMeetings'
import {
  createMeetingProtocolOnBasis,
  PROTOCOL_SEARCH_PAGE,
  searchOnecProtocols,
  type OnecProtocolHit
} from '../../workplace/meetingProtocolCreate'
import {
  detachProtocolDocument,
  PROTOCOL_CREATED_EVENT,
  rememberProtocolDocument,
  useProtocolMarks,
  type ProtocolMark
} from '../../workplace/meetingProtocolMarks'
import './meetingActions.css'

/** File browsing the agent does while drafting — not the protocol itself. */
const NOISY_TOOLS = new Set([
  'Read',
  'read',
  'Grep',
  'grep',
  'Glob',
  'glob',
  'LS',
  'ls',
  'Edit',
  'edit',
  'Write',
  'write',
  'Delete',
  'Shell',
  'shell',
  'SemanticSearch',
  'semSearch',
  'ask_user',
  'ask_choice'
])

function meetingField(value: string | undefined): string {
  const text = (value || '').trim()
  return text || '—'
}

function basename(filePath: string): string {
  const parts = filePath.replace(/\\/g, '/').split('/')
  return parts[parts.length - 1] || filePath
}

function lastToolResult(
  items: { kind: string; tool?: string; done?: boolean; error?: boolean; result?: Record<string, unknown> | null }[],
  name: string
): Record<string, unknown> | null {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]
    if (item.kind !== 'tool') continue
    if (!item.done || item.error || !item.result) continue
    const tool = item.tool || ''
    if (tool === name || tool.endsWith(`.${name}`) || tool.endsWith(`__${name}`)) return item.result
  }
  return null
}

function rosterLines(value: unknown): string {
  if (!Array.isArray(value)) return ''
  return value
    .map((item) => {
      if (!item || typeof item !== 'object') return ''
      const row = item as { speaker?: string; fio?: string }
      const speaker = String(row.speaker || '').trim()
      const fio = String(row.fio || '').trim()
      return speaker && fio ? `${speaker} — ${fio}` : ''
    })
    .filter(Boolean)
    .join('\n')
}

function transcriptIdOf(result: Record<string, unknown> | null | undefined): string {
  return String(result?.transcript_id || '').trim()
}

/** transcript_id из сохранённого запуска, если карточка уже закрылась и лента в памяти стёрта. */
async function transcriptIdFromHistory(workflowId: string, runId: string, audioName: string): Promise<string> {
  const read = async (id: string): Promise<string> => {
    if (!workflowId || !id) return ''
    const detail = await api.getAgentRunDetail(workflowId, id)
    for (let index = detail.events.length - 1; index >= 0; index -= 1) {
      const event = detail.events[index]
      if (event.type !== 'tool_result' || event.ok === false) continue
      const tool = event.tool || ''
      if (tool !== 'audio.transcribe' && !tool.endsWith('.audio.transcribe')) continue
      const result = event.result
      if (!result || typeof result !== 'object') continue
      const found = transcriptIdOf(result as Record<string, unknown>)
      if (found) return found
    }
    return ''
  }
  const direct = await read(runId)
  if (direct) return direct
  const name = audioName.trim()
  if (!name) return ''
  const history = await api.listAgentRuns(workflowId)
  const match = history.find((item) => item.status === 'ok' && (item.message || '').includes(name))
  return match ? read(match.runId) : ''
}

function transcriptLines(text: string): string[] {
  const parts = text
    .split(/(?=\[\d{1,2}:\d{2}(?::\d{2})?\])/)
    .map((part) => part.trim())
    .filter(Boolean)
  return parts.length ? parts : text.trim() ? [text.trim()] : []
}

function voiceSourceLabel(source: string): string {
  if (source === 'voice') return 'по голосу'
  if (source === 'context') return 'по контексту'
  return ''
}

function MeetingDetailCard({
  meeting,
  userId,
  actorFio,
  protocol,
  onEdit,
  onDelete
}: {
  meeting: MeetingEvent
  userId: string
  actorFio: string
  protocol?: ProtocolMark
  onEdit?: (meeting: MeetingEvent) => void
  onDelete?: (meeting: MeetingEvent) => void
}): React.JSX.Element {
  const runs = useRuns()
  const { record, runEntry, rememberStart, patchRecord, forgetRecord } = useMeetingProtocol(meeting, userId)
  const [resolvedProtocolRef, setResolvedProtocolRef] = useState('')
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState('')
  const [reportOpen, setReportOpen] = useState(false)
  const [formOpen, setFormOpen] = useState(false)
  const [formMode, setFormMode] = useState<'create' | 'edit'>('create')
  const [chooserOpen, setChooserOpen] = useState(false)
  const [attachOpen, setAttachOpen] = useState(false)
  const [attachMode, setAttachMode] = useState<'link' | 'basis'>('link')

  const attendees = (meeting.attendees || '')
    .split(/[,;]/)
    .map((part) => part.trim())
    .filter(Boolean)

  const [progressOpen, setProgressOpen] = useState(false)
  const [deciding, setDeciding] = useState(false)
  const onPlatform = onPlatformRun(record)
  const platformRun = usePlatformRun(onPlatform ? record?.platformSessionId || '' : '')
  const state = runEntry?.state
  const agentLiveOnThisMeeting = onPlatform
    ? platformRun.running
    : Boolean(runEntry) &&
      (Boolean(state?.running) || Boolean(state?.pendingHitl) || Boolean(state?.pendingQuestion))
  const isRunning = agentLiveOnThisMeeting
  const runError = onPlatform ? platformRun.error : state?.error || ''

  const toolSteps = useMemo(() => {
    const items = onPlatform
      ? platformRun.steps.map((step) => ({ ...step, title: '' }))
      : (state?.items || []).filter(
          (item): item is Extract<typeof item, { kind: 'tool' }> => item.kind === 'tool'
        )
    const kept = items.filter((item) => !NOISY_TOOLS.has(item.tool) || item.error)
    const folded: { id: string; label: string; done: boolean; error: boolean; count: number }[] = []
    for (const item of kept) {
      const label = toolLabel(item.tool) || item.title || item.tool
      const last = folded[folded.length - 1]
      if (last && last.label === label && last.error === item.error) {
        last.count += 1
        last.done = last.done && item.done
        last.id = item.id
        continue
      }
      folded.push({ id: item.id, label, done: item.done, error: item.error, count: 1 })
    }
    return folded.slice(-8)
  }, [onPlatform, platformRun.steps, state?.items])

  const createdProtocol = useMemo(() => {
    if (onPlatform) return platformRun.protocol
    const items = state?.items || []
    for (let index = items.length - 1; index >= 0; index -= 1) {
      const item = items[index]
      if (item.kind !== 'tool' || item.tool !== 'onec.meeting_protocol_write' || !item.done || item.error) {
        continue
      }
      const result = item.result || {}
      const number = String(result.number || '').trim()
      const refKey = String(result.ref_key || result.erp_document_id || '').trim()
      if (number || refKey) return { number, refKey }
    }
    return null
  }, [onPlatform, platformRun.protocol, state?.items])

  const platformStatus = platformRun.status
  const platformTranscriptId = transcriptIdOf(lastPlatformResult(platformRun.steps, 'audio.transcribe'))
  const assignmentHandoff = useRef('')
  useEffect(() => {
    if (!onPlatform || !platformStatus || platformStatus === 'running' || record?.status !== 'running') return
    if (platformRun.sessionId !== record.platformSessionId) return
    if (record.stage === 'protocol' && platformStatus === 'finished') {
      const key = record.platformSessionId || ''
      if (assignmentHandoff.current === key) return
      assignmentHandoff.current = key
      const transcriptId = (record.transcriptId || '').trim()
      const protocolNumber = platformRun.protocol?.number || ''
      void (async () => {
        try {
          const started = String(lastPlatformResult(platformRun.steps, 'agent.run')?.session_id || '').trim()
          if (started) {
            patchRecord({ stage: 'assignments', platformSessionId: started, status: 'running' })
            return
          }
          const dictated = await transcriptHasDictatedAssignment(transcriptId)
          if (!dictated) {
            patchRecord({ status: 'done' })
            return
          }
          const spoken = await api.invokeServerTool('audio.speakers', { transcript_id: transcriptId })
          const payload = spoken.ok && spoken.result && typeof spoken.result === 'object' ? spoken.result : {}
          const transcriptPath = String((payload as { transcript_path?: string }).transcript_path || '').trim()
          if (!transcriptPath) throw new Error('Нет расшифровки для поручений АСТ00')
          const workflowId = await resolveAssignmentAgentWorkflowId()
          const next = await startPlatformProtocolRun(
            workflowId,
            buildAssignmentMessage({
              transcriptId,
              transcriptPath,
              protocolNumber,
              audioName: record.audioName,
              meeting
            })
          )
          patchRecord({ stage: 'assignments', platformSessionId: next, workflowId, status: 'running' })
        } catch (err) {
          setActionError(err instanceof Error ? err.message : 'Не удалось запустить агента поручений')
          patchRecord({ status: 'done' })
        }
      })()
      return
    }
    if (record.stage !== 'transcribe') {
      patchRecord({ status: platformStatus === 'finished' ? 'done' : 'error' })
      return
    }
    if (platformStatus === 'finished' && platformTranscriptId) {
      patchRecord({
        stage: 'review',
        status: 'done',
        transcriptId: platformTranscriptId,
        protocolWorkflowId: record.protocolWorkflowId || record.workflowId
      })
      return
    }
    if (platformStatus === 'finished') setActionError('Агент закончил без расшифровки — подробности в «Ход работы»')
    patchRecord({ status: 'error' })
  }, [meeting, onPlatform, patchRecord, platformRun.protocol, platformRun.sessionId, platformRun.steps, platformStatus, platformTranscriptId, record])

  const decideApproval = async (allow: boolean, allowAll = false): Promise<void> => {
    const sessionId = record?.platformSessionId || ''
    const approval = platformRun.approval
    if (!sessionId || !approval || deciding) return
    setDeciding(true)
    try {
      await decidePlatformApproval(sessionId, approval.id, allow, allowAll)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось передать решение агенту')
    } finally {
      setDeciding(false)
    }
  }

  const startFromAudio = useCallback(
    async (audioPath: string) => {
      if (busy || isRunning || !audioPath) return
      setActionError('')
      setBusy(true)
      try {
        rememberStart(await beginMeetingProtocolFromAudio(meeting, audioPath, actorFio))
      } catch (err) {
        setActionError(err instanceof Error ? err.message : 'Не удалось запустить формирование протокола')
      } finally {
        setBusy(false)
      }
    },
    [actorFio, busy, isRunning, meeting, rememberStart]
  )

  const attachAudio = useCallback(async () => {
    if (busy || isRunning) return
    try {
      const paths = await window.api.openFile({
        title: 'Выберите аудиозапись совещания',
        filters: [{ name: 'Аудио', extensions: AUDIO_EXTENSIONS }],
        properties: ['openFile']
      })
      const audioPath = paths?.[0]
      if (!audioPath) return
      await startFromAudio(audioPath)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось запустить формирование протокола')
    }
  }, [busy, isRunning, startFromAudio])

  const reportIsTranscript = /^расшифровка/i.test(record?.reportName || '')
  const hasDocx =
    Boolean(record?.reportFileId) &&
    !reportIsTranscript &&
    (record?.status === 'done' || Boolean(protocol?.number))
  const protocolRefKey = (resolvedProtocolRef || protocol?.refKey || '').trim()
  const hasProtocol = Boolean(protocolRefKey || protocol?.number)
  const canOpenReport = hasDocx || Boolean(protocolRefKey)

  const supplementWithAudio = useCallback(async () => {
    if (busy || isRunning || !protocolRefKey) return
    setActionError('')
    setBusy(true)
    try {
      const paths = await window.api.openFile({
        title: 'Выберите аудиозапись для дополнения протокола',
        filters: [{ name: 'Аудио', extensions: AUDIO_EXTENSIONS }],
        properties: ['openFile']
      })
      const audioPath = paths?.[0]
      if (!audioPath) return

      const res = await api.invokeServerTool('onec.meeting_protocols', { ref_key: protocolRefKey }, 60_000)
      const card = (res.ok && res.result && typeof res.result === 'object'
        ? (res.result as { protocol?: Record<string, unknown> }).protocol
        : undefined) as
        | { number?: string; editable?: boolean; status?: string; form?: Record<string, unknown> }
        | undefined
      if (!card?.form) {
        throw new Error(res.error || 'Не удалось прочитать протокол из 1С')
      }

      const workflowId = await resolveProtocolAgentWorkflowId()
      const files = await uploadRunAudio(workflowId, [audioPath])
      const platformSessionId = await startPlatformProtocolRun(
        workflowId,
        buildSupplementMessage(
          meeting,
          audioPath,
          {
            number: String(card.number || ''),
            refKey: protocolRefKey,
            editable: card.editable !== false,
            form: card.form
          },
          { files }
        )
      )
      rememberStart({
        workflowId,
        runId: '',
        backendRunId: '',
        status: 'running',
        audioPath,
        audioName: basename(audioPath),
        startedAt: new Date().toISOString(),
        reportFileId: '',
        reportName: '',
        reportUrl: '',
        stage: 'protocol',
        mode: 'supplement',
        protocolWorkflowId: workflowId,
        refKey: protocolRefKey,
        platformSessionId
      })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось запустить дополнение протокола')
    } finally {
      setBusy(false)
    }
  }, [busy, isRunning, meeting, protocolRefKey, rememberStart])

  const chainKey = useRef('')
  const workflowEntry = record?.workflowId ? runs.entries[record.workflowId] : undefined
  useEffect(() => {
    const stage = record?.stage
    if (!stage || stage === 'protocol' || onPlatformRun(record)) return
    const live = runEntry?.state
    if (live?.running && stage === 'transcribe') {
      const seen = transcriptIdOf(lastToolResult(live.items, 'audio.transcribe'))
      if (seen && seen !== record?.transcriptId) patchRecord({ transcriptId: seen })
      return
    }
    if (stage === 'transcribe' || stage === 'speakers') {
      const fromFeed = transcriptIdOf(
        lastToolResult(live?.items || workflowEntry?.state.items || [], 'audio.transcribe')
      )
      const known = (record?.transcriptId || fromFeed).trim()
      const key = known ? `review:${known}` : `review:history:${record?.backendRunId || record?.audioName || ''}`
      if (chainKey.current === key) return
      chainKey.current = key
      void (async () => {
        try {
          const transcriptId =
            known ||
            (await transcriptIdFromHistory(
              record?.protocolWorkflowId || record?.workflowId || '',
              record?.backendRunId || '',
              record?.audioName || ''
            ))
          if (!transcriptId) {
            chainKey.current = ''
            return
          }
          if (stage === 'speakers' && record?.workflowId) {
            runs.cancel(record.workflowId, record.backendRunId)
          }
          patchRecord({
            stage: 'review',
            status: 'done',
            transcriptId,
            protocolWorkflowId: record?.protocolWorkflowId || record?.workflowId
          })
        } catch (err) {
          chainKey.current = ''
          setActionError(err instanceof Error ? err.message : 'Не удалось открыть расшифровку')
        }
      })()
      return
    }
    const transcriptId = (record?.transcriptId || '').trim()
    if (!transcriptId) return
    const key = `review:${transcriptId}`
    if (chainKey.current === key) return
    chainKey.current = key
    patchRecord({ stage: 'review', status: 'done', transcriptId })
  }, [meeting, patchRecord, record, runEntry, runs, workflowEntry])

  const [voiceDraft, setVoiceDraft] = useState<
    { speaker: string; fio: string; userId: string; source: string; said: string }[]
  >([])
  const [transcriptFile, setTranscriptFile] = useState<{ name: string; url: string } | null>(null)
  const transcriptPathRef = useRef('')
  const showReview =
    Boolean(record?.transcriptId) && record?.stage === 'review' && !isRunning && !hasProtocol

  useEffect(() => {
    const transcriptId = (record?.transcriptId || '').trim()
    const workflowId = (record?.protocolWorkflowId || record?.workflowId || '').trim()
    if (!showReview || !transcriptId) return
    let cancelled = false
    void (async () => {
      const spoken = await api.invokeServerTool('audio.speakers', { transcript_id: transcriptId })
      if (cancelled || !spoken.ok || !spoken.result || typeof spoken.result !== 'object') return
      const payload = spoken.result as {
        transcript_path?: string
        voices?: { speaker?: string; fio?: string; user_id?: string; source?: string; said?: string }[]
      }
      transcriptPathRef.current = String(payload.transcript_path || '').trim()
      const rows = Array.isArray(payload.voices) ? payload.voices : []
      setVoiceDraft(
        rows.map((row) => ({
          speaker: String(row.speaker || '').trim(),
          fio: String(row.fio || '').trim(),
          userId: String(row.user_id || '').trim(),
          source: String(row.source || '').trim(),
          said: String(row.said || '').trim()
        }))
      )
      if (!workflowId) return
      const doc = await api.invokeServerTool('audio.transcript_docx', {
        transcript_id: transcriptId,
        workflow_id: workflowId
      })
      if (cancelled || !doc.ok) return
      const files = await api.listWorkflowFiles(workflowId)
      const match = files.find((item) => /^Расшифровка-/i.test(item.name || ''))
      if (match?.downloadUrl) {
        setTranscriptFile({ name: match.name, url: match.downloadUrl })
      }
    })()
    return () => {
      cancelled = true
    }
  }, [record?.protocolWorkflowId, record?.transcriptId, record?.workflowId, showReview])

  const fioHints = attendees.filter((name) => name.trim() && name.trim() !== 'Совещания')

  const confirmAndCreateProtocol = useCallback(async () => {
    const transcriptId = (record?.transcriptId || '').trim()
    if (!transcriptId || busy) return
    setActionError('')
    setBusy(true)
    try {
      const named = voiceDraft.filter((row) => row.speaker && row.fio.trim())
      const bound = await api.invokeServerTool('audio.bind_speakers', {
        transcript_id: transcriptId,
        voices: named.map((row) => ({
          speaker: row.speaker,
          fio: row.fio.trim(),
          user_id: row.userId
        }))
      })
      if (!bound.ok) throw new Error(bound.error || 'Не удалось записать, кто говорил')
      const result = (bound.result || {}) as { transcript_path?: string; people?: unknown }
      const identified = {
        transcriptId,
        transcriptPath: String(result.transcript_path || transcriptPathRef.current).trim(),
        roster:
          rosterLines(result.people) ||
          voiceDraft
            .filter((row) => row.fio.trim())
            .map((row) => `${row.speaker} — ${row.fio.trim()}`)
            .join('\n') ||
          'ФИО не указаны: в протоколе оставляй метки «Голос N».'
      }
      const workflowId = (record?.protocolWorkflowId || '').trim() || (await resolveProtocolAgentWorkflowId())
      let message = ''
      if (record?.mode === 'supplement' && record.refKey) {
        const res = await api.invokeServerTool('onec.meeting_protocols', { ref_key: record.refKey }, 60_000)
        const card = (res.ok && res.result && typeof res.result === 'object'
          ? (res.result as { protocol?: { number?: string; editable?: boolean; form?: Record<string, unknown> } }).protocol
          : undefined)
        if (!card?.form) throw new Error(res.error || 'Не удалось прочитать протокол из 1С')
        message = buildSupplementMessage(
          meeting,
          record.audioPath,
          {
            number: String(card.number || ''),
            refKey: record.refKey,
            editable: card.editable !== false,
            form: card.form
          },
          { identified }
        )
      } else {
        message = buildProtocolMessage(meeting, record?.audioPath || '', {
          nextMeetingStart: record?.nextMeetingStart,
          identified
        })
      }
      const platformSessionId = await startPlatformProtocolRun(workflowId, message)
      patchRecord({
        workflowId,
        runId: '',
        backendRunId: '',
        status: 'running',
        stage: 'protocol',
        transcriptId,
        platformSessionId
      })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Не удалось создать протокол')
    } finally {
      setBusy(false)
    }
  }, [busy, meeting, patchRecord, record, voiceDraft])

  const detachProtocol = (): void => {
    if (isRunning) return
    const label = protocol?.number ? `Протокол ${protocol.number}` : 'Протокол'
    const ok = window.confirm(
      `${label} будет отвязан от этого совещания во вкладке «Совещания».\nДокумент в 1С не удаляется.`
    )
    if (!ok) return
    detachProtocolDocument(userId, meeting, protocolRefKey)
    forgetRecord()
    setResolvedProtocolRef('')
    setReportOpen(false)
    setFormOpen(false)
    setActionError('')
  }

  useEffect(() => {
    setResolvedProtocolRef('')
  }, [meeting.id, meeting.start, protocol?.refKey, protocol?.number])

  useEffect(() => {
    const number = (protocol?.number || '').trim()
    if ((protocol?.refKey || '').trim() || !number) return
    let cancelled = false
    void api
      .invokeServerTool(
        'onec.meeting_protocols',
        {
          meeting_kind: 'any',
          number,
          review_only: false,
          include_closed: true,
          max_results: 5
        },
        60_000
      )
      .then((res) => {
        if (cancelled || !res.ok || !res.result || typeof res.result !== 'object') return
        const rows = (res.result as { protocols?: { ref_key?: string }[] }).protocols
        const hit = Array.isArray(rows)
          ? rows.find((row) => String(row?.ref_key || '').trim())
          : undefined
        const ref = String(hit?.ref_key || '').trim()
        if (ref) setResolvedProtocolRef(ref)
      })
    return () => {
      cancelled = true
    }
  }, [protocol?.number, protocol?.refKey])

  useEffect(() => {
    if (!hasProtocol || agentLiveOnThisMeeting || record?.status !== 'running') return
    patchRecord({ status: 'done' })
  }, [hasProtocol, agentLiveOnThisMeeting, record?.status, patchRecord])

  // Agent finished or wrote the protocol: remember the document and refresh calendar marks.
  const recordStatus = record?.status
  useEffect(() => {
    if (createdProtocol) {
      rememberProtocolDocument(userId, meeting, createdProtocol)
    }
    if (recordStatus === 'done' || createdProtocol) {
      window.dispatchEvent(new CustomEvent(PROTOCOL_CREATED_EVENT))
    }
  }, [recordStatus, createdProtocol, userId, meeting.id])

  const openForm = (mode: 'create' | 'edit'): void => {
    setChooserOpen(false)
    setFormMode(mode)
    setFormOpen(true)
  }

  const attachFromOnec = (hit: OnecProtocolHit): void => {
    setAttachOpen(false)
    setResolvedProtocolRef(hit.refKey)
    rememberProtocolDocument(userId, meeting, { number: hit.number, refKey: hit.refKey, manual: true })
    openForm('edit')
  }

  const createOnBasis = (hit: OnecProtocolHit): void => {
    setAttachOpen(false)
    setActionError('')
    setBusy(true)
    void createMeetingProtocolOnBasis(hit.refKey, meeting)
      .then((result) => {
        if (!result.ok || !result.refKey) {
          setActionError(result.error || 'Не удалось создать протокол на основании')
          return
        }
        setResolvedProtocolRef(result.refKey)
        rememberProtocolDocument(userId, meeting, {
          number: result.number || '',
          refKey: result.refKey,
          manual: true
        })
        openForm('edit')
      })
      .catch((err: unknown) => {
        setActionError(err instanceof Error ? err.message : 'Не удалось создать протокол на основании')
      })
      .finally(() => setBusy(false))
  }

  return (
    <div className={showReview ? 'spec-detail-card wp-card meeting-protocol-card--review' : 'spec-detail-card wp-card'}>
      <div className={showReview ? 'meeting-protocol-scroll' : undefined}>
      <h2>{meetingField(meeting.subject)}</h2>
      <dl className="spec-detail-meta">
        <div>
          <dt>Дата / время</dt>
          <dd>
            {formatMeetingStamp(meeting.start)}
            {meeting.end ? ` – ${formatMeetingStamp(meeting.end)}` : ''}
          </dd>
        </div>
        <div>
          <dt>Место</dt>
          <dd>{meetingField(meeting.location)}</dd>
        </div>
        <div>
          <dt>Формат</dt>
          <dd>{meetingFormatHint(meeting.location)}</dd>
        </div>
        <div>
          <dt>Организатор</dt>
          <dd>{meetingField(meeting.organizer)}</dd>
        </div>
        <div>
          <dt>Участники</dt>
          <dd>
            {attendees.length ? (
              <ul className="spec-detail-list">
                {attendees.map((name) => (
                  <li key={name}>{name}</li>
                ))}
              </ul>
            ) : (
              '—'
            )}
          </dd>
        </div>
        {meeting.owner && !isOutlookFolderOwner(meeting.owner) ? (
          <div>
            <dt>Владелец</dt>
            <dd>{meeting.owner}</dd>
          </div>
        ) : null}
      </dl>

      {record ? (
        <div className="meeting-protocol-progress">
          <div className="meeting-protocol-progress-row">
            <span className="meeting-protocol-label">Аудио</span>
            <span>{record.audioName || basename(record.audioPath)}</span>
          </div>
          <div className="meeting-protocol-progress-row">
            <span className="meeting-protocol-label">Статус</span>
            <span>
              {isRunning && onPlatform && platformRun.approval
                ? 'Ждёт вашего разрешения'
                : isRunning && onPlatform && platformRun.question
                  ? 'Агент задал вопрос'
                : isRunning
                ? record.stage === 'transcribe'
                  ? 'Расшифровка…'
                  : record.stage === 'speakers'
                    ? 'Определение говорящих…'
                    : record.stage === 'protocol'
                      ? 'Формирование протокола…'
                      : record.stage === 'assignments'
                        ? 'Поручения АСТ00…'
                      : record.stage === 'review'
                        ? 'Проверьте, кто говорил'
                        : state?.status || 'В работе…'
                : record.stage === 'review'
                  ? 'Проверьте, кто говорил'
                : protocol?.number
                  ? `Протокол в 1С: ${protocol.number}`
                  : createdProtocol?.number
                    ? `Протокол создан: ${createdProtocol.number}`
                    : record.status === 'done'
                      ? 'Готово'
                      : record.status === 'error'
                        ? 'Ошибка'
                        : hasProtocol
                          ? 'Готово'
                          : 'В работе…'}
            </span>
          </div>
          {toolSteps.length ? (
            <ul className="meeting-protocol-steps">
              {toolSteps.map((step) => (
                <li key={step.id} className={step.error ? 'is-error' : step.done ? 'is-done' : ''}>
                  {step.label}
                  {step.count > 1 ? ` ×${step.count}` : ''}
                </li>
              ))}
            </ul>
          ) : null}
          {record.stage !== 'review' && (runError || record.status === 'error') ? (
            <p className="meeting-protocol-error">{runError || 'Запуск завершился с ошибкой'}</p>
          ) : null}
          {onPlatform && platformRun.approval ? (
            <div className="meeting-protocol-hitl">
              <p>{platformRun.approval.title || 'Нужно ваше разрешение'}</p>
              {platformRun.approval.subject ? (
                <p className="meeting-protocol-hitl-intent">{platformRun.approval.subject}</p>
              ) : null}
              <div className="meeting-protocol-hitl-actions">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={deciding}
                  onClick={() => void decideApproval(true)}
                >
                  Разрешить
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={deciding}
                  onClick={() => void decideApproval(false)}
                >
                  Отклонить
                </button>
                <button type="button" className="btn-ghost" onClick={() => setProgressOpen(true)}>
                  Подробнее
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={deciding}
                  onClick={() => void decideApproval(true, true)}
                >
                  Все операции до конца прогона
                </button>
              </div>
            </div>
          ) : null}
          {onPlatform && platformRun.question ? (
            <div className="meeting-protocol-hitl">
              <p>{platformRun.question.title || 'Агент задал вопрос'}</p>
              <div className="meeting-protocol-hitl-actions">
                <button type="button" className="btn-primary" onClick={() => setProgressOpen(true)}>
                  Ответить
                </button>
              </div>
            </div>
          ) : null}
          {onPlatform ? (
            <button type="button" className="cal-btn meeting-protocol-progress-open" onClick={() => setProgressOpen(true)}>
              Ход работы
            </button>
          ) : null}
          {state?.pendingHitl ? (
            <div className="meeting-protocol-hitl">
              <p>{state.pendingHitl.title || 'Нужно ваше решение'}</p>
              {state.pendingHitl.intent ? (
                <p className="meeting-protocol-hitl-intent">{state.pendingHitl.intent}</p>
              ) : null}
              <div className="meeting-protocol-hitl-actions">
                <button
                  type="button"
                  className="btn-primary"
                  onClick={() =>
                    runs.respondHitl(record.workflowId, state.pendingHitl!.requestId, true)
                  }
                >
                  Подтвердить
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() =>
                    runs.respondHitl(record.workflowId, state.pendingHitl!.requestId, false)
                  }
                >
                  Отклонить
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() =>
                    runs.respondHitl(record.workflowId, state.pendingHitl!.requestId, true, true)
                  }
                >
                  Все операции до конца прогона
                </button>
              </div>
            </div>
          ) : null}
          {state?.pendingQuestion ? (
            <p className="meeting-protocol-hint">
              Агент задал вопрос — ответьте во вкладке «Решения».
            </p>
          ) : null}
        </div>
      ) : null}

      {showReview ? (
        <div className="meeting-protocol-review">
          <div className="meeting-protocol-progress-row meeting-protocol-file-row">
            <span className="meeting-protocol-label">Расшифровка</span>
            {transcriptFile ? (
              <button
                type="button"
                className="cal-btn meeting-protocol-file"
                title={transcriptFile.name}
                onClick={() => void api.download(transcriptFile.url, transcriptFile.name)}
              >
                {transcriptFile.name}
              </button>
            ) : (
              <span>Файл Word ещё готовится</span>
            )}
          </div>
          <p className="meeting-protocol-hint">
            Кто что сказал. ФИО можно поменять: в протокол 1С и в задачи попадёт то, что указано здесь.
          </p>
          <ul className="meeting-voice-list">
            {voiceDraft.map((row, index) => {
              const source = voiceSourceLabel(row.source)
              const lines = transcriptLines(row.said)
              return (
                <li key={row.speaker || index} className="meeting-voice">
                  <div className="meeting-voice-head">
                    <span className="meeting-voice-name">{row.speaker || 'Голос'}</span>
                    {source ? <span className="meeting-voice-source">{source}</span> : null}
                  </div>
                  <label className="meeting-voice-field">
                    <span>ФИО участника</span>
                    <FioCombobox
                      value={row.fio}
                      hints={fioHints}
                      placeholder="Начните вводить фамилию"
                      onChange={(value) => {
                        setVoiceDraft((current) =>
                          current.map((item, itemIndex) =>
                            itemIndex === index ? { ...item, fio: value, userId: '' } : item
                          )
                        )
                      }}
                    />
                  </label>
                  {lines.length ? (
                    <div className="meeting-voice-said">
                      {lines.map((line, lineIndex) => (
                        <p key={`${lineIndex}-${line.slice(0, 24)}`}>{line}</p>
                      ))}
                    </div>
                  ) : null}
                </li>
              )
            })}
          </ul>
        </div>
      ) : null}
      </div>

      <MeetingAudioControls
        meeting={meeting}
        transcribeBusy={busy || isRunning}
        onTranscribe={(path) => void startFromAudio(path)}
      />

      {actionError ? <p className="meeting-protocol-error">{actionError}</p> : null}

      {isRunning && !hasProtocol ? null : (
        <footer className="spec-detail-actions meeting-protocol-actions">
          {onEdit && !showReview ? (
            <button type="button" className="cal-btn" onClick={() => onEdit(meeting)}>
              Изменить встречу
            </button>
          ) : null}
          {onDelete && !showReview ? (
            <button type="button" className="cal-btn is-danger" onClick={() => onDelete(meeting)} disabled={busy}>
              Удалить совещание
            </button>
          ) : null}
          {hasProtocol ? (
            <button
              type="button"
              className="cal-btn"
              onClick={() => openForm('edit')}
              disabled={!protocolRefKey}
              title={
                protocolRefKey
                  ? 'Показать и изменить то, что заполнено в 1С'
                  : 'Подтягиваем ссылку на документ 1С…'
              }
            >
              Изменить протокол
            </button>
          ) : showReview ? (
            <button
              type="button"
              className="cal-btn primary meeting-protocol-continue"
              onClick={() => void confirmAndCreateProtocol()}
              disabled={busy}
              title="Продолжить. Голоса без ФИО останутся как «Голос N»"
            >
              {busy ? 'Продолжаем…' : 'Продолжить'}
            </button>
          ) : (
            <button
              type="button"
              className="cal-btn primary"
              onClick={() => setChooserOpen(true)}
              disabled={busy}
            >
              {busy ? 'Запуск…' : 'Создать протокол'}
            </button>
          )}
          {hasProtocol || showReview ? null : (
            <button
              type="button"
              className="cal-btn"
              onClick={() => {
                setAttachMode('link')
                setAttachOpen(true)
              }}
              disabled={busy}
              title="Найти готовый протокол в 1С по номеру и привязать к совещанию"
            >
              Подгрузить из 1С
            </button>
          )}
          {hasProtocol || showReview ? null : (
            <button
              type="button"
              className="cal-btn"
              onClick={() => {
                setAttachMode('basis')
                setAttachOpen(true)
              }}
              disabled={busy}
              title="Создать протокол этого совещания на основании выбранного: шапка копируется, задачи основания остаются на контроле"
            >
              <CopyPlus size={14} aria-hidden /> На основании
            </button>
          )}
          {!showReview && (hasProtocol || hasDocx) ? (
            <button
              type="button"
              className="cal-btn primary"
              onClick={() => setReportOpen(true)}
              disabled={!canOpenReport}
            >
              Получить протокол
            </button>
          ) : null}
          {hasProtocol ? (
            <button
              type="button"
              className="cal-btn"
              onClick={() => void supplementWithAudio()}
              disabled={busy || isRunning || !protocolRefKey}
              title="Агент дополнит и исправит задачи, решения и другие данные протокола по новой записи"
            >
              {busy ? 'Запуск…' : 'Дополнить аудиозаписью'}
            </button>
          ) : null}
          {!showReview && (hasProtocol || hasDocx) ? (
            <button
              type="button"
              className="cal-btn"
              onClick={detachProtocol}
              disabled={busy || isRunning}
              title="Отвязать протокол от этого совещания; документ в 1С не удаляется"
            >
              Удалить протокол
            </button>
          ) : null}
        </footer>
      )}
      {protocol?.number ? (
        <p className="meeting-protocol-hint">Протокол в 1С: {protocol.number}</p>
      ) : null}

      <ProtocolCreateChooser
        open={chooserOpen}
        busy={busy}
        onClose={() => setChooserOpen(false)}
        onAudio={() => {
          setChooserOpen(false)
          void attachAudio()
        }}
        onManual={() => openForm('create')}
      />

      <ProtocolAttachDialog
        open={attachOpen}
        mode={attachMode}
        onClose={() => setAttachOpen(false)}
        onPick={attachMode === 'basis' ? createOnBasis : attachFromOnec}
      />

      <MeetingProtocolForm
        open={formOpen}
        meeting={meeting}
        actorFio={actorFio}
        mode={formMode}
        refKey={protocolRefKey}
        onClose={() => setFormOpen(false)}
        onCreated={(result) => {
          rememberProtocolDocument(userId, meeting, {
            number: result.number || protocol?.number || '',
            refKey: result.refKey || protocolRefKey
          })
        }}
      />

      {progressOpen && record?.platformSessionId ? (
        <PlatformRunDialog sessionId={record.platformSessionId} onClose={() => setProgressOpen(false)} />
      ) : null}

      <MeetingReportModal
        open={reportOpen}
        onClose={() => setReportOpen(false)}
        reportUrl={hasDocx ? record?.reportUrl || '' : ''}
        reportName={hasDocx ? record?.reportName || 'protocol.docx' : 'protocol.docx'}
        protocolRefKey={protocolRefKey}
      />
    </div>
  )
}

function ProtocolAttachDialog({
  open,
  mode,
  onClose,
  onPick
}: {
  open: boolean
  mode: 'link' | 'basis'
  onClose: () => void
  onPick: (hit: OnecProtocolHit) => void
}): React.JSX.Element | null {
  const titleId = useId()
  const [query, setQuery] = useState('')
  // Запрос, по которому получены текущие результаты: для дозагрузки страниц берём его же.
  const [searched, setSearched] = useState('')
  const [searching, setSearching] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')
  const [hits, setHits] = useState<OnecProtocolHit[] | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [nextSkip, setNextSkip] = useState(0)
  const listRef = useRef<HTMLUListElement>(null)
  // Новый поиск увеличивает поколение: ответы устаревших запросов отбрасываются.
  const generationRef = useRef(0)
  const appendingRef = useRef(false)
  // onClose из родителя — новая функция на каждом рендере; храним в ref, чтобы не перезапускать поиск.
  const onCloseRef = useRef(onClose)
  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  // Сброс только при открытии диалога. Ре-рендер родителя во время запроса не должен его обрывать.
  useEffect(() => {
    if (!open) return
    generationRef.current += 1
    appendingRef.current = false
    setSearching(false)
    setLoadingMore(false)
    setError('')
    setHits(null)
    setHasMore(false)
    setNextSkip(0)
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') onCloseRef.current()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  /** Одна страница из 1С. append=false — новый поиск с первой страницы, true — следующая страница. */
  const fetchPage = useCallback(async (text: string, skip: number, append: boolean): Promise<void> => {
    if (append && appendingRef.current) return
    const generation = generationRef.current
    if (append) {
      appendingRef.current = true
      setLoadingMore(true)
    } else {
      setSearching(true)
    }
    setError('')
    try {
      const res = await searchOnecProtocols(text, { skip })
      if (generation !== generationRef.current) return
      if (!res.ok) {
        setError(res.error)
        if (!append) setHits(null)
        return
      }
      setSearched(text)
      setHits((prev) => (append && prev ? [...prev, ...res.hits] : res.hits))
      setHasMore(res.hasMore)
      setNextSkip(skip + PROTOCOL_SEARCH_PAGE)
    } finally {
      if (generation === generationRef.current) {
        if (append) appendingRef.current = false
        setSearching(false)
        setLoadingMore(false)
      }
    }
  }, [])

  const loadMore = useCallback((): void => {
    if (!hits || !hasMore || appendingRef.current || searching) return
    void fetchPage(searched, nextSkip, true)
  }, [fetchPage, hasMore, hits, nextSkip, searched, searching])

  // Подгрузка по мере прокрутки: если первая страница не заполняет список, догружаем сразу.
  useEffect(() => {
    const node = listRef.current
    if (!node || !hasMore || loadingMore || searching || error) return
    if (node.scrollHeight <= node.clientHeight + 8) loadMore()
  }, [hits, hasMore, loadingMore, searching, error, loadMore])

  if (!open) return null

  const search = (): void => {
    if (searching || query.trim().length < 3) return
    generationRef.current += 1
    appendingRef.current = false
    void fetchPage(query, 0, false)
  }

  return createPortal(
    <div className="modal-overlay" onClick={onClose} role="presentation">
      <div
        className="modal-card is-resizable meeting-protocol-attach"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(event) => event.stopPropagation()}
      >
        <h4 className="modal-title" id={titleId}>
          {mode === 'basis' ? 'Протокол на основании' : 'Подгрузить протокол из 1С'}
        </h4>
        <p className="spec-v04-muted">
          {mode === 'basis'
            ? 'Найдите протокол-основание по номеру. Для этого совещания создастся новый черновик: дата и состав берутся из встречи, задачи основания остаются на контроле.'
            : 'Найдите протокол по номеру — он привяжется к совещанию и откроется для изменения.'}
        </p>
        <form
          className="meeting-protocol-attach-search"
          onSubmit={(event) => {
            event.preventDefault()
            void search()
          }}
        >
          <input
            className="onec-reconnect-input"
            type="search"
            autoFocus
            value={query}
            placeholder="Номер, например ДР__143_О_004 или 143_О_004"
            onChange={(event) => setQuery(event.target.value)}
          />
          <button type="submit" className="btn-primary" disabled={searching || query.trim().length < 3}>
            <Search size={14} aria-hidden /> {searching ? 'Ищем…' : 'Найти'}
          </button>
        </form>
        {error ? <p className="meeting-protocol-error">{error}</p> : null}
        {hits && !hits.length ? (
          <p className="spec-v04-muted">Протоколы с таким номером не найдены или у вас нет к ним доступа.</p>
        ) : null}
        {hits?.length ? (
          <>
            <ul
              ref={listRef}
              className="meeting-protocol-attach-list"
              onScroll={(event) => {
                const node = event.currentTarget
                if (node.scrollTop + node.clientHeight >= node.scrollHeight - 80) loadMore()
              }}
            >
              {hits.map((hit) => (
                <li key={hit.refKey}>
                  <button type="button" className="meeting-protocol-attach-item" onClick={() => onPick(hit)}>
                    <span className="meeting-protocol-attach-number">{hit.number}</span>
                    <span className="meeting-protocol-attach-meta">
                      {[hit.date ? hit.date.split('-').reverse().join('.') : '', hit.status || (hit.posted ? 'Проведён' : '')]
                        .filter(Boolean)
                        .join(' · ')}
                    </span>
                    {hit.topic ? <span className="meeting-protocol-attach-topic">{hit.topic}</span> : null}
                  </button>
                </li>
              ))}
            </ul>
            <p className="meeting-protocol-attach-status spec-v04-muted">
              {loadingMore
                ? 'Загружаем ещё…'
                : hasMore
                  ? `Показано ${hits.length} · прокрутите список вниз, чтобы загрузить ещё`
                  : `Показаны все найденные протоколы (${hits.length})`}
            </p>
          </>
        ) : null}
        <div className="modal-actions">
          <button type="button" className="btn-light" onClick={onClose}>
            Отмена
          </button>
        </div>
      </div>
    </div>,
    document.body
  )
}

function ProtocolCreateChooser({
  open,
  busy,
  onClose,
  onAudio,
  onManual
}: {
  open: boolean
  busy: boolean
  onClose: () => void
  onAudio: () => void
  onManual: () => void
}): React.JSX.Element | null {
  const titleId = useId()
  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])
  if (!open) return null
  return createPortal(
    <div className="modal-overlay" onClick={onClose} role="presentation">
      <div
        className="modal-card meeting-protocol-chooser"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(event) => event.stopPropagation()}
      >
        <h4 className="modal-title" id={titleId}>
          Создать протокол
        </h4>
        <p className="spec-v04-muted">Как заполнить протокол совещания?</p>
        <div className="meeting-protocol-chooser-options">
          <button type="button" className="meeting-protocol-chooser-option" onClick={onAudio} disabled={busy}>
            <Mic size={20} aria-hidden />
            <span className="meeting-protocol-chooser-option-title">Прикрепить аудио</span>
            <span className="meeting-protocol-chooser-option-sub">
              Агент расшифрует запись, составит протокол и создаст черновик в 1С
            </span>
          </button>
          <button type="button" className="meeting-protocol-chooser-option" onClick={onManual} disabled={busy}>
            <PenLine size={20} aria-hidden />
            <span className="meeting-protocol-chooser-option-title">Вручную</span>
            <span className="meeting-protocol-chooser-option-sub">Заполнить форму протокола 1С самостоятельно</span>
          </button>
        </div>
        <div className="modal-actions">
          <button type="button" className="btn-light" onClick={onClose}>
            Отмена
          </button>
        </div>
      </div>
    </div>,
    document.body
  )
}

export function MeetingsGridTab({ user }: { user: UserProfile }): React.JSX.Element {
  const fio = erpActorFio(user)
  const userId = user.id || ''
  const sharedMeetings = useSpecV04Sources(user).meetings
  const [meetings, setMeetings] = useState<MeetingEvent[]>(sharedMeetings)
  const [loading, setLoading] = useState(sharedMeetings.length === 0)
  const [error, setError] = useState('')
  // День из кнопки «Открыть план» на вкладке «Сегодня» открываем сразу в режиме дня.
  const [requestedDay] = useState(() => peekRequestedMeetingsDay())
  const [view, setView] = useState<CalendarView>(() => (requestedDay ? 'day' : 'week'))
  const [anchor, setAnchor] = useState(() => requestedDay ?? new Date())
  useEffect(() => {
    clearRequestedMeetingsDay()
  }, [])
  const [tileFilter, setTileFilter] = useState('all')
  /** Открытая карточка совещания: сам ключ и рамка блока, у которого её показать. */
  const [picked, setPicked] = useState<{ key: string; anchor: DOMRect } | null>(null)
  const { query, setQuery } = usePageSearch()
  const [barStatus, setBarStatus] = useState('')
  const trackedVersion = useTrackedCalendarsVersion()
  const tracked = useTrackedCalendars(fio)
  const [hiddenOwners, setHiddenOwners] = useState<string[]>([])
  const [quick, setQuick] = useState<MeetingQuickFilters>(EMPTY_MEETING_QUICK_FILTERS)
  const [syncedAt, setSyncedAt] = useState('')
  const [showOwn, setShowOwn] = useShowOwnMeetings(fio)
  const [editor, setEditor] = useState<{ mode: 'create' | 'edit'; meeting?: MeetingEvent } | null>(null)
  const hideOwn = ownMeetingsHidden(user, showOwn)
  const canPlan = isMeetingPlannerUser(user)

  const owners = useMemo(
    () => meetingCalendarOwners(fio, tracked.people, tracked.order),
    [fio, tracked.people, tracked.order]
  )
  // Не owners[0]: список переупорядочен приоритетом, а свой календарь от него не зависит.
  const selfLabel = useMemo(() => meetingSelfLabel(fio) || fio, [fio])
  const visibleOwners = useMemo(
    () => owners.filter((person) => !hiddenOwners.some((hidden) => samePersonName(hidden, person))),
    [owners, hiddenOwners]
  )
  const ownerIndex = useCallback(
    (person: string) => owners.findIndex((item) => samePersonName(item, person)),
    [owners]
  )

  /** Цвет закреплён за человеком: смена приоритета не должна перекрашивать календарь. */
  const colorIndex = useCallback(
    (person: string) => {
      const slot = tracked.colorSlots.find((item) => samePersonName(item.person, person))
      if (slot) return slot.slot
      if (samePersonName(person, selfLabel)) return 0
      // Календарь добавили до появления слотов — берём позицию в списке отслеживаемых.
      const at = tracked.people.findIndex((item) => samePersonName(item, person))
      return at < 0 ? 0 : at + 1
    },
    [selfLabel, tracked.colorSlots, tracked.people]
  )
  const ownerColor = useCallback(
    (person: string) => calendarColor(colorIndex(person)),
    [colorIndex]
  )

  const load = useCallback((force = false, quiet = false) => {
    if (!quiet) setLoading(true)
    void ensureOutlookMeetings(view, anchor, { owner: fio, force, includeOwn: !hideOwn })
      .then((cal) => {
        if (cal.ok || cal.meetings.length) {
          setMeetings(cal.meetings || [])
          setError('')
          setSyncedAt(
            new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
          )
          return
        }
        setError(cal.error || 'Outlook недоступен')
      })
      .catch((err) => {
        setError(err instanceof Error ? err.message : 'Ошибка календаря')
      })
      .finally(() => setLoading(false))
  }, [anchor, fio, view, trackedVersion, hideOwn])

  useEffect(() => {
    if (!sharedMeetings.length) return
    setMeetings((current) => (current.length ? current : sharedMeetings))
    setLoading(false)
  }, [sharedMeetings])

  useEffect(() => {
    load(false)
  }, [load])

  const outlookSync = useOutlookSyncTick()
  useEffect(() => {
    if (!outlookSync) return
    load(true, true)
  }, [outlookSync, load])

  // Приглашение из календаря «Совещания» доходит до участников через Exchange не мгновенно.
  const refreshAfterPlanning = useCallback(() => {
    window.setTimeout(() => load(true), 5000)
  }, [load])

  /** Что вообще показываем: только календари с включённой галочкой. Плитки считаем от этого же. */
  const ownerScoped = useMemo(
    () =>
      meetings.filter((item) => {
        if (isCanceledMeeting(item)) return false
        const hers = isSelfCalendarMeeting(item, fio)
        if (hers) return !hideOwn
        return visibleOwners.some((person) => samePersonName(meetingOwnerName(item, selfLabel), person))
      }),
    [meetings, visibleOwners, selfLabel, hideOwn]
  )

  const visibleMeetings = useMemo(() => {
    const q = query.trim().toLowerCase()
    const now = new Date()
    const scoped = applyMeetingQuickFilters(ownerScoped, quick, {
      selfLabel,
      others: visibleOwners
    })
    return scoped.filter((item) => {
      if (!meetingMatchesTile(item, tileFilter, now)) return false
      if (barStatus === 'past' && !meetingMatchesTile(item, 'done', now)) return false
      if (barStatus === 'today' && !meetingMatchesTile(item, 'today', now)) return false
      if (barStatus === 'upcoming' && !meetingMatchesTile(item, 'upcoming', now)) return false
      if (q && !`${item.subject} ${item.location} ${item.organizer} ${item.attendees}`.toLowerCase().includes(q)) {
        return false
      }
      return true
    })
  }, [ownerScoped, quick, selfLabel, visibleOwners, tileFilter, query, barStatus])

  // Совещание могло уйти из выборки после смены фильтров — тогда карточку закрываем.
  const selected = picked
    ? visibleMeetings.find((item) => meetingInstanceKey(item) === picked.key)
    : undefined
  useEffect(() => {
    if (picked && !selected) setPicked(null)
  }, [picked, selected])

  const protocolMarks = useProtocolMarks(userId, meetings, view, anchor)

  const tiles: SpecSummaryTile[] = useMemo(() => {
    const counts = countMeetingTiles(ownerScoped)
    const dash = (n: number): string => (n ? String(n) : '—')
    return [
      {
        id: 'period',
        icon: 'meet-period',
        label: 'Совещания за период',
        value: dash(counts.period),
        tone: 'orange'
      },
      { id: 'today', icon: 'meet-today', label: 'Сегодня', value: dash(counts.today), tone: 'yellow' },
      { id: 'done', icon: 'meet-done', label: 'Прошло', value: dash(counts.done), tone: 'green' },
      { id: 'upcoming', icon: 'meet-next', label: 'Дальше', value: dash(counts.upcoming), tone: 'blue' }
    ]
  }, [ownerScoped])

  const shiftAnchorBy = useCallback(
    (step: number) => {
      setAnchor((current) => {
        if (view === 'month') return new Date(current.getFullYear(), current.getMonth() + step, 1)
        if (view === 'day') return addDays(current, step)
        return addDays(mondayOf(current), step * 7)
      })
    },
    [view]
  )

  const chromeTiles: ChromeTileSpec[] = useMemo(() => {
    const activeId = tileFilter === 'all' ? 'period' : tileFilter
    const select = (id: string): void => {
      setTileFilter((current) => (id === 'period' ? 'all' : toggleSimpleTile(current, id)))
    }
    return tiles.map((tile) => ({
      id: tile.id,
      label: tile.label,
      node: (
        <MeetingTileBreakdown
          tile={tile}
          active={activeId === tile.id}
          rows={
            visibleOwners.length > 1
              ? meetingOwnerCounts(ownerScoped, tile.id, visibleOwners, selfLabel).map((row) => ({
                  ...row,
                  color: ownerColor(row.person)
                }))
              : []
          }
          onSelect={select}
        />
      )
    }))
  }, [tiles, tileFilter, ownerScoped, visibleOwners, selfLabel, ownerColor])

  // Сетка пересчитывает раскладку и пересечения, когда меняется любая из этих функций,
  // поэтому держим их стабильными.
  const eventPalette = useCallback(
    (meeting: MeetingEvent) => calendarPalette(colorIndex(meetingOwnerName(meeting, selfLabel))),
    [colorIndex, selfLabel]
  )
  const rowKeyOf = useCallback(
    (meeting: MeetingEvent) => {
      const owner = meetingOwnerName(meeting, selfLabel)
      return visibleOwners.find((person) => samePersonName(person, owner)) || ''
    },
    [visibleOwners, selfLabel]
  )
  const priorityOf = useCallback(
    (meeting: MeetingEvent) => {
      const at = ownerIndex(meetingOwnerName(meeting, selfLabel))
      return at < 0 ? owners.length : at
    },
    [ownerIndex, owners.length, selfLabel]
  )

  /** Режим дня: строка на каждый видимый календарь, порядок — как в левой панели. */
  const dayRows: DayRowSpec[] = useMemo(
    () =>
      visibleOwners.map((person) => ({
        key: person,
        label: formatSurnameInitials(person),
        palette: calendarPalette(colorIndex(person))
      })),
    [visibleOwners, colorIndex]
  )

  const calendarRows: MeetingCalendarRow[] = useMemo(
    () =>
      owners.map((person) => {
        const status = calendarStatusFor(person, tracked.statuses)
        return {
          person,
          color: ownerColor(person),
          palette: colorIndex(person),
          visible: !hiddenOwners.some((hidden) => samePersonName(hidden, person)),
          removable: !samePersonName(person, selfLabel),
          hint: status?.hint ? `${person}: ${status.hint}` : person,
          note: status?.hint || ''
        }
      }),
    [owners, tracked.statuses, hiddenOwners, ownerColor, colorIndex, selfLabel]
  )

  return (
    <>
    <StandardTabChrome
      tabId="meetings"
      userId={userId}
      defaults={DEFAULT_MEETINGS_LAYOUT}
      labels={{ ...STANDARD_TAB_LABELS, main: 'Календарь' }}
      chromeTiles={chromeTiles}
      // Периодом здесь управляет левая панель, общий KPI-календарь только путал.
      hideGlobalPeriod
      filterToolbarExtra={
        canPlan ? (
          <button
            type="button"
            className="meetings-agent-btn"
            onClick={() => launchPlatformAgent(MEETING_PLANNER_AGENT.id, MEETING_PLANNER_AGENT.title)}
            title={MEETING_PLANNER_AGENT.title}
          >
            <Bot size={14} aria-hidden />
            Запустить ИИ-агента
          </button>
        ) : null
      }
      widgets={{
        filters: (
        <GridFilterBar
          search={{ value: query, onChange: setQuery, placeholder: 'Поиск совещаний…' }}
          selects={[
            {
              id: 'status',
              value: barStatus,
              emptyLabel: 'Статус: все',
              onChange: setBarStatus,
              options: [
                { value: 'past', label: 'Прошло' },
                { value: 'today', label: 'Сегодня' },
                { value: 'upcoming', label: 'Дальше' }
              ]
            }
          ]}
          onReset={() => {
            setQuery('')
            setBarStatus('')
            setTileFilter('all')
            setView('week')
            setAnchor(new Date())
            setHiddenOwners([])
            setQuick(EMPTY_MEETING_QUICK_FILTERS)
          }}
        />
        ),
        rail: (
        <MeetingsSidePanel
          view={view}
          anchor={anchor}
          onView={setView}
          onShift={shiftAnchorBy}
          onToday={() => setAnchor(new Date())}
          onPickDay={(day) => setAnchor(day)}
          calendars={calendarRows}
          onToggleCalendar={(person) =>
            setHiddenOwners((current) =>
              current.some((hidden) => samePersonName(hidden, person))
                ? current.filter((hidden) => !samePersonName(hidden, person))
                : [...current, person]
            )
          }
          onMoveCalendar={(person, step) => {
            const at = ownerIndex(person)
            const to = at + step
            if (at < 0 || to < 0 || to >= owners.length) return
            const next = [...owners]
            next.splice(to, 0, ...next.splice(at, 1))
            tracked.setOrder(next)
          }}
          onPickColor={(person, slot) => tracked.setColor(person, slot)}
          onRemoveCalendar={(person) => {
            setHiddenOwners((current) => current.filter((hidden) => !samePersonName(hidden, person)))
            tracked.remove(person)
          }}
          onAddCalendar={(person) => {
            const opened = owners.find((item) => samePersonName(item, person))
            if (opened) return `Календарь ${formatSurnameInitials(opened)} уже открыт`
            tracked.add(person)
            return ''
          }}
          filters={quick}
          onFilters={setQuick}
          loading={loading}
          syncedAt={syncedAt}
          onRefresh={() => load(true)}
        />
        ),
        main: (
        <div className="wp-card meetings-grid-calendar">
          <div className="meetings-toolbar-row">
            {isIlchenkoAccount(user) ? (
              <label className="own-meetings-toggle">
                <input type="checkbox" checked={showOwn} onChange={(event) => setShowOwn(event.target.checked)} />
                <span>Показывать мои совещания</span>
              </label>
            ) : null}
            <button type="button" className="meetings-create-btn" onClick={() => setEditor({ mode: 'create' })}>
              + Новое совещание
            </button>
          </div>
          <MeetingsCalendar
            view={view}
            anchor={anchor}
            meetings={visibleMeetings}
            loading={loading}
            error={error}
            ownerName={fio}
            onView={setView}
            onShift={shiftAnchorBy}
            onToday={() => setAnchor(new Date())}
            onRefresh={() => load(true)}
            selectedId={selected ? meetingInstanceKey(selected) : ''}
            onSelectMeeting={(meeting, rect) =>
              setPicked({ key: meetingInstanceKey(meeting), anchor: rect })
            }
            showDetailsModal={false}
            protocolMarks={protocolMarks}
            hideHeader
            eventPalette={eventPalette}
            dayRows={dayRows}
            rowKeyOf={rowKeyOf}
            priorityOf={priorityOf}
          />
          {selected && picked ? (
            <MeetingPopover key={picked.key} anchor={picked.anchor} onClose={() => setPicked(null)}>
              <MeetingDetailCard
                meeting={selected}
                userId={userId}
                actorFio={fio}
                protocol={protocolMarks.get(meetingInstanceKey(selected))}
                onEdit={(item) => setEditor({ mode: 'edit', meeting: item })}
                onDelete={(item) => {
                  const mark = protocolMarks.get(meetingInstanceKey(item))
                  if (!confirmDeleteMeeting(item, Boolean(mark))) return
                  void deleteOutlookMeeting(item).then((message) => {
                    if (message) {
                      window.alert(message)
                      return
                    }
                    setPicked(null)
                    void load(true)
                    refreshAfterPlanning()
                  })
                }}
              />
            </MeetingPopover>
          ) : null}
          {editor ? (
            <MeetingEditorDialog
              mode={editor.mode}
              meeting={editor.meeting}
              day={anchor}
              meetings={ownerScoped}
              plannerFio={user.fio || fio}
              plannerPosition={user.position || ''}
              onClose={() => setEditor(null)}
              onSaved={() => {
                void load(true)
                refreshAfterPlanning()
              }}
            />
          ) : null}
        </div>
        )
      }}
    />
    </>
  )
}
