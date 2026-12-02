import { useEffect, useMemo, useState } from 'react'
import { api } from '../api/client'
import type {
  AppHealth,
  ChatThread,
  SupportTicketItem,
  ToolStatus,
  UserProfile,
  WorkflowHealthInfo
} from '../api/types'
import { HistoryWorkplace } from './HistoryWorkplace'
import { SettingsWorkplace } from './SettingsWorkplace'
import { TICKET_STATUS_LABEL } from './labels'
import { SupportDeskPage } from '../support/SupportDeskPage'
import { canOpenSupportDesk } from '../support/supportAdmins'
import { formatDueDate, supportStatusLabel } from '../support/supportStatus'
import { TodayWorkplace } from './WorkplaceBoard'
import { humanWhen, parseIso, windowFor } from '../utils/calendar'

function Head({
  title,
  count,
  badge
}: {
  title: string
  count?: number
  badge?: string
}): React.JSX.Element {
  return (
    <div className="wp-head">
      <div>
        <div className="wp-head-title-row">
          <h1 className="page-title">{title}</h1>
          {badge ? <span className="orch-badge">{badge}</span> : null}
          {count != null && <span className="wp-count">{count}</span>}
        </div>
      </div>
    </div>
  )
}

function ticketToThread(item: SupportTicketItem, meId: string): ChatThread {
  const mine = item.authorId === meId
  return {
    id: item.threadId,
    kind: 'support',
    title: mine ? item.assigneeFio || 'Поддержка' : item.authorFio || 'Поддержка',
    position: item.subject || item.authorPosition || 'Поддержка',
    preview: item.preview,
    lastMessageAt: item.queuedAt,
    unread: 0,
    pinned: true,
    peerId: mine ? item.assignedTo : item.authorId,
    activityStatus: '',
    online: false,
    ticketStatus: item.status,
    avatarUrl: null
  }
}

export function TodayTab({
  user,
  onOpenDecisions,
  onOpenMetrics,
  onOpenPassport,
  onRun,
  onOpenRun,
  onAskOrchestrator
}: {
  user: UserProfile
  onOpenDecisions: () => void
  onOpenMetrics: () => void
  onOpenPassport: (workflowId: string, title: string, tab?: 'info' | 'files' | 'results') => void
  onRun: (workflowId: string, title: string) => void
  onOpenRun: (workflowId: string, title: string, runId?: string) => void
  onAskOrchestrator: (message: string, appContext: string) => void
}): React.JSX.Element {
  return (
    <TodayWorkplace
      userId={user.id || ''}
      userFio={user.fio || ''}
      onOpenDecisions={onOpenDecisions}
      onOpenMetrics={onOpenMetrics}
      onOpenPassport={onOpenPassport}
      onRun={onRun}
      onOpenRun={onOpenRun}
      onAskOrchestrator={onAskOrchestrator}
    />
  )
}

export { DecisionsTab } from './DecisionsWorkplace'

export function HistoryTab({
  onOpenRun
}: {
  onOpenRun: (workflowId: string, title: string, runId?: string) => void
}): React.JSX.Element {
  return <HistoryWorkplace onOpenRun={onOpenRun} />
}

export function SettingsTab({
  user,
  onDiagnostics,
  onTickets,
  onFiles,
  onSupport,
  onOpenAgent,
  onOpenPassport,
  onOpenHistory
}: {
  user: UserProfile
  onDiagnostics: () => void
  onTickets: () => void
  onFiles: () => void
  onSupport: () => void
  onOpenAgent: (workflowId: string, title: string) => void
  onOpenPassport: (workflowId: string, title: string) => void
  onOpenHistory: (workflowId: string, title: string) => void
}): React.JSX.Element {
  return (
    <SettingsWorkplace
      user={user}
      onDiagnostics={onDiagnostics}
      onTickets={onTickets}
      onFiles={onFiles}
      onSupport={onSupport}
      onOpenAgent={onOpenAgent}
      onOpenPassport={onOpenPassport}
      onOpenHistory={onOpenHistory}
    />
  )
}

