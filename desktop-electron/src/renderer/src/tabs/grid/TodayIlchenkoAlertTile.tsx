import { useRef } from 'react'
import type { UserProfile } from '../../api/types'
import { isDueWithinDays } from '../../workplace/assignmentRegistryMappers'
import type { AssignmentRegistryTileId } from '../../workplace/assignmentRegistryTypes'
import { useAssignmentRegistry } from '../../workplace/useAssignmentRegistry'
import { openWorkplaceTab } from '../../workplace/workplaceNav'

function isoDay(day: Date): string {
  const month = String(day.getMonth() + 1).padStart(2, '0')
  const date = String(day.getDate()).padStart(2, '0')
  return `${day.getFullYear()}-${month}-${date}`
}

/** Тот же период, что открыт в реестре поручений, иначе с начала года по сегодня. */
function registryRange(userId: string): { from: string; to: string } {
  const today = new Date()
  const fallback = { from: `${today.getFullYear()}-01-01`, to: isoDay(today) }
  try {
    const raw = sessionStorage.getItem(`orch-registry:${userId || 'default'}:filters`)
    if (!raw) return fallback
    const parsed = JSON.parse(raw) as { from?: string; to?: string }
    const from = /^\d{4}-\d{2}-\d{2}$/.test(parsed.from || '') ? String(parsed.from) : fallback.from
    const to = /^\d{4}-\d{2}-\d{2}$/.test(parsed.to || '') ? String(parsed.to) : fallback.to
    return { from, to }
  } catch {
    return fallback
  }
}

/**
 * Плитка «Поручения»: слева просроченные, справа срок близко.
 * Числа из того же журнала и того же периода, что реестр.
 * Каждая цифра открывает реестр со своим фильтром.
 */
export function TodayIlchenkoAlertTile({ user }: { user: UserProfile }): React.JSX.Element {
  const range = registryRange(user.id || '')
  const { rows, loading, error } = useAssignmentRegistry(user.id || '', range.from, range.to)
  const overdue = rows.filter((row) => row.open && row.overdue).length
  const dueSoon = rows.filter((row) => isDueWithinDays(row, 3)).length
  const pending = loading && !rows.length
  const problem = error && !rows.length ? assignmentErrorText(error) : ''
  const overdueText = pending ? '…' : problem ? '—' : String(overdue)
  const dueSoonText = pending ? '…' : problem ? '—' : String(dueSoon)
  const overdueRef = useRef<HTMLButtonElement>(null)
  const dueSoonRef = useRef<HTMLButtonElement>(null)

  const openRegistry = (tile: AssignmentRegistryTileId): void => {
    try {
      const key = `orch-registry:${user.id || 'default'}:filters`
      const raw = sessionStorage.getItem(key)
      const parsed = raw ? (JSON.parse(raw) as { columns?: unknown }) : {}
      sessionStorage.setItem(
        key,
        JSON.stringify({ from: range.from, to: range.to, tile, columns: parsed.columns ?? {} })
      )
    } catch {
      /* ignore */
    }
    openWorkplaceTab('assignments_registry', { registryTile: tile })
  }

  const openNearest = (event: React.MouseEvent<HTMLDivElement>): void => {
    if ((event.target as HTMLElement).closest('button')) return
    const left = overdueRef.current?.getBoundingClientRect()
    const right = dueSoonRef.current?.getBoundingClientRect()
    if (!left || !right) {
      openRegistry('overdue')
      return
    }
    const mid = (left.right + right.left) / 2
    openRegistry(event.clientX < mid ? 'overdue' : 'due_soon')
  }

  return (
    <div
      className="ht-metric ht-metric-pair"
      role="group"
      aria-label="Поручения: просроченные и подходящие ко сроку"
      onClick={pending ? undefined : openNearest}
    >
      <span className="ht-metric-value">
        {pending ? (
          <span className="ht-wave" aria-label="Загрузка">
            <i />
            <i />
            <i />
          </span>
        ) : (
          <>
            <button
              ref={overdueRef}
              type="button"
              className="ht-metric-hit"
              title="Открыть просроченные поручения"
              aria-label={`Просроченные поручения: ${overdueText}`}
              onClick={() => openRegistry('overdue')}
            >
              <span className={overdue ? 'ht-metric-overdue' : undefined}>{overdueText}</span>
            </button>
            <span className="ht-metric-dot" aria-hidden>
              ·
            </span>
            <button
              ref={dueSoonRef}
              type="button"
              className="ht-metric-hit"
              title="Открыть поручения, у которых подходит срок"
              aria-label={`Поручения с подходящим сроком: ${dueSoonText}`}
              onClick={() => openRegistry('due_soon')}
            >
              <span className={dueSoon ? 'ht-metric-soon' : undefined}>{dueSoonText}</span>
            </button>
          </>
        )}
      </span>
      <span className="ht-metric-label">Поручения</span>
      <span className="ht-metric-hint">
        {problem ? (
          problem
        ) : (
          <>
            <button
              type="button"
              className="ht-metric-hit"
              title="Открыть просроченные поручения"
              onClick={() => openRegistry('overdue')}
            >
              просрочено
            </button>
            <span aria-hidden> · </span>
            <button
              type="button"
              className="ht-metric-hit"
              title="Открыть поручения, у которых подходит срок"
              onClick={() => openRegistry('due_soon')}
            >
              скоро
            </button>
          </>
        )}
      </span>
    </div>
  )
}

function assignmentErrorText(error: string): string {
  if (/503/.test(error)) {
    return 'Журнал поручений сейчас недоступен: сервер 1С ответил 503. Это не пароль — публикация OData не принимает запросы.'
  }
  if (/401|402|парол|учёт/i.test(error)) {
    return 'Журнал поручений не открылся: 1С не приняла учётную запись.'
  }
  return 'Журнал поручений не открылся. Повторите позже.'
}
