import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { api } from '../api/client'
import type { UserProfile } from '../api/types'
import {
  loadAssignmentCard,
  type AssignmentCard,
  type AssignmentTask,
  type AssignmentTaskStep
} from '../workplace/fetchDocflowAssignments'
import { formatSurnameInitials } from '../workplace/tileFilters'
import { onecGatewayInvokeArgs } from '../workplace/userContext'

export type TaskStageTarget = {
  id: string
  kind: string
  text: string
  number: string
  refKey: string
  statusLabel: string
  /** Карточка текущей задачи ДО. По ней берётся одна цепочка, а не весь документ. */
  taskId: string
  taskNumber: string
}

const GUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** Карточка поручения: только предмет «Поручения (ТД) …». Остальные документы идут общим маршрутом. */
export function taskRowStageTarget(row: {
  id: string
  title: string
  status: string
  sourceKind?: string
  documentTitle?: string
  taskName?: string
  process?: string
  targetId?: string
  refKey?: string
  taskNumber?: string
}): TaskStageTarget | null {
  if (row.sourceKind !== 'docflow') return null
  const blob = `${row.documentTitle || ''} ${row.process || ''} ${row.taskName || ''}`
  const number = /поручения\s*\(тд\)\s+(\S+)/i.exec(blob)?.[1]?.replace(/[.,;]+$/, '') || ''
  if (!number) return null
  const targetId = String(row.targetId || '').trim()
  const refKey = GUID_RE.test(targetId) ? targetId : ''
  const taskId = String(row.refKey || row.id || '').trim()
  return {
    id: row.id,
    kind: 'assignment',
    text: row.title,
    number,
    refKey,
    statusLabel: row.status,
    taskId,
    taskNumber: String(row.taskNumber || '').trim()
  }
}

export type TaskRouteTarget = {
  targetId: string
  targetType: string
  currentId: string
  taskNumber: string
  title: string
}

/** Предмет любой задачи документооборота: служебная, приказ, входящее и остальные. */
export function taskRouteTarget(row: {
  sourceKind?: string
  targetId?: string
  targetType?: string
  refKey?: string
  taskNumber?: string
  documentTitle?: string
}): TaskRouteTarget | null {
  if (row.sourceKind !== 'docflow') return null
  const targetId = String(row.targetId || '').trim()
  if (!GUID_RE.test(targetId)) return null
  return {
    targetId,
    targetType: String(row.targetType || '').trim(),
    currentId: String(row.refKey || '').trim(),
    taskNumber: String(row.taskNumber || '').trim(),
    title: String(row.documentTitle || '').trim()
  }
}

/** Весь маршрут документа в журнале: без текущей задачи, поэтому цепочка не обрезается. */
export function documentRouteTarget(targetId: string, targetType: string, title = ''): TaskRouteTarget | null {
  const id = String(targetId || '').trim()
  if (!GUID_RE.test(id)) return null
  return {
    targetId: id,
    targetType: String(targetType || '').trim(),
    currentId: '',
    taskNumber: '',
    title: String(title || '').trim()
  }
}

export function DocflowDocumentRoute({
  user,
  targetId,
  targetType,
  title
}: {
  user: UserProfile
  targetId: string
  targetType: string
  title?: string
}): React.JSX.Element | null {
  const target = documentRouteTarget(targetId, targetType, title)
  if (!target) return null
  return <TaskDocflowRoute user={user} target={target} />
}

