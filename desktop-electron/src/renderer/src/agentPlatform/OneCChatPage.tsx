import { useCallback, useEffect, useState } from 'react'
import { OrchSlotMain } from '../layout/GridSlots'
import { apiGet } from './api/client'
import type { PlatformSession, PlatformSessionsResponse } from './api/types'
import { BotIcon, FileIcon, FolderIcon, RefreshIcon } from './components/Icons'
import { formatTime, SESSION_STATUS } from './platformLabels'
import { AgentSession, type ChatMode } from './pages/AgentSession'
import { formatSize } from './pages/SessionAttachments'
import { openOneCDialog, updateVoiceDock, useVoiceDock, voiceDock } from './voice/voiceDock'
import './styles/index.css'
import './styles/onec-chat.css'

const CONFIG_ID = 'onec-chat'
const SHOW_PROGRESS_KEY = 'orchestrator.agentPlatform.showProgress'
const RECENT_LIMIT = 12
const FILES_POLL_MS = 4000

const EXAMPLES = [
  'Сколько документов реализации проведено за прошлый месяц и на какую сумму?',
  'Выгрузи в Excel остатки товаров на складах с диаграммой по складам',
  'Топ-10 контрагентов по сумме продаж за этот год',
  'Найди мои незакрытые заказы клиентов старше 30 дней'
]

interface OneCStatus {
  server: string
  ref: string
  login: string
  ready: boolean
  error: string
  connected: boolean
}

interface ResultFile {
  name: string
  path: string
  full_path: string
  size: number
  modified: string
}

// Идущий диалог, из которого пользователь сам вышел в «Новый диалог»: заново его не открываем.
let leftDialog: string | null = null

function readShowProgress(): boolean {
  try {
    return localStorage.getItem(SHOW_PROGRESS_KEY) === 'true'
  } catch {
    return false
  }
}

function openFile(path: string): void {
  void window.api.openPath(path)
}

