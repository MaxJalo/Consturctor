import { useEffect, useState } from 'react'
import { api } from '../api/client'
import { DocflowReviewButtons } from '../components/agentfeed/DocflowActionsBlock'
import type { UserProfile } from '../api/types'
import { formatTaskVerdicts } from '../workplace/chatCheckDelivery'
import {
  forgetAssignmentCard,
  loadAssignmentCard,
  mapReviewToCheck,
  type AssignmentCard,
  type AssignmentTask
} from '../workplace/fetchDocflowAssignments'

export function CheckVerdictText({
  label,
  measure,
  fallback
}: {
  label: string
  measure: string
  fallback: string
}): React.JSX.Element {
  const [text, setText] = useState('Читаю вердикт…')

  useEffect(() => {
    const number = /[А-ЯA-Z]{2,}\d{2}-\d+/.exec(label)?.[0] || ''
    if (!number) {
      setText(fallback)
      return
    }
    let alive = true
    void api
      .getAssignmentReview(number)
      .then((review) => {
        if (!alive) return
        const verdict = review ? formatTaskVerdicts([mapReviewToCheck(review)], label, measure) : ''
        setText(verdict || fallback)
      })
      .catch(() => {
        if (alive) setText(fallback)
      })
    return () => {
      alive = false
    }
  }, [label, measure, fallback])

  return <div className="messenger-bubble-text">{text}</div>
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

function liveCheckId(task: AssignmentTask): string {
  if (fold(task.state).includes('принято проверяющим')) return ''
  return task.openCheckTaskId
}

function pickCheckTask(card: AssignmentCard, measure: string): AssignmentTask | null {
  const lines = card.assignment.lines.filter((line) => sameText(line.text, measure))
  const surnames = lines
    .map((line) => fold(line.executor).split(' ')[0] || '')
    .filter((name) => name.length > 2)
  const titled = card.tasks.filter((task) => sameText(task.title, measure))
  const byPerson = surnames.length
    ? card.tasks.filter((task) => surnames.some((name) => fold(task.performer).includes(name)))
    : []
  const pool = titled.length ? titled : byPerson
  if (pool.length) return pool.find((task) => liveCheckId(task)) || null
  const checks = card.tasks.filter((task) => liveCheckId(task))
  return checks.length === 1 ? checks[0] : null
}

function reviewRef(review: Record<string, unknown> | null): string {
  if (!review) return ''
  const ref = review.ref_key || review.target_id
  return typeof ref === 'string' ? ref.trim() : ''
}

function plainVerdict(text: string): string {
  const value = text.trim()
  if (!value) return ''
  if (/WORK_RESULT|TESTS:\s*PASS/i.test(value)) return ''
  if (value.startsWith('Проверяю задачу')) return ''
  if (value.startsWith('Агент ждёт')) return ''
  if (value.startsWith('Эта проверка остановлена')) return ''
  return value
}

export function ChatCheckActions({
  me,
  refKey,
  label,
  measure,
  verdictText = '',
  onChanged,
  onAccepted
}: {
  me: UserProfile
  refKey: string
  label: string
  measure: string
  /** Текст проверки в пузыре чата, если сохранённого вердикта ещё нет. */
  verdictText?: string
  onChanged: () => void
  onAccepted?: (checkTaskId: string) => void
}): React.JSX.Element | null {
  const [taskId, setTaskId] = useState('')
  const [step, setStep] = useState('')
  const [title, setTitle] = useState('')
  const [settled, setSettled] = useState(false)
  const [commentSeed, setCommentSeed] = useState('')

  useEffect(() => {
    let alive = true
    setSettled(false)
    setTaskId('')

    const applyCard = (card: AssignmentCard): void => {
      const found = pickCheckTask(card, measure)
      if (!found?.openCheckTaskId) {
        setTaskId('')
        setSettled(true)
        return
      }
      setSettled(false)
      setTaskId(found.openCheckTaskId)
      setStep(found.openCheckStep || 'Проверить исполнение')
      setTitle(found.openCheckName || 'Проверить исполнение')
    }

    const number = /[А-ЯA-Z]{2,}\d{2}-\d+/.exec(label)?.[0] || ''
    const protocol = label.startsWith('Протокол')

    void (async () => {
      let id = refKey
      if (!id && number && !protocol) {
        id = reviewRef(await api.getAssignmentReview(number))
      }
      if (id) {
        forgetAssignmentCard(id)
        const card = await loadAssignmentCard(me, id, { fresh: true })
        if (alive) applyCard(card)
        return
      }
      if (!protocol || !number) {
        if (alive) setSettled(true)
        return
      }
      const review = await api.getAssignmentReview(number)
      if (!alive || !review) {
        if (alive) setSettled(true)
        return
      }
      const lines = mapReviewToCheck(review).lines.filter((line) => line.action?.taskId)
      const matched = lines.filter((line) => measure && sameText(line.event, measure))
      const line = (matched[0] || (lines.length === 1 ? lines[0] : undefined))?.action
      if (!line?.taskId) {
        setSettled(true)
        return
      }
      setTaskId(line.taskId)
      setStep(line.step || 'Проверить исполнение')
      setTitle(line.title || 'Проверить исполнение')
    })().catch(() => {
      if (alive) setSettled(true)
    })
    return () => {
      alive = false
    }
  }, [me, refKey, label, measure])

  useEffect(() => {
    let alive = true
    const plain = plainVerdict(verdictText)
    const number = /[А-ЯA-Z]{2,}\d{2}-\d+/.exec(label)?.[0] || ''
    if (!number) {
      setCommentSeed(plain)
      return
    }
    void api
      .getAssignmentReview(number)
      .then((review) => {
        if (!alive) return
        const verdict = review ? formatTaskVerdicts([mapReviewToCheck(review)], label, measure) : ''
        setCommentSeed(verdict || plain)
      })
      .catch(() => {
        if (alive) setCommentSeed(plain)
      })
    return () => {
      alive = false
    }
  }, [label, measure, verdictText])

  if (settled || !taskId) return null

  return (
    <div className="messenger-check-actions">
      <DocflowReviewButtons
        taskId={taskId}
        closeAction="close"
        title={title || 'Проверить исполнение'}
        step={step || 'Проверить исполнение'}
        acceptLabel="Закрыть"
        commentSeed={commentSeed}
        onDone={(action) => {
          setSettled(true)
          setTaskId('')
          if ((action === 'close' || action === 'close_without_report') && taskId) onAccepted?.(taskId)
          if (refKey) forgetAssignmentCard(refKey)
          onChanged()
        }}
      />
    </div>
  )
}
