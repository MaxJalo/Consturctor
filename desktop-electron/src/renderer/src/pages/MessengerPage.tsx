import { useEffect, useMemo, useRef, useState } from 'react'
import { Bot, CalendarClock, Check, ChevronDown, ChevronLeft, ChevronRight, CircleCheck, CornerUpLeft, Paperclip, Pencil, RotateCcw, Trash2, X } from 'lucide-react'
import { api, parseChatMessage, scheduleDraftFromRecord } from '../api/client'
import { agentShareFromBoard, encodeAgentMessage } from '../api/chatCodec'
import { loadUserAvatar } from '../api/avatars'
import wallpaperUrl from '../assets/chat/wallpaper.png'
import type {
  AgentSharePayload,
  BoardAgent,
  ChatAttachment,
  ChatMessage,
  ChatThread,
  UserProfile,
  WorkflowRecord
} from '../api/types'
import { triggerChipLabel } from './AgentSchedulePage'
import { canOpenSupportDesk } from '../support/supportAdmins'
import { attachDocflowFiles, readUploadFile } from '../workplace/docflowDocumentCreate'
import { runDocflowAction } from '../workplace/taskSourceActions'
import { requestAssignmentFocus } from '../workplace/assignmentFocus'
import { forgetAssignmentCard, loadAssignmentCard } from '../workplace/fetchDocflowAssignments'
import { openWorkplaceTab } from '../workplace/workplaceNav'
import {
  buildPeerTaskCheckMessage,
  CLOSURE_AGENT_TITLE,
  resolveClosureAgentWorkflowId
} from '../workplace/assignmentClosureAgent'
import { ChatCheckActions, CheckVerdictText } from './ChatCheckActions'
import { TaskStagePanel } from './TaskStagePanel'
import { pendingChatChecks, postChatCheck, trackChatCheck } from '../workplace/chatCheckDelivery'
import { onecGatewayInvokeArgs } from '../workplace/userContext'
import { useRuns } from '../store/runs'
import { localizeStatusText } from '../utils/statusText'
import './messengerActions.css'

interface MessengerPageProps {
  thread: ChatThread
  me: UserProfile
  onThreadChange: (thread: ChatThread) => void
  onOpenAgent: (workflowId: string, title: string) => void
  onBack?: () => void
}

interface PeerTask {
  id: string
  kind: string
  text: string
  due: string
  number: string
  refKey: string
  docflowTaskId: string
  statusLabel: string
  role: 'author' | 'executor'
  reported: boolean
}

interface TaskReply {
  label: string
  text: string
}

function dueLabel(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value || '')
  if (!match) return 'без срока'
  return `до ${match[3]}.${match[2]}.${match[1]}`
}

function assignmentNumberFromQuote(label: string): string {
  const match = /^Поручение\s+(\S+)\s+·/.exec((label || '').trim())
  return match?.[1] || ''
}

function quoteNumber(label: string): string {
  const match = /^(?:Поручение|Протокол)\s+(\S+)\s+·/.exec((label || '').trim())
  return match?.[1] || ''
}

function dueFromQuote(label: string): string {
  const match = /до\s+(\d{2})\.(\d{2})\.(\d{4})/.exec(label || '')
  if (!match) return ''
  return `${match[3]}-${match[2]}-${match[1]}`
}

function isAgentReport(message: ChatMessage): boolean {
  if (message.replyKind === 'check') return true
  return /WORK_RESULT|TESTS:\s*PASS/i.test(message.text)
}

function analysisReady(message: ChatMessage): boolean {
  if (message.receipt === 'sending' || message.receipt === 'failed') return false
  const text = message.text.trim()
  if (!text || text.startsWith('Проверяю задачу')) return false
  if (text.startsWith('Агент ждёт ваше решение')) return false
  if (text.startsWith('Эта проверка остановлена')) return false
  return true
}

function withPendingChecks(rows: ChatMessage[], peerId: string, threadId: string, meId: string): ChatMessage[] {
  const known = new Set(rows.map((row) => row.clientId).filter(Boolean))
  const extras = pendingChatChecks(peerId)
    .filter((item) => !known.has(item.clientId))
    .map(
      (item): ChatMessage => ({
        id: `local-${item.clientId}`,
        threadId,
        senderId: meId,
        mine: true,
        text: 'Проверяю задачу…',
        clientId: item.clientId,
        createdAt: new Date().toISOString(),
        editedAt: '',
        deleted: false,
        receipt: 'sending',
        attachments: [],
        agent: null,
        replyLabel: item.replyLabel,
        replyText: item.replyText,
        replyKind: 'check'
      })
    )
  return [...rows, ...extras]
}

function keepFresherCheck(prev: ChatMessage[], row: ChatMessage): ChatMessage {
  const local = prev.find((item) => item.clientId && item.clientId === row.clientId)
  if (!local) return row
  const localText = local.text.trim()
  const serverText = row.text.trim()
  if (localText && !localText.startsWith('Проверяю задачу') && serverText.startsWith('Проверяю задачу')) {
    return { ...row, text: local.text }
  }
  return row
}

function measureSettled(messages: ChatMessage[], message: ChatMessage): boolean {
  const measure = message.replyText.trim()
  const number = quoteNumber(message.replyLabel)
  if (!measure) return false
  const origin = Date.parse(message.createdAt)
  return messages.some((item) => {
    const kind = bubbleKind(item)
    if (kind !== 'accepted' && kind !== 'return') return false
    if (!sameMeasure(item.replyText, measure)) return false
    if (number && quoteNumber(item.replyLabel) !== number) return false
    const at = Date.parse(item.createdAt)
    if (Number.isNaN(origin) || Number.isNaN(at)) return true
    return at >= origin
  })
}

function bubbleKind(message: ChatMessage): '' | 'comment' | 'done' | 'return' | 'check' | 'accepted' {
  if (message.replyKind === 'check') return 'check'
  if (message.replyKind === 'return' || message.clientId.startsWith('rework-')) return 'return'
  if (message.replyKind === 'accepted' || message.clientId.startsWith('accepted-')) return 'accepted'
  if (message.replyKind === 'done' || message.replyKind === 'comment') return message.replyKind
  return ''
}

function TaskQuote({
  label,
  text,
  onPeek,
  onOpen
}: {
  label: string
  text: string
  onPeek: (label: string, quote: string) => void
  onOpen: (label: string, quote: string) => void
}): React.JSX.Element | null {
  if (!text) return null
  if (assignmentNumberFromQuote(label)) {
    return (
      <button
        type="button"
        className="messenger-reply-quote messenger-reply-link"
        title="Ход задачи. Двойной щелчок — поручение в ДО"
        onClick={() => onPeek(label, text)}
        onDoubleClick={(event) => {
          event.preventDefault()
          onOpen(label, text)
        }}
      >
        {label && <span>{label}</span>}
        <b>{text}</b>
      </button>
    )
  }
  return (
    <div className="messenger-reply-quote">
      {label && <span>{label}</span>}
      <b>{text}</b>
    </div>
  )
}

function taskMeta(task: PeerTask): string {
  const kind = task.kind === 'protocol' ? 'Протокол' : 'Поручение'
  const number = task.number ? ` ${task.number}` : ''
  return `${kind}${number} · ${dueLabel(task.due)}`
}

function taskDirection(task: PeerTask): { label: string; tone: 'mine' | 'from-me' } {
  if (task.role === 'author') return { label: 'От меня', tone: 'from-me' }
  return { label: 'Мне', tone: 'mine' }
}

function sameMeasure(left: string, right: string): boolean {
  const fold = (value: string): string => value.toLowerCase().replace(/ё/g, 'е').replace(/\s+/g, ' ').trim()
  const a = fold(left)
  const b = fold(right)
  if (!a || !b) return false
  if (a === b) return true
  const short = a.length <= b.length ? a : b
  const long = a.length <= b.length ? b : a
  return short.length >= 12 && long.includes(short)
}

function initials(name: string): string {
  const parts = (name || '').replace(/\./g, ' ').split(/\s+/).filter(Boolean)
  if (!parts.length) return '?'
  if (parts.length === 1) return parts[0][0].toUpperCase()
  return (parts[0][0] + parts[1][0]).toUpperCase()
}

