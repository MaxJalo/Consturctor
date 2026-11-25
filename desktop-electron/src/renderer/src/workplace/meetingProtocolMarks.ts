import { useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import { addDays, mondayOf, type CalendarView } from '../utils/calendar'
import {
  meetingInstanceKey,
  meetingOutlookMarker,
  parseMeetingTime,
  type MeetingEvent
} from '../utils/outlookMeetings'
import { meetingProtocolKey } from './meetingProtocolStore'

export const PROTOCOL_CREATED_EVENT = 'orch-protocol-created'

export type ProtocolMark = {
  number: string
  refKey: string
  /** Picked by the user from 1С: trusted even without the outlook: marker in the comment. */
  manual?: boolean
  /** Protocols the user unlinked from this meeting; auto-matching by the outlook marker skips them. */
  detached?: string[]
}

export type OnecProtocolRow = {
  ref_key?: string
  number?: string
  date?: string
  time_start?: string
  time_end?: string
  meeting_topic?: string
  comment?: string
  brief?: string
}

const STORAGE_PREFIX = 'orch-meeting-protocol-doc-v1:'

function storageKey(userId: string): string {
  return `${STORAGE_PREFIX}${(userId || '').trim() || 'default'}`
}

function readStored(userId: string): Record<string, ProtocolMark> {
  try {
    const raw = localStorage.getItem(storageKey(userId))
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, ProtocolMark>
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

export function rememberProtocolDocument(
  userId: string,
  meeting: MeetingEvent,
  mark: ProtocolMark
): void {
  const key = meetingInstanceKey(meeting)
  if (!key) return
  const bucket = readStored(userId)
  const previous = bucket[key]
  const manual = mark.manual ?? (previous?.manual && previous.refKey === mark.refKey)
  const detached = (previous?.detached || []).filter((ref) => ref !== mark.refKey)
  bucket[key] = {
    number: mark.number || '',
    refKey: mark.refKey || '',
    ...(manual ? { manual: true } : {}),
    ...(detached.length ? { detached } : {})
  }
  writeStored(userId, bucket)
}

/** Unlink the protocol from this meeting in the Meetings tab only; the 1С document stays. */
export function detachProtocolDocument(userId: string, meeting: MeetingEvent, refKey: string): void {
  const key = meetingInstanceKey(meeting)
  if (!key) return
  const bucket = readStored(userId)
  const previous = storedMarkForMeeting(meeting, bucket)
  const detached = new Set(previous?.detached || [])
  if (refKey) detached.add(refKey)
  if (previous?.refKey) detached.add(previous.refKey)
  for (const legacy of [meetingProtocolKey(meeting), (meeting.id || '').trim()]) {
    if (legacy && legacy !== key) delete bucket[legacy]
  }
  bucket[key] = { number: '', refKey: '', detached: [...detached] }
  writeStored(userId, bucket)
}

function writeStored(userId: string, bucket: Record<string, ProtocolMark>): void {
  try {
    localStorage.setItem(storageKey(userId), JSON.stringify(bucket))
  } catch {
    /* quota */
  }
  window.dispatchEvent(new CustomEvent(PROTOCOL_CREATED_EVENT))
}

function isoDay(day: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`
}

export function calendarQueryRange(view: CalendarView, anchor: Date): { from: string; to: string } {
  if (view === 'day') {
    const day = new Date(anchor.getFullYear(), anchor.getMonth(), anchor.getDate())
    return { from: isoDay(day), to: isoDay(day) }
  }
  if (view === 'week') {
    const start = mondayOf(anchor)
    return { from: isoDay(start), to: isoDay(addDays(start, 6)) }
  }
  const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1)
  const last = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0)
  return { from: isoDay(addDays(first, -7)), to: isoDay(addDays(last, 7)) }
}

function protocolMeetingDay(row: OnecProtocolRow): string {
  const fromDate = String(row.date || '').trim().slice(0, 10)
  if (fromDate) return fromDate
  const comment = String(row.comment || '')
  const match = comment.match(/outlook:[^\s|]+\|(\d{4}-\d{2}-\d{2})/)
  return match?.[1] || ''
}

const POSITIONAL_MEETING_ID = /^meeting-\d+$/

function outlookMarkerIds(comment: string): string[] {
  const ids: string[] = []
  const re = /outlook:([^\s|]+)/g
  let match: RegExpExecArray | null
  while ((match = re.exec(comment))) ids.push(match[1])
  return ids
}

function normTopic(value: string): string {
  return value
    .toLowerCase()
    .replace(/[«»“”„"]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

function clockOf(value: string): string {
  const match = value.match(/(\d{1,2}):(\d{2})/)
  if (!match) return ''
  return `${match[1].padStart(2, '0')}:${match[2]}`
}

function meetingClock(meeting: MeetingEvent): string {
  const start = parseMeetingTime(meeting.start)
  if (!start) return ''
  return `${String(start.getHours()).padStart(2, '0')}:${String(start.getMinutes()).padStart(2, '0')}`
}

function sameTopic(meeting: MeetingEvent, row: OnecProtocolRow): boolean {
  const subject = normTopic(meeting.subject || '')
  const topic = normTopic(String(row.meeting_topic || ''))
  if (subject.length < 12 || topic.length < 12) return false
  return subject === topic || subject.includes(topic) || topic.includes(subject)
}

/** Outlook meeting ↔ Document_ТД_Протокол by outlook marker (id + day) or legacy id + same day as protocol. */
export function protocolMatchesMeeting(meeting: MeetingEvent, row: OnecProtocolRow): boolean {
  const id = (meeting.id || '').trim()
  const comment = String(row.comment || '')
  if (!id || !comment.includes('outlook:')) return false
  const marker = meetingOutlookMarker(meeting)
  if (marker && comment.includes(marker)) return true
  const legacy = `outlook:${id}`
  if (!comment.includes(legacy)) return false
  const meetingDay = parseMeetingTime(meeting.start)
  const protocolDay = protocolMeetingDay(row)
  if (!protocolDay || !meetingDay) return false
  return isoDay(meetingDay) === protocolDay
}

/**
 * A launch without EntryID stamps the protocol as outlook:meeting-N. That N changes
 * on the next calendar read, so the marker no longer hits the same occurrence.
 * Day, start time and topic still identify it.
 */
export function protocolMatchesMeetingContent(meeting: MeetingEvent, row: OnecProtocolRow): boolean {
  const comment = String(row.comment || '')
  const realIds = outlookMarkerIds(comment).filter((id) => !POSITIONAL_MEETING_ID.test(id))
  const mine = (meeting.id || '').trim()
  if (realIds.length && !realIds.includes(mine)) return false
  const meetingDay = parseMeetingTime(meeting.start)
  const protocolDay = protocolMeetingDay(row)
  if (!meetingDay || !protocolDay || isoDay(meetingDay) !== protocolDay) return false
  if (!sameTopic(meeting, row)) return false
  const meetingTime = meetingClock(meeting)
  const protocolTime = clockOf(String(row.time_start || ''))
  if (meetingTime && protocolTime && meetingTime !== protocolTime) return false
  return true
}

function storedMarkForMeeting(
  meeting: MeetingEvent,
  stored: Record<string, ProtocolMark>
): ProtocolMark | undefined {
  const key = meetingInstanceKey(meeting)
  return stored[key] || stored[meetingProtocolKey(meeting)] || stored[(meeting.id || '').trim()]
}

function markFitsMeeting(
  meeting: MeetingEvent,
  mark: ProtocolMark | undefined,
  protocols: OnecProtocolRow[]
): boolean {
  if (!mark?.refKey) return Boolean(mark?.number)
  if (mark.manual) return true
  const row = protocols.find((item) => String(item.ref_key || '').trim() === mark.refKey)
  if (!row) return true
  if (protocolMatchesMeeting(meeting, row) || protocolMatchesMeetingContent(meeting, row)) return true
  const comment = String(row.comment || '')
  if (!comment.includes('outlook:')) return false
  return false
}

export function marksForMeetings(
  meetings: MeetingEvent[],
  protocols: OnecProtocolRow[],
  stored: Record<string, ProtocolMark>
): Map<string, ProtocolMark> {
  const marks = new Map<string, ProtocolMark>()
  const usedRefs = new Set<string>()
  for (const meeting of meetings) {
    const instanceKey = meetingInstanceKey(meeting)
    const local = storedMarkForMeeting(meeting, stored)
    if (local?.refKey && markFitsMeeting(meeting, local, protocols)) {
      marks.set(instanceKey, local)
      usedRefs.add(local.refKey)
    }
  }
  for (const meeting of meetings) {
    const instanceKey = meetingInstanceKey(meeting)
    if (marks.has(instanceKey)) continue
    const detached = new Set(storedMarkForMeeting(meeting, stored)?.detached || [])
    const hit = protocols.find((row) => {
      const ref = String(row.ref_key || '').trim()
      return Boolean(ref) && !usedRefs.has(ref) && !detached.has(ref) && protocolMatchesMeeting(meeting, row)
    })
    const contentHits = protocols.filter((row) => {
      const ref = String(row.ref_key || '').trim()
      return Boolean(ref) && !usedRefs.has(ref) && !detached.has(ref) && protocolMatchesMeetingContent(meeting, row)
    })
    const timed = contentHits.filter((row) => {
      const meetingTime = meetingClock(meeting)
      const protocolTime = clockOf(String(row.time_start || ''))
      return Boolean(meetingTime) && meetingTime === protocolTime
    })
    const content = timed.length === 1 ? timed[0] : contentHits.length === 1 ? contentHits[0] : undefined
    if (!hit && !content) {
      const local = storedMarkForMeeting(meeting, stored)
      if (local?.number && !local.refKey && markFitsMeeting(meeting, local, protocols)) {
        marks.set(instanceKey, local)
      }
      continue
    }
    const chosen = hit || content
    const refKey = String(chosen?.ref_key || '').trim()
    if (!refKey) continue
    usedRefs.add(refKey)
    const local = storedMarkForMeeting(meeting, stored)
    marks.set(instanceKey, {
      number: String(chosen?.number || '').trim() || local?.number || '',
      refKey
    })
  }
  return marks
}

export function useProtocolMarks(
  userId: string,
  meetings: MeetingEvent[],
  view: CalendarView,
  anchor: Date
): Map<string, ProtocolMark> {
  const range = calendarQueryRange(view, anchor)
  const [protocols, setProtocols] = useState<OnecProtocolRow[]>([])
  const [stored, setStored] = useState<Record<string, ProtocolMark>>(() => readStored(userId))
  const [tick, setTick] = useState(0)

  useEffect(() => {
    setStored(readStored(userId))
  }, [userId, tick])

  useEffect(() => {
    const refresh = (): void => setTick((value) => value + 1)
    window.addEventListener(PROTOCOL_CREATED_EVENT, refresh)
    return () => window.removeEventListener(PROTOCOL_CREATED_EVENT, refresh)
  }, [])

  useEffect(() => {
    let cancelled = false
    void api
      .invokeServerTool(
        'onec.meeting_protocols',
        {
          meeting_kind: 'any',
          date_from: range.from,
          date_to: range.to,
          review_only: false,
          include_closed: true,
          max_results: 200
        },
        60_000
      )
      .then((res) => {
        if (cancelled || !res.ok || !res.result || typeof res.result !== 'object') return
        const rows = (res.result as { protocols?: OnecProtocolRow[] }).protocols
        setProtocols(Array.isArray(rows) ? rows : [])
      })
    return () => {
      cancelled = true
    }
  }, [range.from, range.to, tick])

  return useMemo(
    () => marksForMeetings(meetings, protocols, stored),
    [meetings, protocols, stored]
  )
}