export function TicketsPage({
  user,
  onBack,
  onOpenThread
}: {
  user: UserProfile
  onBack: () => void
  onOpenThread: (thread: ChatThread) => void
}): React.JSX.Element {
  const desk = canOpenSupportDesk(user)
  const [items, setItems] = useState<SupportTicketItem[]>([])
  const [loading, setLoading] = useState(!desk)
  const [error, setError] = useState('')

  useEffect(() => {
    if (desk) return
    let alive = true
    void api
      .listMySupportTickets()
      .then((rows) => {
        if (!alive) return
        setItems(rows)
        setError('')
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось загрузить заявки')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [desk])

  if (desk) {
    return (
      <div className="wp-page">
        <button className="btn-ghost" type="button" onClick={onBack}>
          Назад
        </button>
        <SupportDeskPage me={user} onOpenThread={onOpenThread} />
      </div>
    )
  }

  return (
    <div className="wp-page">
      <button className="btn-ghost" type="button" onClick={onBack}>
        Назад к настройкам
      </button>
      <Head title="Журнал заявок" count={items.length} badge="мои обращения" />
      {error ? <div className="wp-banner wp-banner-warn">{error}</div> : null}
      <div className="wp-list">
        {loading ? <article className="wp-card">Загружаем заявки с сервера…</article> : null}
        {!loading && !items.length ? (
          <article className="wp-card">Заявок пока нет. Новое обращение создаётся кнопкой «Поддержка».</article>
        ) : null}
        {items.map((item) => (
          <article key={item.id} className="wp-card">
            <div className="wp-code">
              {item.category === 'bug' ? 'Ошибка' : 'Пожелание'}
              {' · '}
              {supportStatusLabel(item.status, item.assigneeFio) || TICKET_STATUS_LABEL[item.status] || item.status}
            </div>
            <h2>{item.subject || 'Без темы'}</h2>
            <p>{item.preview || 'Нет текста'}</p>
            {item.dueOn ? <p>Срок: {formatDueDate(item.dueOn)}</p> : null}
            <p>{item.queuedAt && parseIso(item.queuedAt) ? humanWhen(parseIso(item.queuedAt) as Date) : ''}</p>
            <div className="wp-actions">
              <button
                className="btn-primary"
                type="button"
                disabled={!item.threadId}
                onClick={() => onOpenThread(ticketToThread(item, user.id))}
              >
                Открыть диалог
              </button>
            </div>
          </article>
        ))}
      </div>
    </div>
  )
}

export function DiagnosticsPage({
  onBack,
  onOpenRun
}: {
  onBack: () => void
  onOpenRun: (workflowId: string, title: string, runId?: string) => void
}): React.JSX.Element {
  const [health, setHealth] = useState<AppHealth | null>(null)
  const [workflow, setWorkflow] = useState<WorkflowHealthInfo | null>(null)
  const [tools, setTools] = useState<ToolStatus[]>([])
  const [backendUrl, setBackendUrl] = useState('')
  const [failed, setFailed] = useState<
    { workflowId: string; title: string; runId: string; at: string; status: string }[]
  >([])
  const [period, setPeriod] = useState<'week' | 'month'>('week')
  const [reloadKey, setReloadKey] = useState(0)
  const [query, setQuery] = useState('')
  const [updatedAt, setUpdatedAt] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let alive = true
    const reload = async (): Promise<void> => {
      setLoading(true)
      try {
        const config = await window.api.getConfig()
        const win = windowFor(period, new Date())
        const [appHealth, wfHealth, onec, imap, turbo, board] = await Promise.all([
          api.getHealth().catch(() => null),
          api.getWorkflowHealth().catch(() => null),
          api.getToolStatus('onec').catch(() => null),
          api.getToolStatus('imap').catch(() => null),
          api.getToolStatus('turboproject').catch(() => null),
          api.getWorkflowBoard({ window_from: win.from, window_to: win.to }).catch(() => null)
        ])
        if (!alive) return
        setBackendUrl(config.backendUrl || '')
        setHealth(appHealth)
        setWorkflow(wfHealth)
        setTools([onec, imap, turbo].filter((item): item is ToolStatus => item != null))
        const rows = (board?.events || [])
          .filter((event) => {
            const status = (event.status || '').toLowerCase()
            return status === 'error' || status === 'needs_attention' || status === 'waiting_human'
          })
          .sort((left, right) => (right.startAt || '').localeCompare(left.startAt || ''))
          .slice(0, 20)
          .map((event) => ({
            workflowId: event.workflowId,
            title: event.title,
            runId: event.runId,
            at: event.startAt,
            status: event.status || ''
          }))
        setFailed(rows)
        setUpdatedAt(new Date().toISOString())
        setError('')
      } catch (err) {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось снять диагностику')
      } finally {
        if (alive) setLoading(false)
      }
    }
    void reload()
    return () => {
      alive = false
    }
  }, [period, reloadKey])

  const toolLabel: Record<string, string> = {
    onec: '1С',
    imap: 'Почта',
    turboproject: 'Turbo Project'
  }
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return failed
    return failed.filter((item) => `${item.title} ${item.workflowId} ${item.runId}`.toLowerCase().includes(q))
  }, [failed, query])
  const updatedStamp = updatedAt ? parseIso(updatedAt) : null

  return (
    <div className="wp-page wp-diag-page">
      <div className="wp-diag-toolbar">
        <button className="btn-ghost" type="button" onClick={onBack}>
          Назад к настройкам
        </button>
        <div className="wp-diag-toolbar-actions">
          <select className="wp-select" value={period} onChange={(event) => setPeriod(event.target.value as 'week' | 'month')}>
            <option value="week">Окно: неделя</option>
            <option value="month">Окно: месяц</option>
          </select>
          <input
            className="wp-search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Поиск по агенту / run id"
          />
        </div>
      </div>
      <Head title="Диагностика" badge={health?.status || (loading ? 'проверка' : 'нет ответа')} />
      <div className="wp-diag-toolbar">
        <p className="wp-sub">
          {updatedStamp ? `Обновлено: ${humanWhen(updatedStamp)}` : 'Состояние ещё не снималось'}
        </p>
        <button className="btn-primary" type="button" onClick={() => setReloadKey((v) => v + 1)} disabled={loading}>
          {loading ? 'Обновляем…' : 'Обновить'}
        </button>
      </div>
      {error ? <div className="wp-banner wp-banner-warn">{error}</div> : null}
      <section className="wp-card">
        <h2>Backend</h2>
        {loading ? <p>Снимаем состояние сервера…</p> : null}
        <div className="wp-diag-grid">
          <div className="wp-diag-kv">
            <span>Адрес</span>
            <strong>{backendUrl || 'не задан'}</strong>
          </div>
          <div className="wp-diag-kv">
            <span>ERP</span>
            <strong>{health ? (health.erpReachable ? `доступен · ${health.erpServer || '—'}` : 'недоступен') : 'нет ответа'}</strong>
          </div>
          <div className="wp-diag-kv">
            <span>LLM</span>
            <strong>{health?.llmProvider || 'нет данных'}</strong>
          </div>
          <div className="wp-diag-kv">
            <span>Workflows</span>
            <strong>
              {workflow
                ? workflow.ok
                  ? `ок${workflow.who ? ` · ${workflow.who}` : ''}`
                  : workflow.message || 'ошибка'
                : 'нет ответа'}
            </strong>
          </div>
        </div>
      </section>
      <section className="wp-card">
        <h2>Инструменты</h2>
        {!tools.length && !loading ? <p>Статусы инструментов недоступны.</p> : null}
        <div className="wp-diag-tools">
          {tools.map((item) => (
            <span key={item.name} className={`wp-diag-tool ${item.configured ? 'ok' : 'off'}`}>
              {toolLabel[item.name] || item.name}: {item.configured ? `подключен · ${item.mode}` : 'не настроен'}
            </span>
          ))}
        </div>
      </section>
      <section className="wp-card">
        <h2>Проблемные запуски</h2>
        {!filtered.length && !loading ? <p>В выбранном окне нет проблемных запусков.</p> : null}
        <div className="wp-list">
          {filtered.map((item) => (
            <article key={`${item.workflowId}-${item.runId}-${item.at}`} className="wp-card">
              <h2>{item.title}</h2>
              <p>
                <span className="wp-code">{item.status || 'ошибка'}</span> · {item.workflowId}
                {item.at ? ` · ${humanWhen(parseIso(item.at) || new Date(item.at))}` : ''}
              </p>
              <div className="wp-actions">
                <button
                  className="btn-primary wp-diag-run-btn"
                  type="button"
                  onClick={() => onOpenRun(item.workflowId, item.title, item.runId)}
                >
                  Открыть запуск
                </button>
              </div>
            </article>
          ))}
        </div>
      </section>
    </div>
  )
}
