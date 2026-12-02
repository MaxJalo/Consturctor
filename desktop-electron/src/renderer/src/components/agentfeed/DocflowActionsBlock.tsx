import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../../api/client'
import type { UserProfile } from '../../api/types'
import { runDocflowAction, type DocflowUiAction } from '../../workplace/taskSourceActions'
import type { TaskActionContext } from '../../workplace/taskSourceKind'
import { defaultReworkDue, localDateInput, type AgentDocflowAction } from './docflowActions'

type RowState = { busy?: string; message?: string; error?: boolean; done?: boolean }

let profile: Promise<UserProfile> | null = null

function currentUser(): Promise<UserProfile> {
  profile ??= api.me(8_000).catch((err) => {
    profile = null
    throw err
  })
  return profile
}

function ReworkCommentModal({
  comment,
  due,
  busy,
  fromAgent = false,
  error,
  onComment,
  onDue,
  onCancel,
  onConfirm
}: {
  comment: string
  due: string
  busy: boolean
  fromAgent?: boolean
  error?: string
  onComment: (value: string) => void
  onDue: (value: string) => void
  onCancel: () => void
  onConfirm: () => void
}): React.JSX.Element {
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape' && !busy) onCancel()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [busy, onCancel])

  return createPortal(
    <div className="rework-modal" role="dialog" aria-modal="true" aria-labelledby="rework-modal-title">
      <button type="button" className="rework-modal-backdrop" aria-label="Закрыть" disabled={busy} onClick={onCancel} />
      <form
        className="rework-modal-card"
        onSubmit={(event) => {
          event.preventDefault()
          onConfirm()
        }}
      >
        <h3 id="rework-modal-title">Вернуть на доработку</h3>
        <p className="rework-modal-lead">
          {fromAgent
            ? 'Поле заполнено заключением агента. Поправьте текст, если нужно: вместе со сроком он попадёт исполнителю.'
            : 'Напишите, что нужно доработать, и выберите срок исполнения. Этот текст и дата попадут в задачу исполнителя.'}
        </p>
        <label className="rework-modal-due">
          Срок исполнения
          <input
            type="date"
            value={due}
            min={localDateInput()}
            required
            disabled={busy}
            onChange={(event) => onDue(event.target.value)}
          />
        </label>
        <textarea
          rows={8}
          value={comment}
          disabled={busy}
          autoFocus
          placeholder="Что нужно доработать"
          onChange={(event) => onComment(event.target.value)}
        />
        {error ? <p className="rework-modal-error">{error}</p> : null}
        <div className="rework-modal-actions">
          <button type="submit" className="closure-btn danger" disabled={busy || !comment.trim() || !due}>
            {busy ? 'Отправляем…' : 'Подтвердить'}
          </button>
          <button type="button" className="closure-btn" disabled={busy} onClick={onCancel}>
            Отмена
          </button>
        </div>
      </form>
    </div>,
    document.body
  )
}

function DueShiftModal({
  currentDue,
  due,
  busy,
  error,
  onDue,
  onCancel,
  onConfirm
}: {
  currentDue: string
  due: string
  busy: boolean
  error?: string
  onDue: (value: string) => void
  onCancel: () => void
  onConfirm: () => void
}): React.JSX.Element {
  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape' && !busy) onCancel()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [busy, onCancel])

  return createPortal(
    <div className="rework-modal" role="dialog" aria-modal="true" aria-labelledby="shift-due-title">
      <button type="button" className="rework-modal-backdrop" aria-label="Закрыть" disabled={busy} onClick={onCancel} />
      <form
        className="rework-modal-card"
        onSubmit={(event) => {
          event.preventDefault()
          onConfirm()
        }}
      >
        <h3 id="shift-due-title">Перенести срок</h3>
        <p className="rework-modal-lead">
          {currentDue
            ? `Сейчас у исполнителя срок ${currentDue}. Новая дата запишется в задачу и в строку поручения.`
            : 'Новая дата запишется в задачу исполнителя и в строку поручения.'}
        </p>
        <label className="rework-modal-due">
          Новый срок
          <input
            type="date"
            value={due}
            min={localDateInput()}
            required
            disabled={busy}
            autoFocus
            onChange={(event) => onDue(event.target.value)}
          />
        </label>
        {error ? <p className="rework-modal-error">{error}</p> : null}
        <div className="rework-modal-actions">
          <button type="submit" className="closure-btn primary" disabled={busy || !due}>
            {busy ? 'Переносим…' : 'Перенести срок'}
          </button>
          <button type="button" className="closure-btn" disabled={busy} onClick={onCancel}>
            Отмена
          </button>
        </div>
      </form>
    </div>,
    document.body
  )
}

