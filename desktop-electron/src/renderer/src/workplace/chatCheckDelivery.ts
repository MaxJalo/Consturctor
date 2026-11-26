import { agentClient } from '../api/agent'
import { api } from '../api/client'
import type { AgentEvent } from '../api/types'
import { splitAgentResult, type ClosureCheckAssignment, type ClosureCheckLine } from '../components/agentfeed/docflowActions'
import { mapReviewToCheck } from './fetchDocflowAssignments'

export interface ChatCheckDelivery {
  runId: string
  threadId: string
  peerId: string
  replyLabel: string
  replyText: string
  refKey: string
  clientId: string
}

const checkSlot = globalThis as typeof globalThis & {
  __orchChatChecks?: Map<string, ChatCheckDelivery>
  __orchChatCheckListener?: boolean
}
if (!checkSlot.__orchChatChecks) checkSlot.__orchChatChecks = new Map()
const pending = checkSlot.__orchChatChecks
let hooked = false

function clip(value: string, max: number): string {
  const text = value.trim()
  return text.length > max ? text.slice(0, max) : text
}

function answerOf(event: AgentEvent): string {
  const direct = String(event.answer || '').trim()
  if (direct) return direct
  const payload = event.payload
  return String(payload?.answer || payload?.text || event.text || '').trim()
}

function fold(value: string): string {
  return value.toLowerCase().replace(/ё/g, 'е').replace(/\s+/g, ' ').trim()
}

function sameText(left: string, right: string): boolean {
  const a = fold(left)
  const b = fold(right)
  if (!a || !b) return false
  if (a === b || a.includes(b) || b.includes(a)) return true
  return false
}

function assignmentNumber(label: string): string {
  return /[А-ЯA-Z]{2,}\d{2}-\d+/.exec(label)?.[0] || ''
}

function stripWorkProtocol(text: string): string {
  return text
    .replace(/^[ \t]*#{0,6}[ \t]*WORK[ _]?RESULT\b[^\n]*\n?/i, '')
    .replace(/\n*FILES:\s*\n(?:[ \t]*- .+\n?)*/gi, '\n')
    .replace(/\n*TESTS:\s*PASS\b[^\n]*/gi, '')
    .trim()
}

function lineVerdict(line: ClosureCheckLine): string {
  const head = [line.executor.trim(), line.conclusion.trim()].filter(Boolean).join(' — ')
  const body = line.comment.trim() || line.evidence.trim()
  return [head, body].filter(Boolean).join('\n\n')
}

/** Вердикт задачи из сохранённой проверки, без служебного WORK_RESULT. */
export function formatTaskVerdicts(
  assignments: ClosureCheckAssignment[],
  label: string,
  measure: string
): string {
  const number = assignmentNumber(label)
  const scoped = assignments.filter((item) => !number || item.number === number)
  const list = scoped.length ? scoped : assignments
  const blocks: string[] = []
  for (const assignment of list) {
    const lines = assignment.lines.filter((line) => line.conclusion.trim() || line.comment.trim())
    const matched = lines.filter((line) => measure && sameText(line.event, measure))
    const use = matched.length ? matched : lines
    for (const line of use) {
      const text = lineVerdict(line)
      if (text) blocks.push(text)
    }
  }
  return blocks.join('\n\n').trim()
}

function verdictFromAnswer(raw: string, item: ChatCheckDelivery): string {
  const split = splitAgentResult(raw)
  return formatTaskVerdicts(split.assignments, item.replyLabel, item.replyText)
}

function notify(item: ChatCheckDelivery, text: string, failed = false): void {
  window.dispatchEvent(
    new CustomEvent('orch-chat-check', {
      detail: {
        clientId: item.clientId,
        text,
        failed,
        peerId: item.peerId,
        threadId: item.threadId,
        replyLabel: item.replyLabel,
        replyText: item.replyText
      }
    })
  )
}

async function publish(item: ChatCheckDelivery, text: string): Promise<void> {
  const body = clip(text, 4000) || 'Агент закончил проверку без текста.'
  try {
    await api.chatCommand({
      type: 'send_message',
      client_id: item.clientId,
      thread_id: item.threadId.startsWith('dm:') ? '' : item.threadId,
      peer_id: item.peerId,
      text: body,
      file_ids: [],
      reply_label: clip(item.replyLabel, 160),
      reply_text: clip(item.replyText, 300),
      reply_kind: 'check',
      private: true
    })
    notify(item, body)
  } catch (err) {
    const message = err instanceof Error ? err.message : 'Не удалось отправить результат в чат'
    notify(item, message, true)
  }
}

async function verdictText(raw: string, item: ChatCheckDelivery): Promise<string> {
  const fromAnswer = verdictFromAnswer(raw, item)
  if (fromAnswer) return fromAnswer
  if (item.refKey) {
    const review = await api.getAssignmentReview(item.refKey).catch(() => null)
    const saved = review ? formatTaskVerdicts([mapReviewToCheck(review)], item.replyLabel, item.replyText) : ''
    if (saved) return saved
  }
  const split = splitAgentResult(raw)
  return stripWorkProtocol(split.text)
}

function finish(runId: string, text: string, asVerdict: boolean): void {
  const item = pending.get(runId)
  if (!item) return
  pending.delete(runId)
  const body = asVerdict ? verdictText(text, item) : Promise.resolve(text)
  void body.then((value) => publish(item, value))
}

function onAgentEvent(event: AgentEvent): void {
  if (event.type === 'run_adopted') {
    const requested = String(event.runId || '')
    const linked = String(event.linkedRunId || '')
    const item = pending.get(requested)
    if (item && linked && linked !== requested) {
      pending.delete(requested)
      pending.set(linked, item)
    }
    return
  }
  const runId = String(event.runId || '')
  const item = runId ? pending.get(runId) : undefined
  if (!item) return
  if (event.type === 'result') {
    finish(runId, answerOf(event), true)
    return
  }
  if (event.type === 'error') {
    finish(runId, String(event.message || 'Проверка не выполнена').trim() || 'Проверка не выполнена.', false)
    return
  }
  if (event.type === 'question' || event.type === 'hitl') {
    const note = 'Агент ждёт ваше решение в верхней панели. Итог проверки появится здесь.'
    notify(item, note)
    void publish(item, note)
  }
}

function ensureHook(): void {
  if (hooked || checkSlot.__orchChatCheckListener || !window.agent?.onEvent) return
  hooked = true
  checkSlot.__orchChatCheckListener = true
  agentClient.onEvent(onAgentEvent)
}

export function postChatCheck(item: ChatCheckDelivery, text: string): void {
  void publish(item, text)
}

export function pendingChatChecks(peerId: string): ChatCheckDelivery[] {
  if (!peerId) return []
  return [...pending.values()].filter((item) => item.peerId === peerId)
}

export function trackChatCheck(item: ChatCheckDelivery): void {
  if (!item.runId || !item.clientId || !item.peerId) return
  ensureHook()
  for (const [runId, previous] of [...pending.entries()]) {
    if (runId === item.runId) continue
    pending.delete(runId)
    const note = 'Эта проверка остановлена: запущена новая.'
    notify(previous, note)
    void publish(previous, note)
  }
  pending.set(item.runId, item)
}
