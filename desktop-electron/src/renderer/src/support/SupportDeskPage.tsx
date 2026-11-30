import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { ChatThread, SupportTicketItem, UserProfile } from '../api/types'
import { isDefaultSupportAssignee, isKartashova, isZhalybin } from './supportAdmins'
import { supportStatusLabel } from './supportStatus'

const COLUMNS: { id: 'wish' | 'bug'; title: string }[] = [
  { id: 'wish', title: 'Пожелания' },
  { id: 'bug', title: 'Ошибки' }
]

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

function formatDuration(fromIso: string, now: number): string {
  const start = Date.parse(fromIso)
  if (!Number.isFinite(start)) return ''
  const mins = Math.max(0, Math.floor((now - start) / 60000))
  if (mins < 1) return 'меньше минуты'
  if (mins < 60) return `${mins} мин`
  const hours = Math.floor(mins / 60)
  const rest = mins % 60
  if (hours < 48) return rest ? `${hours} ч ${rest} мин` : `${hours} ч`
  const days = Math.floor(hours / 24)
  const leftHours = hours % 24
  return leftHours ? `${days} д ${leftHours} ч` : `${days} д`
}

function ticketMeta(item: SupportTicketItem, now: number): string {
  const label = supportStatusLabel(item.status, item.assigneeFio)
  if (item.status === 'assigned' && item.assignedAt) {
    return `${label} · ${formatDuration(item.assignedAt, now)}`
  }
  if ((item.status === 'queued' || !item.status) && item.queuedAt) {
    return `${label} · ${formatDuration(item.queuedAt, now)}`
  }
  return label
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
  const [now, setNow] = useState(() => Date.now())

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
    const clock = window.setInterval(() => setNow(Date.now()), 30000)
    return () => {
      alive = false
      window.clearInterval(timer)
      window.clearInterval(clock)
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

  const viewerIsDefault = isDefaultSupportAssignee(me.fio)

  return (
    <div className="support-desk">
      <div>
        <h1 className="page-title">Поддержка</h1>
        <p className="support-desk-lead">
          {viewerIsDefault
            ? 'Общая очередь. Заявку можно забрать себе или перенаправить.'
            : 'Общая очередь. Заявку можно забрать себе.'}
        </p>
      </div>
      {error ? <div className="support-desk-error">{error}</div> : null}
      <div className="support-desk-cols">
        {COLUMNS.map((column) => {
          const rows = items.filter((item) => item.category === column.id)
          return (
            <section key={column.id} className="support-column">
              <h2>
                {column.title}
                <span>{rows.length}</span>
              </h2>
              {loading ? <p className="support-empty">Загружаем заявки…</p> : null}
              {!loading && rows.length === 0 ? <p className="support-empty">Заявок нет</p> : null}
              {rows.map((item) => {
                const waiting = item.status === 'queued' || !item.status
                const inWork = item.status === 'assigned'
                const redirectTargets: { id: 'self' | 'kartashova' | 'zhalybin'; label: string }[] = []
                if (viewerIsDefault && (waiting || inWork)) {
                  if (inWork && item.assignedTo !== me.id) redirectTargets.push({ id: 'self', label: 'Себе' })
                  if (!isKartashova(item.assigneeFio)) redirectTargets.push({ id: 'kartashova', label: 'Карташовой' })
                  if (!isZhalybin(item.assigneeFio)) redirectTargets.push({ id: 'zhalybin', label: 'Жалыбину' })
                }
                return (
                  <article key={item.id} className="support-card">
                    <h3>{item.subject || item.authorFio || 'Заявка'}</h3>
                    <p>{item.authorFio || 'Сотрудник'}</p>
                    {item.preview ? <p>{item.preview}</p> : null}
                    <div className="support-card-meta">{ticketMeta(item, now)}</div>
                    <div className="support-desk-actions">
                      {waiting ? (
                        <button
                          type="button"
                          className="btn-primary support-action"
                          disabled={pendingId === item.id}
                          onClick={() =>
                            void run(
                              item,
                              () => api.claimSupportTicket(item.id),
                              (row) => row?.status === 'assigned' && row.assignedTo === me.id
                            )
                          }
                        >
                          Забрать себе
                        </button>
                      ) : null}
                      {(waiting || inWork) && redirectTargets.length > 0 ? (
                        <select
                          className="support-redirect"
                          value=""
                          disabled={pendingId === item.id}
                          aria-label="Перенаправить"
                          onChange={(event) => {
                            const target = event.target.value as 'self' | 'kartashova' | 'zhalybin'
                            if (!target) return
                            void run(
                              item,
                              () => api.assignSupportTicket(item.id, target),
                              (row) =>
                                target === 'self'
                                  ? row?.assignedTo === me.id
                                  : target === 'kartashova'
                                    ? isKartashova(row?.assigneeFio || '')
                                    : isZhalybin(row?.assigneeFio || '')
                            )
                          }}
                        >
                          <option value="">Перенаправить</option>
                          {redirectTargets.map((target) => (
                            <option key={target.id} value={target.id}>
                              {target.label}
                            </option>
                          ))}
                        </select>
                      ) : null}
                      <button type="button" className="btn-ghost-dark support-action" onClick={() => onOpenThread(toThread(item))}>
                        Открыть
                      </button>
                      {inWork ? (
                        <button
                          type="button"
                          className="btn-ghost support-action"
                          disabled={pendingId === item.id}
                          onClick={() =>
                            void run(
                              item,
                              () => api.completeSupportTicket(item.id),
                              (row) => row?.status === 'done'
                            )
                          }
                        >
                          Выполнено
                        </button>
                      ) : null}
                    </div>
                  </article>
                )
              })}
            </section>
          )
        })}
      </div>
    </div>
  )
}