function contextOf(item: AgentDocflowAction): TaskActionContext {
  return {
    kind: 'docflow',
    rowId: item.taskId,
    title: item.title,
    refKey: item.taskId,
    step: item.step,
    taskName: item.title,
    targetId: item.targetId
  }
}

export function DocflowActionRow({
  item,
  bare = false
}: {
  item: AgentDocflowAction
  /** Без шапки «поручение, задача»: строка уже стоит под задачей. */
  bare?: boolean
}): React.JSX.Element {
  const [state, setState] = useState<RowState>({})
  const [rework, setRework] = useState(false)
  const [comment, setComment] = useState('')
  const [due, setDue] = useState(defaultReworkDue())
  const openRework = (): void => {
    setComment(item.comment || item.reason)
    setDue(defaultReworkDue())
    setState({})
    setRework(true)
  }

  const run = async (label: string, action: DocflowUiAction, note = '', nextDue = ''): Promise<void> => {
    setState({ busy: label })
    try {
      const user = await currentUser()
      const result = await runDocflowAction(user, contextOf(item), action, note, nextDue)
      const done = action !== 'open_card' && result.ok
      setState({ message: result.message, error: !result.ok, done })
      if (done) setRework(false)
    } catch (err) {
      setState({ message: err instanceof Error ? err.message : 'Действие не выполнено', error: true })
    }
  }

  const busy = Boolean(state.busy)
  const recommendClose = item.action === 'close'
  return (
    <li className={`docflow-action-row${state.done ? ' done' : ''}${bare ? ' bare' : ''}`}>
      <div className="docflow-action-head">
        {bare ? null : (
          <strong>
            {item.assignment}
            {item.line ? `, ${item.line}` : ''}
          </strong>
        )}
        {item.performer && !bare ? <span className="docflow-action-performer">{item.performer}</span> : null}
        <span className={`docflow-action-advice ${recommendClose ? 'close' : 'return'}`}>
          {recommendClose ? 'Агент предлагает закрыть' : 'Агент предлагает вернуть'}
        </span>
      </div>
      {item.event && !bare ? <div className="docflow-action-event">{item.event}</div> : null}
      {item.reason ? <div className="docflow-action-reason">{item.reason}</div> : null}
      {state.done ? null : (
        <div className="docflow-action-buttons">
          <button
            type="button"
            className={`closure-btn${recommendClose ? ' primary' : ''}`}
            disabled={busy}
            onClick={() => void run('close', 'close')}
          >
            {state.busy === 'close' ? 'Отправляем…' : 'Закрыть'}
          </button>
          <button
            type="button"
            className={`closure-btn${recommendClose ? '' : ' danger'}`}
            disabled={busy}
            onClick={openRework}
          >
            Вернуть
          </button>
          <button
            type="button"
            className="closure-btn ghost"
            disabled={busy}
            onClick={() => void run('card', 'open_card')}
          >
            Карточка
          </button>
        </div>
      )}
      {rework && !state.done ? (
        <ReworkCommentModal
          comment={comment}
          due={due}
          busy={busy}
          fromAgent={Boolean(item.comment || item.reason)}
          error={state.error ? state.message : undefined}
          onComment={setComment}
          onDue={setDue}
          onCancel={() => setRework(false)}
          onConfirm={() => void run('return', 'return', comment, due)}
        />
      ) : null}
      {state.message ? (
        <div className={`docflow-action-message${state.error ? ' error' : ''}`}>{state.message}</div>
      ) : null}
    </li>
  )
}

