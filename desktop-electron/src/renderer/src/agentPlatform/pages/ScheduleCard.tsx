import { useEffect, useState } from 'react'
import { apiRequest } from '../api/client'
import type { AgentSchedule, IntervalUnit, ScheduleKind } from '../api/types'
import { Segmented } from '../components/Segmented'

const KINDS: { key: ScheduleKind; label: string }[] = [
  { key: 'time', label: 'По времени' },
  { key: 'interval', label: 'Через период' },
  { key: 'manual', label: 'Вручную' }
]
const KIND_LABEL: Record<ScheduleKind, string> = {
  time: 'по времени',
  interval: 'через период',
  manual: 'вручную'
}
const UNITS: { key: IntervalUnit; label: string; forms: [string, string, string] }[] = [
  { key: 'minutes', label: 'минут', forms: ['минуту', 'минуты', 'минут'] },
  { key: 'hours', label: 'часов', forms: ['час', 'часа', 'часов'] },
  { key: 'days', label: 'дней', forms: ['день', 'дня', 'дней'] }
]
const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
const WORKDAYS = [0, 1, 2, 3, 4]
const MIN_MINUTES = 5
const MAX_TIMES = 6

function plural(count: number, forms: [string, string, string]): string {
  const mod10 = count % 10
  const mod100 = count % 100
  if (mod10 === 1 && mod100 !== 11) return forms[0]
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return forms[1]
  return forms[2]
}

function daysLabel(days: number[]): string {
  if (!days.length || days.length === 7) return 'Каждый день'
  if (days.join() === WORKDAYS.join()) return 'По будням'
  if (days.join() === '5,6') return 'По выходным'
  return days.map((day) => WEEKDAYS[day]).join(', ')
}

/** Та же формулировка, что AgentSchedule.summary() на платформе. */
export function scheduleSummary(schedule: AgentSchedule): string {
  if (schedule.kind === 'time') return `${daysLabel(schedule.weekdays)} в ${schedule.times.join(', ')}`
  if (schedule.kind === 'interval') {
    const forms = UNITS.find((unit) => unit.key === schedule.unit)?.forms ?? UNITS[1].forms
    const head =
      schedule.every === 1
        ? schedule.unit === 'minutes'
          ? 'Каждую минуту'
          : `Каждый ${forms[0]}`
        : `Каждые ${schedule.every} ${plural(schedule.every, forms)}`
    const parts = [head]
    if (schedule.window_start) parts.push(`с ${schedule.window_start} до ${schedule.window_end}`)
    if (schedule.weekdays.length) parts.push(daysLabel(schedule.weekdays).toLowerCase())
    return parts.join(', ')
  }
  return 'Вручную — когда запустит пользователь'
}

function draftFrom(schedule: AgentSchedule): AgentSchedule {
  return {
    ...schedule,
    times: schedule.times.length ? [...schedule.times] : ['09:00'],
    every: schedule.every > 0 ? schedule.every : 1,
    weekdays: [...schedule.weekdays]
  }
}

function draftError(draft: AgentSchedule): string {
  if (draft.kind === 'time' && !draft.times.some((time) => /^\d{2}:\d{2}$/.test(time))) return 'Укажите время запуска'
  if (draft.kind === 'interval') {
    if (!Number.isFinite(draft.every) || draft.every < 1) return 'Укажите, через сколько запускать'
    if (draft.unit === 'minutes' && draft.every < MIN_MINUTES) return `Не чаще раза в ${MIN_MINUTES} минут`
    if (draft.window_start && draft.window_end && draft.window_start > draft.window_end) {
      return 'Начало рабочего окна позже конца'
    }
  }
  return ''
}

interface ScheduleCardProps {
  agentId: string
  schedule: AgentSchedule
  onSaved: (schedule: AgentSchedule) => void
  /** Сразу форма, если расписание ещё никто не предлагал. */
  initiallyEditing?: boolean
  /** Подпись кнопки сохранения. В создании агента это «Опубликовать». */
  saveLabel?: string
  /** Перед записью расписания, например сохранить название. Ошибка отменяет публикацию. */
  onBeforeSave?: () => Promise<void>
}

