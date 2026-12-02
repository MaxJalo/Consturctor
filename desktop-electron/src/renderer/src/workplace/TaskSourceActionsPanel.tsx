import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { UserProfile } from '../api/types'
import { onecGatewayInvokeArgs } from './userContext'
import {
  canActOnDocflowTask,
  docflowActionButtons,
  docflowKindOfContext,
  runDocflowAction,
  runTurboAction,
  turboActionButtons,
  type TurboUiAction
} from './taskSourceActions'
import type { TaskActionContext } from './taskSourceKind'
import { saveStoredTaskProgress } from './taskProgressStore'
import { DOCFLOW_KIND_LABEL, DOCFLOW_KIND_TONE, type DocflowActionSpec } from './docflowTaskKind'
import { defaultReworkDue, localDateInput } from '../components/agentfeed/docflowActions'
import { SpecPill } from './specV04Components'

const OPEN_CARD_LABEL = 'Карточка в 1С'

function splitDue(raw: string): { date: string; time: string } {
  const text = raw.trim()
  const iso = /^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}):(\d{2}))?/.exec(text)
  if (iso) return { date: iso[1], time: iso[2] ? `${iso[2]}:${iso[3]}` : '23:59' }
  const ru = /^(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}):(\d{2}))?/.exec(text)
  if (ru) return { date: `${ru[3]}-${ru[2]}-${ru[1]}`, time: ru[4] ? `${ru[4]}:${ru[5]}` : '23:59' }
  return { date: '', time: '23:59' }
}

function extractOldDue(text: string): string {
  const found = /старый срок:\s*(\d{2}\.\d{2}\.\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?)/i.exec(text)
  return found?.[1] || ''
}

function ruDue(raw: string): string {
  const parts = splitDue(raw)
  if (!parts.date) return raw.trim()
  const [year, month, day] = parts.date.split('-')
  return parts.time && parts.time !== '00:00' ? `${day}.${month}.${year} ${parts.time}` : `${day}.${month}.${year}`
}

