import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { FileText, Plus, Printer, Trash2, X } from 'lucide-react'
import {
  addDays,
  DAYS_SHORT,
  formatPeriod,
  isoWeekday,
  mondayOf,
  sameDay,
  type CalendarView
} from '../../utils/calendar'
import {
  allDayCovers,
  isAllDayMeeting,
  isOutlookFolderOwner,
  meetingInstanceKey,
  parseMeetingTime,
  type MeetingEvent
} from '../../utils/outlookMeetings'
import {
  PRINT_DAY_END,
  PRINT_DAY_START,
  PRINT_SNAP,
  meetingPrintPalette,
  PrintSchedule,
  printStamp,
  type PrintSheet,
  type PrintTool
} from './MeetingPrintSchedule'
import {
  conflictSegments,
  isTopSpan,
  meetingSpan,
  minutesLabel,
  spanConflictParts,
  type ConflictSegment,
  type MeetingSpan
} from '../../utils/meetingOverlap'
import { calendarPalette, type CalendarPalette } from '../../workplace/meetingCalendars'
import './meetingsCalendar.css'

/** Высота часа, пока сетка ещё не измерена. */
const HOUR_H = 52
/** Ниже этой высоты час не сжимаем: остаётся прокрутка. */
const MIN_HOUR_H = 28
/** Ниже заголовок и время под ним уже не поместятся. */
const MIN_BLOCK_H = 46
/** Шаг строки заголовка, тот же что в CSS. */
const TITLE_LINE_H = 16
/** Рамки и отступы блока; время идёт сразу под заголовком. */
const BLOCK_CHROME_H = 10
const TIME_ROW_H = 16
/** Ниже времени уже не видно, остаётся только заголовок. */
const TIME_MIN_BLOCK_H = 42

/**
 * Сколько строк заголовка реально влезает в блок такой высоты. Без этого счёта
 * последняя строка обрезается пополам и наезжает на время.
 */
function titleLines(height: number, withTime: boolean): number {
  const free = height - BLOCK_CHROME_H - (withTime ? TIME_ROW_H : 0)
  return Math.max(1, Math.floor(free / TITLE_LINE_H))
}
const DEFAULT_FROM_HOUR = 7
/** Последняя подпись оси. Окно заканчивается в этот час, не продолжается дальше. */
const DEFAULT_TO_HOUR = 20

/** Строка режима дня — один календарь, как в «Расписании» Outlook. */
export type DayRowSpec = { key: string; label: string; palette?: CalendarPalette }

/**
 * Раскладываем совещания по дорожкам: каждое встаёт в первую дорожку, где ни с кем
 * не пересекается. Так внутри одного календаря блоки не залезают друг на друга.
 */
function packSubLanes(blocks: LaneBlock[]): LaneBlock[][] {
  const lanes: LaneBlock[][] = [[]]
  for (const block of [...blocks].sort((left, right) => left.span.from - right.span.from)) {
    const free = lanes.findIndex((lane) =>
      lane.every((item) => item.span.to <= block.span.from || block.span.to <= item.span.from)
    )
    if (free < 0) lanes.push([block])
    else lanes[free].push(block)
  }
  return lanes
}

interface MeetingsCalendarProps {
  view: CalendarView
  anchor: Date
  meetings: MeetingEvent[]
  loading: boolean
  error: string
  ownerName?: string
  onView: (view: CalendarView) => void
  onShift: (step: number) => void
  onToday: () => void
  onRefresh: () => void
  selectedId?: string
  /** anchor — рамка блока на экране: от неё внешняя карточка считает своё место. */
  onSelectMeeting?: (meeting: MeetingEvent, anchor: DOMRect) => void
  showDetailsModal?: boolean
  /** meeting.id → протокол 1С, если для совещания он уже создан. */
  protocolMarks?: ReadonlyMap<string, { number: string }>
  /** Периодом и масштабом управляет внешняя панель. */
  hideHeader?: boolean
  /** Цвет блока встречи по владельцу календаря — тот же, что в легенде. */
  eventPalette?: (meeting: MeetingEvent) => CalendarPalette
  /** Приоритет календаря: меньше — это совещание видно поверх пересечения. */
  priorityOf?: (meeting: MeetingEvent) => number
  /** Режим дня: по строке на календарь. Порядок — тот же, что в левой панели. */
  dayRows?: DayRowSpec[]
  /** К какой строке относится совещание; вернуть ключ из dayRows. */
  rowKeyOf?: (meeting: MeetingEvent) => string
}

type LaneBlock = {
  span: MeetingSpan
  /** Куски блока, накрытые другими совещаниями. */
  parts: ConflictSegment[]
  /** Этот блок остаётся видимым в пересечении. */
  top: boolean
}

type DayLane = {
  day: Date
  blocks: LaneBlock[]
  /** Напоминания Outlook «на весь день» — отдельная строка над сеткой часов. */
  allDay: MeetingEvent[]
}

type ConflictPick = { day: Date; segment: ConflictSegment }

/**
 * Рамка самого блока совещания на сетке. Список пересечений внизу страницы
 * карточки не открывает: она должна вылететь из совещания на его времени.
 */
function meetingBlockAnchor(meeting: MeetingEvent, fallback: DOMRect): DOMRect {
  const node = document.querySelector<HTMLElement>(
    `[data-meeting-key="${CSS.escape(meetingInstanceKey(meeting))}"]`
  )
  if (!node) return fallback
  const box = node.getBoundingClientRect()
  const frame = node.closest('.mcal-scroll')?.getBoundingClientRect()
  const offscreen =
    frame &&
    (box.bottom < frame.top + 4 ||
      box.top > frame.bottom - 4 ||
      box.right < frame.left + 4 ||
      box.left > frame.right - 4)
  if (offscreen) node.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
  return node.getBoundingClientRect()
}