/** Вкладки карточки журнала, как у задачи: документ и отдельный «Маршрут ДО». */
export function DocflowCardTabs({
  user,
  targetId,
  targetType,
  title,
  cardLabel,
  children
}: {
  user: UserProfile
  targetId: string
  targetType: string
  title?: string
  cardLabel: string
  children: React.ReactNode
}): React.JSX.Element {
  const [tab, setTab] = useState<'card' | 'route'>('card')
  useEffect(() => {
    setTab('card')
  }, [targetId])
  return (
    <>
      <div className="tasks-detail-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'card'}
          className={`tasks-detail-tab${tab === 'card' ? ' is-active' : ''}`}
          onClick={() => setTab('card')}
        >
          {cardLabel}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'route'}
          className={`tasks-detail-tab${tab === 'route' ? ' is-active' : ''}`}
          onClick={() => setTab('route')}
        >
          Маршрут ДО
        </button>
      </div>
      {tab === 'route' ? (
        <DocflowDocumentRoute user={user} targetId={targetId} targetType={targetType} title={title} />
      ) : (
        children
      )}
    </>
  )
}

type StageTone = 'run' | 'wait' | 'done' | 'back' | 'other'

type StageNode = {
  key: string
  title: string
  when: string
  meta: string
  comment: string
  tone: StageTone
  head: boolean
}

const TONE_COLOR: Record<StageTone, string> = {
  run: '#0969da',
  wait: '#9a6700',
  done: '#1a7f37',
  back: '#cf222e',
  other: '#656d76'
}

const TONE_LABEL: Record<StageTone, string> = {
  run: 'на исполнении',
  wait: 'проверка',
  done: 'сделано',
  back: 'возврат',
  other: 'служебный шаг'
}

function fold(value: string): string {
  return value.toLowerCase().replace(/ё/g, 'е').replace(/\s+/g, ' ').trim()
}

function stamp(value: string, withTime: boolean): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/.exec(value || '')
  if (!match || match[1] === '0001' || match[1] === '0000') return ''
  const date = `${match[3]}.${match[2]}.${match[1]}`
  if (!withTime || !match[4]) return date
  if (match[4] === '00' && match[5] === '00') return date
  if (match[4] === '23' && match[5] === '59') return date
  return `${date} ${match[4]}:${match[5]}`
}

function personLabel(value: string): string {
  const label = formatSurnameInitials(value)
  return !label || label === '—' ? '' : label
}

function stageTitle(step: AssignmentTaskStep): string {
  const named = step.step.trim()
  if (named) return named
  if (step.kind === 'check') return 'Проверить исполнение'
  if (step.kind === 'execute') return 'Исполнить'
  return step.name.trim() || 'Задача'
}

function stageTone(step: AssignmentTaskStep): StageTone {
  if (step.kind === 'other') return 'other'
  if (!step.executed) return step.kind === 'check' ? 'wait' : 'run'
  if (step.mark === 'ExecutedNegative') return 'back'
  return 'done'
}

function stageState(step: AssignmentTaskStep): string {
  if (step.kind === 'other') return step.executed ? 'Завершено' : 'В работе'
  if (!step.executed) return step.kind === 'check' ? 'Ждёт проверки' : 'На исполнении'
  if (step.mark === 'ExecutedNegative') return step.kind === 'check' ? 'Возврат' : 'Не выполнено'
  if (step.kind === 'check') return 'Принято'
  return 'Исполнено'
}

async function assignmentRefByNumber(user: UserProfile, number: string): Promise<string> {
  const response = await api.invokeServerTool(
    'onec.erp_assignments',
    onecGatewayInvokeArgs(user, { action: 'get', number, include_tasks: false, include_files: false }),
    90_000
  )
  if (!response.ok || !response.result || typeof response.result !== 'object') return ''
  const assignment = (response.result as Record<string, unknown>).assignment
  if (!assignment || typeof assignment !== 'object') return ''
  const row = assignment as Record<string, unknown>
  return String(row.ref_key || row.target_id || '').trim()
}

function kindRank(kind: string): number {
  if (kind === 'check') return 2
  if (kind === 'other') return 1
  return 0
}