/** Задача ещё у исполнителя: автор может закрыть её без его отчёта. */
export function DocflowWaitingRow({
  taskId,
  performer = ''
}: {
  taskId: string
  performer?: string
}): React.JSX.Element {
  const [state, setState] = useState<RowState>({})
  const [confirming, setConfirming] = useState(false)
  const [comment, setComment] = useState('')
  const busy = Boolean(state.busy)
  const ctx: TaskActionContext = { kind: 'docflow', rowId: taskId, title: '', refKey: taskId }

  const run = async (label: string, action: DocflowUiAction, note = ''): Promise<void> => {
    setState({ busy: label })
    try {
      const user = await currentUser()
      const result = await runDocflowAction(user, ctx, action, note)
      const done = action !== 'open_card' && result.ok
      setState(action === 'open_card' && result.ok ? {} : { message: result.message, error: !result.ok, done })
      if (done) setConfirming(false)
    } catch (err) {
      setState({ message: err instanceof Error ? err.message : 'Действие не выполнено', error: true })
    }
  }

  return (
    <li className={`docflow-action-row bare waiting${state.done ? ' done' : ''}`}>
      {state.done ? null : confirming ? (
        <div className="docflow-action-form">
          <div className="docflow-action-reason">
            Задача исполнителя{performer ? ` (${performer})` : ''} будет выполнена от вашего имени, исполнение — принято.
          </div>
          <textarea
            rows={2}
            value={comment}
            disabled={busy}
            placeholder="Комментарий (необязательно): почему закрываете без отчёта"
            onChange={(event) => setComment(event.target.value)}
          />
          <div className="docflow-action-buttons">
            <button
              type="button"
              className="closure-btn primary"
              disabled={busy}
              onClick={() => void run('close', 'close_without_report', comment)}
            >
              {state.busy === 'close' ? 'Закрываем…' : 'Закрыть задачу'}
            </button>
            <button type="button" className="closure-btn" disabled={busy} onClick={() => setConfirming(false)}>
              Отмена
            </button>
          </div>
        </div>
      ) : (
        <div className="docflow-action-buttons">
          <button
            type="button"
            className="closure-btn"
            disabled={busy || !taskId}
            title={taskId ? 'Закрыть задачу исполнителя и принять исполнение' : 'Нет UID задачи — запустите проверку заново'}
            onClick={() => setConfirming(true)}
          >
            Закрыть без отчёта
          </button>
          {taskId ? (
            <button type="button" className="closure-btn ghost" disabled={busy} onClick={() => void run('card', 'open_card')}>
              {state.busy === 'card' ? 'Открываем…' : 'Карточка'}
            </button>
          ) : null}
          <span className="docflow-action-wait">исполнитель ещё не отчитался в ДО</span>
        </div>
      )}
      {state.message ? (
        <div className={`docflow-action-message${state.error ? ' error' : ''}`}>{state.message}</div>
      ) : null}
    </li>
  )
}

/** Закрыть / вернуть на доработку в карточке поручения, пока задача в ДО не принята. */
function shiftDueSeed(currentDue: string): string {
  const day = currentDue.slice(0, 10)
  return /^\d{4}-\d{2}-\d{2}$/.test(day) && day >= localDateInput() ? day : defaultReworkDue()
}

function shownDue(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  return match ? `${match[3]}.${match[2]}.${match[1]}` : value
}

