import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { ChatThread, SupportTicketItem, UserProfile } from '../api/types'
import { isDefaultSupportAssignee, isKartashova, isSupportLead, isZhalybin } from './supportAdmins'
import { formatDueDate, supportOriginLabel } from './supportStatus'

const COLUMNS: { id: 'wish' | 'bug'; title: string }[] = [
  { id: 'wish', title: 'Пожелания' },
  { id: 'bug', title: 'Ошибки' }
]

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

function formatWhen(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  return new Intl.DateTimeFormat('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit'
  }).format(date)
}

function isFresh(status: string): boolean {
  return !status || status === 'queued'
}

function isDone(status: string): boolean {
  return status === 'done' || status === 'closed' || status === 'confirmed'
}

type PersonFilter = 'all' | 'kartashova' | 'zhalybin' | 'mangasaryan'
type RegisterMode = 'work' | 'plan' | 'fact'

function matchesPerson(item: SupportTicketItem, person: PersonFilter): boolean {
  if (person === 'all') return true
  if (person === 'kartashova') return isKartashova(item.assigneeFio)
  if (person === 'zhalybin') return isZhalybin(item.assigneeFio)
  return isDefaultSupportAssignee(item.assigneeFio)
}

function priorityLabel(value: string): string {
  if (value === 'high') return 'Высокий'
  if (value === 'medium' || value === 'normal') return 'Средний'
  return 'Низкий'
}

function holderLabel(item: SupportTicketItem): string {
  if (item.status === 'rejected') return 'Отклонена'
  if (isDone(item.status)) return item.assigneeFio || 'Выполнено'
  return item.assigneeFio || '—'
}

const REDIRECT_TO: { id: 'kartashova' | 'zhalybin'; label: string }[] = [
  { id: 'kartashova', label: 'Карташова' },
  { id: 'zhalybin', label: 'Жалыбин' }
]

const PEOPLE: { id: PersonFilter; label: string }[] = [
  { id: 'all', label: 'Все' },
  { id: 'kartashova', label: 'Карташова' },
  { id: 'zhalybin', label: 'Жалыбин' },
  { id: 'mangasaryan', label: 'Мангасарян' }
]

function originMark(origin: string) {
  const label = supportOriginLabel(origin)
  if (!label) return '—'
  return <span className={`support-origin is-${origin}`}>{label}</span>
}

function toThread(item: SupportTicketItem): ChatThread {
  return {
    id: item.threadId,
    kind: 'support',
    title: item.authorFio || 'Заявка',
    position: item.subject || item.authorPosition,
    preview: item.preview,
    lastMessageAt: item.queuedAt,
    unread: 0,
    pinned: true,
    peerId: item.authorId,
    activityStatus: '',
    online: false,
    ticketStatus: item.status,
    avatarUrl: null
  }
}