function nodesFrom(task: AssignmentTask): { nodes: StageNode[]; partial: boolean } {
  const source = task.steps.length
    ? [...task.steps]
    : [
        {
          id: task.id,
          kind: 'execute',
          name: '',
          step: 'Исполнить',
          performer: task.performer,
          begin: task.begin,
          end: '',
          due: task.due,
          executed: task.executed,
          mark: '',
          comment: task.result
        }
      ]
  source.sort((left, right) => left.begin.localeCompare(right.begin) || kindRank(left.kind) - kindRank(right.kind))
  const headAt = source.reduce((found, step, index) => (!step.executed ? index : found), -1)
  const nodes = source.map((step, index) => {
    const when = stamp(step.begin, true)
    const due = stamp(step.due, false)
    const person = personLabel(step.performer)
    const state = stageState(step)
    const meta = [person, state, due ? `срок ${due}` : ''].filter(Boolean).join(' · ')
    const saved = task.comments.find(
      (item) =>
        item.comment.trim() &&
        item.begin === step.begin &&
        fold(item.step) === fold(step.step || stageTitle(step))
    )
    return {
      key: `${step.id || step.kind}-${index}`,
      title: stageTitle(step),
      when,
      meta,
      comment: step.comment.trim() || saved?.comment.trim() || '',
      tone: stageTone(step),
      head: index === headAt
    }
  })
  return { nodes, partial: task.steps.length === 0 }
}

function processKey(number: string): string {
  const value = number.trim()
  return value.length > 5 && /^\d{5}$/.test(value.slice(-5)) ? value.slice(0, -5) : ''
}

function chainsFor(card: AssignmentCard, task: TaskStageTarget): AssignmentTask[] {
  const taskId = task.taskId || task.id
  const byId = card.tasks.filter(
    (item) =>
      sameId(item.id, taskId) ||
      sameId(item.openCheckTaskId, taskId) ||
      sameId(item.openExecuteTaskId, taskId) ||
      item.steps.some((step) => sameId(step.id, taskId))
  )
  if (byId.length) return byId
  const key = processKey(task.taskNumber)
  if (key) {
    const byChain = card.tasks.filter((item) => item.chain === key)
    if (byChain.length) return byChain
  }
  if (card.tasks.length === 1) return card.tasks
  return []
}

function StageGraph({ nodes }: { nodes: StageNode[] }): React.JSX.Element {
  const [openKey, setOpenKey] = useState<string | null>(null)
  const tones = [...new Set(nodes.map((node) => node.tone))]
  return (
    <div className="stage-graph">
      {tones.length > 1 ? (
        <div className="stage-graph-legend">
          {tones.map((tone) => (
            <span key={tone}>
              <i style={{ background: TONE_COLOR[tone] }} />
              {TONE_LABEL[tone]}
            </span>
          ))}
        </div>
      ) : null}
      <ol className="stage-graph-list">
        {nodes.map((node) => {
          const open = openKey === node.key
          return (
            <li key={node.key} className={`stage-graph-row tone-${node.tone}${node.head ? ' is-head' : ''}${open ? ' is-open' : ''}`}>
              <button
                type="button"
                className="stage-graph-event"
                aria-expanded={open}
                title="Показать комментарий"
                onClick={() => setOpenKey(open ? null : node.key)}
              >
                <span className="stage-graph-title">
                  <b title={node.title}>{node.title}</b>
                  {node.when ? <time>{node.when}</time> : null}
                </span>
                {node.meta ? <span className="stage-graph-meta">{node.meta}</span> : null}
                {open ? (
                  <span className={`stage-graph-comment${node.comment ? '' : ' is-empty'}`}>
                    {node.comment || 'Комментария нет'}
                  </span>
                ) : null}
              </button>
            </li>
          )
        })}
      </ol>
    </div>
  )
}