export function TaskSourceActionsPanel({
  user,
  ctx,
  projectUrl,
  onCompleted
}: {
  user: UserProfile
  ctx: TaskActionContext | null
  projectUrl?: string
  onCompleted?: () => void
}): React.JSX.Element | null {
  const [busy, setBusy] = useState('')
  const [feedback, setFeedback] = useState('')
  const [feedbackIsError, setFeedbackIsError] = useState(false)
  const [pending, setPending] = useState<DocflowActionSpec | null>(null)
  const [comment, setComment] = useState('')
  const [due, setDue] = useState('')
  const [oldDue, setOldDue] = useState('')
  const [newDate, setNewDate] = useState('')
  const [newTime, setNewTime] = useState('23:59')
  const [requestText, setRequestText] = useState('')
  const [dueLoading, setDueLoading] = useState(false)
  const rowId = ctx?.rowId || ''
  const taskId = ctx?.refKey || ''
  const postpone =
    ctx?.kind === 'docflow' && docflowKindOfContext(ctx) === 'postpone' && canActOnDocflowTask(ctx)

  useEffect(() => {
    setPending(null)
    setComment('')
    setDue('')
    setOldDue('')
    setNewDate('')
    setNewTime('23:59')
    setRequestText('')
    setFeedback('')
    setFeedbackIsError(false)
  }, [rowId])

  useEffect(() => {
    if (!postpone || !taskId) return
    let alive = true
    setDueLoading(true)
    void api
      .invokeServerTool(
        'onec.docflow_task_action',
        onecGatewayInvokeArgs(user, { action: 'postpone_card', task_id: taskId }),
        30_000
      )
      .then((res) => {
        if (!alive) return
        const payload = res.ok && res.result && typeof res.result === 'object' ? (res.result as Record<string, unknown>) : {}
        const old = String(payload.old_due || '')
        const next = splitDue(String(payload.new_due || ''))
        const reason = String(payload.reason || '').trim()
        const description = String(payload.description || '').trim()
        setOldDue(old)
        if (next.date) {
          setNewDate(next.date)
          setNewTime(next.time)
        }
        setRequestText([description, reason && !description.includes(reason) ? `Причина: ${reason}` : ''].filter(Boolean).join('\n\n'))
        if (!res.ok) {
          setFeedback(res.error || 'Не удалось прочитать старый и новый срок')
          setFeedbackIsError(true)
        }
      })
      .catch((err: unknown) => {
        if (!alive) return
        setFeedback(err instanceof Error ? err.message : 'Не удалось прочитать старый и новый срок')
        setFeedbackIsError(true)
      })
      .finally(() => {
        if (alive) setDueLoading(false)
      })
    return () => {
      alive = false
    }
  }, [postpone, taskId, user])

  if (!ctx || ctx.kind === 'none' || ctx.kind === 'erp') return null

  const run = async (
    label: string,
    fn: () => Promise<{ ok: boolean; message: string }>,
    completesTask = false
  ): Promise<boolean> => {
    setBusy(label)
    setFeedback('')
    try {
      const result = await fn()
      setFeedback(result.message)
      setFeedbackIsError(!result.ok)
      if (result.ok && completesTask) onCompleted?.()
      return result.ok
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : 'Действие не выполнено')
      setFeedbackIsError(true)
      return false
    } finally {
      setBusy('')
    }
  }

  if (ctx.kind === 'docflow' && postpone) {
    const newDue = newDate ? `${newDate}T${newTime || '23:59'}` : ''
    const decide = (action: 'transfer' | 'refuse', label: string): void => {
      if (action === 'transfer' && !newDate) {
        setFeedback('Укажите новый срок')
        setFeedbackIsError(true)
        return
      }
      if (action === 'refuse' && !comment.trim()) {
        setFeedback('Напишите, почему в переносе отказано')
        setFeedbackIsError(true)
        return
      }
      void run(label, () => runDocflowAction(user, ctx, action, comment, action === 'transfer' ? newDue : ''), true)
    }
    return (
      <div className="task-source-actions">
        <h4 className="task-source-actions-title">
          Перенос срока
          <SpecPill tone={DOCFLOW_KIND_TONE.postpone}>{DOCFLOW_KIND_LABEL.postpone}</SpecPill>
        </h4>
        {requestText && requestText !== ctx.title ? <p className="task-source-feedback">{requestText}</p> : null}
        <div className="task-source-comment">
          <label>
            Старый срок
            <input value={dueLoading && !oldDue && !extractOldDue(ctx.title) ? 'Читаем…' : ruDue(oldDue || extractOldDue(ctx.title)) || '—'} readOnly />
          </label>
          <div className="task-postpone-when">
            <label>
              Новый срок
              <input type="date" value={newDate} disabled={Boolean(busy)} onChange={(event) => setNewDate(event.target.value)} />
            </label>
            <label>
              Время
              <input type="time" value={newTime} disabled={Boolean(busy)} onChange={(event) => setNewTime(event.target.value)} />
            </label>
          </div>
          <label htmlFor="task-postpone-comment">Ваш комментарий</label>
          <textarea
            id="task-postpone-comment"
            rows={3}
            value={comment}
            disabled={Boolean(busy)}
            placeholder="Комментарий к решению"
            onChange={(event) => setComment(event.target.value)}
          />
          <div className="task-source-actions-grid">
            <button type="button" className="spec-btn-launch" disabled={Boolean(busy)} onClick={() => decide('transfer', 'Перенести срок')}>
              {busy === 'Перенести срок' ? 'Отправляем…' : 'Перенести срок'}
            </button>
            <button
              type="button"
              className="spec-btn-outline task-source-btn-danger"
              disabled={Boolean(busy)}
              onClick={() => decide('refuse', 'Отказать в переносе')}
            >
              {busy === 'Отказать в переносе' ? 'Отправляем…' : 'Отказать в переносе'}
            </button>
          </div>
        </div>
        {feedback ? <p className={`task-source-feedback${feedbackIsError ? ' is-error' : ''}`}>{feedback}</p> : null}
      </div>
    )
  }

  if (ctx.kind === 'docflow') {
    const kind = docflowKindOfContext(ctx)
    const buttons = docflowActionButtons(ctx)
    const submitAction = (btn: DocflowActionSpec, note = '', nextDue = ''): void => {
      void run(btn.label, () => runDocflowAction(user, ctx, btn.id, note, nextDue), true).then((ok) => {
        if (!ok) return
        setPending(null)
        setComment('')
        setDue('')
      })
    }
    return (
      <div className="task-source-actions">
        <h4 className="task-source-actions-title">
          Действия 1С:Документооборот
          <SpecPill tone={DOCFLOW_KIND_TONE[kind]}>{DOCFLOW_KIND_LABEL[kind]}</SpecPill>
        </h4>
        {!canActOnDocflowTask(ctx) ? (
          <p className="task-source-feedback">Задача поставлена вами — отметку ставит исполнитель.</p>
        ) : null}
        {pending ? (
          <div className="task-source-comment">
            <label htmlFor="task-source-comment-input">Комментарий для «{pending.label}»</label>
            <textarea
              id="task-source-comment-input"
              rows={3}
              value={comment}
              disabled={Boolean(busy)}
              placeholder={
                pending.id === 'return'
                  ? 'Почему задача возвращена на доработку'
                  : '1С не примет этот результат без комментария'
              }
              onChange={(event) => setComment(event.target.value)}
            />
            {pending.needsDue ? (
              <label className="rework-modal-due">
                Срок исполнения
                <input
                  type="date"
                  value={due}
                  min={localDateInput()}
                  disabled={Boolean(busy)}
                  onChange={(event) => setDue(event.target.value)}
                />
              </label>
            ) : null}
            <div className="task-source-actions-grid">
              <button
                type="button"
                className={pending.tone === 'danger' ? 'spec-btn-danger' : 'spec-btn-launch'}
                disabled={Boolean(busy) || !comment.trim() || (Boolean(pending.needsDue) && !due)}
                onClick={() => submitAction(pending, comment, due)}
              >
                {busy === pending.label ? 'Отправляем…' : pending.label}
              </button>
              <button
                type="button"
                className="spec-btn-outline"
                disabled={Boolean(busy)}
                onClick={() => {
                  setPending(null)
                  setComment('')
                  setDue('')
                }}
              >
                Отмена
              </button>
            </div>
          </div>
        ) : (
          <div className="task-source-actions-grid">
            {buttons.map((btn) => (
              <button
                key={btn.id}
                type="button"
                disabled={Boolean(busy)}
                className={
                  btn.tone === 'primary'
                    ? 'spec-btn-launch'
                    : btn.tone === 'danger'
                      ? 'spec-btn-outline task-source-btn-danger'
                      : 'spec-btn-outline'
                }
                onClick={() => {
                  if (!btn.needsComment) {
                    submitAction(btn)
                    return
                  }
                  setComment('')
                  setDue(btn.needsDue ? defaultReworkDue() : '')
                  setPending(btn)
                }}
              >
                {busy === btn.label ? 'Отправляем…' : btn.label}
              </button>
            ))}
            <button
              type="button"
              disabled={Boolean(busy)}
              className="spec-btn-outline"
              onClick={() => void run(OPEN_CARD_LABEL, () => runDocflowAction(user, ctx, 'open_card'))}
            >
              {busy === OPEN_CARD_LABEL ? 'Открываем…' : OPEN_CARD_LABEL}
            </button>
          </div>
        )}
        {feedback ? (
          <p className={`task-source-feedback${feedbackIsError ? ' is-error' : ''}`}>{feedback}</p>
        ) : null}
      </div>
    )
  }

  const turboButtons = turboActionButtons({ taskUid: ctx.taskUid })
  return (
    <div className="task-source-actions">
      <h4 className="task-source-actions-title">Действия TurboProject</h4>
      <div className="task-source-actions-grid">
        {turboButtons.map((btn) => (
          <button
            key={btn.id}
            type="button"
            disabled={Boolean(busy)}
            className={btn.tone === 'primary' ? 'spec-btn-launch' : 'spec-btn-outline'}
            onClick={() =>
              void run(btn.label, async () => {
                const result = await runTurboAction(user, ctx, btn.id as TurboUiAction, { projectUrl })
                if (result.ok && btn.id === 'mark_done') {
                  saveStoredTaskProgress(ctx.rowId, 100)
                }
                return result
              })
            }
          >
            {busy === btn.label ? '…' : btn.label}
          </button>
        ))}
      </div>
      {feedback ? <p className="task-source-feedback">{feedback}</p> : null}
    </div>
  )
}
