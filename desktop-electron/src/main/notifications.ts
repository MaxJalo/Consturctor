import { app, BrowserWindow, Notification } from 'electron'

const PING_MS = 20_000
const RECONNECT_MS = 4_000
const POLL_MS = 15_000
const KICK_MESSAGE = 'Выполнен вход на другом устройстве. Этот сеанс завершён.'

function notifyWindows(channel: string, payload: unknown): void {
  for (const win of BrowserWindow.getAllWindows()) {
    win.webContents.send(channel, payload)
  }
}

const INBOX_COALESCE_MS = 300
let inboxNotifyTimer: ReturnType<typeof setTimeout> | null = null

/** Одна пачка уведомлений — одно обновление бейджа и доски, не запрос на каждое. */
function notifyInboxChanged(): void {
  if (inboxNotifyTimer) return
  inboxNotifyTimer = setTimeout(() => {
    inboxNotifyTimer = null
    notifyWindows('inbox:changed', { id: '' })
  }, INBOX_COALESCE_MS)
}

export interface ToastPayload {
  title: string
  body?: string
  workflowId?: string
  runId?: string
  requestId?: string
  openDecisions?: boolean
  canStop?: boolean
}

const liveStartToasts = new Map<string, Notification>()
let stopRunHandler: ((workflowId: string, runId: string) => void) | null = null

export function setStopRunHandler(
  handler: ((workflowId: string, runId: string) => void) | null
): void {
  stopRunHandler = handler
}

export function isStartRunTitle(title: string): boolean {
  return /запуск начался|начат плановый запуск/i.test(title || '')
}

export function isFinishRunTitle(title: string): boolean {
  return /запуск закончен/i.test(title || '')
}

function closeStartToast(workflowId: string): void {
  const key = (workflowId || '').trim()
  if (!key) return
  const toast = liveStartToasts.get(key)
  if (!toast) return
  try {
    toast.close()
  } catch {
    /* already dismissed */
  }
  liveStartToasts.delete(key)
}

function stopFromToast(payload: ToastPayload): void {
  const workflowId = (payload.workflowId || '').trim()
  const runId = (payload.runId || '').trim()
  closeStartToast(workflowId)
  try {
    stopRunHandler?.(workflowId, runId)
  } catch {
    /* renderer still applies cancel */
  }
  for (const win of BrowserWindow.getAllWindows()) {
    if (win.isMinimized()) win.restore()
    win.show()
    win.focus()
  }
  notifyWindows('notification:stop', {
    workflowId,
    runId: payload.runId || ''
  })
}

/**
 * Show a native OS toast and, on click, focus the app window and ask the
 * renderer to open the related agent. Mirrors the desktop winotify behavior.
 */
const recentToasts = new Map<string, number>()
const TOAST_DEDUP_MS = 90_000

function toastKey(payload: ToastPayload): string {
  const title = (payload.title || '').trim()
  const workflowId = (payload.workflowId || '').trim()
  if (/Запуск начался|Запуск закончен/.test(title) && workflowId) {
    return `${title}|${workflowId}`
  }
  return `${title}|${workflowId}|${payload.runId || ''}|${payload.requestId || ''}`
}

function shouldSkipDuplicateToast(payload: ToastPayload): boolean {
  const key = toastKey(payload)
  const previous = recentToasts.get(key) || 0
  if (Date.now() - previous < TOAST_DEDUP_MS) return true
  recentToasts.set(key, Date.now())
  return false
}

/** Dev / Cursor: no Windows toast popups — log to integrated terminal instead. */
export function preferConsoleNotifications(): boolean {
  if (process.env.ORCH_CONSOLE_NOTIFY === '1') return true
  if (process.env.ORCH_DEV_QUIET === '1') return true
  try {
    if (!app.isPackaged) return true
  } catch {
    /* before app ready */
  }
  return false
}