export function TaskStagePanel({
  user,
  task,
  onClose,
  embedded = false
}: {
  user: UserProfile
  task: TaskStageTarget
  onClose?: () => void
  /** В карточке вкладки «Задачи»: без своей рамки и кнопки закрытия. */
  embedded?: boolean
}): React.JSX.Element {
  const [card, setCard] = useState<AssignmentCard | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const refKey = task.refKey.trim()
  const number = task.number.trim()
  const isProtocol = task.kind === 'protocol'

  useEffect(() => {
    if (!onClose) return
    const close = onClose
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape') return
      const target = event.target
      if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) return
      close()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => {
    if (isProtocol || (!refKey && !number)) {
      setCard(null)
      setLoading(false)
      setError('')
      return
    }
    let alive = true
    setLoading(true)
    setError('')
    setCard(null)
    void (async () => {
      let missed: unknown = null
      if (refKey) {
        try {
          const result = await loadAssignmentCard(user, refKey, { fresh: true })
          if (alive) setCard(result)
          return
        } catch (err) {
          missed = err
        }
      }
      if (!alive) return
      const id = number ? await assignmentRefByNumber(user, number) : ''
      if (!alive) return
      if (!id) {
        if (missed) throw missed
        setCard(null)
        return
      }
      const result = await loadAssignmentCard(user, id, { fresh: true })
      if (alive) setCard(result)
    })()
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось прочитать ход задачи')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [isProtocol, number, refKey, user])

  const chains = card ? chainsFor(card, task) : []
  const shownNumber = number || card?.assignment.number || ''

  const body = (
    <>
      <div className="task-stage-head">
        <div>
          <div className="task-stage-kicker">Ход задачи</div>
          {shownNumber ? <div className="task-stage-number">Поручение {shownNumber}</div> : null}
        </div>
        {onClose ? (
          <button type="button" className="task-stage-close" title="Закрыть" aria-label="Закрыть ход задачи" onClick={onClose}>
            <X size={16} aria-hidden />
          </button>
        ) : null}
      </div>
      {!embedded && task.text ? <p className="task-stage-text">{task.text}</p> : null}
      {isProtocol ? (
        <p className="task-stage-note">У задачи протокола нет цепочки исполнения и проверки в документообороте.</p>
      ) : loading ? (
        <p className="task-stage-note">Читаем этапы в Документообороте…</p>
      ) : error ? (
        <p className="task-stage-note is-error">{error}</p>
      ) : !card ? (
        <p className="task-stage-note">
          {embedded
            ? 'Карточка поручения в документообороте не найдена.'
            : 'Нет ссылки на карточку поручения. Двойной щелчок откроет его в журнале.'}
        </p>
      ) : !chains.length ? (
        <p className="task-stage-note">
          {card.tasks.length
            ? 'Ход этой задачи в документообороте не найден.'
            : card.note || 'По поручению в Документообороте нет задач.'}
        </p>
      ) : (
        <div className="task-stage-scroll">
          {chains.map((item) => {
            const graph = nodesFrom(item)
            return (
              <section key={item.id || item.title} className="task-stage-chain">
                {chains.length > 1 && item.title ? <h3>{item.title}</h3> : null}
                {item.state ? <p className="task-stage-state">{item.state}</p> : null}
                {graph.partial ? (
                  <p className="task-stage-note">Полная цепочка шагов не пришла — показан текущий этап.</p>
                ) : null}
                <StageGraph nodes={graph.nodes} />
              </section>
            )
          })}
        </div>
      )}
      {embedded ? null : (
        <p className="task-stage-hint">
          {task.kind === 'protocol' || !task.number.trim()
            ? 'Двойной щелчок откроет задачу на вкладке «Задачи».'
            : 'Двойной щелчок откроет поручение в документообороте.'}
        </p>
      )}
    </>
  )

  if (embedded) {
    return (
      <section className="task-stage-embed" aria-label="Ход задачи">
        {body}
      </section>
    )
  }

  return (
    <aside className="task-stage-panel" aria-label="Ход задачи">
      {body}
    </aside>
  )
}

type RouteStep = {
  id: string
  step: string
  name: string
  performer: string
  begin: string
  due: string
  executed: boolean
  mark: string
  comment: string
  state: string
}

function routeTitle(step: RouteStep): string {
  return step.step.trim() || step.name.trim() || 'Задача'
}

function routeTone(step: RouteStep): StageTone {
  const text = `${step.step} ${step.name}`.toLowerCase().replace(/ё/g, 'е')
  if (!step.executed) {
    if (/провер|соглас|утверд|контрол/.test(text)) return 'wait'
    return 'run'
  }
  if (step.mark === 'ExecutedNegative' || /отклон|возврат/.test(text)) return 'back'
  return 'done'
}

function routeState(step: RouteStep): string {
  // В этой базе state «Активен» стоит и у уже исполненной задачи. Для закрытого шага он врёт.
  if (step.executed) {
    if (step.mark === 'ExecutedNegative') return 'Возврат'
    return 'Исполнено'
  }
  if (step.state.trim()) return step.state.trim()
  return routeTone(step) === 'wait' ? 'Ждёт' : 'На исполнении'
}

function sameId(left: string, right: string): boolean {
  const a = left.trim().toLowerCase().replace(/[{}-]/g, '')
  const b = right.trim().toLowerCase().replace(/[{}-]/g, '')
  return Boolean(a) && a === b
}

function nodesFromRoute(steps: RouteStep[], currentId: string): StageNode[] {
  const headAt = steps.findIndex((step) => sameId(step.id, currentId))
  const openAt = steps.findIndex((step) => !step.executed)
  const head = headAt >= 0 ? headAt : openAt
  return steps.map((step, index) => {
    const person = personLabel(step.performer)
    const due = stamp(step.due, false)
    return {
      key: step.id || `route-${index}`,
      title: routeTitle(step),
      when: stamp(step.begin, true),
      meta: [person, routeState(step), due ? `срок ${due}` : ''].filter(Boolean).join(' · '),
      comment: step.comment,
      tone: routeTone(step),
      head: index === head
    }
  })
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function readSteps(payload: Record<string, unknown>): RouteStep[] {
  const raw = Array.isArray(payload.steps) ? payload.steps : []
  return raw.map((item) => {
    const row = asRecord(item)
    return {
      id: String(row.id || ''),
      step: String(row.step || ''),
      name: String(row.name || ''),
      performer: String(row.performer || ''),
      begin: String(row.begin || ''),
      due: String(row.due || ''),
      executed: row.executed === true,
      mark: String(row.mark || ''),
      comment: String(row.comment || ''),
      state: String(row.state || '')
    }
  })
}

/** Маршрут предмета любой задачи документооборота: те же этапы, что у поручения в чате. */
export function TaskDocflowRoute({
  user,
  target
}: {
  user: UserProfile
  target: TaskRouteTarget
}): React.JSX.Element {
  const [steps, setSteps] = useState<RouteStep[] | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    setSteps(null)
    void api
      .invokeServerTool(
        'onec.docflow_target_card',
        onecGatewayInvokeArgs(user, {
          action: 'route',
          target_id: target.targetId,
          target_type: target.targetType,
          task_id: target.currentId,
          task_number: target.taskNumber
        }),
        90_000
      )
      .then((response) => {
        if (!alive) return
        if (!response.ok) throw new Error(response.error || 'Не удалось прочитать маршрут')
        setSteps(readSteps(asRecord(response.result)))
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : 'Не удалось прочитать маршрут')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [target.currentId, target.taskNumber, target.targetId, target.targetType, user])

  const nodes = steps ? nodesFromRoute(steps, target.currentId) : []

  return (
    <section className="task-stage-embed" aria-label="Маршрут документа">
      <div className="task-stage-head">
        <div>
          <div className="task-stage-kicker">Маршрут</div>
          {target.title ? <div className="task-stage-number">{target.title}</div> : null}
        </div>
      </div>
      {loading ? (
        <p className="task-stage-note">Читаем маршрут в Документообороте…</p>
      ) : error ? (
        <p className="task-stage-note is-error">{error}</p>
      ) : !nodes.length ? (
        <p className="task-stage-note">По этому документу в документообороте нет задач маршрута.</p>
      ) : (
        <div className="task-stage-scroll">
          <StageGraph nodes={nodes} />
        </div>
      )}
    </section>
  )
}