function formatSize(size: number): string {
  if (size <= 0) return ''
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} КБ`
  return `${(size / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`
}

function dateLabel(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value.slice(0, 10)
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate())
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const diff = Math.round((today.getTime() - day.getTime()) / 86400000)
  if (diff === 0) return 'Сегодня'
  if (diff === 1) return 'Вчера'
  const dd = String(day.getDate()).padStart(2, '0')
  const mm = String(day.getMonth() + 1).padStart(2, '0')
  return `${dd}.${mm}.${day.getFullYear()}`
}

function formatTime(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
}

function statusLabel(thread: ChatThread): string {
  if (thread.kind === 'support') return 'Поддержка'
  if (thread.online) return 'В сети'
  if (thread.activityStatus === 'busy') return 'Занят'
  if (thread.activityStatus === 'away') return 'Не активен'
  return 'Не в сети'
}

function statusTone(thread: ChatThread): string {
  if (thread.kind === 'support' || thread.online) return 'online'
  if (thread.activityStatus === 'busy') return 'busy'
  return 'offline'
}

function newClientId(): string {
  return crypto.randomUUID().replace(/-/g, '')
}

function cleanAgentText(value: string): string {
  const compact = value.replace(/\s+/g, ' ').trim()
  return compact.replace(/^(?:ии-агент\s*:\s*)+/i, '').trim()
}

function extractField(raw: string, label: string): string {
  const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const rx = new RegExp(`${escaped}\\s*:\\s*([\\s\\S]*?)(?=\\s+[А-Яа-яA-Za-z][^:]{1,30}:|$)`, 'i')
  const match = raw.match(rx)
  return match ? match[1].trim() : ''
}

function parseNotes(rawNotes: string): {
  description: string
  goal: string
  trigger: string
  tools: string[]
} {
  const notes = rawNotes || ''
  const goal = extractField(notes, 'Цель')
  const trigger = extractField(notes, 'Триггер')
  const toolsRaw = extractField(notes, 'Инструменты')
  const tools = toolsRaw
    ? toolsRaw
        .split(/[,;\n]/)
        .map((item) => item.trim())
        .filter(Boolean)
    : []
  const descriptionPart = notes.split(/Цель\s*:/i)[0] || notes
  return {
    description: cleanAgentText(descriptionPart),
    goal: cleanAgentText(goal),
    trigger: cleanAgentText(trigger),
    tools: Array.from(new Set(tools))
  }
}

function compactTrigger(record: WorkflowRecord): string {
  const draft = scheduleDraftFromRecord(record)
  const triggers = draft?.triggers ?? []
  if (triggers.length === 0) return 'Ручной запуск'
  const labels = triggers.map((item) => triggerChipLabel(item)).filter(Boolean)
  if (!labels.length) return 'Триггеры настроены'
  if (labels.length <= 2) return labels.join(' · ')
  return `${labels.slice(0, 2).join(' · ')} (+${labels.length - 2})`
}

function toolsFromRecord(record: WorkflowRecord): string[] {
  const local = (record.localRun ?? {}) as Record<string, unknown>
  const pick = (...keys: string[]): string[] => {
    for (const key of keys) {
      const value = local[key]
      if (Array.isArray(value)) {
        const arr = value.map((item) => String(item || '').trim()).filter(Boolean)
        if (arr.length) return arr
      }
      if (typeof value === 'string' && value.trim()) {
        return value
          .split(/[,;\n]/)
          .map((item) => item.trim())
          .filter(Boolean)
      }
    }
    return []
  }
  const fromLocal = pick(
    'tools',
    'tool_list',
    'toolList',
    'allowed_tools',
    'allowedTools',
    'tool_whitelist',
    'toolWhitelist',
    'required_tools',
    'requiredTools'
  )
  if (fromLocal.length) return Array.from(new Set(fromLocal))
  return []
}

async function buildSharePayload(agent: BoardAgent): Promise<AgentSharePayload> {
  const base = agentShareFromBoard(agent)
  try {
    const record = await api.getWorkflow(agent.id)
    const fromNotes = parseNotes(record.notes || '')
    const goal = (record.plan?.goal || fromNotes.goal || '').trim()
    const triggerSummary = compactTrigger(record)
    const tools = toolsFromRecord(record)
    const mergedTools = tools.length ? tools : fromNotes.tools
    const mergedDescription = cleanAgentText(record.notes || '') || fromNotes.description || base.description
    return {
      ...base,
      title: record.title || base.title,
      description: mergedDescription,
      goal,
      triggerSummary:
        triggerSummary === 'Ручной запуск'
          ? fromNotes.trigger || base.triggerSummary || base.triggerKind || triggerSummary
          : triggerSummary,
      tools: mergedTools
    }
  } catch {
    return {
      ...base,
      triggerSummary: base.triggerSummary || base.triggerKind || 'Ручной запуск'
    }
  }
}

function mergeReceipt(current: string, incoming: string): string {
  if (current === 'failed' && incoming === 'sending') return 'failed'
  const order = ['sending', 'delivered', 'read']
  const left = order.indexOf(current)
  const right = order.indexOf(incoming)
  if (right < 0) return current || incoming
  if (left < 0) return incoming
  return right >= left ? incoming : current
}

function ReceiptTicks({ status }: { status: string }): React.JSX.Element {
  if (status === 'failed') {
    return (
      <span className="messenger-receipt failed" title="Не отправлено">
        !
      </span>
    )
  }
  if (status === 'sending') {
    return (
      <span className="messenger-receipt sending" title="Отправляется">
        <svg viewBox="0 0 14 14" width="12" height="12" aria-hidden>
          <circle cx="7" cy="7" r="5.15" fill="none" stroke="currentColor" strokeWidth="1.45" />
          <path
            d="M7 4.35 V7.15 L9.05 8.55"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.45"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </span>
    )
  }
  if (status === 'read') {
    return (
      <span className="messenger-receipt read" title="Прочитано">
        <svg viewBox="0 0 22 14" width="16" height="11" aria-hidden>
          <path
            d="M1.4 7.2 5.9 11.45 9.35 7.75"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.85"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M7.45 7.2 11.95 11.45 20.55 2.5"
            fill="none"
            stroke="#d8efe6"
            strokeWidth="3.4"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <path
            d="M7.45 7.2 11.95 11.45 20.55 2.5"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.85"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </span>
    )
  }
  return (
    <span className="messenger-receipt delivered" title="Доставлено">
      <svg viewBox="0 0 16 14" width="13" height="11" aria-hidden>
        <path
          d="M1.55 7.2 6.05 11.45 14.65 2.5"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.85"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </span>
  )
}

export function MessengerPage({
  thread,
  me,
  onThreadChange,
  onOpenAgent,
  onBack
}: MessengerPageProps): React.JSX.Element {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [text, setText] = useState('')
  const [pendingFiles, setPendingFiles] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [avatar, setAvatar] = useState<string | null>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [offer, setOffer] = useState<{ agent: AgentSharePayload; mine: boolean } | null>(null)
  const [agents, setAgents] = useState<BoardAgent[]>([])
  const [editing, setEditing] = useState<ChatMessage | null>(null)
  const [peerTasks, setPeerTasks] = useState<PeerTask[]>([])
  const [tasksOpen, setTasksOpen] = useState(false)
  const [stageTask, setStageTask] = useState<PeerTask | null>(null)
  const stageTimer = useRef(0)
  const [reply, setReply] = useState<TaskReply | null>(null)
  const replyRef = useRef<TaskReply | null>(null)
  const [completing, setCompleting] = useState<PeerTask | null>(null)
  const [completeComment, setCompleteComment] = useState('')
  const [completeFile, setCompleteFile] = useState<File | null>(null)
  const [completeBusy, setCompleteBusy] = useState(false)
  const [completeError, setCompleteError] = useState('')
  const [closing, setClosing] = useState<PeerTask | null>(null)
  const [closeComment, setCloseComment] = useState('')
  const [closeBusy, setCloseBusy] = useState(false)
  const [closeError, setCloseError] = useState('')
  const [dueTask, setDueTask] = useState<PeerTask | null>(null)
  const [dueValue, setDueValue] = useState('')
  const [dueBusy, setDueBusy] = useState(false)
  const [dueError, setDueError] = useState('')
  const [checkingId, setCheckingId] = useState('')
  const runs = useRuns()
  const [sideOpen, setSideOpen] = useState(() => {
    try {
      return localStorage.getItem('orch.messenger.employeeCard') !== '0'
    } catch {
      return true
    }
  })
  function setEmployeeCard(open: boolean): void {
    setSideOpen(open)
    try {
      localStorage.setItem('orch.messenger.employeeCard', open ? '1' : '0')
    } catch {
      /* preference stays for this screen */
    }
  }
  const feedRef = useRef<HTMLDivElement>(null)
  const composerRef = useRef<HTMLTextAreaElement>(null)
  const isSupport = thread.kind === 'support'
  const canFinish = isSupport && canOpenSupportDesk(me)
  const [ticket, setTicket] = useState<{ id: string; status: string } | null>(null)
  const supportStatus = ticket?.status || thread.ticketStatus
  const supportClosed =
    isSupport &&
    (supportStatus === 'done' ||
      supportStatus === 'closed' ||
      supportStatus === 'confirmed' ||
      supportStatus === 'rejected')
  const showPeerTasks = !isSupport && Boolean(thread.peerId)
  const stripTasks = useMemo(() => peerTasks.filter((task) => !task.reported), [peerTasks])
  const composerMaxPx = 220

  function fitComposer(): void {
    const node = composerRef.current
    if (!node) return
    node.style.height = '0px'
    node.style.overflowY = 'hidden'
    const content = node.scrollHeight
    node.style.height = `${Math.min(Math.max(content, 44), composerMaxPx)}px`
    node.style.overflowY = content > composerMaxPx ? 'auto' : 'hidden'
  }

  useEffect(() => {
    let alive = true
    setMessages([])
    setError('')
    setEditing(null)
    setCompleting(null)
    setDueTask(null)
    setCheckingId('')
    setTasksOpen(false)
    setStageTask(null)
    window.clearTimeout(stageTimer.current)
    setPeerTasks([])
    void loadUserAvatar({ id: thread.peerId, avatarUrl: thread.avatarUrl }).then((url) => {
      if (alive) setAvatar(url)
    })
    if (thread.peerId && thread.kind !== 'support') {
      void api
        .listChatPeerTasks(thread.peerId)
        .then((rows) => {
          if (!alive) return
          setPeerTasks(rows)
          if (rows.length) setTasksOpen(true)
        })
        .catch(() => {
          if (alive) setPeerTasks([])
        })
    }
    if (thread.id && thread.id !== 'support' && !thread.id.startsWith('dm:')) {
      void api
        .listChatMessages(thread.id)
        .then((rows) => {
          if (!alive) return
          for (const item of pendingChatChecks(thread.peerId)) {
            if (!rows.some((row) => row.clientId === item.clientId)) postChatCheck(item, 'Проверяю задачу…')
          }
          setMessages((prev) => withPendingChecks(rows, thread.peerId, thread.id, me.id).map((row) => keepFresherCheck(prev, row)))
        })
        .catch((err) => {
          if (!alive) return
          setError(err instanceof Error ? err.message : 'Не удалось загрузить чат')
          setMessages((prev) => withPendingChecks(prev, thread.peerId, thread.id, me.id))
        })
      void api.markChatRead(thread.id)
    }
    return () => {
      alive = false
      window.clearTimeout(stageTimer.current)
    }
  }, [me.id, thread.avatarUrl, thread.id, thread.kind, thread.peerId])

  useEffect(() => {
    if (!isSupport || !thread.id || thread.id === 'support') {
      setTicket(null)
      return
    }
    let alive = true
    const loadTicket = (): void => {
      const request = canFinish ? api.listSupportTickets('all') : api.listMySupportTickets()
      void request
        .then((rows) => {
          if (!alive) return
          const row = rows.find((item) => item.threadId === thread.id)
          setTicket(row ? { id: row.id, status: row.status || 'queued' } : null)
        })
        .catch(() => {
          if (alive) setTicket(thread.ticketStatus ? { id: '', status: thread.ticketStatus } : null)
        })
    }
    loadTicket()
    const unsubscribe = window.api.onChatEvent?.((payload) => {
      const kind = String(payload.type || '')
      if (kind === 'ticket_updated' || kind === 'chat_message') loadTicket()
    })
    return () => {
      alive = false
      unsubscribe?.()
    }
  }, [canFinish, isSupport, thread.id, thread.ticketStatus])

  useEffect(() => {
    replyRef.current = null
    setReply(null)
  }, [thread.id])

  useEffect(() => {
    const node = feedRef.current
    if (node) node.scrollTop = node.scrollHeight
  }, [messages.length])

  useEffect(() => {
    fitComposer()
  }, [text])

  useEffect(() => {
    const onResize = (): void => fitComposer()
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  useEffect(() => {
    const onCheck = (event: Event): void => {
      const detail = (event as CustomEvent<{
        clientId?: string
        text?: string
        failed?: boolean
        peerId?: string
        replyLabel?: string
        replyText?: string
      }>).detail
      const clientId = detail?.clientId || ''
      if (!clientId) return
      setMessages((prev) => {
        const known = prev.some((item) => item.clientId === clientId)
        if (!known) {
          if (!detail.peerId || detail.peerId !== thread.peerId) return prev
          const message: ChatMessage = {
              id: `local-${clientId}`,
              threadId: thread.id,
              senderId: me.id,
              mine: true,
              text: detail.text || 'Проверяю задачу…',
              clientId,
              createdAt: new Date().toISOString(),
              editedAt: '',
              deleted: false,
              receipt: detail.failed ? 'failed' : 'sending',
              attachments: [],
              agent: null,
              replyLabel: detail.replyLabel || '',
              replyText: detail.replyText || '',
              replyKind: 'check'
          }
          return [...prev, message]
        }
        return prev.map((item) =>
          item.clientId === clientId
            ? { ...item, text: detail.text || item.text, receipt: detail.failed ? 'failed' : item.receipt }
            : item
        )
      })
    }
    window.addEventListener('orch-chat-check', onCheck)
    return () => window.removeEventListener('orch-chat-check', onCheck)
  }, [me.id, thread.id, thread.peerId])

  useEffect(() => {
    const unsubscribe = window.api.onChatEvent?.((payload) => {
      const kind = String(payload.type || '')
      if (kind === 'chat_message') {
        const raw = payload.message && typeof payload.message === 'object' ? payload.message : payload
        const incoming = parseChatMessage({
          ...(raw as Record<string, unknown>),
          mine: String((raw as Record<string, unknown>).sender_id ?? '') === me.id
        })
        const eventThread = String(payload.thread_id ?? incoming.threadId ?? '')
        setMessages((prev) => {
          const known = prev.some(
            (item) => item.id === incoming.id || (incoming.clientId && item.clientId === incoming.clientId)
          )
          if (!known && eventThread && eventThread !== thread.id && thread.id !== 'support') return prev
          if (prev.some((item) => item.id === incoming.id || (incoming.clientId && item.clientId === incoming.clientId))) {
            return prev.map((item) =>
              item.id === incoming.id || (incoming.clientId && item.clientId === incoming.clientId)
                ? {
                    ...incoming,
                    agent: incoming.agent ?? item.agent,
                    attachments: incoming.attachments.length ? incoming.attachments : item.attachments,
                    replyLabel: incoming.replyLabel || item.replyLabel,
                    replyText: incoming.replyText || item.replyText,
                    replyKind: incoming.replyKind || item.replyKind,
                    receipt: mergeReceipt(item.receipt, incoming.receipt || (incoming.mine ? 'delivered' : 'received'))
                  }
                : item
            )
          }
          return [...prev, incoming]
        })
        if (!incoming.mine && eventThread && (eventThread === thread.id || thread.id === 'support')) {
          void api.markChatRead(eventThread || thread.id)
        }
        if (eventThread && thread.id === 'support') {
          onThreadChange({ ...thread, id: eventThread })
        }
        return
      }
      if (kind === 'chat_message_updated' || kind === 'chat_message_deleted') {
        const eventThread = String(payload.thread_id ?? '')
        const messageId = String(payload.message_id ?? '')
        if (!messageId || (eventThread && eventThread !== thread.id && thread.id !== 'support')) return
        setMessages((prev) =>
          prev.map((item) => {
            if (item.id !== messageId) return item
            if (kind === 'chat_message_deleted') {
              return { ...item, deleted: true, text: '', attachments: [], agent: null }
            }
            return { ...item, text: String(payload.text ?? item.text), editedAt: String(payload.edited_at ?? item.editedAt) }
          })
        )
        return
      }
      if (kind === 'chat_receipt') {
        const eventThread = String(payload.thread_id ?? '')
        const readerId = String(payload.reader_id ?? '')
        if (eventThread && eventThread !== thread.id && thread.id !== 'support') return
        if (readerId && readerId === me.id) return
        setMessages((prev) =>
          prev.map((item) =>
            item.mine && item.receipt !== 'failed' && item.receipt !== 'sending'
              ? { ...item, receipt: 'read' }
              : item
          )
        )
        return
      }
      if (kind === 'thread_opened') {
        const nextId = String(payload.thread_id ?? '')
        const peerId = String(payload.peer_id ?? '')
        if (peerId && peerId === thread.peerId && nextId) {
          onThreadChange({ ...thread, id: nextId })
        }
        return
      }
      if (kind === 'chat_peer_tasks') {
        const peerId = String(payload.peer_id ?? '')
        if (peerId && peerId === thread.peerId) {
          void api
            .listChatPeerTasks(peerId)
            .then((rows) => {
              setPeerTasks(rows)
              setTasksOpen(true)
            })
            .catch(() => undefined)
        }
        return
      }
      if (kind === 'presence') {
        const userId = String(payload.user_id ?? '')
        if (userId && userId === thread.peerId) {
          onThreadChange({
            ...thread,
            activityStatus: String(payload.activity_status ?? thread.activityStatus),
            online: String(payload.activity_status ?? '') === 'online'
          })
        }
      }
    })
    return () => unsubscribe?.()
  }, [me.id, onThreadChange, thread])

  const materials = useMemo(() => {
    const seen = new Set<string>()
    const items: ChatAttachment[] = []
    for (const message of messages) {
      for (const file of message.attachments) {
        const key = file.id || file.filename
        if (!key || seen.has(key)) continue
        seen.add(key)
        items.push(file)
      }
    }
    return items.slice(-8)
  }, [messages])

  const linkedAgents = useMemo(() => {
    const seen = new Set<string>()
    const items: AgentSharePayload[] = []
    for (const message of messages) {
      if (!message.agent) continue
      const key = message.agent.workflowId || message.agent.title
      if (!key || seen.has(key)) continue
      seen.add(key)
      items.push(message.agent)
    }
    return items.slice(-6)
  }, [messages])

  function startEdit(message: ChatMessage): void {
    setEditing(message)
    setText(message.text)
    setPendingFiles([])
    window.setTimeout(() => composerRef.current?.focus(), 0)
  }

  function cancelEdit(): void {
    setEditing(null)
    setText('')
  }

  async function saveEdit(target: ChatMessage): Promise<void> {
    const body = text.trim()
    if (!body || body === target.text) {
      cancelEdit()
      return
    }
    setBusy(true)
    setError('')
    const patchMessage = (value: Partial<ChatMessage>): void =>
      setMessages((prev) => prev.map((item) => (item.id === target.id ? { ...item, ...value } : item)))
    patchMessage({ text: body, editedAt: new Date().toISOString() })
    cancelEdit()
    try {
      await api.chatCommand({ type: 'edit_message', message_id: target.id, text: body })
    } catch (err) {
      patchMessage({ text: target.text, editedAt: target.editedAt })
      setError(err instanceof Error ? err.message : 'Не удалось изменить сообщение')
    } finally {
      setBusy(false)
    }
  }

  async function removeMessage(target: ChatMessage): Promise<void> {
    if (!window.confirm('Удалить сообщение? Собеседник его тоже больше не увидит.')) return
    if (editing?.id === target.id) cancelEdit()
    setError('')
    setMessages((prev) =>
      prev.map((item) =>
        item.id === target.id ? { ...item, deleted: true, text: '', attachments: [], agent: null } : item
      )
    )
    try {
      await api.chatCommand({ type: 'delete_message', message_id: target.id })
    } catch (err) {
      setMessages((prev) => prev.map((item) => (item.id === target.id ? target : item)))
      setError(err instanceof Error ? err.message : 'Не удалось удалить сообщение')
    }
  }

  async function send(agent?: AgentSharePayload): Promise<void> {
    if (supportClosed) return
    if (editing && !agent) {
      await saveEdit(editing)
      return
    }
    const body = text.trim()
    if (!body && !pendingFiles.length && !agent) return
    setBusy(true)
    setError('')
    const clientId = newClientId()
    try {
      const uploaded: ChatAttachment[] = []
      for (const path of pendingFiles) {
        uploaded.push(await api.uploadChatFile(path))
      }
      const payloadText = agent ? encodeAgentMessage(agent, body) : body
      const quote = agent ? null : replyRef.current
      const optimistic: ChatMessage = {
        id: `local-${clientId}`,
        threadId: thread.id,
        senderId: me.id,
        mine: true,
        text: body,
        clientId,
        createdAt: new Date().toISOString(),
        editedAt: '',
        deleted: false,
        receipt: 'sending',
        attachments: uploaded,
        agent: agent ?? null,
        replyLabel: quote?.label || '',
        replyText: quote?.text || '',
        replyKind: quote ? 'comment' : ''
      }
      setMessages((prev) => [...prev, optimistic])
      setText('')
      setPendingFiles([])
      replyRef.current = null
      setReply(null)
      await api.chatCommand({
        type: 'send_message',
        client_id: clientId,
        thread_id: thread.id === 'support' ? '' : thread.id,
        peer_id: thread.peerId,
        kind: isSupport ? 'support' : '',
        text: payloadText,
        file_ids: uploaded.map((item) => item.id),
        reply_label: quote?.label || '',
        reply_text: quote?.text || '',
        reply_kind: quote ? 'comment' : ''
      })
      setMessages((prev) =>
        prev.map((item) =>
          item.clientId === clientId ? { ...item, receipt: mergeReceipt(item.receipt, 'delivered') } : item
        )
      )
    } catch (err) {
      setMessages((prev) =>
        prev.map((item) => (item.clientId === clientId ? { ...item, receipt: 'failed' } : item))
      )
      setError(err instanceof Error ? err.message : 'Не удалось отправить')
    } finally {
      setBusy(false)
    }
  }

  async function finishTicket(): Promise<void> {
    if (!ticket?.id || busy) return
    setBusy(true)
    setError('')
    try {
      if (ticket.status === 'queued') await api.claimSupportTicket(ticket.id)
      await api.completeSupportTicket(ticket.id)
      for (let attempt = 0; attempt < 8; attempt += 1) {
        const rows = await api.listSupportTickets('all')
        const row = rows.find((item) => item.id === ticket.id)
        if (row && (row.status === 'done' || row.status === 'confirmed' || row.status === 'closed')) {
          setTicket({ id: row.id, status: row.status })
          return
        }
        await new Promise((resolve) => window.setTimeout(resolve, 400))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось отметить заявку выполненной')
    } finally {
      setBusy(false)
    }
  }

  function showStages(task: PeerTask): void {
    window.clearTimeout(stageTimer.current)
    stageTimer.current = window.setTimeout(() => {
      setStageTask((current) => (current?.id === task.id ? null : task))
    }, 280)
  }

  function quoteAsTask(label: string, text: string): PeerTask {
    const number = assignmentNumberFromQuote(label)
    const found = peerTasks.find(
      (task) => task.kind === 'assignment' && task.number === number && (!text.trim() || sameMeasure(task.text, text))
    )
    if (found) return found
    return {
      id: `quote:${number}:${text}`,
      kind: 'assignment',
      text,
      due: dueFromQuote(label),
      number,
      refKey: '',
      docflowTaskId: '',
      statusLabel: '',
      role: 'author',
      reported: false
    }
  }

  function openQuotedAssignment(label: string, text: string): void {
    window.clearTimeout(stageTimer.current)
    const number = assignmentNumberFromQuote(label)
    if (!number) return
    requestAssignmentFocus({ number, text })
    openWorkplaceTab('docflow')
  }

  function openTaskFromChat(task: PeerTask): void {
    window.clearTimeout(stageTimer.current)
    if (task.kind !== 'protocol' && task.number.trim()) {
      requestAssignmentFocus({ number: task.number.trim(), text: task.text })
      openWorkplaceTab('docflow')
      return
    }
    openInTasks(task)
  }

  function openInTasks(task: PeerTask): void {
    openWorkplaceTab('tasks', {
      focusTaskId: task.docflowTaskId,
      focusTaskRef: task.refKey,
      focusTaskText: task.text,
      focusTaskNumber: task.number
    })
  }

  function replyTo(task: PeerTask): void {
    const quote = { label: taskMeta(task), text: task.text }
    setEditing(null)
    replyRef.current = quote
    setReply(quote)
    window.setTimeout(() => composerRef.current?.focus(), 0)
  }

  function openComplete(task: PeerTask): void {
    setCompleting(task)
    setCompleteComment('')
    setCompleteFile(null)
    setCompleteError('')
  }

  function openAuthorClose(task: PeerTask): void {
    setClosing(task)
    setCloseComment('')
    setCloseError('')
  }

  async function authorCloseTarget(task: PeerTask): Promise<{ id: string; action: 'close' | 'close_without_report' }> {
    const fallback = { id: task.docflowTaskId, action: 'close_without_report' as const }
    if (!task.refKey) return fallback
    try {
      forgetAssignmentCard(task.refKey)
      const card = await loadAssignmentCard(me, task.refKey)
      const match = card.tasks.find((item) => sameMeasure(item.title, task.text))
      if (match?.openExecuteTaskId) return { id: match.openExecuteTaskId, action: 'close_without_report' }
      if (match?.openCheckTaskId) return { id: match.openCheckTaskId, action: 'close' }
    } catch {
      return fallback
    }
    return fallback
  }

  function openDue(task: PeerTask): void {
    setDueTask(task)
    setDueValue((task.due || '').slice(0, 10))
    setDueError('')
  }

  async function submitDue(): Promise<void> {
    const task = dueTask
    if (!task || dueBusy) return
    const due = dueValue.trim()
    if (!task.id) {
      setDueError('Эту задачу уже нельзя перенести из чата.')
      return
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(due)) {
      setDueError('Укажите срок.')
      return
    }
    setDueBusy(true)
    setDueError('')
    try {
      const session = onecGatewayInvokeArgs(me)
      const result = await api.changeChatTaskDue(task.id, due, {
        fio: session.fio,
        password: session.password,
        erp_login: session.erp_login,
        erp_password: session.erp_password,
        session_login: session.session_login,
        username: session.username
      })
      setPeerTasks((prev) => prev.map((item) => (item.id === task.id ? { ...item, due: result.due || due } : item)))
      setDueTask(null)
      if (result.warning) setError(result.warning)
    } catch (err) {
      setDueError(err instanceof Error ? err.message : 'Не удалось изменить срок')
    } finally {
      setDueBusy(false)
    }
  }

  function taskFromReport(message: ChatMessage): PeerTask {
    const number = quoteNumber(message.replyLabel)
    const text = message.replyText.trim()
    const found = peerTasks.find(
      (task) => task.role === 'author' && task.text.trim() === text && (!number || task.number === number)
    )
    if (found) return found
    return {
      id: '',
      kind: message.replyLabel.startsWith('Протокол') ? 'protocol' : 'assignment',
      text,
      due: dueFromQuote(message.replyLabel),
      number,
      refKey: '',
      docflowTaskId: '',
      statusLabel: '',
      role: 'author',
      reported: true
    }
  }

  async function checkWithAgent(task: PeerTask, busyKey = ''): Promise<void> {
    const key = busyKey || task.id
    if (!key || checkingId) return
    if (!thread.peerId) {
      setError('Некому показать результат: в этом чате нет собеседника.')
      return
    }
    setCheckingId(key)
    setError('')
    try {
      const workflowId = await resolveClosureAgentWorkflowId()
      const message = buildPeerTaskCheckMessage(task)
      const label = task.number.trim() || task.text.trim().slice(0, 80)
      const shown = `Проверить ${task.kind === 'protocol' ? 'задачу протокола' : 'поручение'} ${label}`.trim()
      const runId = runs.startRun({
        workflowId,
        title: CLOSURE_AGENT_TITLE,
        message,
        shownMessage: shown,
        forceRestart: true,
        allowAll: true
      })
      if (!runId) throw new Error('Не удалось запустить проверку')
      const clientId = `check${runId}`.replace(/[^a-zA-Z0-9]/g, '').slice(0, 64)
      const replyLabel = taskMeta(task)
      const replyText = task.text.trim()
      setMessages((prev) => [
        ...prev,
        {
          id: `local-${clientId}`,
          threadId: thread.id,
          senderId: me.id,
          mine: true,
          text: 'Проверяю задачу…',
          clientId,
          createdAt: new Date().toISOString(),
          editedAt: '',
          deleted: false,
          receipt: 'sending',
          attachments: [],
          agent: null,
          replyLabel,
          replyText,
          replyKind: 'check'
        }
      ])
      const delivery = {
        runId,
        threadId: thread.id,
        peerId: thread.peerId,
        replyLabel,
        replyText,
        refKey: task.refKey,
        clientId
      }
      trackChatCheck(delivery)
      postChatCheck(delivery, 'Проверяю задачу…')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось запустить проверку')
    } finally {
      setCheckingId('')
    }
  }

  async function submitComplete(): Promise<void> {
    const task = completing
    if (!task || completeBusy) return
    const comment = completeComment.trim()
    if (!task.docflowTaskId || !task.refKey) {
      setCompleteError('По этой задаче ещё нет открытой задачи «Исполнить» в Документообороте.')
      return
    }
    if (!comment) {
      setCompleteError('Напишите комментарий к выполнению.')
      return
    }
    setCompleteBusy(true)
    setCompleteError('')
    try {
      if (completeFile) {
        const uploaded = await readUploadFile(completeFile)
        const taskId = task.docflowTaskId.trim()
        const attached = await attachDocflowFiles(
          me,
          task.kind === 'protocol' ? 'protocol' : 'assignment',
          task.refKey,
          [taskId ? { ...uploaded, task_id: taskId } : uploaded]
        )
        if (!attached.ok) {
          setCompleteError(attached.error || 'Файл не прикрепился в 1С')
          return
        }
      }
      const result = await runDocflowAction(
        me,
        {
          kind: 'docflow',
          rowId: task.id,
          title: task.text,
          refKey: task.docflowTaskId,
          step: 'Исполнить',
          taskName: 'Исполнить',
          role: 'executor',
          targetId: task.refKey
        },
        'execute',
        comment
      )
      if (!result.closed) {
        setCompleteError(result.message || 'Документооборот не закрыл задачу')
        return
      }
      await api.completeChatTask(task.id)
      setPeerTasks((prev) => prev.filter((item) => item.id !== task.id))
      const note = completeFile ? `${comment}\nФайл: ${completeFile.name}` : comment
      const quote = { label: taskMeta(task), text: task.text }
      const clientId = task.docflowTaskId ? `done-${task.docflowTaskId}`.slice(0, 64) : newClientId()
      setMessages((prev) => [
        ...prev,
        {
          id: `local-${clientId}`,
          threadId: thread.id,
          senderId: me.id,
          mine: true,
          text: note,
          clientId,
          createdAt: new Date().toISOString(),
          editedAt: '',
          deleted: false,
          receipt: 'sending',
          attachments: [],
          agent: null,
          replyLabel: quote.label,
          replyText: quote.text,
          replyKind: 'done'
        }
      ])
      await api.chatCommand({
        type: 'send_message',
        client_id: clientId,
        thread_id: thread.id === 'support' ? '' : thread.id,
        peer_id: thread.peerId,
        text: note,
        file_ids: [],
        reply_label: quote.label,
        reply_text: quote.text,
        reply_kind: 'done'
      })
      setMessages((prev) =>
        prev.map((item) => (item.clientId === clientId ? { ...item, receipt: 'delivered' } : item))
      )
      setCompleting(null)
    } catch (err) {
      setCompleteError(err instanceof Error ? err.message : 'Не удалось выполнить задачу')
    } finally {
      setCompleteBusy(false)
    }
  }

  async function submitAuthorClose(): Promise<void> {
    const task = closing
    if (!task || closeBusy) return
    setCloseBusy(true)
    setCloseError('')
    try {
      const target = await authorCloseTarget(task)
      if (!target.id) {
        setCloseError('По этой задаче ещё нет открытой задачи в Документообороте.')
        return
      }
      const comment = closeComment.trim()
      const result = await runDocflowAction(
        me,
        {
          kind: 'docflow',
          rowId: task.id,
          title: task.text,
          refKey: target.id,
          step: target.action === 'close' ? 'Проверить' : 'Исполнить',
          taskName: task.text,
          role: 'author',
          targetId: task.refKey,
          taskNumber: task.number
        },
        target.action,
        comment
      )
      if (!result.closed) {
        setCloseError(result.message || 'Документооборот не закрыл задачу')
        return
      }
      await api.closeChatTask(task.id)
      setPeerTasks((prev) => prev.filter((item) => item.id !== task.id))
      const note = comment ? `Задача закрыта\n${comment}` : 'Задача закрыта'
      const quote = { label: taskMeta(task), text: task.text }
      const clientId = `accepted-${task.id}`.slice(0, 64)
      setMessages((prev) => [
        ...prev,
        {
          id: `local-${clientId}`,
          threadId: thread.id,
          senderId: me.id,
          mine: true,
          text: note,
          clientId,
          createdAt: new Date().toISOString(),
          editedAt: '',
          deleted: false,
          receipt: 'sending',
          attachments: [],
          agent: null,
          replyLabel: quote.label,
          replyText: quote.text,
          replyKind: 'accepted'
        }
      ])
      await api.chatCommand({
        type: 'send_message',
        client_id: clientId,
        thread_id: thread.id === 'support' ? '' : thread.id,
        peer_id: thread.peerId,
        text: note,
        file_ids: [],
        reply_label: quote.label,
        reply_text: quote.text,
        reply_kind: 'accepted'
      })
      setMessages((prev) =>
        prev.map((item) => (item.clientId === clientId ? { ...item, receipt: 'delivered' } : item))
      )
      setClosing(null)
    } catch (err) {
      setCloseError(err instanceof Error ? err.message : 'Не удалось закрыть задачу')
    } finally {
      setCloseBusy(false)
    }
  }

  async function pickFiles(): Promise<void> {
    const paths = await window.api.openFile({
      title: 'Прикрепить файлы',
      properties: ['openFile', 'multiSelections']
    })
    if (paths.length) setPendingFiles((prev) => [...prev, ...paths])
  }

  async function openAgentPicker(): Promise<void> {
    setPickerOpen(true)
    try {
      const board = await api.getWorkflowBoard()
      setAgents(board.agents.filter((item) => item.kind !== 'draft'))
    } catch {
      // Keep the last loaded list on transient backend failures.
    }
  }

  async function acceptAgent(agent: AgentSharePayload): Promise<void> {
    setOffer(null)
    if (agent.workflowId) {
      try {
        const record = await api.getWorkflow(agent.workflowId)
        onOpenAgent(record.id, record.title || agent.title)
        return
      } catch {
        /* create a local copy */
      }
    }
    const notes = [
      `Агент из чата: ${agent.title}`,
      agent.description,
      agent.goal ? `Цель: ${agent.goal}` : '',
      agent.triggerSummary || agent.triggerKind ? `Триггер: ${agent.triggerSummary || agent.triggerKind}` : ''
    ]
      .filter(Boolean)
      .join('\n')
    try {
      const created = await api.createWorkflow(notes)
      window.alert(`«${created.title || agent.title}» добавлен в ваши агенты.`)
      onOpenAgent(created.id, created.title || agent.title)
    } catch (err) {
      window.alert(err instanceof Error ? err.message : 'Не удалось добавить агента')
    }
  }

  return (
    <div className={stageTask ? 'messenger has-stage' : 'messenger'}>
      <section className="messenger-main">
        <header className="messenger-head">
          {onBack ? (
            <button type="button" className="messenger-back" onClick={onBack}>
              Назад
            </button>
          ) : null}
          <span className="messenger-head-avatar">
            {avatar ? <img src={avatar} alt="" /> : initials(thread.title)}
          </span>
          <div>
            <div className="messenger-head-name">{thread.title || 'Чат'}</div>
            <div className="messenger-head-meta">
              <span>{thread.position || (isSupport ? 'Служба поддержки' : 'Должность не указана')}</span>
              <span className={`messenger-head-status ${statusTone(thread)}`}>{statusLabel(thread)}</span>
            </div>
          </div>
          {canFinish && ticket?.id && (ticket.status === 'queued' || ticket.status === 'assigned') ? (
            <button type="button" className="messenger-done" disabled={busy} onClick={() => void finishTicket()}>
              Выполнено
            </button>
          ) : null}
        </header>

        <div className="messenger-feed-wrap">
          <div
            className="messenger-feed-bg"
            style={{ backgroundImage: `url(${wallpaperUrl})` }}
            aria-hidden
          />
          {showPeerTasks && stripTasks.length > 0 && (
            <section className="messenger-tasks">
              <button
                type="button"
                className="messenger-tasks-toggle"
                aria-expanded={tasksOpen}
                onClick={() => setTasksOpen((open) => !open)}
              >
                <span className="messenger-tasks-label">
                  Задачи <span className="messenger-tasks-count">{stripTasks.length}</span>
                </span>
                <ChevronDown size={18} className={tasksOpen ? 'open' : ''} />
              </button>
              {tasksOpen && (
                <ul className="messenger-tasks-list">
                  {stripTasks.map((task) => {
                    const direction = taskDirection(task)
                    return (
                    <li key={task.id} className={stageTask?.id === task.id ? 'is-stage-open' : undefined}>
                      <button
                        type="button"
                        className="messenger-tasks-open"
                        title={
                          task.kind === 'protocol' || !task.number.trim()
                            ? 'Ход задачи. Двойной щелчок — вкладка «Задачи»'
                            : 'Ход задачи. Двойной щелчок — поручение в ДО'
                        }
                        onClick={() => showStages(task)}
                        onDoubleClick={() => openTaskFromChat(task)}
                      >
                        <div className="messenger-tasks-due">
                          <span className={`messenger-tasks-dir ${direction.tone}`}>{direction.label}</span>
                          <span>{taskMeta(task)}</span>
                        </div>
                        {task.statusLabel && <div className="messenger-tasks-status">{task.statusLabel}</div>}
                        <div className="messenger-tasks-text">{task.text}</div>
                      </button>
                      <div className="messenger-tasks-actions">
                        <button type="button" title="Ответить" aria-label="Ответить" onClick={() => replyTo(task)}>
                          <CornerUpLeft size={15} aria-hidden />
                        </button>
                        {task.role === 'author' ? (
                          <button
                            type="button"
                            title="Закрыть задачу"
                            aria-label="Закрыть задачу"
                            onClick={() => openAuthorClose(task)}
                          >
                            <CircleCheck size={16} aria-hidden />
                          </button>
                        ) : (
                          <button type="button" title="Выполнить" aria-label="Выполнить" onClick={() => openComplete(task)}>
                            <Check size={16} aria-hidden />
                          </button>
                        )}
                      </div>
                    </li>
                    )
                  })}
                </ul>
              )}
            </section>
          )}
          <div className="messenger-feed" ref={feedRef}>
            <div className="messenger-feed-items">
            {messages.length === 0 && <div className="messenger-empty">Нет сообщений</div>}
            {messages.map((message, index) => {
              const label = dateLabel(message.createdAt)
              const prev = index > 0 ? dateLabel(messages[index - 1].createdAt) : ''
              const canManage =
                message.mine && !message.deleted && !message.id.startsWith('local-') && message.replyKind !== 'check'
              const rawKind = bubbleKind(message)
              const agentReport = isAgentReport(message)
              const kind = agentReport ? 'check' : rawKind
              const reportTask = agentReport && analysisReady(message) ? taskFromReport(message) : null
              const bubbleClass = [
                'messenger-bubble',
                message.mine ? 'mine' : '',
                kind === 'done' ? 'report' : '',
                kind === 'accepted' ? 'accepted' : '',
                kind === 'return' ? 'return' : '',
                kind === 'check' ? 'check' : '',
                kind === 'comment' ? 'comment' : '',
                message.deleted ? 'deleted' : '',
                editing?.id === message.id ? 'editing' : ''
              ]
                .filter(Boolean)
                .join(' ')
              if (message.deleted) {
                return (
                  <div key={message.id} className="messenger-item">
                    {label && label !== prev && <div className="messenger-date">{label}</div>}
                    <article className={bubbleClass}>
                      <div className="messenger-bubble-text">Сообщение удалено</div>
                      <div className="messenger-bubble-time">{formatTime(message.createdAt)}</div>
                    </article>
                  </div>
                )
              }
              return (
                <div key={message.id} className="messenger-item">
                  {label && label !== prev && <div className="messenger-date">{label}</div>}
                  <article className={bubbleClass}>
                    {canManage && (
                      <div className="messenger-bubble-actions">
                        {!message.agent && (
                          <button type="button" title="Изменить" onClick={() => startEdit(message)}>
                            <Pencil size={13} aria-hidden />
                          </button>
                        )}
                        <button type="button" title="Удалить" onClick={() => void removeMessage(message)}>
                          <Trash2 size={13} aria-hidden />
                        </button>
                      </div>
                    )}
                    {kind === 'accepted' && (
                      <div className="messenger-accepted-head">
                        <Check size={14} aria-hidden />
                        Принято
                      </div>
                    )}
                    {kind === 'done' && (
                      <div className="messenger-report-head">
                        <Check size={14} aria-hidden />
                        Выполнено
                        {!message.mine && (
                          <span className="messenger-report-actions">
                            <button
                              type="button"
                              title="Изменить срок"
                              aria-label="Изменить срок"
                              onClick={() => openDue(taskFromReport(message))}
                            >
                              <CalendarClock size={15} aria-hidden />
                            </button>
                            <button
                              type="button"
                              title="Проверить с помощью ИИ-агента"
                              aria-label="Проверить с помощью ИИ-агента"
                              disabled={checkingId === message.id}
                              onClick={() => void checkWithAgent(taskFromReport(message), message.id)}
                            >
                              <Bot size={16} aria-hidden />
                            </button>
                          </span>
                        )}
                      </div>
                    )}
                    {kind === 'return' && (
                      <div className="messenger-return-head">
                        <RotateCcw size={14} aria-hidden />
                        Возврат
                      </div>
                    )}
                    {kind === 'check' && (
                      <div className="messenger-check-head">
                        <Bot size={14} aria-hidden />
                        Проверка
                      </div>
                    )}
                    {kind === 'comment' && <div className="messenger-comment-tag">Комментарий</div>}
                    <TaskQuote
                      label={message.replyLabel}
                      text={message.replyText}
                      onPeek={(label, text) => showStages(quoteAsTask(label, text))}
                      onOpen={openQuotedAssignment}
                    />
                    {message.text &&
                      (message.text.includes('WORK_RESULT') || message.text.includes('TESTS: PASS') ? (
                        <CheckVerdictText
                          label={message.replyLabel}
                          measure={message.replyText}
                          fallback={message.text}
                        />
                      ) : (
                        <div className="messenger-bubble-text">{message.text}</div>
                      ))}
                    {reportTask && !measureSettled(messages, message) && (
                      <ChatCheckActions
                        me={me}
                        refKey={reportTask.kind === 'assignment' ? reportTask.refKey : ''}
                        label={message.replyLabel}
                        measure={message.replyText}
                        verdictText={message.text}
                        onChanged={() => {
                          if (!thread.peerId) return
                          void api
                            .listChatPeerTasks(thread.peerId)
                            .then((rows) => setPeerTasks(rows))
                            .catch(() => undefined)
                        }}
                        onAccepted={(checkTaskId) => {
                          const clientId = `accepted-${checkTaskId}`.slice(0, 64)
                          const quote = { label: message.replyLabel, text: message.replyText }
                          setMessages((prev) => [
                            ...prev,
                            {
                              id: `local-${clientId}`,
                              threadId: thread.id,
                              senderId: me.id,
                              mine: true,
                              text: 'Исполнение принято',
                              clientId,
                              createdAt: new Date().toISOString(),
                              editedAt: '',
                              deleted: false,
                              receipt: 'sending',
                              attachments: [],
                              agent: null,
                              replyLabel: quote.label,
                              replyText: quote.text,
                              replyKind: 'accepted'
                            }
                          ])
                          void api
                            .chatCommand({
                              type: 'send_message',
                              client_id: clientId,
                              thread_id: thread.id === 'support' ? '' : thread.id,
                              peer_id: thread.peerId,
                              text: 'Исполнение принято',
                              file_ids: [],
                              reply_label: quote.label,
                              reply_text: quote.text,
                              reply_kind: 'accepted'
                            })
                            .then(() => {
                              setMessages((prev) =>
                                prev.map((item) =>
                                  item.clientId === clientId ? { ...item, receipt: 'delivered' } : item
                                )
                              )
                            })
                            .catch(() => {
                              setMessages((prev) =>
                                prev.map((item) =>
                                  item.clientId === clientId ? { ...item, receipt: 'failed' } : item
                                )
                              )
                            })
                        }}
                      />
                    )}
                    {message.agent && (
                      <button
                        type="button"
                        className="messenger-agent-card"
                        onClick={() => setOffer({ agent: message.agent!, mine: message.mine })}
                      >
                        <span className="messenger-agent-ico">{(message.agent.title[0] || 'А').toUpperCase()}</span>
                        <span>
                          <strong>{message.agent.title}</strong>
                          <em>{localizeStatusText(message.agent.status || message.agent.phase || '', 'Агент')}</em>
                        </span>
                      </button>
                    )}
                    {message.attachments.map((file) => (
                      <button
                        key={file.id || file.filename}
                        type="button"
                        className="messenger-file-card"
                        onClick={() => {
                          void window.api.download({
                            url: `/api/v1/chat/files/${file.id}`,
                            defaultName: file.filename,
                            token: api.getToken()
                          })
                        }}
                      >
                        <span>{(file.filename.split('.').pop() || 'FILE').slice(0, 3).toUpperCase()}</span>
                        <b>{file.filename}</b>
                      </button>
                    ))}
                    {kind === 'check' ? (
                      <div className="messenger-check-foot">
                        <span>Только вам</span>
                        <span>{formatTime(message.createdAt)}</span>
                      </div>
                    ) : kind === 'done' || kind === 'accepted' ? (
                      <div className="messenger-report-foot">
                        <span>{kind === 'accepted' ? 'Принято в 1С' : 'Отправлено в 1С'}</span>
                        <span>
                          {formatTime(message.createdAt)}
                          {message.mine && <ReceiptTicks status={message.receipt} />}
                        </span>
                      </div>
                    ) : (
                      <div className="messenger-bubble-time">
                        {message.editedAt && <span className="messenger-edited">изменено</span>}
                        {formatTime(message.createdAt)}
                        {message.mine && <ReceiptTicks status={message.receipt} />}
                      </div>
                    )}
                  </article>
                </div>
              )
            })}
            </div>
          </div>
        </div>

        {error && <div className="messenger-error">{error}</div>}
        {supportClosed ? (
          <p className="messenger-locked">
            {supportStatus === 'rejected'
              ? 'Заявка отклонена. Писать в неё уже нельзя.'
              : 'Заявка выполнена. Писать в неё уже нельзя.'}
          </p>
        ) : (
        <>
        {pendingFiles.length > 0 && (
          <div className="messenger-pending">
            {pendingFiles.map((path) => (
              <span key={path}>{path.split(/[/\\]/).pop()}</span>
            ))}
          </div>
        )}

        {reply && (
          <div className="messenger-editing">
            <CornerUpLeft size={13} aria-hidden />
            <span>
              {reply.label}
              <em>{reply.text}</em>
            </span>
            <button
              type="button"
              title="Отменить ответ"
              onClick={() => {
                replyRef.current = null
                setReply(null)
              }}
            >
              <X size={14} aria-hidden />
            </button>
          </div>
        )}
        {editing && (
          <div className="messenger-editing">
            <Pencil size={13} aria-hidden />
            <span>
              Редактирование: <em>{editing.text}</em>
            </span>
            <button type="button" title="Отменить (Esc)" onClick={cancelEdit}>
              <X size={14} aria-hidden />
            </button>
          </div>
        )}
        <div className="messenger-composer">
          <div className="messenger-composer-box">
            <textarea
              ref={composerRef}
              value={text}
              placeholder={editing ? 'Новый текст сообщения' : reply ? 'Вопрос по задаче' : 'Сообщение'}
              rows={1}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape' && (editing || reply)) {
                  event.preventDefault()
                  if (editing) cancelEdit()
                  replyRef.current = null
                  setReply(null)
                  return
                }
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault()
                  void send()
                }
              }}
            />
            <div className="messenger-composer-tools">
              <button
                type="button"
                className="messenger-tool-btn"
                title="Агент"
                onClick={() => void openAgentPicker()}
              >
                А
              </button>
              <button
                type="button"
                className="messenger-tool-btn"
                title="Файл"
                onClick={() => void pickFiles()}
              >
                <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden>
                  <path
                    d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
              </button>
              <button
                type="button"
                className="messenger-send-btn"
                title="Отправить"
                disabled={busy}
                onClick={() => void send()}
              >
                <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden>
                  <path
                    d="M12 19V5M5 12l7-7 7 7"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
              </button>
            </div>
          </div>
        </div>
        </>
        )}
      </section>
      {stageTask ? (
        <TaskStagePanel
          user={me}
          task={{
            id: stageTask.id,
            kind: stageTask.kind,
            text: stageTask.text,
            number: stageTask.number,
            refKey: stageTask.refKey,
            statusLabel: stageTask.statusLabel,
            taskId: stageTask.docflowTaskId,
            taskNumber: ''
          }}
          onClose={() => setStageTask(null)}
        />
      ) : null}

      {!isSupport && sideOpen && (
        <aside className="messenger-side">
          <div className="messenger-side-head">
            <div className="messenger-side-title">О сотруднике</div>
            <button
              type="button"
              className="messenger-side-hide"
              title="Скрыть"
              aria-label="Скрыть карточку сотрудника"
              onClick={() => setEmployeeCard(false)}
            >
              <ChevronRight size={16} aria-hidden />
            </button>
          </div>
          <div className="messenger-profile">
            <div className="messenger-side-avatar">
              {avatar ? <img src={avatar} alt="" /> : initials(thread.title)}
            </div>
            <div className="messenger-side-name">{thread.title}</div>
            <div className="messenger-side-pos">{thread.position || 'Должность не указана'}</div>
            <div className={`messenger-side-status ${statusTone(thread)}`}>{statusLabel(thread)}</div>
          </div>

          <div className="messenger-side-label">Общие материалы</div>
          {materials.length === 0 && <div className="messenger-side-empty">Нет общих материалов</div>}
          {materials.map((file) => (
            <button
              key={file.id || file.filename}
              type="button"
              className="messenger-side-card"
              onClick={() => {
                void window.api.download({
                  url: `/api/v1/chat/files/${file.id}`,
                  defaultName: file.filename,
                  token: api.getToken()
                })
              }}
            >
              <span>{(file.filename.split('.').pop() || 'FILE').slice(0, 3).toUpperCase()}</span>
              <div>
                <b>{file.filename}</b>
                <i>{[file.mime.split('/').pop()?.toUpperCase(), formatSize(file.size)].filter(Boolean).join(' · ')}</i>
              </div>
            </button>
          ))}

          <div className="messenger-side-label">Связанные агенты</div>
          {linkedAgents.length === 0 && <div className="messenger-side-empty">Нет связанных агентов</div>}
          {linkedAgents.map((agent) => (
            <button
              key={agent.workflowId || agent.title}
              type="button"
              className="messenger-side-card"
              onClick={() => setOffer({ agent, mine: false })}
            >
              <span className="round">{(agent.title[0] || 'А').toUpperCase()}</span>
              <div>
                <b>{agent.title}</b>
                <i>{localizeStatusText(agent.status || agent.phase || '', 'Агент')}</i>
              </div>
            </button>
          ))}
        </aside>
      )}

      {!isSupport && !sideOpen && (
        <button
          type="button"
          className="messenger-side-reveal"
          title="Показать карточку сотрудника"
          aria-label="Показать карточку сотрудника"
          onClick={() => setEmployeeCard(true)}
        >
          <ChevronLeft size={16} aria-hidden />
        </button>
      )}

      {pickerOpen && (
        <div className="messenger-modal" onClick={() => setPickerOpen(false)}>
          <div className="messenger-dialog" onClick={(event) => event.stopPropagation()}>
            <h3>Поделиться агентом</h3>
            <p>Выберите агента, карточку увидит собеседник и сможет добавить к себе.</p>
            <div className="messenger-dialog-list">
              {agents.length === 0 && <div className="messenger-side-empty">Нет агентов для отправки</div>}
              {agents.map((agent) => (
                <button
                  key={agent.id}
                  type="button"
                  className="messenger-side-card"
                  onClick={async () => {
                    setPickerOpen(false)
                    const payload = await buildSharePayload(agent)
                    void send(payload)
                  }}
                >
                  <span className="round">{(agent.title[0] || 'А').toUpperCase()}</span>
                  <div>
                    <b>{agent.title}</b>
                    <i>{localizeStatusText(agent.status || agent.phase || '', 'Агент')}</i>
                  </div>
                </button>
              ))}
            </div>
            <button className="btn-ghost" onClick={() => setPickerOpen(false)}>
              Отмена
            </button>
          </div>
        </div>
      )}

      {offer && (
        <div className="messenger-modal" onClick={() => setOffer(null)}>
          <div className="messenger-dialog" onClick={(event) => event.stopPropagation()}>
            <h3>{offer.agent.title}</h3>
            <p>
              {offer.mine
                ? 'Так выглядит отправленная карточка агента.'
                : 'Карточка агента из чата. Можно добавить к себе или отказаться.'}
            </p>
            <div className="messenger-offer-rows">
              <label>Описание</label>
              <div>{offer.agent.description || 'не указано'}</div>
              <label>Цель</label>
              <div>{offer.agent.goal || 'не указана'}</div>
              <label>Триггер</label>
              <div>{offer.agent.triggerSummary || offer.agent.triggerKind || 'не указан'}</div>
              <label>Инструменты</label>
              <div>{offer.agent.tools.join(', ') || 'не указаны'}</div>
            </div>
            {offer.mine ? (
              <button className="btn-primary" onClick={() => setOffer(null)}>
                Закрыть
              </button>
            ) : (
              <div className="messenger-offer-actions">
                <button className="btn-ghost" onClick={() => setOffer(null)}>
                  Отказаться
                </button>
                <button className="btn-primary" onClick={() => void acceptAgent(offer.agent)}>
                  Добавить
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {dueTask && (
        <div className="messenger-modal" onClick={() => { if (!dueBusy) setDueTask(null) }}>
          <div className="messenger-dialog messenger-complete" onClick={(event) => event.stopPropagation()}>
            <div className="messenger-complete-head">
              <h3>Изменить срок</h3>
              <button
                type="button"
                className="messenger-complete-close"
                aria-label="Закрыть"
                disabled={dueBusy}
                onClick={() => setDueTask(null)}
              >
                <X size={16} aria-hidden />
              </button>
            </div>
            <div className="messenger-reply-quote">
              <span>{taskMeta(dueTask)}</span>
              <b>{dueTask.text}</b>
            </div>
            <input
              className="messenger-complete-date"
              type="date"
              value={dueValue}
              onChange={(event) => setDueValue(event.target.value)}
            />
            {dueError && <div className="messenger-error">{dueError}</div>}
            <div className="messenger-complete-actions">
              <button type="button" className="btn-ghost" disabled={dueBusy} onClick={() => setDueTask(null)}>
                Отмена
              </button>
              <button type="button" className="btn-primary" disabled={dueBusy} onClick={() => void submitDue()}>
                {dueBusy ? 'Сохранение…' : 'Сохранить'}
              </button>
            </div>
          </div>
        </div>
      )}

      {closing && (
        <div className="messenger-modal" onClick={() => { if (!closeBusy) setClosing(null) }}>
          <div className="messenger-dialog messenger-complete" onClick={(event) => event.stopPropagation()}>
            <div className="messenger-complete-head">
              <h3>Закрыть задачу</h3>
              <button
                type="button"
                className="messenger-complete-close"
                aria-label="Закрыть"
                disabled={closeBusy}
                onClick={() => setClosing(null)}
              >
                <X size={16} aria-hidden />
              </button>
            </div>
            <div className="messenger-reply-quote">
              <span>{taskMeta(closing)}</span>
              <b>{closing.text}</b>
            </div>
            <p>Задача исполнителя будет закрыта, исполнение принято.</p>
            <textarea
              className="messenger-complete-note"
              value={closeComment}
              placeholder="Комментарий (необязательно)"
              rows={3}
              onChange={(event) => setCloseComment(event.target.value)}
            />
            {closeError && <div className="messenger-error">{closeError}</div>}
            <div className="messenger-complete-actions">
              <button type="button" className="btn-ghost" disabled={closeBusy} onClick={() => setClosing(null)}>
                Отмена
              </button>
              <button type="button" className="btn-primary" disabled={closeBusy} onClick={() => void submitAuthorClose()}>
                {closeBusy ? 'Закрываем…' : 'Закрыть задачу'}
              </button>
            </div>
          </div>
        </div>
      )}

      {completing && (
        <div className="messenger-modal" onClick={() => { if (!completeBusy) setCompleting(null) }}>
          <div className="messenger-dialog messenger-complete" onClick={(event) => event.stopPropagation()}>
            <div className="messenger-complete-head">
              <h3>Выполнить задачу</h3>
              <button
                type="button"
                className="messenger-complete-close"
                aria-label="Закрыть"
                disabled={completeBusy}
                onClick={() => setCompleting(null)}
              >
                <X size={16} aria-hidden />
              </button>
            </div>
            <div className="messenger-reply-quote">
              <span>{taskMeta(completing)}</span>
              <b>{completing.text}</b>
            </div>
            <textarea
              className="messenger-complete-note"
              value={completeComment}
              placeholder="Комментарий для 1С"
              rows={4}
              onChange={(event) => setCompleteComment(event.target.value)}
            />
            <div className="messenger-complete-files">
              <label className="messenger-complete-pick">
                <Paperclip size={15} aria-hidden />
                Приложить файл
                <input
                  type="file"
                  onChange={(event) => {
                    setCompleteFile(event.target.files?.[0] ?? null)
                    event.target.value = ''
                  }}
                />
              </label>
              {completeFile && (
                <div className="messenger-complete-chosen">
                  <b title={completeFile.name}>{completeFile.name}</b>
                  <button
                    type="button"
                    aria-label="Убрать файл"
                    disabled={completeBusy}
                    onClick={() => setCompleteFile(null)}
                  >
                    <X size={14} aria-hidden />
                  </button>
                </div>
              )}
            </div>
            {completeError && <div className="messenger-error">{completeError}</div>}
            <div className="messenger-complete-actions">
              <button type="button" className="btn-ghost" disabled={completeBusy} onClick={() => setCompleting(null)}>
                Отмена
              </button>
              <button type="button" className="btn-primary" disabled={completeBusy} onClick={() => void submitComplete()}>
                {completeBusy ? 'Отправка…' : 'Отправить в 1С'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
