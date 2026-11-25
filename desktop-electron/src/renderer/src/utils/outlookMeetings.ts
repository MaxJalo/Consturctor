import { useEffect, useState } from 'react'
import { addDays, mondayOf, type CalendarView } from './calendar'
import {
  calendarStatusFor,
  publishCalendarStatus,
  readTrackedCalendars,
  samePersonFio,
  type CalendarReadStatus
} from './trackedCalendars'

export function isOutlookFolderOwner(value: string | undefined): boolean {
  const text = String(value || '').trim().toLowerCase()
  return !text || text === 'календарь' || text === 'calendar' || text === 'календари' || text === 'calendars'
}

export function meetingFormatHint(location: string): string {
  const loc = (location || '').trim()
  if (!loc) return 'Формат не указан'
  const lower = loc.toLowerCase()
  if (
    lower.includes('teams') ||
    lower.includes('zoom') ||
    lower.includes('meet') ||
    lower.includes('онлайн') ||
    lower.includes('http')
  ) {
    return 'Онлайн'
  }
  return 'Очно / переговорная'
}

export function formatMeetingStamp(value: string): string {
  const parsed = parseMeetingTime(value)
  if (!parsed) return (value || '').trim() || '—'
  return parsed.toLocaleString('ru-RU', {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit'
  })
}

/** A meeting read from the user's Outlook calendar (normalized for the UI). */
export interface MeetingEvent {
  id: string
  subject: string
  start: string
  end: string
  location: string
  organizer: string
  attendees: string
  owner: string
  ownCalendar?: boolean
  /** Importance из Outlook: 0 — низкая, 1 — обычная, 2 — высокая. */
  importance?: number
  /** Outlook AllDayEvent: напоминание на весь день, не слот в сетке часов. */
  allDay?: boolean
}

interface OutlookMeetingRaw {
  entry_id?: string
  subject?: string
  start?: string
  end?: string
  location?: string
  calendar_owner?: string
  own_calendar?: boolean
  organizer?: string
  required_attendees?: string
  optional_attendees?: string
  importance?: number
  all_day?: boolean
}

const CACHE_KEY = 'orchOutlookMeetings:v10'
const REQUEST_TIMEOUT_MS = 180_000

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

function dayKey(day: Date): string {
  return `${day.getFullYear()}-${pad2(day.getMonth() + 1)}-${pad2(day.getDate())}`
}

/**
 * Parse an Outlook COM datetime string into a local Date.
 *
 * COM / pywintypes often stringify a *local* ReceivedTime as
 * "2026-09-03 14:00:00+00:00". `new Date` then treats +00:00 as UTC and the
 * tile shows a shifted clock. Read the wall-clock and ignore that fake offset.
 */