function ResultFiles({ session }: { session: PlatformSession }): React.JSX.Element | null {
  const [files, setFiles] = useState<ResultFile[]>([])
  const [folder, setFolder] = useState('')
  const running = session.status === 'running'

  useEffect(() => {
    let alive = true
    let timer = 0
    const load = async (): Promise<void> => {
      try {
        const data = await apiGet<{ folder: string; items: ResultFile[] }>(
          `/api/v1/platform/onec-chat/${encodeURIComponent(session.id)}/files`
        )
        if (!alive) return
        setFiles(data.items)
        setFolder(data.folder)
      } catch {
        /* панель файлов необязательна: диалог работает и без неё */
      }
      if (alive && running) timer = window.setTimeout(() => void load(), FILES_POLL_MS)
    }
    void load()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [session.id, session.turns, running])

  if (!files.length) return null
  return (
    <div className="onec-files" aria-label="Файлы чат-бота">
      <span className="onec-files-label">Файлы</span>
      {files.map((file) => (
        <button
          key={file.path}
          type="button"
          className="onec-file"
          title={`${file.path} · ${formatSize(file.size)} · открыть`}
          onClick={() => openFile(file.full_path)}
        >
          <FileIcon size={14} />
          <span>{file.name}</span>
        </button>
      ))}
      {folder ? (
        <button type="button" className="onec-file subtle" title="Открыть папку с результатами" onClick={() => openFile(folder)}>
          <FolderIcon size={14} />
          <span>Папка</span>
        </button>
      ) : null}
    </div>
  )
}

function ChatIntro({
  status,
  statusError,
  recent,
  onOpen,
  onRetry
}: {
  status: OneCStatus | null
  statusError: string
  recent: PlatformSession[]
  onOpen: (id: string) => void
  onRetry: () => void
}): React.JSX.Element {
  return (
    <div className="onec-intro">
      <span className="onec-intro-icon">
        <BotIcon size={26} />
      </span>
      <strong>Что сделать в 1С?</strong>
      <p>
        Чат-бот сам войдёт в базу{status?.ref ? ` «${status.ref}»` : ' 1С'} под вашей учётной записью
        {status?.login ? ` (${status.login})` : ''} и сразу выполнит просьбу: найдёт и посчитает данные, соберёт статистику,
        выгрузит таблицу в Excel. Данные в 1С он только читает. Задачи, не связанные с 1С, не выполняет.
      </p>
      {statusError ? (
        <p className="agent-error">
          {statusError}{' '}
          <button type="button" className="onec-link" onClick={onRetry}>
            <RefreshIcon size={13} /> Повторить
          </button>
        </p>
      ) : status && !status.ready ? (
        <p className="agent-error">{status.error}</p>
      ) : null}
      <ul className="onec-examples">
        {EXAMPLES.map((text) => (
          <li key={text}>{text}</li>
        ))}
      </ul>
      {recent.length ? (
        <section className="onec-recent">
          <h4>Недавние диалоги</h4>
          <ul>
            {recent.map((item) => (
              <li key={item.id}>
                <button type="button" onClick={() => onOpen(item.id)}>
                  <span className="onec-recent-title">{item.agent_title || item.prompt}</span>
                  <span className="onec-recent-time">{formatTime(item.updated_at || item.created_at)}</span>
                  <span className={`session-badge ${item.status}`}>{SESSION_STATUS[item.status] ?? item.status}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  )
}

/** Место голоса в поле ввода: сам разговор с Настей идёт на уровне приложения и сюда только показывается. */
function VoiceSlot({ idle }: { idle: boolean }): React.JSX.Element {
  useEffect(() => updateVoiceDock({ idle }), [idle])
  const place = useCallback((node: HTMLDivElement | null) => updateVoiceDock({ composer: node }), [])
  return <div className="onec-voice-slot" ref={place} />
}

/** Вкладка «1С Чат-бот»: один агент без плана работает с базой 1С через COM под текущим пользователем. */
export function OneCChatPage(): React.JSX.Element {
  // Открытый диалог переживает переключение вкладок, пока приложение не перезапущено.
  const { sessionId } = useVoiceDock()
  const [recent, setRecent] = useState<PlatformSession[]>([])
  const [status, setStatus] = useState<OneCStatus | null>(null)
  const [statusError, setStatusError] = useState('')
  const [showProgress, setShowProgressState] = useState(readShowProgress)

  const setShowProgress = useCallback((value: boolean) => {
    setShowProgressState(value)
    try {
      localStorage.setItem(SHOW_PROGRESS_KEY, String(value))
    } catch {
      /* настройка остаётся только в этом окне */
    }
  }, [])

  const open = useCallback((id: string | null) => openOneCDialog(id), [])

  const leave = useCallback(() => {
    leftDialog = sessionId
    openOneCDialog(null)
  }, [sessionId])

  const load = useCallback(async () => {
    setStatusError('')
    try {
      const [sessions, onec] = await Promise.all([
        apiGet<PlatformSessionsResponse>(`/api/v1/platform/sessions?config_id=${CONFIG_ID}&limit=${RECENT_LIMIT}`),
        apiGet<OneCStatus>('/api/v1/platform/onec/status')
      ])
      setRecent(sessions.items)
      setStatus(onec)
      const live = sessions.items.find((item) => item.status === 'running')
      if (live && live.id !== leftDialog && !voiceDock().sessionId) open(live.id)
    } catch (reason) {
      setStatusError(reason instanceof Error ? reason.message : 'Платформа агентов недоступна')
    }
  }, [open])

  useEffect(() => {
    if (!sessionId) void load()
  }, [load, sessionId])

  const chat: ChatMode = {
    title: '1С Чат-бот',
    createPath: '/api/v1/platform/onec-chat',
    createPlaceholder: 'Напишите, что нужно сделать в 1С: найти, посчитать, выгрузить…',
    placeholder: 'Следующая просьба по 1С',
    empty: (
      <ChatIntro status={status} statusError={statusError} recent={recent} onOpen={open} onRetry={() => void load()} />
    ),
    belowFeed: (session) => <ResultFiles session={session} />,
    voice: (idle) => <VoiceSlot idle={idle} />
  }

  return (
    <OrchSlotMain spanAll heavyEmbed>
      <div className="tt-root onec-chat" data-theme="light">
        <AgentSession
          target={sessionId ? { kind: 'session', sessionId } : { kind: 'create', configId: CONFIG_ID }}
          configs={[]}
          backLabel="Новый диалог"
          showProgress={showProgress}
          onShowProgress={setShowProgress}
          onBack={leave}
          onOpened={(id) => open(id)}
          chat={chat}
        />
      </div>
    </OrchSlotMain>
  )
}