function timeLabel(date: Date | null): string {
  if (!date) return ''
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

function meetingRange(meeting: MeetingEvent): string {
  const start = parseMeetingTime(meeting.start)
  const end = parseMeetingTime(meeting.end)
  if (!start) return ''
  return end ? `${timeLabel(start)}–${timeLabel(end)}` : timeLabel(start)
}

function buildLanes(
  days: Date[],
  meetings: MeetingEvent[],
  priorityOf?: (meeting: MeetingEvent) => number,
  groupOf?: (meeting: MeetingEvent) => string
): DayLane[] {
  return days.map((day) => {
    const allDay = meetings
      .filter((meeting) => isAllDayMeeting(meeting) && allDayCovers(meeting, day))
      .sort((left, right) => left.subject.localeCompare(right.subject, 'ru'))
    const spans: MeetingSpan[] = []
    for (const meeting of meetings) {
      if (isAllDayMeeting(meeting)) continue
      const start = parseMeetingTime(meeting.start)
      if (!start || !sameDay(start, day)) continue
      const span = meetingSpan(meeting, priorityOf?.(meeting) ?? 0)
      if (span) spans.push(span)
    }
    spans.sort((left, right) => left.from - right.from || left.priority - right.priority)

    // Пересечения ищем внутри группы. Без groupOf группа одна — все совещания дня
    // делят колонку, поэтому конфликтом считается любое наложение.
    const groups = new Map<string, MeetingSpan[]>()
    for (const span of spans) {
      const key = groupOf ? groupOf(span.meeting) : ''
      groups.set(key, [...(groups.get(key) || []), span])
    }
    const marks = new Map<string, Omit<LaneBlock, 'span'>>()
    for (const group of groups.values()) {
      const segments = conflictSegments(group)
      for (const span of group) {
        marks.set(meetingInstanceKey(span.meeting), {
          parts: spanConflictParts(span, segments),
          top: isTopSpan(span, group)
        })
      }
    }

    return {
      day,
      allDay,
      blocks: spans.map((span) => ({
        span,
        ...(marks.get(meetingInstanceKey(span.meeting)) || { parts: [], top: true })
      }))
    }
  })
}

/** Окно сетки 07:00–20:00. Подписи часов включительно, нижняя граница — 20:00. */
function hourWindow(_lanes: DayLane[]): { from: number; to: number } {
  return { from: DEFAULT_FROM_HOUR, to: DEFAULT_TO_HOUR }
}

function hourLabels(bounds: { from: number; to: number }): number[] {
  const count = bounds.to - bounds.from + 1
  return Array.from({ length: Math.max(0, count) }, (_, index) => bounds.from + index)
}

/** Часть совещания внутри окна. Вне 07:00–20:00 блок не рисуется. */
function clipSpan(
  span: MeetingSpan,
  bounds: { from: number; to: number }
): { from: number; to: number } | null {
  const from = Math.max(span.from, bounds.from * 60)
  const to = Math.min(span.to, bounds.to * 60)
  if (to <= from) return null
  return { from, to }
}

/**
 * Высота часа от видимой области сетки, чтобы 07:00–20:00 помещались без прокрутки.
 * `slots` — число часовых промежутков (20 − 7 = 13), не число подписей.
 */
function useFitHourHeight(slots: number): {
  scrollRef: React.RefObject<HTMLDivElement | null>
  headRef: React.RefObject<HTMLDivElement | null>
  hourH: number
} {
  const scrollRef = useRef<HTMLDivElement>(null)
  const headRef = useRef<HTMLDivElement>(null)
  const [hourH, setHourH] = useState(HOUR_H)

  useLayoutEffect(() => {
    const scroll = scrollRef.current
    if (!scroll || slots <= 0) return
    const measure = (): void => {
      const head = headRef.current?.offsetHeight ?? 0
      const available = scroll.clientHeight - head
      if (available <= 0) return
      const next = Math.max(MIN_HOUR_H, Math.floor(available / slots))
      setHourH((current) => (current === next ? current : next))
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(scroll)
    if (headRef.current) observer.observe(headRef.current)
    return () => observer.disconnect()
  }, [slots])

  return { scrollRef, headRef, hourH }
}

/** Совещание уже закончилось: цвет человека сохраняем, блок просто приглушаем. */
function isPast(span: MeetingSpan, now: Date): boolean {
  const start = parseMeetingTime(span.meeting.start)
  const day = start || now
  return new Date(day.getFullYear(), day.getMonth(), day.getDate(), 0, span.to).getTime() < now.getTime()
}

export function MeetingsCalendar(props: MeetingsCalendarProps): React.JSX.Element {
  const { view, anchor, meetings, loading, error, ownerName, showDetailsModal = true } = props
  const [details, setDetails] = useState<MeetingEvent | null>(null)
  const [conflict, setConflict] = useState<ConflictPick | null>(null)
  const [printOpen, setPrintOpen] = useState(false)

  const selectMeeting = (meeting: MeetingEvent, anchor: DOMRect): void => {
    props.onSelectMeeting?.(meeting, anchor)
    if (showDetailsModal) setDetails(meeting)
  }

  const days = useMemo(() => {
    if (view === 'day') return [new Date(anchor.getFullYear(), anchor.getMonth(), anchor.getDate())]
    if (view === 'month') return []
    const start = mondayOf(anchor)
    return Array.from({ length: 7 }, (_, index) => addDays(start, index))
  }, [view, anchor])

  const monthDays = useMemo(() => {
    if (view !== 'month') return []
    const start = mondayOf(new Date(anchor.getFullYear(), anchor.getMonth(), 1))
    return Array.from({ length: 42 }, (_, index) => addDays(start, index))
  }, [view, anchor])

  const lanes = useMemo(
    () =>
      buildLanes(
        view === 'month' ? monthDays : days,
        meetings,
        props.priorityOf,
        // В режиме дня у каждого календаря своя строка, и чужое совещание рядом ничего
        // не закрывает. Штриховкой отмечаем только накладки внутри одного календаря.
        view === 'day' ? props.rowKeyOf : undefined
      ),
    [view, monthDays, days, meetings, props.priorityOf, props.rowKeyOf]
  )

  useEffect(() => {
    setConflict(null)
  }, [view, anchor, meetings])

  const total = lanes.reduce((sum, lane) => sum + lane.blocks.length + lane.allDay.length, 0)

  // Печать совпадает с открытым режимом: день, семь дней недели или выбранный месяц.
  const printDays = useMemo(() => {
    const visible =
      view === 'month' ? lanes.filter((lane) => lane.day.getMonth() === anchor.getMonth()) : lanes
    const groups = visible.map((lane) => ({
      day: lane.day,
      items: lane.blocks.map((block) => block.span.meeting),
      allDay: lane.allDay
    }))
    // Месяц — только дни с совещаниями, иначе колонок слишком много.
    // День и неделя оставляют пустые дни: в них можно вставить совещание.
    return view === 'month'
      ? groups.filter((group) => group.items.length > 0 || group.allDay.length > 0)
      : groups
  }, [lanes, view, anchor])

  return (
    <div className="run-calendar meetings-calendar mcal-root">
      {props.hideHeader ? null : (
        <div className="cal-head">
          <div className="cal-heading">
            <div className="cal-title">Календарь совещаний</div>
            <div className="cal-period">{formatPeriod(view, anchor)}</div>
          </div>
          <div className="cal-controls">
            <button className="cal-btn cal-btn-arrow" onClick={() => props.onShift(-1)}>
              &lt;
            </button>
            <button className="cal-btn" onClick={props.onToday}>
              Сегодня
            </button>
            <button className="cal-btn cal-btn-arrow" onClick={() => props.onShift(1)}>
              &gt;
            </button>
            <button
              className={view === 'day' ? 'cal-btn active' : 'cal-btn'}
              onClick={() => props.onView('day')}
            >
              День
            </button>
            <button
              className={view === 'week' ? 'cal-btn active' : 'cal-btn'}
              onClick={() => props.onView('week')}
            >
              Неделя
            </button>
            <button
              className={view === 'month' ? 'cal-btn active' : 'cal-btn'}
              onClick={() => props.onView('month')}
            >
              Месяц
            </button>
            <button className="cal-btn primary" onClick={props.onRefresh} disabled={loading}>
              {loading ? 'Обновление…' : 'Обновить из Outlook'}
            </button>
          </div>
        </div>
      )}

      <div className="cal-legend meetings-note">
        {error ? (
          <span className="meetings-error">{error}</span>
        ) : loading ? (
          <span>Читаем совещания из Outlook…</span>
        ) : (
          <span>
            Совещания {ownerName || 'текущего пользователя'} из Outlook · {total}
            {total ? '' : ' (пусто в этом периоде)'}
          </span>
        )}
        <button type="button" className="mcal-print-btn" onClick={() => setPrintOpen(true)}>
          <Printer size={14} aria-hidden />
          Печать
        </button>
      </div>

      {view === 'day' ? (
        <DayStrip
          lane={lanes[0]}
          rows={props.dayRows}
          rowKeyOf={props.rowKeyOf}
          onSelect={selectMeeting}
          onConflict={setConflict}
          selectedId={props.selectedId}
          protocolMarks={props.protocolMarks}
          eventPalette={props.eventPalette}
        />
      ) : view === 'month' ? (
        <MonthGrid
          anchor={anchor}
          lanes={lanes}
          onSelect={selectMeeting}
          onConflict={setConflict}
          selectedId={props.selectedId}
          protocolMarks={props.protocolMarks}
          eventPalette={props.eventPalette}
        />
      ) : (
        <WeekGrid
          lanes={lanes}
          onSelect={selectMeeting}
          onConflict={setConflict}
          selectedId={props.selectedId}
          protocolMarks={props.protocolMarks}
          eventPalette={props.eventPalette}
        />
      )}

      {conflict ? (
        <ConflictPanel
          pick={conflict}
          onClose={() => setConflict(null)}
          onSelect={selectMeeting}
          eventPalette={props.eventPalette}
          // В режиме дня накладка лежит в своих дорожках — видно оба совещания.
          markTop={view !== 'day'}
        />
      ) : null}

      {showDetailsModal && details ? (
        <MeetingDetails meeting={details} onClose={() => setDetails(null)} />
      ) : null}
      {printOpen ? (
        <MeetingPrintDialog days={printDays} onClose={() => setPrintOpen(false)} />
      ) : null}
    </div>
  )
}

interface GridProps {
  lanes: DayLane[]
  onSelect: (meeting: MeetingEvent, anchor: DOMRect) => void
  onConflict: (pick: ConflictPick) => void
  selectedId?: string
  protocolMarks?: ReadonlyMap<string, { number: string }>
  eventPalette?: (meeting: MeetingEvent) => CalendarPalette
}

function WeekGrid({
  lanes,
  onSelect,
  onConflict,
  selectedId,
  protocolMarks,
  eventPalette
}: GridProps): React.JSX.Element {
  const bounds = hourWindow(lanes)
  const hours = hourLabels(bounds)
  const slots = Math.max(1, bounds.to - bounds.from)
  const { scrollRef, headRef, hourH } = useFitHourHeight(slots)
  const height = slots * hourH
  const now = new Date()
  const perMinute = hourH / 60
  const offset = (minutes: number): number => (minutes - bounds.from * 60) * perMinute
  const nowMinutes = now.getHours() * 60 + now.getMinutes()
  const labelTop = (hour: number): number => {
    const y = offset(hour * 60)
    if (hour <= bounds.from) return Math.max(8, y)
    if (hour >= bounds.to) return Math.max(8, height - 8)
    return y
  }

  const showAllDay = lanes.some((lane) => lane.allDay.length > 0)
  return (
    <div className="cal-scroll mcal-scroll" ref={scrollRef}>
      <div className="mcal-sticky-head" ref={headRef}>
        <div className="mcal-head">
          <div className="mcal-gutter-cell" />
          {lanes.map((lane) => {
            const today = sameDay(lane.day, now)
            const count = lane.blocks.length + lane.allDay.length
            return (
              <div key={lane.day.toISOString()} className={`mcal-head-day${today ? ' is-today' : ''}`}>
                <span className="mcal-head-dow">{DAYS_SHORT[isoWeekday(lane.day)]}</span>
                <span className="mcal-head-date">{lane.day.getDate()}</span>
                {count ? <span className="mcal-head-count">{count}</span> : null}
              </div>
            )
          })}
        </div>
        {showAllDay ? (
          <div className="mcal-allday">
            <div className="mcal-gutter-cell mcal-allday-gutter">Весь день</div>
            {lanes.map((lane) => (
              <div key={lane.day.toISOString()} className="mcal-allday-col">
                <WeekAllDay
                  meetings={lane.allDay}
                  selectedId={selectedId}
                  eventPalette={eventPalette}
                  protocolMarks={protocolMarks}
                  onClick={onSelect}
                />
              </div>
            ))}
          </div>
        ) : null}
      </div>
      <div className="mcal-body" style={{ height }}>
          <div className="mcal-gutter">
            {hours.map((hour) => (
              <span key={hour} className="mcal-hour" style={{ top: labelTop(hour) }}>
                {String(hour).padStart(2, '0')}:00
              </span>
            ))}
          </div>
          {lanes.map((lane) => (
            <div
              key={lane.day.toISOString()}
              className={`mcal-col${sameDay(lane.day, now) ? ' is-today' : ''}`}
            >
              {hours.map((hour) => (
                <div key={hour} className="mcal-line" style={{ top: Math.min(offset(hour * 60), height - 1) }} />
              ))}
              {sameDay(lane.day, now) && nowMinutes >= bounds.from * 60 && nowMinutes <= bounds.to * 60 ? (
                <div className="mcal-now" style={{ top: offset(nowMinutes) }} />
              ) : null}
              {lane.blocks.map((block) => {
                const clipped = clipSpan(block.span, bounds)
                if (!clipped) return null
                const key = meetingInstanceKey(block.span.meeting)
                const top = offset(clipped.from)
                const blockHeight = Math.min(
                  Math.max(MIN_BLOCK_H, (clipped.to - clipped.from) * perMinute),
                  Math.max(18, height - top)
                )
                return (
                  <MeetingBlock
                    key={key}
                    block={block}
                    now={now}
                    style={{ top }}
                    height={blockHeight}
                    selected={selectedId === key}
                    onClick={onSelect}
                    onConflict={(segment) => onConflict({ day: lane.day, segment })}
                    protocolNumber={protocolMarks?.get(key)?.number}
                    palette={eventPalette?.(block.span.meeting)}
                  />
                )
              })}
            </div>
          ))}
      </div>
    </div>
  )
}

function DayStrip({
  lane,
  rows,
  rowKeyOf,
  onSelect,
  onConflict,
  selectedId,
  protocolMarks,
  eventPalette
}: Omit<GridProps, 'lanes'> & {
  lane?: DayLane
  rows?: DayRowSpec[]
  rowKeyOf?: (meeting: MeetingEvent) => string
}): React.JSX.Element {
  const bounds = hourWindow(lane ? [lane] : [])
  const hours = hourLabels(bounds)
  const slots = Math.max(1, bounds.to - bounds.from)
  const { scrollRef, headRef, hourH } = useFitHourHeight(slots)
  if (!lane) return <div className="mcal-empty">Нет данных за день</div>
  const height = slots * hourH
  const now = new Date()
  const isToday = sameDay(lane.day, now)
  const perMinute = hourH / 60
  const offset = (minutes: number): number => (minutes - bounds.from * 60) * perMinute
  const nowMinutes = now.getHours() * 60 + now.getMinutes()
  const labelTop = (hour: number): number => {
    const y = offset(hour * 60)
    if (hour <= bounds.from) return Math.max(8, y)
    if (hour >= bounds.to) return Math.max(8, height - 8)
    return y
  }

  const board = (rows?.length ? rows : [{ key: '', label: 'Календарь', palette: undefined }]).map(
    (row) => {
      const blocks = row.key
        ? lane.blocks.filter((block) => rowKeyOf?.(block.span.meeting) === row.key)
        : lane.blocks
      const allDay = row.key
        ? lane.allDay.filter((meeting) => rowKeyOf?.(meeting) === row.key)
        : lane.allDay
      return { row, subLanes: packSubLanes(blocks), allDay }
    }
  )
  const showAllDay = board.some((column) => column.allDay.length > 0)

  return (
    <div className="cal-scroll mcal-scroll" ref={scrollRef}>
      <div className="mcal-day-v" style={{ ['--mcal-cols' as string]: board.length }}>
        <div className="mcal-day-v-head" ref={headRef}>
          <div className={`mcal-day-v-corner${isToday ? ' is-today' : ''}`}>
            <span className="mcal-head-dow">{DAYS_SHORT[isoWeekday(lane.day)]}</span>
            <span className="mcal-head-date">{lane.day.getDate()}</span>
          </div>
          {board.map(({ row }) => (
            <div key={row.key || 'self'} className="mcal-day-v-name" title={row.key || row.label}>
              <span
                className="mcal-day-dot"
                style={{ background: row.palette?.dot || '#2F6BD8' }}
                aria-hidden
              />
              <span className="mcal-day-label">{row.label}</span>
            </div>
          ))}
          {showAllDay ? (
            <>
              <div className="mcal-allday-gutter">Весь день</div>
              {board.map(({ row, allDay }) => (
                <div key={`allday-${row.key || 'self'}`} className="mcal-day-allday-col">
                  {allDay.map((meeting) => (
                    <AllDayChip
                      key={meetingInstanceKey(meeting)}
                      meeting={meeting}
                      selected={selectedId === meetingInstanceKey(meeting)}
                      palette={eventPalette?.(meeting) || row.palette}
                      protocolNumber={protocolMarks?.get(meetingInstanceKey(meeting))?.number}
                      onClick={onSelect}
                    />
                  ))}
                </div>
              ))}
            </>
          ) : null}
        </div>
        <div className="mcal-day-v-body" style={{ height }}>
          <div className="mcal-gutter">
            {hours.map((hour) => (
              <span key={hour} className="mcal-hour" style={{ top: labelTop(hour) }}>
                {String(hour).padStart(2, '0')}:00
              </span>
            ))}
          </div>
          {board.map(({ row, subLanes }) => {
            const laneCount = Math.max(1, subLanes.length)
            const empty = subLanes.length === 1 && !subLanes[0].length
            return (
              <div key={row.key || 'self'} className={`mcal-day-v-col${isToday ? ' is-today' : ''}`}>
                {hours.map((hour) => (
                  <div key={hour} className="mcal-line" style={{ top: Math.min(offset(hour * 60), height - 1) }} />
                ))}
                {isToday && nowMinutes >= bounds.from * 60 && nowMinutes <= bounds.to * 60 ? (
                  <div className="mcal-now" style={{ top: offset(nowMinutes) }} />
                ) : null}
                {empty ? <span className="mcal-day-free">Свободно</span> : null}
                {subLanes.map((subLane, index) =>
                  subLane.map((block) => {
                    const clipped = clipSpan(block.span, bounds)
                    if (!clipped) return null
                    const key = meetingInstanceKey(block.span.meeting)
                    const share = 100 / laneCount
                    const top = offset(clipped.from)
                    return (
                      <MeetingBlock
                        key={key}
                        block={block}
                        now={now}
                        style={{
                          top,
                          left: `calc(${index * share}% + 2px)`,
                          width: `calc(${share}% - 6px)`,
                          right: 'auto'
                        }}
                        height={Math.min(
                          Math.max(MIN_BLOCK_H, (clipped.to - clipped.from) * perMinute),
                          Math.max(18, height - top)
                        )}
                        selected={selectedId === key}
                        onClick={onSelect}
                        onConflict={(segment) => onConflict({ day: lane.day, segment })}
                        protocolNumber={protocolMarks?.get(key)?.number}
                        palette={eventPalette?.(block.span.meeting)}
                      />
                    )
                  })
                )}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}

/** «3 совещания»: слово согласуем с числом. */
function meetingsCountLabel(count: number): string {
  const mod10 = count % 10
  const mod100 = count % 100
  const word =
    mod10 === 1 && mod100 !== 11
      ? 'совещание'
      : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)
        ? 'совещания'
        : 'совещаний'
  return `${count} ${word}`
}

function MonthGrid({
  anchor,
  lanes,
  eventPalette
}: GridProps & { anchor: Date }): React.JSX.Element {
  const now = new Date()
  // Самый приоритетный — тот, кто в списке календарей стоит выше всех и вообще
  // есть в этом месяце. В ячейке дня показываем только его число совещаний.
  const topPriority = lanes.reduce((best, lane) => {
    for (const block of lane.blocks) best = Math.min(best, block.span.priority)
    return best
  }, Number.POSITIVE_INFINITY)
  return (
    <div className="cal-scroll mcal-scroll">
      <div className="mcal-month">
        <div className="mcal-month-head">
          {DAYS_SHORT.map((name) => (
            <span key={name}>{name}</span>
          ))}
        </div>
        <div className="mcal-month-grid">
          {lanes.map((lane) => {
            const inMonth = lane.day.getMonth() === anchor.getMonth()
            const today = sameDay(lane.day, now)
            const top = lane.blocks.filter((block) => block.span.priority === topPriority)
            const palette = top[0]
              ? eventPalette?.(top[0].span.meeting)
              : lane.allDay[0]
                ? eventPalette?.(lane.allDay[0])
                : undefined
            return (
              <div
                key={lane.day.toISOString()}
                className={[
                  'mcal-month-cell',
                  inMonth ? '' : 'is-out',
                  today ? 'is-today' : ''
                ]
                  .filter(Boolean)
                  .join(' ')}
              >
                <span className="mcal-month-day">{lane.day.getDate()}</span>
                {top.length ? (
                  <span
                    className="mcal-month-count"
                    style={{
                      background: palette?.fill || '#E7EFFC',
                      borderColor: palette?.border || '#A8C3F2',
                      color: palette?.text || '#17325F'
                    }}
                    title={meetingsCountLabel(top.length)}
                  >
                    {top.length}
                  </span>
                ) : null}
                {lane.allDay.slice(0, 2).map((meeting) => (
                  <span
                    key={meetingInstanceKey(meeting)}
                    className="mcal-month-allday"
                    title={`${meeting.subject} · весь день`}
                  >
                    {meeting.subject}
                  </span>
                ))}
                {lane.allDay.length > 2 ? (
                  <span className="mcal-month-allday">+{lane.allDay.length - 2}</span>
                ) : null}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}

function WeekAllDay({
  meetings,
  selectedId,
  eventPalette,
  protocolMarks,
  onClick
}: {
  meetings: MeetingEvent[]
  selectedId?: string
  eventPalette?: (meeting: MeetingEvent) => CalendarPalette
  protocolMarks?: ReadonlyMap<string, { number: string }>
  onClick: (meeting: MeetingEvent, anchor: DOMRect) => void
}): React.JSX.Element | null {
  const first = meetings[0]
  if (!first) return null
  if (meetings.length === 1) {
    return (
      <AllDayChip
        meeting={first}
        selected={selectedId === meetingInstanceKey(first)}
        palette={eventPalette?.(first)}
        protocolNumber={protocolMarks?.get(meetingInstanceKey(first))?.number}
        onClick={onClick}
      />
    )
  }
  const colors = eventPalette?.(first) || calendarPalette(0)
  const extra = meetings.length - 1
  const title = meetings.map((meeting) => meeting.subject).filter(Boolean).join('\n')
  return (
    <button
      type="button"
      className="mcal-allday-chip"
      style={{
        background: colors.fill,
        borderColor: colors.border,
        color: colors.text,
        borderLeftColor: colors.dot
      }}
      title={title}
      onClick={(event) => {
        event.stopPropagation()
        onClick(first, event.currentTarget.getBoundingClientRect())
      }}
    >
      <span className="mcal-allday-chip-text">Встреча и ещё {extra}</span>
    </button>
  )
}

function AllDayChip({
  meeting,
  selected,
  palette,
  protocolNumber,
  onClick
}: {
  meeting: MeetingEvent
  selected?: boolean
  palette?: CalendarPalette
  protocolNumber?: string
  onClick: (meeting: MeetingEvent, anchor: DOMRect) => void
}): React.JSX.Element {
  const colors = palette || calendarPalette(0)
  return (
    <button
      type="button"
      data-meeting-key={meetingInstanceKey(meeting)}
      className={['mcal-allday-chip', selected ? 'is-selected' : '', protocolNumber != null ? 'has-protocol' : '']
        .filter(Boolean)
        .join(' ')}
      style={{
        background: colors.fill,
        borderColor: colors.border,
        color: colors.text,
        borderLeftColor: colors.dot
      }}
      title={protocolNumber ? `${meeting.subject}\nПротокол ${protocolNumber}` : meeting.subject}
      onClick={(event) => {
        event.stopPropagation()
        onClick(meeting, event.currentTarget.getBoundingClientRect())
      }}
    >
      <span className="mcal-allday-chip-text">{meeting.subject}</span>
      {protocolNumber ? <span className="mcal-event-protocol">{protocolNumber}</span> : null}
    </button>
  )
}

function MeetingBlock({
  block,
  now,
  style,
  height,
  onClick,
  onConflict,
  selected,
  compact,
  horizontal,
  protocolNumber,
  palette
}: {
  block: LaneBlock
  now: Date
  style: React.CSSProperties
  /** Высота блока: от неё зависит и вёрстка, и число строк заголовка. */
  height: number
  onClick: (meeting: MeetingEvent, anchor: DOMRect) => void
  onConflict: (segment: ConflictSegment) => void
  selected?: boolean
  compact?: boolean
  horizontal?: boolean
  protocolNumber?: string
  palette?: CalendarPalette
}): React.JSX.Element {
  const { span, parts, top } = block
  const withTime = height >= TIME_MIN_BLOCK_H
  const showProtocolNumber = Boolean(protocolNumber)
  const lines = titleLines(height - (showProtocolNumber ? 16 : 0), withTime)
  const colors = palette || calendarPalette(0)
  const range = `${minutesLabel(span.from)}–${minutesLabel(span.to)}`
  const overlaps = new Set(
    parts.flatMap((part) => part.meetings.map(meetingInstanceKey))
  )
  overlaps.delete(meetingInstanceKey(span.meeting))
  // Карточка открывается только по явному клику: отпускание после прокрутки/протяжки не считаем кликом.
  const pressRef = useRef<{ x: number; y: number } | null>(null)
  const minutes = Math.max(1, span.to - span.from)
  const share = (value: number): string => `${((value / minutes) * 100).toFixed(2)}%`
  const tip = [
    span.meeting.subject,
    protocolNumber ? `Протокол ${protocolNumber}` : '',
    range,
    span.meeting.location,
    span.meeting.organizer,
    overlaps.size ? `Пересекается с ${overlaps.size} · нажмите на штриховку` : ''
  ]
    .filter(Boolean)
    .join('\n')
  return (
    <div
      data-meeting-key={meetingInstanceKey(span.meeting)}
      className={[
        'mcal-event',
        compact ? 'is-compact' : '',
        horizontal ? 'is-horizontal' : '',
        selected ? 'is-selected' : '',
        parts.length ? (top ? 'has-conflict is-top' : 'has-conflict is-under') : '',
        isPast(span, now) ? 'is-past' : '',
        protocolNumber != null ? 'has-protocol' : ''
      ]
        .filter(Boolean)
        .join(' ')}
      style={{
        ...style,
        height,
        background: colors.fill,
        borderColor: colors.border,
        color: colors.text,
        // Приоритет календаря решает, чей блок останется сверху в наложении.
        zIndex: 4 + Math.max(0, 40 - span.priority * 2)
      }}
      title={tip}
      onPointerDown={(event) => {
        pressRef.current = { x: event.clientX, y: event.clientY }
      }}
      onClick={(event) => {
        event.stopPropagation()
        const press = pressRef.current
        pressRef.current = null
        if (press && Math.hypot(event.clientX - press.x, event.clientY - press.y) > 4) return
        onClick(span.meeting, event.currentTarget.getBoundingClientRect())
      }}
    >
      <span className="mcal-event-duration" style={{ background: colors.dot }} aria-hidden />
      {/* maxHeight — гарантия от обрезанной пополам строки, line-clamp добавляет многоточие. */}
      <span className="mcal-event-title" style={{ maxHeight: lines * TITLE_LINE_H }}>
        <span className="mcal-event-title-text" style={{ WebkitLineClamp: lines }}>
          {span.meeting.subject}
        </span>
      </span>
      {withTime ? <span className="mcal-event-time">{range}</span> : null}
      {showProtocolNumber ? <span className="mcal-event-protocol">{protocolNumber}</span> : null}
      {parts.map((part) =>
        compact ? null : (
          <button
            key={`${part.from}-${part.to}`}
            type="button"
            className="mcal-hatch"
            style={
              horizontal
                ? { left: share(part.from - span.from), width: share(part.to - part.from) }
                : { top: share(part.from - span.from), height: share(part.to - part.from) }
            }
            aria-label="Показать пересечения"
            title={`Пересечение ${minutesLabel(part.from)}–${minutesLabel(part.to)}: ${part.meetings.length} совещания`}
            onClick={(event) => {
              event.stopPropagation()
              onConflict(part)
            }}
          />
        )
      )}
      {protocolNumber != null && !showProtocolNumber ? (
        <span className="mcal-event-doc" title="Протокол создан в 1С">
          <FileText size={11} aria-hidden />
        </span>
      ) : null}
      {compact && parts.length ? (
        <button
          type="button"
          className="mcal-event-hatch"
          aria-label="Показать пересечения"
          title={`Пересекается с ${overlaps.size} — показать список`}
          onClick={(event) => {
            event.stopPropagation()
            onConflict(parts[0])
          }}
        />
      ) : null}
    </div>
  )
}

function ConflictPanel({
  pick,
  onClose,
  onSelect,
  eventPalette,
  markTop
}: {
  pick: ConflictPick
  onClose: () => void
  onSelect: (meeting: MeetingEvent, anchor: DOMRect) => void
  eventPalette?: (meeting: MeetingEvent) => CalendarPalette
  /** Отметить первое совещание как то, что осталось видимым в сетке. */
  markTop?: boolean
}): React.JSX.Element {
  const { segment, day } = pick
  return (
    <section className="mcal-conflict">
      <header className="mcal-conflict-head">
        <span>
          Пересечение {minutesLabel(segment.from)}–{minutesLabel(segment.to)},{' '}
          {day.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' })} ·{' '}
          {segment.meetings.length} совещания
        </span>
        <button type="button" className="mcal-conflict-close" aria-label="Закрыть" onClick={onClose}>
          <X size={14} aria-hidden />
        </button>
      </header>
      <ul className="mcal-conflict-list">
        {segment.meetings.map((meeting, index) => (
          <li key={meetingInstanceKey(meeting)}>
            <button
              type="button"
              className="mcal-conflict-item"
              onClick={(event) =>
                onSelect(meeting, meetingBlockAnchor(meeting, event.currentTarget.getBoundingClientRect()))
              }
            >
              <span
                className="mcal-conflict-dot"
                style={{ background: (eventPalette?.(meeting) || calendarPalette(0)).dot }}
                aria-hidden
              />
              <span className="mcal-conflict-title">{meeting.subject}</span>
              <span className="mcal-conflict-time">{meetingRange(meeting)}</span>
              {markTop && index === 0 ? (
                <span className="mcal-conflict-tag">видно в сетке</span>
              ) : null}
            </button>
          </li>
        ))}
      </ul>
    </section>
  )
}

function MeetingDetails({
  meeting,
  onClose
}: {
  meeting: MeetingEvent
  onClose: () => void
}): React.JSX.Element {
  const start = parseMeetingTime(meeting.start)
  const end = parseMeetingTime(meeting.end)
  const when = !start
    ? ''
    : isAllDayMeeting(meeting)
      ? `${start.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' })}, весь день`
      : `${start.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' })}, ${timeLabel(start)}${
          end ? `–${timeLabel(end)}` : ''
        }`
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card is-resizable meeting-details" onClick={(event) => event.stopPropagation()}>
        <div className="modal-title">{meeting.subject}</div>
        {when && <p className="meeting-details-row">🕑 {when}</p>}
        {meeting.location && <p className="meeting-details-row">📍 {meeting.location}</p>}
        {meeting.organizer && <p className="meeting-details-row">Организатор: {meeting.organizer}</p>}
        {meeting.attendees && <p className="meeting-details-row">Участники: {meeting.attendees}</p>}
        {meeting.owner && !isOutlookFolderOwner(meeting.owner) ? (
          <p className="meeting-details-row muted">Календарь: {meeting.owner}</p>
        ) : null}
        <div className="modal-actions">
          <button className="btn-light" onClick={onClose}>
            Закрыть
          </button>
        </div>
      </div>
    </div>
  )
}

type PrintDay = { day: Date; items: MeetingEvent[]; allDay: MeetingEvent[] }

function FitField({
  label,
  value,
  placeholder,
  room,
  inputRef,
  onChange
}: {
  label: string
  value: string
  placeholder?: string
  room?: 'people'
  inputRef?: React.RefObject<HTMLTextAreaElement | null>
  onChange: (value: string) => void
}): React.JSX.Element {
  const ownRef = useRef<HTMLTextAreaElement>(null)
  const ref = inputRef ?? ownRef
  useLayoutEffect(() => {
    const node = ref.current
    const panel = node?.closest<HTMLElement>('.mcal-print-edit')
    if (!node || !panel) return
    node.style.height = '0px'
    const share = room === 'people' ? 0.5 : 0.22
    const cap = Math.max(64, Math.floor(panel.clientHeight * share))
    node.style.height = `${Math.min(node.scrollHeight, cap)}px`
  }, [value, room, ref])
  return (
    <label className={room === 'people' ? 'is-people' : undefined}>
      {label}
      <textarea
        ref={ref}
        rows={1}
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  )
}

function PrintMeetingFields({
  meeting,
  subjectRef,
  onChange
}: {
  meeting: MeetingEvent
  subjectRef: React.RefObject<HTMLTextAreaElement | null>
  onChange: (partial: Partial<MeetingEvent>) => void
}): React.JSX.Element {
  const colors = meetingPrintPalette(meetingInstanceKey(meeting))
  return (
    <aside
      className="mcal-print-edit"
      style={{
        background: colors.fill,
        borderColor: colors.border,
        color: colors.text,
        ['--edit-border' as string]: colors.border
      }}
    >
      <p className="mcal-print-edit-title">Совещание</p>
      <FitField
        label="Тема"
        value={meeting.subject}
        inputRef={subjectRef}
        onChange={(subject) => onChange({ subject })}
      />
      <FitField
        label="Место"
        value={meeting.location}
        onChange={(location) => onChange({ location })}
      />
      <FitField
        label="Участники"
        value={meeting.attendees}
        placeholder="через запятую"
        room="people"
        onChange={(attendees) => onChange({ attendees })}
      />
    </aside>
  )
}

/** Срезает выделенный интервал: начало сдвигается, хвост укорачивается, дырка делит блок надвое. */
function cutPrintMeeting(item: MeetingEvent, day: Date, from: number, to: number): MeetingEvent[] {
  const start = parseMeetingTime(item.start)
  if (!start) return [item]
  if (!sameDay(start, day)) return [item]
  const end = parseMeetingTime(item.end)
  const begin = start.getHours() * 60 + start.getMinutes()
  let finish = end ? end.getHours() * 60 + end.getMinutes() : begin + 60
  if (end && !sameDay(end, start)) finish = 24 * 60
  const visibleFrom = Math.max(begin, PRINT_DAY_START)
  const visibleTo = Math.min(finish, PRINT_DAY_END)
  if (visibleTo <= visibleFrom || to <= visibleFrom || from >= visibleTo) return [item]
  if (from <= visibleFrom && to >= visibleTo) return []
  if (from <= visibleFrom) return [{ ...item, start: printStamp(day, to) }]
  if (to >= visibleTo) return [{ ...item, end: printStamp(day, from) }]
  return [
    { ...item, end: printStamp(day, from) },
    { ...item, id: `${item.id}-cut-${to}`, start: printStamp(day, to) }
  ]
}

function MeetingPrintDialog({
  days,
  onClose
}: {
  days: PrintDay[]
  onClose: () => void
}): React.JSX.Element {
  const [draft, setDraft] = useState<PrintDay[]>(days)
  const [tool, setTool] = useState<PrintTool>(null)
  const [sheet, setSheet] = useState<PrintSheet>('landscape')
  const [selectedKey, setSelectedKey] = useState<string | null>(null)
  const subjectRef = useRef<HTMLTextAreaElement>(null)
  const focusSubject = useRef(false)

  const selected = selectedKey
    ? draft.flatMap((group) => group.items).find((item) => meetingInstanceKey(item) === selectedKey) || null
    : null

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => {
    if (!focusSubject.current) return
    focusSubject.current = false
    subjectRef.current?.focus()
  }, [selectedKey])

  const patchSelected = (partial: Partial<MeetingEvent>): void => {
    if (!selectedKey) return
    setDraft((current) =>
      current.map((group) => ({
        ...group,
        items: group.items.map((item) => (meetingInstanceKey(item) === selectedKey ? { ...item, ...partial } : item))
      }))
    )
  }

  const applyRange = (day: Date, from: number, to: number): void => {
    const start = Math.max(PRINT_DAY_START, Math.min(from, to))
    const end = Math.min(PRINT_DAY_END, Math.max(from, to))
    if (end - start < PRINT_SNAP) return
    if (tool === 'insert') {
      const meeting: MeetingEvent = {
        id: `print-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        subject: '',
        start: printStamp(day, start),
        end: printStamp(day, end),
        location: '',
        organizer: '',
        attendees: '',
        owner: ''
      }
      focusSubject.current = true
      setSelectedKey(meetingInstanceKey(meeting))
      setDraft((current) =>
        current.map((group) =>
          group.day.getTime() === day.getTime() ? { ...group, items: [...group.items, meeting] } : group
        )
      )
      return
    }
    if (tool !== 'delete') return
    setDraft((current) =>
      current.map((group) =>
        group.day.getTime() === day.getTime()
          ? { ...group, items: group.items.flatMap((item) => cutPrintMeeting(item, day, start, end)) }
          : group
      )
    )
  }

  const toggleTool = (next: PrintTool): void => {
    setTool((current) => (current === next ? null : next))
  }

  return createPortal(
    <div className={`mcal-print-backdrop is-${sheet}`} role="dialog" aria-label="Печать совещаний">
      <div className="mcal-print-toolbar">
        <div className="mcal-print-tools" role="toolbar" aria-label="Инструменты">
          <button
            type="button"
            className={tool === 'insert' ? 'is-on' : ''}
            onClick={() => toggleTool('insert')}
          >
            <Plus size={14} aria-hidden /> Вставить
          </button>
          <button
            type="button"
            className={tool === 'delete' ? 'is-on' : ''}
            onClick={() => toggleTool('delete')}
          >
            <Trash2 size={14} aria-hidden /> Удалить
          </button>
        </div>
        <p className="mcal-print-hint">
          {tool === 'insert'
            ? 'Зажмите на графике и протяните интервал — совещание встанет на это время'
            : tool === 'delete'
              ? 'Протяните по совещанию: задетая часть уйдёт, целиком — совещание исчезнет'
              : selected
                ? 'Поля выбранного совещания — справа от листа'
                : 'Выберите совещание, чтобы указать тему, место и участников'}
        </p>
        <div className="mcal-print-orient" role="group" aria-label="Расположение листа A4">
          <button
            type="button"
            className={sheet === 'landscape' ? 'is-on' : ''}
            onClick={() => setSheet('landscape')}
          >
            Горизонтальный
          </button>
          <button
            type="button"
            className={sheet === 'portrait' ? 'is-on' : ''}
            onClick={() => setSheet('portrait')}
          >
            Вертикальный
          </button>
        </div>
        <div className="mcal-print-actions">
          <button type="button" className="is-primary" onClick={() => window.print()}>
            <Printer size={14} aria-hidden /> Печать
          </button>
          <button type="button" onClick={onClose}>
            Закрыть
          </button>
        </div>
      </div>
      <div className={`mcal-print-stage${selected && tool !== 'delete' ? ' has-edit' : ''}`}>
        <div
          className="mcal-print-preview"
          onClick={(event) => {
            const target = event.target as HTMLElement
            if (target.closest('.mcp-row, .mcp-allday-chip, button, input, textarea')) return
            setSelectedKey(null)
          }}
        >
          <div
            className="mcp-fit"
            style={
              selected && tool !== 'delete'
                ? { background: meetingPrintPalette(meetingInstanceKey(selected)).fill }
                : undefined
            }
          >
            {draft.length ? (
              <PrintSchedule
                days={draft}
                tool={tool}
                sheet={sheet}
                selectedKey={selectedKey}
                onSelect={setSelectedKey}
                onRange={applyRange}
              />
            ) : (
              <p className="mcal-print-empty">В этом периоде нет совещаний</p>
            )}
          </div>
        </div>
        {selected && tool !== 'delete' ? (
          <PrintMeetingFields
            meeting={selected}
            subjectRef={subjectRef}
            onChange={patchSelected}
          />
        ) : null}
      </div>
    </div>,
    document.body
  )
}