export function parseMeetingTime(raw: string): Date | null {
  const value = (raw || '').trim()
  if (!value) return null
  const com = value.match(
    /^(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(?:Z|[+-]00:00)?$/
  )
  if (com) {
    const stamp = new Date(
      Number(com[1]),
      Number(com[2]) - 1,
      Number(com[3]),
      Number(com[4]),
      Number(com[5]),
      Number(com[6] || 0)
    )
    if (!Number.isNaN(stamp.getTime())) return stamp
  }
  const direct = new Date(value)
  if (!Number.isNaN(direct.getTime())) return direct
  const iso = value.replace(' ', 'T')
  const parsed = new Date(iso)
  if (!Number.isNaN(parsed.getTime())) return parsed
  const ru = value.match(
    /^(\d{1,2})\.(\d{1,2})\.(\d{4})(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?)?/
  )
  if (ru) {
    const stamp = new Date(
      Number(ru[3]),
      Number(ru[2]) - 1,
      Number(ru[1]),
      Number(ru[4] || 0),
      Number(ru[5] || 0),
      Number(ru[6] || 0)
    )
    if (!Number.isNaN(stamp.getTime())) return stamp
  }
  return null
}

/** Keep meetings that belong to the logged-in system user (ФИО из 1С). */
export function meetingInvolvesPerson(meeting: MeetingEvent, person: string): boolean {
  if (meeting.ownCalendar || isOutlookFolderOwner(meeting.owner)) return true
  const name = (person || '').trim()
  if (!name) return true
  const hay = [meeting.organizer, meeting.attendees, meeting.subject, meeting.owner]
    .join(' ')
    .toLocaleLowerCase('ru')
  const parts = name.replace(/\./g, ' ').split(/\s+/).filter(Boolean)
  const last = (parts[0] || '').toLocaleLowerCase('ru')
  if (last.length >= 4 && !hay.includes(last)) return false
  if (parts.length > 1) {
    const first = parts[1].toLocaleLowerCase('ru')
    if (hay.includes(first)) return true
    if (last && hay.includes(`${last} ${first[0]}`)) return true
    if (first.length >= 4 && hay.includes(first.slice(0, 4))) return true
    return hay.includes(last)
  }
  return last ? hay.includes(last) : false
}

function meetingDayKey(meeting: MeetingEvent): string {
  const parsed = parseMeetingTime(meeting.start)
  if (parsed) return dayKey(parsed)
  const raw = (meeting.start || '').trim()
  return raw.length >= 10 ? raw.slice(0, 10) : raw
}

/** One calendar occurrence (Outlook id + local day). Recurring series share id but not this key. */
export function meetingInstanceKey(meeting: MeetingEvent): string {
  const id = (meeting.id || '').trim()
  const day = meetingDayKey(meeting)
  if (id && day) return `${id}|${day}`
  if (id) return id
  return `${day}|${(meeting.subject || '').trim()}`
}

/** Marker in comment протокола 1С: outlook:<EntryID>|YYYY-MM-DD */
export function meetingOutlookMarker(meeting: MeetingEvent): string {
  const id = (meeting.id || '').trim()
  if (!id) return ''
  const day = meetingDayKey(meeting)
  return day ? `outlook:${id}|${day}` : `outlook:${id}`
}

function meetingDedupeKey(meeting: MeetingEvent): string {
  const id = (meeting.id || '').trim()
  const start = (meeting.start || '').trim()
  if (id) return `${id}\0${start}`
  return `${start}\0${(meeting.subject || '').trim()}`
}

/** Outlook помечает отмену префиксом в теме: «Canceled:», «Cancelled:», «Отменено:», «Отмена:». */
export function isCanceledMeeting(meeting: Pick<MeetingEvent, 'subject'>): boolean {
  return /canceled|cancelled|отмен[её]н|отмена/i.test(meeting.subject || '')
}

function meetingOwnerRank(meeting: MeetingEvent): number {
  const owner = (meeting.owner || '').trim()
  if (owner && !isOutlookFolderOwner(owner)) return 2
  if (owner) return 1
  return 0
}

/** Outlook COM may return the same appointment twice (shared calendars / merged folders). */
export function dedupeMeetingEvents(meetings: MeetingEvent[]): MeetingEvent[] {
  const byKey = new Map<string, MeetingEvent>()
  for (const meeting of meetings) {
    if (isCanceledMeeting(meeting)) continue
    const key = meetingDedupeKey(meeting)
    const prev = byKey.get(key)
    if (!prev || meetingOwnerRank(meeting) > meetingOwnerRank(prev)) byKey.set(key, meeting)
  }
  return [...byKey.values()]
}

/** Stable when Outlook did not return EntryID. A list index changes on the next read. */
function fallbackMeetingId(raw: OutlookMeetingRaw): string {
  const start = (raw.start || '').trim()
  const subject = (raw.subject || '').trim()
  const owner = (raw.calendar_owner || '').trim()
  return `cal:${start}|${subject}|${owner}`
}

function normalizeMeeting(raw: OutlookMeetingRaw, index: number): MeetingEvent {
  const attendees = [raw.required_attendees, raw.optional_attendees]
    .map((item) => (item || '').trim())
    .filter(Boolean)
    .join('; ')
  return {
    id: (raw.entry_id || '').trim() || fallbackMeetingId(raw) || `meeting-${index}`,
    subject: (raw.subject || '').trim() || 'Совещание',
    start: (raw.start || '').trim(),
    end: (raw.end || '').trim(),
    location: (raw.location || '').trim(),
    organizer: (raw.organizer || '').trim(),
    attendees,
    owner: (raw.calendar_owner || '').trim(),
    ownCalendar: Boolean(raw.own_calendar) || isOutlookFolderOwner(raw.calendar_owner),
    importance: Number.isFinite(Number(raw.importance)) ? Number(raw.importance) : 1,
    allDay: Boolean(raw.all_day)
  }
}

/**
 * Встреча на весь день: флаг Outlook или полночь–полночь длительностью от 20 часов.
 * Такие записи — напоминания, их не ставят в сетку часов.
 */
export function isAllDayMeeting(meeting: MeetingEvent): boolean {
  if (meeting.allDay) return true
  const start = parseMeetingTime(meeting.start)
  const end = parseMeetingTime(meeting.end)
  if (!start || !end) return false
  if (start.getHours() !== 0 || start.getMinutes() !== 0) return false
  return end.getTime() - start.getTime() >= 20 * 60 * 60 * 1000
}

/** День попадает в интервал встречи на весь день. Конец Outlook — полночь следующего дня, не включая его. */
export function allDayCovers(meeting: MeetingEvent, day: Date): boolean {
  const start = parseMeetingTime(meeting.start)
  if (!start) return false
  const end = parseMeetingTime(meeting.end)
  const dayStart = new Date(day.getFullYear(), day.getMonth(), day.getDate())
  const next = new Date(dayStart)
  next.setDate(next.getDate() + 1)
  const from = start.getTime()
  const to = end ? end.getTime() : from + 24 * 60 * 60 * 1000
  return from < next.getTime() && to > dayStart.getTime()
}

/** The date window (local) that a given calendar view/anchor needs to render. */
export function meetingWindow(view: CalendarView, anchor: Date): { from: Date; to: Date } {
  if (view === 'day') {
    const from = new Date(anchor.getFullYear(), anchor.getMonth(), anchor.getDate())
    return { from, to: addDays(from, 1) }
  }
  if (view === 'month') {
    const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1)
    const from = mondayOf(first)
    return { from, to: addDays(from, 42) }
  }
  const from = mondayOf(anchor)
  return { from, to: addDays(from, 7) }
}

