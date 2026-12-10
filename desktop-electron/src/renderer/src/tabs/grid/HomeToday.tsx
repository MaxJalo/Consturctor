import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { FileText, Check } from 'lucide-react'
import { useReportError } from '../../components/ErrorToast'
import { api, type SuccessfulAgentResult } from '../../api/client'
import { useSedLive } from '../../sed/sedLive'
import { openWorkplaceTab } from '../../workplace/workplaceNav'
import { agentClient } from '../../api/agent'
import type { UserProfile } from '../../api/types'
import type { SpecMailRow } from '../../workplace/specV04DemoData'
import { mailPartyLabel } from '../../workplace/specV04Mappers'
import type { SpecSummaryTile } from '../../workplace/specV04Shell'

type TodayRow = {
  id: string
  title: string
  status: string
  deadline?: string
  source?: string
  tone?: 'overdue' | 'soon' | 'normal'
  documentId?: string
  taskId?: string
  canAccept?: boolean
}
import { useTodayPlanTimeline } from '../../workplace/useTodayPlanTimeline'
import { userGivenName } from '../../workplace/userContext'
import type { TodayPlanBlock } from './todayDemoData'

const DAY_START = 8
const DAY_END = 18
const PX = 48
/** Должен совпадать с animation-duration у .ht-wave i */
const TILE_WAVE_MS = 1200
const TILE_WAVE_STAGGER_MS = 160

function tileWaveDelays(): string[] {
  const elapsed = Date.now() % TILE_WAVE_MS
  return [0, 1, 2].map((index) => `${-elapsed + index * TILE_WAVE_STAGGER_MS}ms`)
}

/** Три точки в одной фазе на всех плитках: задержка считается от общих часов, а не от момента появления плитки. */
function TileWaveDots(): React.JSX.Element {
  const [delays] = useState(tileWaveDelays)
  return (
    <span className="ht-wave" aria-label="Загрузка">
      {delays.map((delay, index) => (
        <i key={index} style={{ animationDelay: delay }} />
      ))}
    </span>
  )
}

/** Один агент за день запускается несколько раз: на «Сегодня» остаётся только последний прогон и его файлы. */
function latestRunPerAgent(rows: SuccessfulAgentResult[]): SuccessfulAgentResult[] {
  const sorted = [...rows].sort((a, b) => Date.parse(b.finishedAt) - Date.parse(a.finishedAt))
  const seen = new Set<string>()
  const latest: SuccessfulAgentResult[] = []
  for (const item of sorted) {
    const key = (item.workflowId || item.agentTitle).trim() || item.id
    if (seen.has(key)) continue
    seen.add(key)
    latest.push(item)
  }
  return latest
}

export function TileArrow({ dir }: { dir: 'left' | 'right' }): React.JSX.Element {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden>
      <path
        d={dir === 'left' ? 'M10 3.5 L5.5 8 L10 12.5' : 'M6 3.5 L10.5 8 L6 12.5'}
        fill="none"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}

export function TodayTilesStrip({ children, watch }: { children: ReactNode; watch: string }): React.JSX.Element {
  const scroller = useRef<HTMLDivElement>(null)
  const [edges, setEdges] = useState({ overflow: false, left: false, right: false })

  const measure = useCallback(() => {
    const el = scroller.current
    if (!el) return
    const max = el.scrollWidth - el.clientWidth
    const overflow = max > 4
    const left = overflow && el.scrollLeft > 4
    const right = overflow && el.scrollLeft < max - 4
    setEdges((prev) => (prev.overflow === overflow && prev.left === left && prev.right === right ? prev : { overflow, left, right }))
  }, [])

  useLayoutEffect(() => {
    measure()
    const el = scroller.current
    if (!el) return
    const onScroll = (): void => measure()
    el.addEventListener('scroll', onScroll, { passive: true })
    const observer = new ResizeObserver(() => measure())
    observer.observe(el)
    return () => {
      el.removeEventListener('scroll', onScroll)
      observer.disconnect()
    }
  }, [measure, watch])

  const nudge = (dir: -1 | 1): void => {
    const el = scroller.current
    if (!el) return
    const tile = el.querySelector<HTMLElement>('.ht-metric')
    const step = (tile?.offsetWidth || 220) + 10
    el.scrollBy({ left: dir * step, behavior: 'smooth' })
  }

  return (
    <div className="ht-metrics-carousel">
      {edges.overflow ? (
        <button
          type="button"
          className="ht-metrics-arrow"
          aria-label="Предыдущие плитки"
          disabled={!edges.left}
          onClick={() => nudge(-1)}
        >
          <TileArrow dir="left" />
        </button>
      ) : null}
      <div className="ht-metrics" ref={scroller}>
        {children}
      </div>
      {edges.overflow ? (
        <button
          type="button"
          className="ht-metrics-arrow"
          aria-label="Следующие плитки"
          disabled={!edges.right}
          onClick={() => nudge(1)}
        >
          <TileArrow dir="right" />
        </button>
      ) : null}
    </div>
  )
}