export function showToast(payload: ToastPayload): void {
  if (shouldSkipDuplicateToast(payload)) return
  const title = (payload.title || '').trim() || 'Уведомление'
  const workflowId = (payload.workflowId || '').trim()
  const canStop = Boolean(payload.canStop || isStartRunTitle(title))
  if (isFinishRunTitle(title)) closeStartToast(workflowId)
  notifyInboxChanged()
  if (preferConsoleNotifications()) {
    const body = (payload.body || '').trim()
    console.log(`[notify] ${title}${body ? ` — ${body}` : ''}`)
    return
  }
  if (!Notification.isSupported()) {
    notifyWindows('notification:open', payload)
    return
  }
  const options: Electron.NotificationConstructorOptions = {
    title,
    body: (payload.body || '').trim(),
    timeoutType: canStop ? 'never' : 'default',
    urgency: canStop ? 'critical' : 'normal'
  }
  if (canStop) {
    options.actions = [{ type: 'button', text: 'Остановить' }]
    if (process.platform === 'win32') {
      options.toastXml = startToastXml(title, options.body || '', payload)
    }
  }
  const toast = new Notification(options)
  if (canStop && workflowId) liveStartToasts.set(workflowId, toast)
  toast.on('click', () => {
    for (const win of BrowserWindow.getAllWindows()) {
      if (win.isMinimized()) win.restore()
      win.show()
      win.focus()
    }
    notifyWindows('notification:open', {
      workflowId: payload.workflowId || '',
      runId: payload.runId || '',
      requestId: payload.requestId || '',
      body: payload.body || '',
      openDecisions: Boolean(payload.openDecisions || payload.requestId)
    })
  })
  toast.on('action', () => {
    if (canStop) stopFromToast(payload)
  })
  toast.on('close', () => {
    if (workflowId && liveStartToasts.get(workflowId) === toast) {
      liveStartToasts.delete(workflowId)
    }
  })
  toast.show()
}