export function DocflowReviewButtons({
  taskId,
  closeAction,
  title = '',
  step = '',
  acceptLabel = 'Закрыть',
  commentSeed = '',
  executeTaskId = '',
  currentDue = '',
  assignmentId = '',
  lineNo = '',
  onDone
}: {
  taskId: string
  closeAction: 'close' | 'close_without_report'
  title?: string
  step?: string
  acceptLabel?: string
  /** Заключение агента: подставляется в комментарий возврата, человек может поправить. */
  commentSeed?: string
  /** Открытая задача исполнителя: её срок можно перенести, не закрывая задачу. */
  executeTaskId?: string
  currentDue?: string
  assignmentId?: string
  lineNo?: string
  onDone?: (action: DocflowUiAction) => void
}): React.JSX.Element {
  const [state, setState] = useState<RowState>({})
  const [rework, setRework] = useState(false)
  const [shifting, setShifting] = useState(false)
  const [note, setNote] = useState(commentSeed)
  const [noteEdited, setNoteEdited] = useState(false)
  const [due, setDue] = useState(defaultReworkDue())
  const [nextDue, setNextDue] = useState(shiftDueSeed(currentDue))
  const busy = Boolean(state.busy)
  useEffect(() => {
    if (!rework || noteEdited) return
    setNote(commentSeed)
  }, [commentSeed, noteEdited, rework])
  const openRework = (): void => {
    setNoteEdited(false)
    setNote(commentSeed)
    setDue(defaultReworkDue())
    setState({})
    setRework(true)
  }
  const ctx: TaskActionContext = {
    kind: 'docflow',
    rowId: taskId,
    title,
    refKey: taskId,
    step,
    taskName: title,
    executeTaskId,
    assignmentId,
    lineNo
  }

  const run = async (label: string, action: DocflowUiAction, text = '', dueValue = ''): Promise<void> => {
    setState({ busy: label })
    try {
      const user = await currentUser()
      const result = await runDocflowAction(user, ctx, action, text, dueValue)
      const done = result.ok && action !== 'shift_due'
      setState({ message: result.message, error: !result.ok, done })
      if (result.ok) {
        setRework(false)
        setShifting(false)
        onDone?.(action)
      }
    } catch (err) {
      setState({ message: err instanceof Error ? err.message : 'Действие не выполнено', error: true })
    }
  }

  if (state.done) {
    return (
      <div className="docflow-action-row bare done">
        {state.message ? <div className="docflow-action-message">{state.message}</div> : null}
      </div>
    )
  }

  return (
    <div className="docflow-action-row bare">
      <div className="docflow-action-buttons">
        <button
          type="button"
          className="closure-btn primary"
          disabled={busy || !taskId}
          title={
            closeAction === 'close_without_report'
              ? 'Закрыть задачу исполнителя и принять исполнение'
              : 'Принять исполнение'
          }
          onClick={() => void run('close', closeAction)}
        >
          {state.busy === 'close' ? 'Отправляем…' : acceptLabel}
        </button>
        {executeTaskId ? (
          <button
            type="button"
            className="closure-btn"
            disabled={busy}
            onClick={() => {
              setNextDue(shiftDueSeed(currentDue))
              setState({})
              setShifting(true)
            }}
          >
            Перенести срок
          </button>
        ) : null}
        <button type="button" className="closure-btn danger" disabled={busy || !taskId} onClick={openRework}>
          Вернуть на доработку
        </button>
      </div>
      {state.message && !rework ? (
        <div className={`docflow-action-message${state.error ? ' error' : ''}`}>{state.message}</div>
      ) : null}
      {rework ? (
        <ReworkCommentModal
          comment={note}
          due={due}
          busy={busy}
          fromAgent={Boolean(commentSeed.trim())}
          error={state.error ? state.message : undefined}
          onComment={(value) => {
            setNoteEdited(true)
            setNote(value)
          }}
          onDue={setDue}
          onCancel={() => setRework(false)}
          onConfirm={() => void run('return', 'return', note, due)}
        />
      ) : null}
      {shifting ? (
        <DueShiftModal
          currentDue={shownDue(currentDue)}
          due={nextDue}
          busy={busy}
          error={state.error ? state.message : undefined}
          onDue={setNextDue}
          onCancel={() => setShifting(false)}
          onConfirm={() => void run('shift', 'shift_due', '', nextDue)}
        />
      ) : null}
    </div>
  )
}

export function DocflowActionsBlock({ actions }: { actions: AgentDocflowAction[] }): React.JSX.Element | null {
  if (!actions.length) return null
  return (
    <section className="docflow-actions">
      <h4>Задачи в 1С:Документооборот — решение за вами</h4>
      <ul>
        {actions.map((item) => (
          <DocflowActionRow key={`${item.taskId}:${item.line}`} item={item} />
        ))}
      </ul>
    </section>
  )
}