function fmtHour(hour: number): string {
  const h = Math.floor(hour)
  const m = Math.round((hour - h) * 60) % 60
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
}

function initialsOf(name: string): string {
  const parts = name.replace(/[.]/g, ' ').split(/\s+/).filter(Boolean)
  if (!parts.length) return '?'
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return (parts[0][0] + (parts[1][0] || '')).toUpperCase()
}

function colorFor(seed: string): string {
  const colors = ['#3f3f46', '#1f4b3a', '#1e3a5f', '#5b3a29', '#3b2f4a', '#3f2f2a']
  let hash = 0
  for (const ch of seed) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0
  return colors[hash % colors.length]
}

function pillClass(status: string): string {
  if (/выполн|готово/i.test(status)) return 'ht-pill ht-pill-done'
  if (/нов/i.test(status)) return 'ht-pill ht-pill-new'
  if (/работ/i.test(status)) return 'ht-pill ht-pill-work'
  return 'ht-pill ht-pill-wait'
}

function toneOf(block: TodayPlanBlock): string {
  if (block.lane === 'lunch' || block.who === 'ai' || block.kind === 'reg') return 'violet'
  if (block.tone === 'mint' || block.tone === 'teal') return 'green'
  if (block.tone === 'orange' || block.tone === 'pink') return 'sand'
  return 'blue'
}

function plural(n: number, one: string, few: string, many: string): string {
  const n10 = n % 10
  const n100 = n % 100
  if (n10 === 1 && n100 !== 11) return `${n} ${one}`
  if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return `${n} ${few}`
  return `${n} ${many}`
}

function TodayMailList({
  rows,
  sent,
  onOpen
}: {
  rows: SpecMailRow[]
  sent: boolean
  onOpen: (mail: SpecMailRow) => void
}): React.JSX.Element {
  return (
    <div className="ht-rows">
      {rows.slice(0, 5).map((mail) => {
        const party = mailPartyLabel(mail) || (sent ? 'Без получателя' : 'Без отправителя')
        return (
          <button
            key={mail.id}
            type="button"
            className={`ht-mail ${mail.unread ? 'is-unread' : ''}`}
            onClick={() => onOpen(mail)}
          >
            <span className="ht-avatar" style={{ background: colorFor(party) }}>
              {initialsOf(party)}
            </span>
            <span className="ht-main">
              <span className="ht-mail-top">
                <span className="ht-title">{party}</span>
                <span className="ht-mail-meta">
                  <span className="ht-mail-status" title={mail.unread ? 'Не прочитано' : 'Прочитано'}>
                    {mail.unread ? (
                      <span className="ht-mail-unread" aria-label="Не прочитано" />
                    ) : (
                      <Check size={14} strokeWidth={2.5} className="ht-mail-read" aria-label="Прочитано" />
                    )}
                  </span>
                  <span className="ht-time">{mail.time}</span>
                </span>
              </span>
              <span className="ht-subject">{mail.subject}</span>
              {mail.preview || mail.bodyPreview ? (
                <span className="ht-preview">{mail.preview || mail.bodyPreview}</span>
              ) : null}
            </span>
          </button>
        )
      })}
    </div>
  )
}

