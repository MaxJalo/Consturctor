import { useEffect, useState } from 'react'
import { updateVoiceDock } from '../agentPlatform/voice/voiceDock'
import { api } from '../api/client'
import type { ChatAttachment, ChatThread, SupportTicketItem } from '../api/types'
import { formatDueDate, supportStatusLabel } from './supportStatus'

type SupportCategory = 'wish' | 'bug'

const TABS: { id: SupportCategory; label: string; empty: string }[] = [
  { id: 'wish', label: 'Пожелания', empty: 'Пожеланий пока нет' },
  { id: 'bug', label: 'Ошибки', empty: 'Ошибок пока нет' }
]

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

type PendingShot = { path: string; preview: string }

function releaseShot(shot: PendingShot): void {
  if (shot.preview.startsWith('blob:')) URL.revokeObjectURL(shot.preview)
}

function todayInputValue(): string {
  const now = new Date()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${now.getFullYear()}-${month}-${day}`
}

function placeVoice(node: HTMLDivElement | null): void {
  updateVoiceDock({ corner: node })
}

function clipboardImage(event: React.ClipboardEvent): File | null {
  const fromFiles = Array.from(event.clipboardData?.files || []).find((file) => file.type.startsWith('image/'))
  if (fromFiles) return fromFiles
  const item = Array.from(event.clipboardData?.items || []).find((entry) => entry.type.startsWith('image/'))
  return item?.getAsFile() || null
}

export function SupportBubble({
  meId,
  reveal = 0,
  onOpenTicket
}: {
  meId: string
  reveal?: number
  onOpenTicket: (thread: ChatThread) => void
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [tab, setTab] = useState<SupportCategory>('wish')
  const [creating, setCreating] = useState(false)
  const [subject, setSubject] = useState('')
  const [comment, setComment] = useState('')
  const [dueOn, setDueOn] = useState('')
  const [pendingFiles, setPendingFiles] = useState<PendingShot[]>([])
  const [items, setItems] = useState<SupportTicketItem[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function load(): Promise<SupportTicketItem[]> {
    const rows = await api.listMySupportTickets()
    setItems(rows)
    return rows
  }

  useEffect(() => {
    if (!reveal) return
    setOpen(true)
  }, [reveal])

  useEffect(() => {
    let alive = true
    const refresh = (): void => {
      void load().catch((err: unknown) => {
        if (alive && open) setError(err instanceof Error ? err.message : 'Не удалось открыть поддержку')
      })
    }
    if (open) setError('')
    refresh()
    const timer = window.setInterval(refresh, 12000)
    const unsubscribe = window.api.onChatEvent?.((payload) => {
      const kind = String(payload.type || '')
      if (kind === 'chat_message' || kind === 'ticket_updated' || kind === 'chat_receipt') refresh()
    })
    return () => {
      alive = false
      window.clearInterval(timer)
      unsubscribe?.()
    }
  }, [open])

  function resetForm(): void {
    setPendingFiles((prev) => {
      prev.forEach(releaseShot)
      return []
    })
    setSubject('')
    setComment('')
    setDueOn('')
    setCreating(false)
    setError('')
  }

  function removeShot(path: string): void {
    setPendingFiles((prev) => {
      const shot = prev.find((item) => item.path === path)
      if (shot) releaseShot(shot)
      return prev.filter((item) => item.path !== path)
    })
  }

  async function pasteScreenshot(event: React.ClipboardEvent): Promise<void> {
    const items = Array.from(event.clipboardData?.items || [])
    const hasImage = items.some((item) => item.type.startsWith('image/'))
    const hasText = items.some((item) => item.kind === 'string' && item.type.startsWith('text/'))
    if (!hasImage && hasText) return
    const imageFile = clipboardImage(event)
    const direct = imageFile ? window.api.getPathForFile(imageFile) : ''
    const saved = direct || (await window.api.saveClipboardImage?.()) || ''
    if (!saved) {
      if (hasImage) setError('Не удалось вставить скриншот')
      return
    }
    event.preventDefault()
    const preview = imageFile
      ? URL.createObjectURL(imageFile)
      : (await window.api.readLocalImage(saved).catch(() => '')) || ''
    if (!preview) {
      setError('Не удалось вставить скриншот')
      return
    }
    setError('')
    setPendingFiles((prev) => {
      if (prev.some((item) => item.path === saved)) {
        if (preview.startsWith('blob:')) URL.revokeObjectURL(preview)
        return prev
      }
      return [...prev, { path: saved, preview }]
    })
  }

  async function createTicket(): Promise<void> {
    const title = subject.trim()
    const text = comment.trim()
    if (!title || !text || busy) return
    setBusy(true)
    setError('')
    const category = tab
    const known = new Set(items.map((item) => item.id))
    const clientId = `sup-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
    try {
      const uploaded: ChatAttachment[] = []
      for (const shot of pendingFiles) {
        uploaded.push(await api.uploadChatFile(shot.path))
      }
      await api.chatCommand({
        type: 'send_message',
        client_id: clientId,
        kind: 'support',
        category,
        origin: 'orchestrator',
        subject: title,
        due_on: dueOn,
        text,
        file_ids: uploaded.map((item) => item.id)
      })
      for (let attempt = 0; attempt < 8; attempt += 1) {
        const rows = await load()
        if (rows.some((item) => item.category === category && item.subject === title && !known.has(item.id))) {
          break
        }
        await wait(400)
      }
      resetForm()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Не удалось создать заявку')
    } finally {
      setBusy(false)
    }
  }

  function openTicket(item: SupportTicketItem): void {
    if (!item.threadId) return
    const mine = item.authorId === meId
    setOpen(false)
    onOpenTicket({
      id: item.threadId,
      kind: 'support',
      title: mine ? item.assigneeFio || 'Поддержка' : item.authorFio || 'Поддержка',
      position: item.subject || 'Поддержка',
      preview: item.preview,
      lastMessageAt: item.queuedAt,
      unread: 0,
      pinned: true,
      peerId: mine ? item.assignedTo : item.authorId,
      activityStatus: '',
      online: false,
      ticketStatus: item.status,
      avatarUrl: null
    })
  }

  const visible = items.filter((item) => item.category === tab)
  const alerts = items.filter((item) => item.unread > 0).length
  const empty = TABS.find((item) => item.id === tab)?.empty || ''
  const canCreate = Boolean(subject.trim() && comment.trim())

  return (
    <div className="chat-dock">
      {open && (
        <div className="chat-dock-panel is-assistant" role="dialog" aria-label="Техническая поддержка">
          <div className="chat-dock-tabs">
            {TABS.map((item) => (
              <button
                key={item.id}
                type="button"
                className={`chat-dock-tab${tab === item.id ? ' is-active' : ''}`}
                onClick={() => {
                  setTab(item.id)
                  resetForm()
                }}
              >
                {item.label}
              </button>
            ))}
          </div>
          {creating ? (
            <form
              className="chat-dock-create"
              onPaste={(event) => {
                void pasteScreenshot(event)
              }}
              onSubmit={(event) => {
                event.preventDefault()
                void createTicket()
              }}
            >
              <input
                value={subject}
                onChange={(event) => setSubject(event.target.value)}
                placeholder="Тема"
                maxLength={200}
              />
              <textarea
                rows={4}
                value={comment}
                onChange={(event) => setComment(event.target.value)}
                placeholder="Комментарий"
              />
              <label className="chat-dock-due">
                Желаемый срок
                <input type="date" value={dueOn} min={todayInputValue()} onChange={(event) => setDueOn(event.target.value)} />
              </label>
              {pendingFiles.length > 0 ? (
                <div className="chat-dock-shots">
                  {pendingFiles.map((shot) => (
                    <div key={shot.path} className="chat-dock-shot">
                      <img src={shot.preview} alt="" />
                      <button type="button" aria-label="Убрать скриншот" onClick={() => removeShot(shot.path)}>
                        ×
                      </button>
                    </div>
                  ))}
                </div>
              ) : null}
              {error ? <p className="chat-dock-error">{error}</p> : null}
              <div className="chat-dock-create-actions">
                <button type="button" className="chat-dock-cancel" onClick={resetForm}>
                  Отмена
                </button>
                <button type="submit" className="chat-dock-submit" disabled={busy || !canCreate}>
                  Создать
                </button>
              </div>
            </form>
          ) : (
            <>
              <div className="chat-dock-log">
                {visible.length === 0 ? <p className="chat-dock-hint">{empty}</p> : null}
                {visible.map((item) => (
                  <article
                    key={item.id}
                    className={item.unread > 0 ? 'chat-dock-ticket is-unread' : 'chat-dock-ticket'}
                    role="button"
                    tabIndex={0}
                    onClick={() => openTicket(item)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault()
                        openTicket(item)
                      }
                    }}
                  >
                    <h3>
                      <span>{item.subject || 'Без темы'}</span>
                      {item.unread > 0 ? (
                        <i className="chat-dock-unread">{item.unread > 9 ? '9+' : item.unread}</i>
                      ) : null}
                    </h3>
                    {item.preview ? <p>{item.preview}</p> : null}
                    {item.dueOn ? <div className="chat-dock-due-line">Срок: {formatDueDate(item.dueOn)}</div> : null}
                    <div className={`chat-dock-status is-${item.status || 'queued'}`}>
                      {supportStatusLabel(item.status, item.assigneeFio)}
                    </div>
                  </article>
                ))}
              </div>
              {error ? <p className="chat-dock-error">{error}</p> : null}
              <button type="button" className="chat-dock-plus" title="Создать" onClick={() => setCreating(true)}>
                +
              </button>
            </>
          )}
        </div>
      )}
      <div className="chat-dock-row">
        <div className="chat-dock-voice" ref={placeVoice} />
        <button type="button" className="chat-dock-btn" onClick={() => setOpen((value) => !value)}>
          Поддержка
          {alerts > 0 ? <i className="chat-dock-alert">{alerts > 9 ? '9+' : alerts}</i> : null}
        </button>
      </div>
    </div>
  )
}