interface MeetingCache {
  day: string
  from: string
  to: string
  owner: string
  meetings: MeetingEvent[]
  fetchedAt?: number
}

/** Как часто перечитывать Outlook, пока программа открыта. */
export const OUTLOOK_SYNC_MS = 2 * 60_000

/**
 * Outlook COM — один поток. Пока предыдущее чтение не закончилось, следующее
 * ждёт здесь, а не в таймере «не ответил вовремя»: таймер запускается только
 * когда очередь дошла до самого вызова.
 */
let outlookTail: Promise<unknown> = Promise.resolve()

export function enqueueOutlookRead<T>(job: () => Promise<T>): Promise<T> {
  const run = outlookTail.then(job, job)
  outlookTail = run.then(
    () => undefined,
    () => undefined
  )
  return run
}

export function useOutlookSyncTick(): number {
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const bump = (): void => setTick((value) => value + 1)
    const timer = window.setInterval(bump, OUTLOOK_SYNC_MS)
    window.addEventListener('focus', bump)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', bump)
    }
  }, [])
  return tick
}

function readCache(): MeetingCache | null {
  try {
    const raw = window.localStorage.getItem(CACHE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as MeetingCache
    if (!parsed || !Array.isArray(parsed.meetings)) return null
    return parsed
  } catch {
    return null
  }
}

function writeCache(cache: MeetingCache): void {
  try {
    window.localStorage.setItem(CACHE_KEY, JSON.stringify(cache))
  } catch {
    /* ignore quota / serialization issues */
  }
}

/** Users whose meetings come from someone else's shared Outlook calendar instead of their own. */
const SHARED_MEETING_OWNER = 'Амураль Игорь Борисович'

function foldMeetingFio(value: string): string {
  return value.toLocaleLowerCase('ru').replace(/ё/g, 'е')
}

function isMarinaTishchenko(fio: string): boolean {
  const name = foldMeetingFio(fio)
  return name.includes('тищенко') && name.includes('марина') && name.includes('николаевна')
}

export function sharedMeetingCalendarFor(fio: string | undefined): string {
  const folded = foldMeetingFio(String(fio || '').trim())
  if (!folded) return ''
  const surname = folded.split(/\s+/)[0] || ''
  if (surname === 'ильченко' || isMarinaTishchenko(folded)) return SHARED_MEETING_OWNER
  return ''
}

type CalendarRequestResult = {
  ok: boolean
  meetings: MeetingEvent[]
  error?: string
  calendars?: CalendarReadStatus[]
}

/** Low-level: ask the local Outlook (via the agent sidecar) for meetings. */
function requestOutlookMeetings(range: {
  dateFrom: string
  dateTo: string
  people?: string[]
  forUser?: string
  allVisible?: boolean
  calendarOwners?: string[]
  includeOwn?: boolean
}): Promise<CalendarRequestResult> {
  return new Promise((resolve) => {
    const requestId = `cal-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
    let settled = false
    const finish = (result: CalendarRequestResult): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      unsubscribe()
      resolve(result)
    }
    const timer = setTimeout(
      () => finish({ ok: false, meetings: [], error: 'Outlook не ответил вовремя' }),
      REQUEST_TIMEOUT_MS
    )
    const unsubscribe = window.agent.onEvent((payload) => {
      if (String(payload.type || '') !== 'calendar_result') return
      if (String(payload.requestId || '') !== requestId) return
      if (payload.ok) {
        const raw = Array.isArray(payload.events) ? (payload.events as OutlookMeetingRaw[]) : []
        const meetings = dedupeMeetingEvents(
          raw
            .map((item, index) => normalizeMeeting(item, index))
            .filter((item) => meetingInvolvesPerson(item, range.forUser || ''))
        )
        const calendars = (Array.isArray(payload.calendars) ? payload.calendars : []).map((item) => {
          const row = (item || {}) as { person?: unknown; count?: unknown; hint?: unknown }
          return {
            person: String(row.person || ''),
            count: Number(row.count) || 0,
            hint: row.hint ? String(row.hint) : undefined
          }
        })
        finish({ ok: true, meetings, calendars })
      } else {
        finish({
          ok: false,
          meetings: [],
          error: String(payload.error || 'Не удалось прочитать календарь Outlook')
        })
      }
    })
    void window.agent.readCalendar({
      requestId,
      dateFrom: range.dateFrom,
      dateTo: range.dateTo,
      people: range.people,
      forUser: range.forUser,
      allVisible: range.allVisible,
      calendarOwners: range.calendarOwners,
      includeOwn: range.includeOwn
    })
  })
}

/**
 * Return the user's meetings for the window a view needs, hitting Outlook at most
 * once per day (the "first launch of the day" fetch) unless `force` is set or the
 * cached window does not cover what is requested. Subsequent same-day reads for a
 * covered window are served from localStorage without touching Outlook COM.
 */
export function countMeetingsOnDay(meetings: MeetingEvent[], anchor = new Date()): number {
  const y = anchor.getFullYear()
  const m = anchor.getMonth()
  const d = anchor.getDate()
  return meetings.filter((item) => {
    if (isCanceledMeeting(item)) return false
    if (isAllDayMeeting(item)) return allDayCovers(item, anchor)
    const start = parseMeetingTime(item.start)
    if (!start) return false
    return start.getFullYear() === y && start.getMonth() === m && start.getDate() === d
  }).length
}

function calendarScope(owner: string): { baseCalendar: string; calendarOwners: string[]; askOwners: boolean } {
  const baseCalendar = sharedMeetingCalendarFor(owner)
  const tracked = readTrackedCalendars(owner).filter(
    (person) => !baseCalendar || !samePersonFio(person, baseCalendar)
  )
  const calendarOwners = [baseCalendar || owner, ...tracked].filter(
    (person, index, all) =>
      Boolean(person) && all.findIndex((item) => samePersonFio(item, person)) === index
  )
  return { baseCalendar, calendarOwners, askOwners: Boolean(baseCalendar || tracked.length) }
}

function subjectKey(subject: string): string {
  return (subject || '').toLowerCase().replace(/^(re|fw|fwd|rv|ответ|пересл)\s*:\s*/i, '').replace(/\s+/g, ' ').trim()
}

/**
 * Start of the next meeting of the same series (same subject) after `meeting`, up to 45 days
 * ahead; '' when Outlook has none or does not answer. Bypasses the day cache: it holds only
 * the window the calendar grid shows.
 */
export async function findNextMeetingOccurrence(meeting: MeetingEvent, owner: string): Promise<string> {
  const start = parseMeetingTime(meeting.start)
  const key = subjectKey(meeting.subject)
  if (!start || !key) return ''
  const from = addDays(new Date(start.getFullYear(), start.getMonth(), start.getDate()), 1)
  const { calendarOwners, askOwners } = calendarScope((owner || '').trim())
  const result = await enqueueOutlookRead(() =>
    requestOutlookMeetings({
      dateFrom: dayKey(from),
      dateTo: dayKey(addDays(from, 45)),
      ...(askOwners ? { calendarOwners } : {})
    })
  )
  if (!result.ok) return ''
  const next = result.meetings
    .filter((item) => subjectKey(item.subject) === key)
    .map((item) => ({ item, at: parseMeetingTime(item.start) }))
    .filter((row): row is { item: MeetingEvent; at: Date } => Boolean(row.at) && row.at!.getTime() >= from.getTime())
    .sort((a, b) => a.at.getTime() - b.at.getTime())[0]
  return next ? next.item.start : ''
}

export async function ensureOutlookMeetings(
  view: CalendarView,
  anchor: Date,
  options: { force?: boolean; owner?: string; allVisible?: boolean; includeOwn?: boolean } = {}
): Promise<{ ok: boolean; meetings: MeetingEvent[]; error?: string; cached: boolean }> {
  const win = meetingWindow(view, anchor)
  const fromKey = dayKey(win.from)
  const toKey = dayKey(addDays(win.to, -1))
  const today = dayKey(new Date())
  const owner = (options.owner || '').trim()
  const { baseCalendar, calendarOwners, askOwners } = calendarScope(owner)
  const includeOwn = Boolean(options.includeOwn)
  const cacheOwner = askOwners
    ? `${owner}@${calendarOwners.join('|')}${includeOwn ? '|own' : ''}`
    : owner
  const queuedAt = Date.now()

  return enqueueOutlookRead(async () => {
    const cache = readCache()
    const covers =
      !!cache &&
      cache.day === today &&
      cache.owner === cacheOwner &&
      cache.from <= fromKey &&
      cache.to >= toKey
    const age = cache?.fetchedAt != null ? Date.now() - cache.fetchedAt : Number.POSITIVE_INFINITY
    // Соседний экран уже дочитал этот период, пока запрос стоял в очереди.
    const writtenWhileWaiting = cache?.fetchedAt != null && cache.fetchedAt >= queuedAt - 1000
    if (covers && cache && (writtenWhileWaiting || (!options.force && age < OUTLOOK_SYNC_MS))) {
      return {
        ok: true,
        meetings: dedupeMeetingEvents(
          askOwners
            ? cache.meetings
            : cache.meetings.filter((item) => meetingInvolvesPerson(item, owner))
        ),
        error: '',
        cached: true
      }
    }

    const result = await requestOutlookMeetings(
      askOwners
        ? { dateFrom: fromKey, dateTo: toKey, calendarOwners, includeOwn }
        : {
            dateFrom: fromKey,
            dateTo: toKey,
            forUser: options.allVisible ? owner : undefined,
            allVisible: Boolean(options.allVisible)
          }
    )
    if (!result.ok) return { ...result, cached: false }
    publishCalendarStatus(result.calendars || [])
    const baseStatus = baseCalendar ? calendarStatusFor(baseCalendar, result.calendars || []) : undefined
    if (baseStatus?.hint && !result.meetings.length) {
      return { ok: false, meetings: [], error: `Календарь «${baseCalendar}»: ${baseStatus.hint}`, cached: false }
    }
    writeCache({
      day: today,
      from: fromKey,
      to: toKey,
      owner: cacheOwner,
      meetings: result.meetings,
      fetchedAt: Date.now()
    })
    return { ...result, cached: false }
  })
}
