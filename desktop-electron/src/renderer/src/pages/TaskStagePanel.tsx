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

function sameText(left: string, right: string): boolean {
  const a = fold(left)
  const b = fold(right)
  if (!a || !b) return false
  if (a === b) return true
  const short = a.length <= b.length ? a : b
  const long = a.length <= b.length ? b : a
  return short.length >= 12 && long.includes(short)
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

function chainsFor(card: AssignmentCard, text: string): AssignmentTask[] {
  const matched = card.tasks.filter((item) => sameText(item.title, text))
  return matched.length ? matched : card.tasks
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
  onClose
}: {
  user: UserProfile
  task: TaskStageTarget
  onClose: () => void
}): React.JSX.Element {
  const [card, setCard] = useState<AssignmentCard | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const refKey = task.refKey.trim()
  const number = task.number.trim()
  const isProtocol = task.kind === 'protocol'

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key !== 'Escape') return
      const target = event.target
      if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) return
      onClose()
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
      let id = refKey
      if (!id) id = await assignmentRefByNumber(user, number)
      if (!alive) return
      if (!id) {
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

  const chains = card ? chainsFor(card, task.text) : []
  const matched = card ? card.tasks.filter((item) => sameText(item.title, task.text)).length : 0
  const showingAll = Boolean(card && task.text.trim() && matched === 0 && card.tasks.length > 1)
  const shownNumber = number || card?.assignment.number || ''

  return (
    <aside className="task-stage-panel" aria-label="Ход задачи">
      <div className="task-stage-head">
        <div>
          <div className="task-stage-kicker">Ход задачи</div>
          {shownNumber ? <div className="task-stage-number">Поручение {shownNumber}</div> : null}
        </div>
        <button type="button" className="task-stage-close" title="Закрыть" aria-label="Закрыть ход задачи" onClick={onClose}>
          <X size={16} aria-hidden />
        </button>
      </div>
      {task.text ? <p className="task-stage-text">{task.text}</p> : null}
      {isProtocol ? (
        <p className="task-stage-note">У задачи протокола нет цепочки исполнения и проверки в документообороте.</p>
      ) : loading ? (
        <p className="task-stage-note">Читаем этапы в Документообороте…</p>
      ) : error ? (
        <p className="task-stage-note is-error">{error}</p>
      ) : !card ? (
        <p className="task-stage-note">Нет ссылки на карточку поручения. Двойной щелчок откроет его в журнале.</p>
      ) : !chains.length ? (
        <p className="task-stage-note">
          {card.note || 'По поручению в Документообороте нет задач.'}
        </p>
      ) : (
        <div className="task-stage-scroll">
          {showingAll ? <p className="task-stage-note">В поручении несколько задач — показаны все.</p> : null}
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
      <p className="task-stage-hint">
        {task.kind === 'protocol' || !task.number.trim()
          ? 'Двойной щелчок откроет задачу на вкладке «Задачи».'
          : 'Двойной щелчок откроет поручение в документообороте.'}
      </p>
    </aside>
  )
}