function ManagerDesk({
  me,
  canRedirect,
  items,
  loading,
  error,
  pendingId,
  run,
  onOpenThread
}: {
  me: UserProfile
  canRedirect: boolean
  items: SupportTicketItem[]
  loading: boolean
  error: string
  pendingId: string
  run: (
    item: SupportTicketItem,
    action: () => Promise<void>,
    ready: (row: SupportTicketItem | undefined, rows: SupportTicketItem[]) => boolean
  ) => Promise<void>
  onOpenThread: (thread: ChatThread) => void
}): React.JSX.Element {
  const [tab, setTab] = useState<'wish' | 'bug'>('wish')
  const [person, setPerson] = useState<PersonFilter>('all')
  const [sheet, setSheet] = useState<RegisterMode>('work')
  const [redirectFor, setRedirectFor] = useState('')

  const inTab = items.filter((item) => item.category === tab)
  const fresh = inTab.filter((item) => isFresh(item.status))
  const scoped = canRedirect
    ? person === 'all'
      ? inTab
      : inTab.filter((item) => matchesPerson(item, person))
    : inTab.filter((item) => item.assignedTo === me.id)
  const planCount = scoped.length
  const factCount = scoped.filter((item) => isDone(item.status)).length
  const register = scoped.filter((item) => {
    if (sheet === 'fact') return isDone(item.status)
    if (sheet === 'plan') return true
    return item.status === 'assigned'
  })

  function chooseSheet(next: 'plan' | 'fact'): void {
    setSheet((current) => (current === next ? 'work' : next))
  }

  function sendTo(item: SupportTicketItem, target: 'kartashova' | 'zhalybin'): void {
    setRedirectFor('')
    void run(
      item,
      () => api.assignSupportTicket(item.id, target),
      (row) => (target === 'kartashova' ? isKartashova(row?.assigneeFio || '') : isZhalybin(row?.assigneeFio || ''))
    )
  }

  return (
    <div className="support-desk">
      <h1 className="page-title">Поддержка</h1>
      <div className="support-switch" role="tablist">
        {COLUMNS.map((column) => (
          <button
            key={column.id}
            type="button"
            className={tab === column.id ? 'is-active' : ''}
            onClick={() => setTab(column.id)}
          >
            {column.title}
          </button>
        ))}
      </div>
      {error ? <div className="support-desk-error">{error}</div> : null}

      <section className="support-board">
        <h2>Новые</h2>
        <div className="support-table-wrap">
          <table className="support-table">
            <thead>
              <tr>
                <th>От кого</th>
                <th>Откуда</th>
                <th>Дата</th>
                <th>Тема</th>
                <th>Содержание</th>
                <th>Срок</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={7} className="support-empty">
                    Загружаем заявки…
                  </td>
                </tr>
              ) : null}
              {!loading && fresh.length === 0 ? (
                <tr>
                  <td colSpan={7} className="support-empty">
                    Новых заявок нет
                  </td>
                </tr>
              ) : null}
              {fresh.map((item) => (
                <tr key={item.id}>
                  <td>{item.authorFio || 'Сотрудник'}</td>
                  <td>{originMark(item.origin)}</td>
                  <td>{formatWhen(item.queuedAt)}</td>
                  <td>
                    <button type="button" className="support-subject" onClick={() => onOpenThread(toThread(item))}>
                      {item.subject || 'Без темы'}
                    </button>
                  </td>
                  <td className="support-clip">{item.preview || '—'}</td>
                  <td>{item.dueOn ? formatDueDate(item.dueOn) : '—'}</td>
                  <td className="support-actions-cell">
                    <div className="support-row-actions">
                      <button
                        type="button"
                        className="support-mini support-mini-accept"
                        disabled={pendingId === item.id}
                        onClick={() =>
                          void run(
                            item,
                            () => api.claimSupportTicket(item.id),
                            (row) => row?.status === 'assigned' && row.assignedTo === me.id
                          )
                        }
                      >
                        Принять
                      </button>
                      <button
                        type="button"
                        className="support-mini support-mini-reject"
                        disabled={pendingId === item.id}
                        onClick={() =>
                          void run(
                            item,
                            () => api.rejectSupportTicket(item.id),
                            (row) => row?.status === 'rejected'
                          )
                        }
                      >
                        Отклонить
                      </button>
                      {canRedirect ? (
                        <button
                          type="button"
                          className="support-mini"
                          disabled={pendingId === item.id}
                          onClick={() => setRedirectFor((current) => (current === item.id ? '' : item.id))}
                        >
                          Перенаправить
                        </button>
                      ) : null}
                    </div>
                    {canRedirect && redirectFor === item.id ? (
                      <div className="support-redirect-pop">
                        {REDIRECT_TO.map((target) => (
                          <button key={target.id} type="button" onClick={() => sendTo(item, target.id)}>
                            {target.label}
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="support-board">
        <div className="support-work-bar">
          {canRedirect ? (
            <div className="support-switch">
              {PEOPLE.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={person === item.id ? 'is-active' : ''}
                  onClick={() => setPerson(item.id)}
                >
                  {item.label}
                </button>
              ))}
            </div>
          ) : (
            <div />
          )}
          <div className="support-planfact">
            <button type="button" className={sheet === 'plan' ? 'is-active' : ''} onClick={() => chooseSheet('plan')}>
              <span>План</span>
              <b>{planCount}</b>
            </button>
            <button type="button" className={sheet === 'fact' ? 'is-active' : ''} onClick={() => chooseSheet('fact')}>
              <span>Факт</span>
              <b>{factCount}</b>
            </button>
          </div>
        </div>
        <div className="support-table-wrap">
          <table className="support-table support-table-work">
            <thead>
              <tr>
                <th>Тема</th>
                <th>Описание</th>
                <th>От кого</th>
                <th>Откуда</th>
                <th>У кого в работе</th>
                <th>Дата поступления</th>
                <th>Срок</th>
                <th>Приоритет</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={8} className="support-empty">
                    Загружаем заявки…
                  </td>
                </tr>
              ) : null}
              {!loading && register.length === 0 ? (
                <tr>
                  <td colSpan={8} className="support-empty">
                    {sheet === 'fact' ? 'Выполненных заявок нет' : sheet === 'plan' ? 'Заявок нет' : 'В работе ничего нет'}
                  </td>
                </tr>
              ) : null}
              {register.map((item) => (
                <tr key={item.id}>
                  <td>
                    <button type="button" className="support-subject" onClick={() => onOpenThread(toThread(item))}>
                      {item.subject || 'Без темы'}
                    </button>
                  </td>
                  <td className="support-clip">{item.preview || '—'}</td>
                  <td>{item.authorFio || 'Сотрудник'}</td>
                  <td>{originMark(item.origin)}</td>
                  <td>{holderLabel(item)}</td>
                  <td>{formatWhen(item.queuedAt)}</td>
                  <td>{item.dueOn ? formatDueDate(item.dueOn) : '—'}</td>
                  <td>
                    <span className={`support-priority is-${item.priority || 'low'}`}>{priorityLabel(item.priority)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}

export function SupportDeskPage({
  me,
  onOpenThread
}: {
  me: UserProfile
  onOpenThread: (thread: ChatThread) => void
}): React.JSX.Element {
  const [items, setItems] = useState<SupportTicketItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [pendingId, setPendingId] = useState('')

  async function load(): Promise<SupportTicketItem[]> {
    const rows = await api.listSupportTickets('all')
    setItems(rows)
    setError('')
    return rows
  }

  useEffect(() => {
    let alive = true
    void load()
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось загрузить заявки')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    const timer = window.setInterval(() => {
      void load().catch(() => undefined)
    }, 12000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [])

  async function run(
    item: SupportTicketItem,
    action: () => Promise<void>,
    ready: (row: SupportTicketItem | undefined, rows: SupportTicketItem[]) => boolean
  ): Promise<void> {
    setPendingId(item.id)
    setError('')
    try {
      await action()
      for (let attempt = 0; attempt < 8; attempt += 1) {
        const rows = await api.listSupportTickets('all')
        const found = rows.find((row) => row.id === item.id)
        if (ready(found, rows)) {
          setItems(rows)
          return
        }
        await wait(400)
      }
      await load()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось обновить заявку')
      await load().catch(() => undefined)
    } finally {
      setPendingId('')
    }
  }

  return (
    <ManagerDesk
      me={me}
      canRedirect={isSupportLead(me)}
      items={items}
      loading={loading}
      error={error}
      pendingId={pendingId}
      run={run}
      onOpenThread={onOpenThread}
    />
  )
}
