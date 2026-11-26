import { addDays, mondayOf } from '../utils/calendar'
import { dayKeyFromDate, type KpiRangeShortcut } from '../pages/KpiRangePicker'

export function currentWeekRange(today = new Date()): { from: string; to: string } {
  const monday = mondayOf(today)
  return { from: dayKeyFromDate(monday), to: dayKeyFromDate(addDays(monday, 6)) }
}

export function currentMonthRange(today = new Date()): { from: string; to: string } {
  const year = today.getFullYear()
  const monthIndex = today.getMonth()
  const last = new Date(year, monthIndex + 1, 0).getDate()
  const month = String(monthIndex + 1).padStart(2, '0')
  return {
    from: `${year}-${month}-01`,
    to: `${year}-${month}-${String(last).padStart(2, '0')}`
  }
}

export function rollingKpiRange(days: KpiRangeShortcut, today = new Date()): { from: string; to: string } {
  const from = addDays(today, -(Number(days) - 1))
  return { from: dayKeyFromDate(from), to: dayKeyFromDate(today) }
}

function periodIncludesDay(from: string, to: string, day: string): boolean {
  if (!from || !to || !day) return false
  const lo = from <= to ? from : to
  const hi = from <= to ? to : from
  return day >= lo && day <= hi
}

/** Сохранённый период с «сегодня» оставляем. Прошлый месяц и короткие окна пересчитываем от текущей даты. */
export function alignStoredPeriod(
  stored: { from: string; to: string; shortcut: KpiRangeShortcut | null },
  today = new Date()
): { from: string; to: string; shortcut: KpiRangeShortcut | null } {
  if (stored.shortcut === '7' || stored.shortcut === '30' || stored.shortcut === '90') {
    return { ...rollingKpiRange(stored.shortcut, today), shortcut: stored.shortcut }
  }
  if (periodIncludesDay(stored.from, stored.to, dayKeyFromDate(today))) return stored
  return { ...currentMonthRange(today), shortcut: null }
}