function escapeXml(value: string): string {
  return (value || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function startToastXml(title: string, body: string, payload: ToastPayload): string {
  const wid = encodeURIComponent(payload.workflowId || '')
  const rid = encodeURIComponent(payload.runId || '')
  const stopArgs = escapeXml(`orch-stop:?wid=${wid}&rid=${rid}`)
  return (
    `<toast activationType="foreground" duration="long">` +
    `<visual><binding template="ToastGeneric">` +
    `<text>${escapeXml(title)}</text>` +
    `<text>${escapeXml(body)}</text>` +
    `</binding></visual>` +
    `<actions>` +
    `<action content="Остановить" arguments="${stopArgs}" activationType="foreground"/>` +
    `</actions></toast>`
  )
}

let activationInstalled = false

export function installToastActivation(): void {
  if (activationInstalled) return
  const handle = (
    Notification as typeof Notification & {
      handleActivation?: (callback: (details: {
        type?: string
        arguments?: string
        actionIndex?: number
      }) => void) => void
    }
  ).handleActivation
  if (typeof handle !== 'function') return
  activationInstalled = true
  handle((details) => {
    const raw = String(details?.arguments || '')
    if (!raw.startsWith('orch-stop:')) return
    const query = raw.slice(raw.indexOf('?') + 1)
    const params = new URLSearchParams(query)
    stopFromToast({
      title: 'Запуск начался',
      workflowId: decodeURIComponent(params.get('wid') || ''),
      runId: decodeURIComponent(params.get('rid') || ''),
      canStop: true
    })
  })
}

function websocketUrl(backendUrl: string, token: string): string {
  const url = new URL(backendUrl)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  url.pathname = '/api/v1/notifications/ws'
  url.search = `token=${encodeURIComponent(token)}`
  return url.toString()
}

export type NotificationCommand = Record<string, unknown>

export class NotificationGuard {
  private socket: WebSocket | null = null
  private token = ''
  private kicked = false
  private generation = 0
  private pingTimer: ReturnType<typeof setInterval> | null = null
  private pollTimer: ReturnType<typeof setInterval> | null = null
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  // Ids already toasted, so WS pushes and /pending polls do not double-notify.
  private readonly shownIds = new Set<string>()
  private readonly ackQueue: string[] = []
  private ackActive = 0

  constructor(
    private readonly backendUrl: string,
    private readonly onCommand?: (command: NotificationCommand) => void
  ) {}

  start(token: string): void {
    this.detach()
    this.token = token
    this.kicked = false
    this.shownIds.clear()
    this.connect()
    void this.pollPending()
    this.pollTimer = setInterval(() => {
      void this.pollPending()
    }, POLL_MS)
  }

  stop(): void {
    this.detach()
  }

  private detach(): void {
    this.generation += 1
    this.clearTimers()
    this.ackQueue.length = 0
    this.token = ''
    const socket = this.socket
    this.socket = null
    if (socket) {
      try {
        socket.close()
      } catch {
        /* ignore */
      }
    }
  }

  private isLive(generation: number, socket?: WebSocket | null): boolean {
    if (this.kicked || this.generation !== generation || !this.token) return false
    if (socket && this.socket !== socket) return false
    return true
  }

  private connect(): void {
    if (!this.token || this.kicked) return
    const generation = this.generation
    const socket = new WebSocket(websocketUrl(this.backendUrl, this.token))
    this.socket = socket

    socket.addEventListener('open', () => {
      if (!this.isLive(generation, socket)) return
      this.startPing()
      void this.pollPending()
    })

    socket.addEventListener('message', (event) => {
      if (!this.isLive(generation, socket)) return
      this.onMessage(String(event.data || ''))
    })

    socket.addEventListener('close', (event) => {
      if (this.generation !== generation) return
      if (this.socket === socket) this.socket = null
      this.clearPing()
      if (this.kicked) return
      // 4001 is sent both to the replaced remote session and to our own
      // previous socket after reconnect. Only a live session_replaced or a
      // 401 on the current token should log this window out.
      if (event.code === 4001) return
      this.scheduleReconnect()
    })

    socket.addEventListener('error', () => {
      /* close handler reconnects */
    })
  }

  private onMessage(text: string): void {
    if (text === 'pong' || text === 'ping') return
    let payload: Record<string, unknown>
    try {
      payload = JSON.parse(text) as Record<string, unknown>
    } catch {
      return
    }
    const kind = String(payload.type || '')
    if (kind === 'session_replaced') {
      this.kick(String(payload.message || KICK_MESSAGE))
      return
    }
    if (
      kind === 'evaluate_trigger' ||
      kind === 'run_agent' ||
      kind === 'form_orchestrator' ||
      kind === 'calc_orchestrator'
    ) {
      this.onCommand?.(payload)
      return
    }
    if (kind === 'notification') {
      this.handleNotification(payload)
      return
    }
    if (kind === 'board_updated') {
      notifyWindows('board:updated', payload)
      return
    }
    if (
      kind === 'chat_message' ||
      kind === 'chat_message_updated' ||
      kind === 'chat_message_deleted' ||
      kind === 'thread_opened' ||
      kind === 'chat_receipt' ||
      kind === 'presence' ||
      kind === 'ticket_updated' ||
      kind === 'chat_peer_tasks'
    ) {
      notifyWindows('chat:event', payload)
    }
  }

  private handleNotification(payload: Record<string, unknown>): void {
    const id = String(payload.id || '')
    if (id && this.shownIds.has(id)) return
    if (id) this.shownIds.add(id)
    const title = String(payload.title || '')
    showToast({
      title,
      body: String(payload.body || ''),
      workflowId: String(payload.workflow_id || payload.workflowId || ''),
      runId: String(payload.run_id || payload.runId || ''),
      openDecisions: /ожидает подтверждения/i.test(title),
      canStop: isStartRunTitle(title)
    })
    notifyInboxChanged()
    if (id) this.enqueueAck(id)
  }

  private enqueueAck(id: string): void {
    if (!id || this.ackQueue.includes(id)) return
    this.ackQueue.push(id)
    this.pumpAcks()
  }

  private pumpAcks(): void {
    const limit = 3
    while (this.ackActive < limit && this.ackQueue.length && this.token && !this.kicked) {
      const id = this.ackQueue.shift()
      if (!id) break
      this.ackActive += 1
      void this.ack(id).finally(() => {
        this.ackActive -= 1
        this.pumpAcks()
      })
    }
  }

  private async ack(id: string): Promise<void> {
    const token = this.token
    if (!token || this.kicked) return
    try {
      await fetch(
        `${this.backendUrl}/api/v1/notifications/${encodeURIComponent(id)}/ack`,
        {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${token}`,
            Accept: 'application/json'
          }
        }
      )
    } catch {
      /* the next poll re-delivers if ack did not land */
    }
  }

  private kick(message: string): void {
    if (this.kicked) return
    this.kicked = true
    const text = message.trim() || KICK_MESSAGE
    this.detach()
    notifyWindows('session:kicked', { message: text })
  }

  private async pollPending(): Promise<void> {
    const generation = this.generation
    const token = this.token
    if (!token || this.kicked) return
    try {
      const response = await fetch(`${this.backendUrl}/api/v1/notifications/pending`, {
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: 'application/json'
        }
      })
      if (!this.isLive(generation) || this.token !== token) return
      if (response.status === 401) {
        this.kick(KICK_MESSAGE)
        return
      }
      if (!response.ok) return
      const items = (await response.json()) as unknown
      if (!this.isLive(generation) || this.token !== token) return
      if (!Array.isArray(items)) return
      for (const item of items) {
        if (item && typeof item === 'object') {
          this.handleNotification(item as Record<string, unknown>)
        }
      }
    } catch {
      /* network blips are retried on the next poll */
    }
  }

  private startPing(): void {
    this.clearPing()
    this.pingTimer = setInterval(() => {
      if (this.socket && this.socket.readyState === WebSocket.OPEN) {
        this.socket.send('ping')
      }
    }, PING_MS)
  }

  private scheduleReconnect(): void {
    if (this.kicked || !this.token || this.reconnectTimer) return
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null
      this.connect()
    }, RECONNECT_MS)
  }

  private clearPing(): void {
    if (this.pingTimer) {
      clearInterval(this.pingTimer)
      this.pingTimer = null
    }
  }

  private clearTimers(): void {
    this.clearPing()
    if (this.pollTimer) {
      clearInterval(this.pollTimer)
      this.pollTimer = null
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
  }
}