/** Как часто запускать агента: подтверждение того, что понял облачный агент, и правка. */
export function ScheduleCard({
  agentId,
  schedule,
  onSaved,
  initiallyEditing = false,
  saveLabel,
  onBeforeSave
}: ScheduleCardProps): React.JSX.Element {
  const [editing, setEditing] = useState(initiallyEditing)
  const [draft, setDraft] = useState<AgentSchedule>(() => draftFrom(schedule))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const confirmLabel = saveLabel || 'Да, верно'
  const editLabel = saveLabel || 'Сохранить'

  useEffect(() => {
    if (!editing) setDraft(draftFrom(schedule))
  }, [editing, schedule])

  async function save(next: AgentSchedule): Promise<void> {
    setSaving(true)
    setError('')
    try {
      if (onBeforeSave) await onBeforeSave()
      const body: AgentSchedule = {
        ...next,
        times: next.kind === 'time' ? next.times.filter(Boolean) : [],
        window_start: next.kind === 'interval' ? next.window_start : '',
        window_end: next.kind === 'interval' ? next.window_end : ''
      }
      const saved = await apiRequest<{ schedule: AgentSchedule }>(
        'PUT',
        `/api/v1/platform/agents/${encodeURIComponent(agentId)}/schedule`,
        body
      )
      setEditing(false)
      onSaved(saved.schedule)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось сохранить расписание')
    } finally {
      setSaving(false)
    }
  }

  function patch(update: Partial<AgentSchedule>): void {
    setDraft((current) => ({ ...current, ...update }))
  }

  function toggleDay(day: number): void {
    setDraft((current) => {
      const days = current.weekdays.includes(day)
        ? current.weekdays.filter((item) => item !== day)
        : [...current.weekdays, day].sort((a, b) => a - b)
      return { ...current, weekdays: days.length === 7 ? [] : days }
    })
  }

  if (editing) {
    const invalid = draftError(draft)
    const windowed = Boolean(draft.window_start || draft.window_end)
    return (
      <section className="tt-schedule editing">
        <header>
          <strong>Как часто запускать агента</strong>
        </header>
        <Segmented items={KINDS} value={draft.kind} label="Тип вызова" onChange={(kind) => patch({ kind })} />
        {draft.kind === 'time' ? (
          <div className="tt-schedule-row">
            <span>Время (МСК)</span>
            <div className="tt-schedule-times">
              {draft.times.map((time, index) => (
                <span key={index} className="tt-schedule-time">
                  <input
                    type="time"
                    value={time}
                    onChange={(event) =>
                      patch({ times: draft.times.map((item, at) => (at === index ? event.target.value : item)) })
                    }
                  />
                  {draft.times.length > 1 ? (
                    <button
                      type="button"
                      aria-label="Убрать время"
                      onClick={() => patch({ times: draft.times.filter((_, at) => at !== index) })}
                    >
                      ×
                    </button>
                  ) : null}
                </span>
              ))}
              {draft.times.length < MAX_TIMES ? (
                <button type="button" className="tt-schedule-add" onClick={() => patch({ times: [...draft.times, '18:00'] })}>
                  + время
                </button>
              ) : null}
            </div>
          </div>
        ) : null}
        {draft.kind === 'interval' ? (
          <>
            <div className="tt-schedule-row">
              <span>Каждые</span>
              <div className="tt-schedule-every">
                <input
                  type="number"
                  min={1}
                  value={draft.every}
                  onChange={(event) => patch({ every: Math.max(0, Math.floor(Number(event.target.value) || 0)) })}
                />
                <select
                  value={draft.unit}
                  onChange={(event) => {
                    const unit = event.target.value as IntervalUnit
                    patch(unit === 'days' ? { unit, window_start: '', window_end: '' } : { unit })
                  }}
                >
                  {UNITS.map((unit) => (
                    <option key={unit.key} value={unit.key}>
                      {unit.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {draft.unit !== 'days' ? (
              <div className="tt-schedule-row">
                <label className="tt-schedule-check">
                  <input
                    type="checkbox"
                    checked={windowed}
                    onChange={(event) =>
                      patch(
                        event.target.checked
                          ? { window_start: '09:00', window_end: '18:00' }
                          : { window_start: '', window_end: '' }
                      )
                    }
                  />
                  Только в рабочее время
                </label>
                {windowed ? (
                  <div className="tt-schedule-every">
                    с <input type="time" value={draft.window_start} onChange={(event) => patch({ window_start: event.target.value })} />
                    до <input type="time" value={draft.window_end} onChange={(event) => patch({ window_end: event.target.value })} />
                  </div>
                ) : null}
              </div>
            ) : null}
          </>
        ) : null}
        {draft.kind !== 'manual' ? (
          <div className="tt-schedule-row">
            <span>Дни</span>
            <div className="tt-schedule-days">
              {WEEKDAYS.map((label, day) => (
                <button
                  key={label}
                  type="button"
                  className={!draft.weekdays.length || draft.weekdays.includes(day) ? 'on' : ''}
                  aria-pressed={!draft.weekdays.length || draft.weekdays.includes(day)}
                  onClick={() => toggleDay(day)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <p className="tt-schedule-note">Плановых запусков не будет: агента запускаете вы сами.</p>
        )}
        {!invalid ? <p className="tt-schedule-note">Будет так: {scheduleSummary(draft)}</p> : null}
        {error || invalid ? <p className="agent-error">{error || invalid}</p> : null}
        <div className="tt-schedule-actions">
          <button type="button" className="tt-schedule-primary" disabled={saving || Boolean(invalid)} onClick={() => void save(draft)}>
            {saving ? 'Сохраняю…' : editLabel}
          </button>
          <button type="button" className="tt-schedule-secondary" disabled={saving} onClick={() => setEditing(false)}>
            Отмена
          </button>
        </div>
      </section>
    )
  }

  if (!schedule.confirmed) {
    return (
      <section className="tt-schedule ask">
        <header>
          <strong>Как часто запускать агента?</strong>
          <span className="tt-schedule-kind">{KIND_LABEL[schedule.kind]}</span>
        </header>
        <p className="tt-schedule-question">
          Я понял так: <b>{scheduleSummary(schedule)}</b>. Правильно?
        </p>
        {schedule.reason ? <p className="tt-schedule-note">{schedule.reason}</p> : null}
        {error ? <p className="agent-error">{error}</p> : null}
        <div className="tt-schedule-actions">
          <button type="button" className="tt-schedule-primary" disabled={saving} onClick={() => void save(schedule)}>
            {saving ? 'Сохраняю…' : confirmLabel}
          </button>
          <button type="button" className="tt-schedule-secondary" disabled={saving} onClick={() => setEditing(true)}>
            Нет, изменить
          </button>
        </div>
      </section>
    )
  }

  return (
    <section className="tt-schedule">
      <header>
        <strong>Запуск: {scheduleSummary(schedule)}</strong>
        <button type="button" className="tt-schedule-secondary" onClick={() => setEditing(true)}>
          Изменить
        </button>
      </header>
      <p className="tt-schedule-note">
        {schedule.kind === 'manual'
          ? 'Плановых запусков нет — агента запускаете вы.'
          : 'Оркестратор запускает агента по этому расписанию, пока он открыт на вашем компьютере.'}
      </p>
    </section>
  )
}