export function HomeToday({
  user,
  periodDay,
  tiles,
  activeTileIds,
  onTile,
  mailRows,
  mailLoading,
  mailError,
  tasks,
  tasksLoading,
  tasksError,
  projects,
  onOpenMeetings,
  onOpenDecisions,
  onOpenMail,
  onOpenTask,
  onOpenRun,
  assignments
}: {
  user: UserProfile
  periodDay: Date
  tiles: SpecSummaryTile[]
  activeTileIds: string[]
  onTile: (id: string) => void
  mailRows: SpecMailRow[]
  mailLoading: boolean
  mailError: string
  tasks: TodayRow[]
  tasksLoading: boolean
  tasksError: string
  projects: TodayRow[]
  onOpenMeetings: () => void
  onOpenDecisions: () => void
  onOpenMail: (mail?: SpecMailRow) => void
  onOpenTask: (row: TodayRow) => void
  onOpenRun?: (workflowId: string, title: string, runId: string) => void
  assignments?: React.ReactNode
}): React.JSX.Element {
  const [scale, setScale] = useState(false)
  const [agentResults, setAgentResults] = useState<SuccessfulAgentResult[] | null>(null)
  const dayKey = `${periodDay.getFullYear()}-${periodDay.getMonth()}-${periodDay.getDate()}`

  useEffect(() => {
    let alive = true
    const load = (): void => {
      void api
        .listSuccessfulAgentResults()
        .then((rows) => {
          if (!alive) return
          const shown = rows.filter((item) => {
            const stamp = new Date(item.finishedAt)
            return (
              !Number.isNaN(stamp.getTime()) &&
              stamp.getFullYear() === periodDay.getFullYear() &&
              stamp.getMonth() === periodDay.getMonth() &&
              stamp.getDate() === periodDay.getDate()
            )
          })
          setAgentResults(latestRunPerAgent(shown))
        })
        .catch(() => {
          if (alive) setAgentResults([])
        })
    }
    setAgentResults(null)
    load()
    // Прогон заканчивается после открытия «Сегодня»: без этого файлы не появляются.
    const off = agentClient.onEvent((event) => {
      const type = String(event.type || '')
      if (type === 'result' || type === 'error' || type === 'files_updated') {
        window.setTimeout(load, 700)
      }
    })
    const timer = window.setInterval(load, 20_000)
    return () => {
      alive = false
      off()
      window.clearInterval(timer)
    }
  }, [dayKey, periodDay])
  useReportError(mailError)
  useReportError(tasksError)
  const sed = useSedLive()
  const sedLoading = !sed.loaded
  const sedTiles: SpecSummaryTile[] = [
    {
      id: 'sed-me',
      label: 'СЭД мне',
      value: sed.ok ? String(sed.summary.total_to_me) : '—',
      hint: sed.summary.overdue_count ? `просрочено ${sed.summary.overdue_count}` : 'задачи вам',
      loading: sedLoading
    },
    {
      id: 'sed-control',
      label: 'СЭД на контроле',
      value: sed.ok ? String(sed.summary.on_control) : '—',
      hint: 'веду я',
      loading: sedLoading
    }
  ]
  const sedRows: TodayRow[] = sed.tasks
    .filter((task) => task.tab === 'to_me')
    .map((task) => ({
      id: `sed:${task.id}`,
      title: task.title,
      status: task.tone === 'overdue' ? 'Просрочено' : task.tone === 'soon' ? 'Скоро срок' : 'Назначена',
      deadline: task.plan_due_at ? new Date(task.plan_due_at).toLocaleDateString('ru-RU') : '',
      source: 'СЭД',
      tone: task.tone,
      documentId: task.document_id,
      taskId: task.id,
      canAccept: task.can_accept
    }))
  const shownTiles = [...sedTiles, ...tiles]
  const shownTasks = [...sedRows, ...tasks]
  const taskListPending = sedRows.length === 0 && (tasksLoading || sedLoading)
  const plan = useTodayPlanTimeline(periodDay, { userId: user.id || '', fio: user.fio || '' })
  const now = new Date()
  const nowHour = now.getHours() + now.getMinutes() / 60
  const sameDay =
    periodDay.getFullYear() === now.getFullYear() &&
    periodDay.getMonth() === now.getMonth() &&
    periodDay.getDate() === now.getDate()

  const agenda = useMemo(() => {
    const items = [...plan.meetingBlocks, plan.lunchBlock].filter(Boolean)
    return items.sort((a, b) => a.startHour - b.startHour)
  }, [plan.lunchBlock, plan.meetingBlocks])
  const agentCount = plan.aiBlocks.length

  const next = agenda.find((item) => item.startHour > nowHour)
  const inboxMail = useMemo(() => mailRows.filter((row) => row.direction !== 'sent'), [mailRows])
  const sentMail = useMemo(() => mailRows.filter((row) => row.direction === 'sent'), [mailRows])
  const unread = mailRows.filter((row) => row.unread && row.direction !== 'sent').length
  const workCount = tasks.length + sedRows.length
  const lede = next
    ? `Дальше в ${fmtHour(next.startHour)} — ${next.title}. В работе ${plural(workCount, 'задача', 'задачи', 'задач')} и ${plural(unread, 'непрочитанное письмо', 'непрочитанных письма', 'непрочитанных писем')}.`
    : `На этот день ${plural(agenda.length, 'событие', 'события', 'событий')} в плане. В работе ${plural(workCount, 'задача', 'задачи', 'задач')} и ${plural(unread, 'непрочитанное письмо', 'непрочитанных письма', 'непрочитанных писем')}.`

  const focusIds = activeTileIds.filter((id) => id !== 'all')
  const focusEvents = focusIds.includes('ev')
  const focusTasks = focusIds.some((id) => id === 'onec' || id === 'onec-from-me')
  const focusMail = focusIds.includes('outlook')

  return (
    <div className="home-today">
      <header className="ht-hello">
        <div>
          <h1>Добрый день, {userGivenName(user.fio || '')}</h1>
          <p>{user.position || user.role || 'Оркестратор должности'}</p>
        </div>
      </header>
      <p className="ht-lede">{lede}</p>

      <TodayTilesStrip watch={shownTiles.map((tile) => `${tile.id}:${tile.loading ? 1 : 0}`).join(',')}>
        {assignments}
        {shownTiles.map((tile) => {
          const active = focusIds.includes(tile.id) || (tile.id === 'onec' && focusIds.includes('onec-from-me'))
          return (
            <button
              key={tile.id}
              type="button"
              className={`ht-metric ${active ? 'is-on' : ''} ${!tile.loading && tile.value === '—' ? 'is-empty' : ''} ${tile.id === 'sed-me' && sed.ok && sed.summary.overdue_count > 0 ? 'is-overdue' : ''}`}
              title={tile.tooltip || tile.label}
              aria-busy={tile.loading || undefined}
              onClick={() => {
                if (tile.id === 'sed-me') openWorkplaceTab('sed', { sedSection: 'tasks' })
                else if (tile.id === 'sed-control') openWorkplaceTab('sed', { sedSection: 'tasks' })
                else onTile(tile.id)
              }}
            >
              <span className="ht-metric-value">{tile.loading ? <TileWaveDots /> : tile.value}</span>
              <span className="ht-metric-label">{tile.label}</span>
              <span className="ht-metric-hint">{active ? 'фильтр включён' : tile.hint}</span>
            </button>
          )
        })}
      </TodayTilesStrip>

      {focusIds.length ? (
        <div className="ht-filter">
          <span>Показан фильтр по выбранной плитке</span>
          <button type="button" onClick={() => onTile('day')}>
            Показать всё
          </button>
        </div>
      ) : null}

      <div className="ht-board">
        <div className="ht-stack">
          {!focusTasks && !focusMail ? (
            <section className="ht-card">
              <div className="ht-card-h">
                <h2>План на день</h2>
                <button className="ht-text" type="button" onClick={() => setScale((value) => !value)}>
                  {scale ? 'Списком' : 'Шкалой'}
                </button>
              </div>
              {plan.meetingsError ? <p className="ht-note">{plan.meetingsError}</p> : null}
              {plan.loading ? <p className="ht-note">Загружаем календарь…</p> : null}
              {scale ? (
                <DayScale blocks={agenda} nowHour={sameDay ? nowHour : null} />
              ) : (
                <Agenda blocks={agenda} nowHour={sameDay ? nowHour : null} onOpenMeetings={onOpenMeetings} />
              )}
              {agentCount ? (
                <p className="ht-note">
                  Регламентных запусков сегодня: {agentCount}. Почасовые срабатывания в план не выводятся.
                </p>
              ) : null}
            </section>
          ) : null}

          {!focusEvents && !focusTasks ? (
            <section className="ht-card ht-card-mail">
              <div className="ht-card-h">
                <h2>Письма Outlook</h2>
                <button className="ht-text" type="button" onClick={() => onOpenMail()}>
                  Все
                </button>
              </div>
              {mailLoading ? <p className="ht-note">Загружаем почту…</p> : null}
              <div className="ht-mail-split">
                <section aria-label="Входящие">
                  <h3 className="ht-mail-dir">Входящие</h3>
                  {!mailLoading && !inboxMail.length ? <p className="ht-note">Входящих за этот день нет</p> : null}
                  <TodayMailList rows={inboxMail} sent={false} onOpen={onOpenMail} />
                </section>
                <section aria-label="Исходящие">
                  <h3 className="ht-mail-dir">Исходящие</h3>
                  {!mailLoading && !sentMail.length ? <p className="ht-note">Исходящих за этот день нет</p> : null}
                  <TodayMailList rows={sentMail} sent onOpen={onOpenMail} />
                </section>
              </div>
            </section>
          ) : null}

          {!focusTasks && !focusMail ? (
            <section className="ht-card">
              <div className="ht-card-h">
                <h2>Предстоящие события</h2>
                <button className="ht-text" type="button" onClick={onOpenMeetings}>
                  Все
                </button>
              </div>
              {!agenda.length ? <p className="ht-note">Нет событий на выбранный день</p> : null}
              <div className="ht-rows">
                {agenda
                  .filter((item) => item.lane !== 'lunch' && item.kind !== 'reg')
                  .map((item) => (
                    <button key={item.id} type="button" className="ht-event" onClick={onOpenMeetings}>
                      <span className="ht-time">{fmtHour(item.startHour)}</span>
                      <span className="ht-main">
                        <span className="ht-title">{item.title}</span>
                        <span className="ht-preview">
                          {fmtHour(item.startHour)}–{fmtHour(item.endHour)}
                          {item.subtitle ? ` · ${item.subtitle}` : ''}
                        </span>
                      </span>
                    </button>
                  ))}
              </div>
            </section>
          ) : null}
        </div>

        <div className="ht-stack">
          {!focusEvents && !focusMail ? (
            <section className="ht-card">
              <div className="ht-card-h">
                <h2>Задачи на сегодня</h2>
                <span className="ht-quiet">{taskListPending ? '…' : shownTasks.length}</span>
              </div>
              {!taskListPending && !shownTasks.length ? <p className="ht-note">Нет задач на этот день</p> : null}
              <div className="ht-rows">
                {shownTasks.slice(0, 8).map((task) => (
                  <button
                    key={task.id}
                    type="button"
                    className={`ht-task${task.tone === 'overdue' ? ' is-overdue' : task.tone === 'soon' ? ' is-soon' : ''}`}
                    onClick={() => {
                      if (task.documentId) openWorkplaceTab('sed', { sedDocumentId: task.documentId })
                      else onOpenTask(task)
                    }}
                  >
                    <span className="ht-main">
                      <span className="ht-title">{task.title}</span>
                      <span className="ht-preview">
                        {task.source || 'Задача'}
                        {task.deadline && task.deadline !== '—' ? (
                          <span className={task.tone === 'overdue' ? 'ht-due is-overdue' : task.tone === 'soon' ? 'ht-due is-soon' : 'ht-due'}>
                            {` · ${task.deadline}`}
                          </span>
                        ) : null}
                      </span>
                    </span>
                    <span className="ht-task-side">
                      {task.canAccept && task.taskId ? (
                        <span
                          role="button"
                          tabIndex={0}
                          className="ht-ack"
                          onClick={(event) => {
                            event.stopPropagation()
                            void api.sedAccept(task.taskId || '')
                          }}
                          onKeyDown={(event) => {
                            if (event.key !== 'Enter') return
                            event.stopPropagation()
                            void api.sedAccept(task.taskId || '')
                          }}
                        >
                          Принять
                        </span>
                      ) : null}
                      <span className={pillClass(task.status)}>{task.status}</span>
                    </span>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          {projects.length && !focusEvents && !focusMail ? (
            <section className="ht-card">
              <div className="ht-card-h">
                <h2>Проектные задачи</h2>
                <span className="ht-quiet">{projects.length}</span>
              </div>
              <div className="ht-rows">
                {projects.slice(0, 6).map((task) => (
                  <button key={task.id} type="button" className="ht-task" onClick={() => onOpenTask(task)}>
                    <span className="ht-main">
                      <span className="ht-title">{task.title}</span>
                      <span className="ht-preview">Turbo · {task.deadline || 'без срока'}</span>
                    </span>
                    <span className={pillClass(task.status)}>{task.status}</span>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          {!focusEvents && !focusMail ? (
            <section className="ht-card">
              <div className="ht-card-h">
                <h2>Подготовленные решения</h2>
                <span className="ht-quiet">{agentResults ? agentResults.length : '…'}</span>
              </div>
              {agentResults === null ? <p className="ht-note">Загружаем результаты агентов…</p> : null}
              {agentResults && !agentResults.length ? (
                <p className="ht-note">Нет успешных результатов агентов за выбранный день</p>
              ) : null}
              <div className="ht-rows">
                {(agentResults ?? []).map((item) => {
                  return (
                    <div key={`${item.source}:${item.id}`} className="ht-result">
                      <button
                        type="button"
                        className="ht-result-main"
                        onClick={() => {
                          if (item.workflowId && onOpenRun) onOpenRun(item.workflowId, item.agentTitle, item.id)
                          else onOpenDecisions()
                        }}
                      >
                        <span className="ht-title">{item.agentTitle}</span>
                        <span className="ht-preview">{item.result}</span>
                      </button>
                      {item.files.length ? (
                        <span className="ht-result-files">
                          {item.files.map((file) => (
                            <button
                              key={file.id || file.name}
                              type="button"
                              className="ht-result-file"
                              title={file.name}
                              aria-label={`Скачать ${file.name}`}
                              onClick={() => void api.download(file.downloadUrl, file.name)}
                            >
                              <FileText size={16} aria-hidden />
                            </button>
                          ))}
                        </span>
                      ) : null}
                    </div>
                  )
                })}
              </div>
            </section>
          ) : null}
        </div>
      </div>
    </div>
  )
}

function Agenda({
  blocks,
  nowHour,
  onOpenMeetings
}: {
  blocks: TodayPlanBlock[]
  nowHour: number | null
  onOpenMeetings: () => void
}): React.JSX.Element {
  const nodes: React.ReactNode[] = []
  let placed = nowHour == null
  const marker =
    nowHour == null ? null : (
      <div className="ht-now" key="now">
        <span>Сейчас</span>
        <i />
        <b>{fmtHour(nowHour)}</b>
      </div>
    )
  for (const item of blocks) {
    if (!placed && marker && item.startHour >= (nowHour as number)) {
      nodes.push(marker)
      placed = true
    }
    const state =
      nowHour == null ? '' : nowHour >= item.endHour ? 'is-past' : nowHour >= item.startHour ? 'is-now' : ''
    nodes.push(
      <button key={item.id} type="button" className={`ht-agenda ${state}`} onClick={onOpenMeetings}>
        <span className="ht-agenda-time">{fmtHour(item.startHour)}</span>
        <span className={`ht-agenda-body tone-${toneOf(item)}`}>
          <span className="ht-agenda-top">
            <span className="ht-agenda-title">{item.title}</span>
            <span className="ht-tag">{item.who === 'ai' ? 'Агент' : 'Календарь'}</span>
          </span>
          <span className="ht-preview">
            {fmtHour(item.startHour)}–{fmtHour(item.endHour)}
            {item.subtitle ? ` · ${item.subtitle}` : ''}
          </span>
        </span>
      </button>
    )
  }
  if (!placed && marker) nodes.push(marker)
  return <div className="ht-agenda-list">{nodes}</div>
}

function DayScale({ blocks, nowHour }: { blocks: TodayPlanBlock[]; nowHour: number | null }): React.JSX.Element {
  const hours = Array.from({ length: DAY_END - DAY_START + 1 }, (_, index) => DAY_START + index)
  const span = DAY_END - DAY_START
  return (
    <div className="ht-scale" style={{ ['--px' as string]: `${PX}px`, ['--h' as string]: `${span * PX}px` }}>
      <div>
        <div className="ht-scale-spacer" />
        <div className="ht-scale-hours">
          {hours.map((hour) => (
            <span key={hour} style={{ top: `calc(${hour - DAY_START} * var(--px))` }}>
              {String(hour).padStart(2, '0')}:00
            </span>
          ))}
        </div>
      </div>
      <div>
        <div className="ht-lane-labels">
          <span>Календарь</span>
          <span>Агенты</span>
        </div>
        <div className="ht-lanes">
          {nowHour != null && nowHour >= DAY_START && nowHour <= DAY_END ? (
            <div className="ht-scale-now" style={{ top: `calc(${nowHour - DAY_START} * var(--px))` }} />
          ) : null}
          {(['calendar', 'agent'] as const).map((lane) => (
            <div key={lane} className="ht-lane">
              {blocks
                .filter((item) => (lane === 'agent' ? item.who === 'ai' : item.who !== 'ai'))
                .map((item) => (
                  <div
                    key={item.id}
                    className={`ht-block tone-${toneOf(item)}`}
                    style={{
                      top: `calc(${Math.max(0, item.startHour - DAY_START)} * var(--px) + 2px)`,
                      height: `calc(${Math.max(0.4, item.endHour - item.startHour)} * var(--px) - 4px)`
                    }}
                  >
                    <span>{fmtHour(item.startHour)}</span>
                    <strong>{item.title}</strong>
                  </div>
                ))}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
