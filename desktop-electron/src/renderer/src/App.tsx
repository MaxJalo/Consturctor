import { useEffect, useRef, useState } from 'react'
import { Sidebar, type PageKey } from './components/Sidebar'
import { UserMenu } from './components/UserMenu'
import { LoginPage } from './pages/LoginPage'
import { CreatePage } from './pages/CreatePage'
import { AgentsPage } from './pages/AgentsPage'
import { InstructionLibraryPage } from './pages/InstructionLibraryPage'
import { FilesPage } from './pages/FilesPage'
import { KpiPage } from './pages/SimplePages'
import { OrchestratorPage } from './pages/OrchestratorPage'
import { ReviewPage } from './pages/ReviewPage'
import { RegulationChatPage } from './pages/RegulationChatPage'
import { RegulationCreationHistoryPage } from './pages/RegulationCreationHistoryPage'
import { BpProcessesPage } from './pages/BpProcessesPage'
import { BpProcessPage } from './pages/BpProcessPage'
import { ScreenWatchPage } from './pages/ScreenWatchPage'
import { ScreenAgentPage } from './pages/ScreenAgentPage'
import { hasSelectedProcessesText, isProcessSelectText, visibleAssistantText } from './utils/regulationChat'
import { RoleMatchPage } from './pages/RoleMatchPage'
import { ReadinessPage } from './pages/ReadinessPage'
import { SuggestionsPage } from './pages/SuggestionsPage'
import { PassportPage } from './pages/PassportPage'
import { AgentStudioPage } from './pages/AgentStudioPage'
import { RunBannerCarousel, type BannerEntry } from './components/RunBannerCarousel'
import { useFormation } from './components/agentfeed'
import { useRuns, deriveLatestOutput } from './store/runs'
import { isInFlightRunStatus, isLiveRunState } from './store/liveRun'
import { AgentRunRouter } from './pages/AgentRunRouter'
import { PlatformCreatePage, showCreateSession } from './agentPlatform/PlatformCreatePage'
import { PlatformAgentPage, platformWorkflowId } from './agentPlatform/PlatformAgentPage'
import { AgentSchedulePage } from './pages/AgentSchedulePage'
import { AgentKpiPreviewPage } from './pages/AgentKpiPreviewPage'
import { AgentHistoryPage } from './pages/AgentHistoryPage'
import { MessengerPage } from './pages/MessengerPage'
import { SupportBubble } from './support/SupportBubble'
import { SupportDeskPage } from './support/SupportDeskPage'
import { canOpenSupportDesk } from './support/supportAdmins'
import { agentClient } from './api/agent'
import { api, notesFromPassport, suggestionsFromRoleMatch } from './api/client'
import { applyLocalPassportAnswers, localPassportFromSuggestion } from './api/localPassport'
import { clearAvatarCache, loadUserAvatar } from './api/avatars'
import type {
  AgentDraft,
  AgentSuggestion,
  LoginResult,
  PassportSession,
  RegulationCreationSession,
  RegulationParseResult,
  RoleMatchResult,
  ScheduleDraft,
  UserProfile,
  ChatThread,
  DirectoryUser
} from './api/types'
import {
  clearComCredentials,
  clearSession,
  comCredentials,
  loadSession,
  saveSession,
  setComCredentials
} from './store/session'

function rememberPosition(user: UserProfile): void {
  const position = (user.position || '').trim()
  if (!user.id || !user.fio || !position) return
  void window.api
    .saveProfileCache({
      userId: user.id,
      fio: user.fio,
      department: user.department || '',
      position
    })
    .catch(() => undefined)
}

const CONSTRUCTOR_ORCHESTRATOR_TABS = false
let constructorHandoffApplied = ''

type View =
  | { kind: 'tab'; key: PageKey }
  | { kind: 'review'; result: RegulationParseResult }
  | { kind: 'regchat' }
  | { kind: 'reghistory' }
  | { kind: 'bpprocesses' }
  | { kind: 'screenwatch' }
  | { kind: 'screenagent' }
  | { kind: 'bpprocess'; processId: string; title: string }
  | { kind: 'rolematch' }
  | { kind: 'readiness' }
  | { kind: 'suggestions' }
  | { kind: 'passport' }
  | { kind: 'studio'; workflowId: string; title: string }
  | { kind: 'agentrun'; workflowId: string; title: string; autoStart?: boolean }
  | { kind: 'platformcreate'; fromProcess?: { processId: string; title: string } }
  | { kind: 'platformagent'; agentId: string; title: string }
  | { kind: 'schedule'; workflowId: string; title: string; published?: boolean }
  | { kind: 'kpi'; workflowId: string; title: string; draft: ScheduleDraft }
  | { kind: 'history'; workflowId: string; title: string; runId?: string }
  | { kind: 'chat'; thread: ChatThread }
  | { kind: 'loading'; title: string; subtitle: string }
  | { kind: 'soon'; title: string; note: string }

function decodeJwtPart(part: string): string {
  const normalized = part.replace(/-/g, '+').replace(/_/g, '/')
  const padded = normalized + '='.repeat((4 - (normalized.length % 4)) % 4)
  try {
    return decodeURIComponent(
      atob(padded)
        .split('')
        .map((ch) => `%${ch.charCodeAt(0).toString(16).padStart(2, '0')}`)
        .join('')
    )
  } catch {
    return ''
  }
}

function isConstructorToken(token: string): boolean {
  const parts = token.split('.')
  if (parts.length < 2) return false
  const payloadRaw = decodeJwtPart(parts[1] || '')
  if (!payloadRaw) return false
  try {
    const payload = JSON.parse(payloadRaw) as Record<string, unknown>
    const cid = String(payload.cid || payload.client || '').trim().toLowerCase()
    return !cid || cid === 'constructor'
  } catch {
    return false
  }
}

function fioKey(value: string): string {
  return value.trim().toLowerCase().replace(/\s+/g, ' ')
}

function fioEquals(left: string, right: string): boolean {
  const a = fioKey(left)
  const b = fioKey(right)
  return Boolean(a) && Boolean(b) && (a === b || a.startsWith(b) || b.startsWith(a))
}

function findExistingChat(threads: ChatThread[], name: string, peerId?: string): ChatThread | undefined {
  if (peerId) {
    const byPeer = threads.find((item) => item.kind !== 'support' && item.peerId === peerId)
    if (byPeer) return byPeer
  }
  return threads.find((item) => item.kind !== 'support' && fioEquals(item.title, name))
}

function isOpenRegulationDraft(session: RegulationCreationSession | null): boolean {
  if (!session?.draftId) return false
  if (session.resultRegulation || session.resultDocumentPath) return false
  return session.status !== 'finalized' && session.status !== 'closed'
}

function regulationDraftPreview(session: RegulationCreationSession | null): string {
  if (!session) return ''
  for (let i = session.messages.length - 1; i >= 0; i -= 1) {
    const item = session.messages[i]
    if (item.role !== 'assistant') continue
    const text = visibleAssistantText(item.content)
    if (text) return text
  }
  return ''
}

function lastRegulationQuestion(
  session: RegulationCreationSession | null
): { messageId: string; text: string } | null {
  if (!session || !isOpenRegulationDraft(session)) return null
  const last = session.messages[session.messages.length - 1]
  if (!last || last.role !== 'assistant') return null
  const text = visibleAssistantText(last.content).replace(/\s+/g, ' ').trim()
  if (!text) return null
  const alreadySelected = session.messages.some(
    (item) => item.role === 'user' && hasSelectedProcessesText(item.content || '')
  )
  if (alreadySelected && isProcessSelectText(text)) return null
  return { messageId: last.messageId || 'assistant-last', text }
}

function clipToastBody(text: string, max = 180): string {
  if (text.length <= max) return text
  return `${text.slice(0, max - 1).trim()}...`
}

export function App(): React.JSX.Element {
  const [booting, setBooting] = useState(true)
  const [user, setUser] = useState<UserProfile | null>(null)
  const [showLogout, setShowLogout] = useState(true)
  const [view, setView] = useState<View>({ kind: 'tab', key: 'create' })
  const supportOrigin = useRef<View | null>(null)
  const [supportReveal, setSupportReveal] = useState(0)
  const [unread, setUnread] = useState(0)
  const [avatarUrl, setAvatarUrl] = useState<string | null>(null)
  const [regulation, setRegulation] = useState<RegulationParseResult | null>(null)
  const [roleMatch, setRoleMatch] = useState<RoleMatchResult | null>(null)
  const [draft, setDraft] = useState<AgentDraft | null>(null)
  const [suggestions, setSuggestions] = useState<AgentSuggestion[]>([])
  const [suggestion, setSuggestion] = useState<AgentSuggestion | null>(null)
  const [passport, setPassport] = useState<PassportSession | null>(null)
  const [passportError, setPassportError] = useState('')
  const [busy, setBusy] = useState(false)
  const kickedRef = useRef(false)
  const seenHitlRef = useRef<Set<string>>(new Set())
  const seenRegQuestionRef = useRef<Set<string>>(new Set())
  const [windowFocused, setWindowFocused] = useState(() =>
    typeof document === 'undefined' ? true : document.hasFocus()
  )
  const [chatRefreshAt, setChatRefreshAt] = useState(0)
  const [regChat, setRegChat] = useState<RegulationCreationSession | null>(null)
  const [regChatBusy, setRegChatBusy] = useState(false)
  const [regChatBusyKind, setRegChatBusyKind] = useState<'reading' | 'question' | 'document'>('question')
  const formation = useFormation()
  const runs = useRuns()

  // Запись процесса для агента остановили в трее или плашке — вопросы ИИ появятся на её странице.
  useEffect(() => window.api.screenWatch.onAgentRecorded(() => setView({ kind: 'screenagent' })), [])

  useEffect(() => {
    let done = false
    const finish = (): void => {
      if (done) return
      done = true
      setBooting(false)
    }
    const watchdog = window.setTimeout(finish, 10_000)
    ;(async () => {
      try {
        const config = await window.api.getConfig()
        setShowLogout(!config.testUser)
        const stored = loadSession()
        if (stored?.accessToken) {
          if (!isConstructorToken(stored.accessToken)) {
            clearSession(true)
          } else {
            api.setToken(stored.accessToken)
            try {
              let profile = await api.me(8_000)
              if (!(profile.position || '').trim()) {
                const cached = await window.api.loadProfileCache().catch(() => null)
                if (cached && cached.fio === profile.fio && cached.position) {
                  profile = {
                    ...profile,
                    position: cached.position,
                    department: profile.department || cached.department
                  }
                }
              } else {
                rememberPosition(profile)
              }
              setUser(profile)
            } catch {
              clearSession(true)
              api.setToken(null)
            }
          }
        }
      } catch {
        /* show login even if config or restore fails */
      } finally {
        window.clearTimeout(watchdog)
        finish()
      }
    })()
    return () => {
      window.clearTimeout(watchdog)
      done = true
    }
  }, [])

  useEffect(() => {
    if (!user) return
    let alive = true
    void api
      .getActiveRegulationCreation()
      .then((session) => {
        if (!alive || !session) return
        setRegChat((prev) => prev ?? session)
      })
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [user])

  useEffect(() => {
    if (!user) {
      setAvatarUrl(null)
      return
    }
    let alive = true
    void loadUserAvatar(user).then((url) => {
      if (alive) setAvatarUrl(url)
    })
    return () => {
      alive = false
    }
  }, [user])

  useEffect(() => {
    const subscribe = window.api.onSessionKicked
    if (!subscribe) return
    return subscribe((payload) => {
      if (kickedRef.current) return
      kickedRef.current = true
      const text =
        (payload.message || '').trim() ||
        'Выполнен вход на другом устройстве. Этот сеанс завершён.'
      window.alert(text)
      void resetToLogin()
    })
  }, [])

  useEffect(() => {
    if (!user) {
      kickedRef.current = false
      void window.api.stopNotifications?.()
      void agentClient.ready(null, { login: '', password: '' }).catch(() => undefined)
      return
    }
    const token = api.getToken()
    if (token) {
      void window.api.startNotifications?.(token)
    }
    const creds = comCredentials()
    void agentClient
      .ready(token, { login: creds.login || user.fio, password: creds.password })
      .catch(() => undefined)
  }, [user?.id])

  useEffect(() => {
    if (!user) return
    let alive = true
    const refresh = async (): Promise<void> => {
      const count = await api.unreadNotificationCount()
      if (alive) setUnread(count)
    }
    void refresh()
    const timer = setInterval(refresh, 20000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [user])

  useEffect(() => {
    const unsubscribe = window.api.onChatEvent?.(() => {
      setChatRefreshAt(Date.now())
    })
    return () => unsubscribe?.()
  }, [])

  useEffect(() => {
    if (!user) return
    void runs.hydrateLive()
    const unsubscribe = window.api.onBoardUpdated?.(() => {
      void runs.hydrateLive()
    })
    const timer = window.setInterval(() => {
      void runs.hydrateLive()
    }, 15000)
    return () => {
      unsubscribe?.()
      window.clearInterval(timer)
    }
  }, [user?.id])

  useEffect(() => {
    const onFocus = (): void => setWindowFocused(true)
    const onBlur = (): void => setWindowFocused(false)
    window.addEventListener('focus', onFocus)
    window.addEventListener('blur', onBlur)
    return () => {
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('blur', onBlur)
    }
  }, [])

  // A clicked OS toast (incoming notification) opens the related agent
  // or the regulation-creation chat that asked the question.
  useEffect(() => {
    const unsubscribe = window.api.onNotificationOpen?.((payload) => {
      if (payload?.draftId) {
        setView({ kind: 'regchat' })
        return
      }
      const workflowId = payload?.workflowId || ''
      if (workflowId) void openAgentRun(workflowId, payload?.runId || '')
    })
    return () => unsubscribe?.()
  }, [])

  useEffect(() => {
    const unsubscribe = window.api.onNotificationHitl?.((payload) => {
      const workflowId = payload?.workflowId || ''
      const requestId = payload?.requestId || ''
      if (!workflowId || !requestId) return
      seenHitlRef.current.add(requestId)
      runs.acknowledgeHitl(workflowId, requestId, Boolean(payload.approved))
    })
    return () => unsubscribe?.()
  }, [runs])

  // The main process toasts incoming notifications; refresh the bell badge.
  useEffect(() => {
    if (!user) return
    let timer: ReturnType<typeof setTimeout> | null = null
    const unsubscribe = window.api.onInboxChanged?.(() => {
      if (timer) clearTimeout(timer)
      timer = setTimeout(() => {
        timer = null
        void api.unreadNotificationCount().then(setUnread).catch(() => undefined)
      }, 400)
    })
    return () => {
      if (timer) clearTimeout(timer)
      unsubscribe?.()
    }
  }, [user])

  // When a tool needs approval while you are not watching that agent, raise a
  // Windows toast with Accept / Reject. Do not mark the request as shown while
  // the user is still on the page, otherwise leaving the page silences it.
  useEffect(() => {
    const activeWorkflowId =
      view.kind === 'agentrun' || view.kind === 'history' || view.kind === 'studio'
        ? view.workflowId
        : ''
    for (const entry of Object.values(runs.entries)) {
      const hitl = entry.state.pendingHitl
      const question = entry.state.pendingQuestion
      const requestId = hitl?.requestId || question?.requestId || ''
      if (!requestId || seenHitlRef.current.has(requestId)) continue
      const locallyOwned = Boolean(entry.state.activeRunId)
      const watchingThisAgent = windowFocused && activeWorkflowId === entry.workflowId
      if (watchingThisAgent && locallyOwned) continue
      seenHitlRef.current.add(requestId)
      void window.api.showNotification?.({
        title: 'Агент ожидает подтверждения',
        body: `${entry.title || 'ИИ-агент'}: ${hitl?.title || hitl?.intent || hitl?.tool || question?.question || 'нужно подтверждение'}`,
        workflowId: entry.workflowId,
        runId: entry.state.activeRunId || entry.backendRunId || '',
        requestId
      })
    }
  }, [runs.entries, view, windowFocused])

  // Each new interview question during regulation creation raises a Windows
  // toast so the user knows the chat is waiting for an answer.
  useEffect(() => {
    if (!regChat || regChatBusy) return
    const watchingChat = windowFocused && view.kind === 'regchat'
    if (watchingChat) return
    const question = lastRegulationQuestion(regChat)
    if (!question) return
    const key = `${regChat.draftId}:${question.messageId}`
    if (seenRegQuestionRef.current.has(key)) return
    seenRegQuestionRef.current.add(key)
    void window.api.showNotification?.({
      title: 'Система ждёт вашего ответа на сообщение',
      body: clipToastBody(question.text),
      draftId: regChat.draftId
    })
  }, [regChat, regChatBusy, view.kind, windowFocused])

  function onLoggedIn(result: LoginResult, remember: boolean, password = '', keepPassword = false): void {
    if (user && user.id !== result.user.id) {
      formation.cancel()
      formation.clear()
      runs.clearAll()
      setRegChat(null)
      setRegChatBusy(false)
    }
    api.setToken(result.accessToken || null)
    if (keepPassword) {
      if (user && user.id !== result.user.id) clearComCredentials()
    } else {
      setComCredentials(result.user.fio, password)
    }
    if (remember && result.accessToken) {
      saveSession({ accessToken: result.accessToken, fio: result.user.fio })
    } else {
      clearSession(true)
    }
    setUser(result.user)
    rememberPosition(result.user)
    setView({ kind: 'tab', key: 'create' })
    if (result.accessToken) {
      const creds = comCredentials()
      void agentClient
        .ready(result.accessToken, { login: creds.login || result.user.fio, password: creds.password })
        .catch(() => undefined)
      void api.me().then(setUser).catch(() => undefined)
    }
  }

  async function resetToLogin(): Promise<void> {
    void window.api.stopNotifications?.()
    formation.cancel()
    formation.clear()
    runs.clearAll()
    setRegChat(null)
    setRegChatBusy(false)
    clearSession(true)
    clearComCredentials()
    api.setToken(null)
    clearAvatarCache()
    setAvatarUrl(null)
    setRegulation(null)
    setRoleMatch(null)
    setDraft(null)
    setSuggestions([])
    setSuggestion(null)
    setPassport(null)
    setPassportError('')
    setView({ kind: 'tab', key: 'create' })
    setUser(null)
  }

  const onLoggedInRef = useRef(onLoggedIn)
  onLoggedInRef.current = onLoggedIn

  useEffect(() => {
    const apply = (code: string): void => {
      const value = (code || '').trim()
      if (!value || constructorHandoffApplied === value) return
      constructorHandoffApplied = value
      void api
        .redeemDesktopHandoff(value)
        .then(async (result) => {
          const secret = await window.api.takeHandoffPassword?.()
          const password = secret?.password || ''
          void window.api.ackHandoff?.(value)
          onLoggedInRef.current(result, true, password, !password)
        })
        .catch((error: unknown) => {
          if (constructorHandoffApplied === value) constructorHandoffApplied = ''
          const message = error instanceof Error ? error.message : 'Не удалось открыть сессию'
          window.alert(message)
        })
    }
    void window.api.consumeHandoff?.().then((code) => apply(code || ''))
    return window.api.onSessionHandoff?.(apply)
  }, [])

  function onLogout(): void {
    void resetToLogin()
  }

  function fail(title: string, err: unknown): void {
    setBusy(false)
    setView({
      kind: 'soon',
      title,
      note: err instanceof Error ? err.message : String(err)
    })
  }

  function openChat(thread: ChatThread): void {
    if (thread.kind === 'support' && view.kind !== 'chat') supportOrigin.current = view
    setView({ kind: 'chat', thread })
    setChatRefreshAt(Date.now())
  }

  function backFromSupportChat(): void {
    const origin = supportOrigin.current
    supportOrigin.current = null
    const desk = origin?.kind === 'tab' && origin.key === 'support'
    setView(origin ?? { kind: 'tab', key: canOpenSupportDesk(user) ? 'support' : 'create' })
    if (!desk) setSupportReveal((value) => value + 1)
  }

  async function openChatByFio(fio: string, picked?: DirectoryUser): Promise<void> {
    const name = (picked?.fio || fio).trim()
    if (!name) return
    const me = user
    if (me && (picked?.id === me.id || name.toLowerCase() === me.fio.trim().toLowerCase())) {
      return
    }
    try {
      const threads = await api.listChatThreads()
      const existing = findExistingChat(threads, name, picked?.id)
      if (existing) {
        openChat(existing)
        return
      }
      let match = picked && picked.id ? picked : null
      if (!match?.id) {
        const users = await api.listDirectoryUsers(name)
        match =
          users.find((item) => fioEquals(item.fio, name) && item.id && item.id !== me?.id) ||
          users.find((item) => item.id && item.id !== me?.id) ||
          null
      }
      if (!match?.id) {
        fail('Чат', new Error('Пользователь не найден'))
        return
      }
      const known = findExistingChat(threads, match.fio, match.id)
      if (known) {
        openChat(known)
        return
      }
      try {
        await api.openDirectChat(match.id)
      } catch {
        /* still open a local dialog */
      }
      const next = (await api.listChatThreads()).find((item) => item.peerId === match.id)
      openChat(
        next || {
          id: `dm:${match.id}`,
          kind: 'dm',
          title: match.fio || name,
          position: match.position,
          preview: '',
          lastMessageAt: '',
          unread: 0,
          pinned: false,
          peerId: match.id,
          activityStatus: match.activityStatus,
          online: match.online,
          ticketStatus: '',
          avatarUrl: match.avatarUrl
        }
      )
    } catch (err) {
      fail('Чат', err)
    }
  }

  async function startRegulationChat(opts?: { fresh?: boolean }): Promise<void> {
    setView({
      kind: 'loading',
      title: opts?.fresh ? 'Создаём чат регламента' : 'Открываем черновик регламента',
      subtitle: opts?.fresh
        ? 'Готовим профиль стиля и первый вопрос.'
        : 'Загружаем сохранённые ответы и историю вопросов.'
    })
    try {
      if (!opts?.fresh && regChat && isOpenRegulationDraft(regChat)) {
        try {
          const latest = await api.getRegulationCreationSession(regChat.draftId)
          setRegChat(latest)
        } catch {
          /* keep the in-memory draft */
        }
        setView({ kind: 'regchat' })
        return
      }
      const session = opts?.fresh
        ? await api.startRegulationCreation({ fresh: true })
        : (await api.getActiveRegulationCreation()) || (await api.startRegulationCreation())
      setRegChat(session)
      setView({ kind: 'regchat' })
    } catch (err) {
      fail('Не удалось начать', err)
    }
  }

  async function continueRegulationHistoryDraft(draftId: string): Promise<void> {
    setView({
      kind: 'loading',
      title: 'Открываем черновик регламента',
      subtitle: 'Загружаем сохранённую историю и готовим продолжение.'
    })
    try {
      const session = await api.resumeRegulationCreation(draftId)
      setRegChat(session)
      setView({ kind: 'regchat' })
    } catch (err) {
      fail('Не удалось открыть черновик', err)
    }
  }

  async function extractFunctions(result: RegulationParseResult): Promise<void> {
    let position = (user?.position || '').trim()
    let department = (user?.department || '').trim()
    if (!position) {
      const cached = await window.api.loadProfileCache().catch(() => null)
      if (cached && (!user?.fio || cached.fio === user.fio)) {
        position = cached.position
        department = department || cached.department
      }
    }
    if (!position) {
      position = window.prompt('Должность не найдена в профиле. Укажите должность:')?.trim() || ''
    }
    if (!department) {
      department =
        window.prompt('Подразделение не найдено в профиле. Укажите подразделение:')?.trim() || ''
    }
    if (!position || !department) return
    setView({
      kind: 'loading',
      title: 'Cursor Agent выделяет функциональные блоки',
      subtitle: 'Передаём полный распознанный регламент агенту. Это может занять несколько минут.'
    })
    try {
      const extracted = await api.extractRegulationFunctions(result.regulationId, position, department)
      setRegulation(result)
      setRoleMatch(extracted)
      setView({ kind: 'rolematch' })
    } catch (err) {
      fail('Поиск фрагментов по должности', err)
    }
  }

  async function finishRoleMatch(): Promise<void> {
    if (!regulation || !roleMatch) return
    setBusy(true)
    setView({
      kind: 'loading',
      title: 'Создаём черновик ИИ-агента',
      subtitle: 'Сохраняем подтверждённые функции и готовим уточняющие вопросы.'
    })
    try {
      const created = await api.createAgentDraft(regulation.regulationId, roleMatch.runId)
      const items = created.agentSuggestions.length
        ? created.agentSuggestions
        : suggestionsFromRoleMatch(roleMatch)
      setDraft({ ...created, agentSuggestions: items })
      setBusy(false)
      setView({ kind: 'readiness' })
    } catch (err) {
      fail('Готовность регламента', err)
    }
  }

  async function openAgentRun(
    workflowId: string,
    runId: string,
    _autoStart = false
  ): Promise<void> {
    let title = ''
    try {
      const record = await api.getWorkflow(workflowId)
      title = record.title
    } catch {
      /* fall back to a generic title */
    }
    const live = runs.entries[workflowId]
    if (live && isLiveRunState(live.state)) {
      setView({
        kind: 'agentrun',
        workflowId,
        title: title || live.title,
        autoStart: false
      })
      return
    }
    if (runId) {
      try {
        const detail = await api.getAgentRunDetail(workflowId, runId)
        if (isInFlightRunStatus(detail.item.status)) {
          runs.noteRunning(workflowId, title, runId)
          void runs.attachHistoryFeed(workflowId)
          setView({ kind: 'agentrun', workflowId, title, autoStart: false })
          return
        }
      } catch {
        /* open history of this finished run */
      }
      setView({ kind: 'history', workflowId, title, runId })
      return
    }
    setView({ kind: 'agentrun', workflowId, title, autoStart: false })
  }

  async function continueDraft(draftId: string): Promise<void> {
    setView({
      kind: 'loading',
      title: 'Открываем черновик',
      subtitle: 'Загружаем выделенные функции и готовим список ИИ-агентов.'
    })
    try {
      const loaded = await api.getAgentDraft(draftId)
      setDraft(loaded)
      const items = loaded.agentSuggestions ?? []
      setSuggestions(items)
      if (loaded.status === 'ready' && items.length) {
        setView({ kind: 'suggestions' })
      } else {
        setView({ kind: 'readiness' })
      }
    } catch (err) {
      fail('Не удалось открыть черновик', err)
    }
  }

  function completeReadiness(nextDraft: AgentDraft): void {
    setDraft(nextDraft)
    setSuggestions(
      nextDraft.agentSuggestions.length
        ? nextDraft.agentSuggestions
        : roleMatch
          ? suggestionsFromRoleMatch(roleMatch)
          : []
    )
    setView({ kind: 'suggestions' })
  }

  async function formDraftSuggestion(draftId: string, agentId: string): Promise<void> {
    setView({
      kind: 'loading',
      title: 'Готовим паспорт ИИ-агента',
      subtitle: 'Загружаем выбранную функцию из черновика.'
    })
    try {
      const loaded = await api.getAgentDraft(draftId)
      setDraft(loaded)
      const items = loaded.agentSuggestions ?? []
      setSuggestions(items)
      const picked = items.find((item) => item.agentId === agentId) ?? items[0]
      if (!picked) {
        setView({ kind: 'suggestions' })
        return
      }
      await openPassport(picked)
    } catch (err) {
      fail('Не удалось открыть черновик', err)
    }
  }

  async function openPassport(item: AgentSuggestion): Promise<void> {
    setSuggestion(item)
    setPassportError('')
    setView({ kind: 'passport' })
    setPassport(localPassportFromSuggestion(item, draft?.draftId || ''))
    setBusy(false)
  }

  async function answerPassport(answers: Record<string, string>): Promise<void> {
    if (!passport) return
    setPassportError('')
    setPassport(applyLocalPassportAnswers(passport, answers))
  }

  async function startWorkflowFromPassport(): Promise<void> {
    if (!passport) return
    const title = (passport.passport?.name || passport.bpName || 'ИИ-агент').trim()
    setView({
      kind: 'loading',
      title: 'Создаём агента',
      subtitle: 'Готовим рабочее пространство и запускаем проектирование через локальный Cursor SDK.'
    })
    setBusy(true)
    try {
      const created = await api.createWorkflow(
        notesFromPassport(passport),
        draft?.draftId || passport.draftId || ''
      )
      setView({ kind: 'studio', workflowId: created.id, title: created.title || title })
    } catch (err) {
      fail('Ошибка создания агента', err)
    } finally {
      setBusy(false)
    }
  }

  if (booting) {
    return (
      <div className="app-root boot-screen">
        <div className="spinner spinner-on-dark" />
        <div className="boot-label">Загрузка Constructor...</div>
      </div>
    )
  }

  if (!user) {
    return <LoginPage onLoggedIn={onLoggedIn} />
  }

  const activeKey: PageKey | null =
    view.kind === 'tab'
      ? view.key
      : view.kind === 'chat'
        ? null
        : view.kind === 'history' ||
            view.kind === 'agentrun' ||
            view.kind === 'platformagent' ||
            view.kind === 'studio' ||
            view.kind === 'schedule' ||
            view.kind === 'kpi'
          ? 'agents'
          : 'create'

  function renderCreatePage(): React.JSX.Element {
    return (
      <CreatePage
        onAnalyzeStarted={() => setView({ kind: 'bpprocesses' })}
        onOpenProcesses={() => setView({ kind: 'bpprocesses' })}
        onStartRegulationChat={() => void startRegulationChat({ fresh: true })}
        onCreateAgent={() => setView({ kind: 'platformcreate' })}
        onCreateAgentFromScreen={() => setView({ kind: 'screenagent' })}
        hasRegulationDraft={isOpenRegulationDraft(regChat)}
        regulationDraftBusy={regChatBusy}
        onResumeRegulationDraft={() => void startRegulationChat()}
        onRestartRegulationDraft={() => void startRegulationChat({ fresh: true })}
        onOpenRegulationHistory={() => setView({ kind: 'reghistory' })}
        onOpenScreenWatch={() => setView({ kind: 'screenwatch' })}
      />
    )
  }

  function renderContent(): React.JSX.Element {
    if (view.kind === 'chat') {
      return (
        <MessengerPage
          thread={view.thread}
          me={user!}
          onThreadChange={(thread) => setView({ kind: 'chat', thread })}
          onOpenAgent={(workflowId) => void openAgentRun(workflowId, '')}
          onBack={view.thread.kind === 'support' ? backFromSupportChat : undefined}
        />
      )
    }
    if (view.kind === 'loading') {
      return (
        <div className="center-state">
          <div className="spinner" />
          <div style={{ fontSize: 22, fontWeight: 600, color: 'var(--main-text)' }}>{view.title}</div>
          <div>{view.subtitle}</div>
        </div>
      )
    }
    if (view.kind === 'soon') {
      return (
        <div>
          <h1 className="page-title">{view.title}</h1>
          <div className="placeholder-card">{view.note}</div>
          <button
            className="btn-primary"
            style={{ maxWidth: 200, marginTop: 20 }}
            onClick={() => setView({ kind: 'tab', key: 'create' })}
          >
            На главную
          </button>
        </div>
      )
    }
    if (view.kind === 'review') {
      return (
        <ReviewPage
          result={view.result}
          onBack={() => setView({ kind: 'tab', key: 'create' })}
          onContinue={() => extractFunctions(view.result)}
          continueBusy={busy}
        />
      )
    }
    if (view.kind === 'screenwatch') {
      return <ScreenWatchPage onBack={() => setView({ kind: 'tab', key: 'create' })} />
    }
    if (view.kind === 'screenagent') {
      return (
        <ScreenAgentPage
          onBack={() => setView({ kind: 'tab', key: 'create' })}
          onOpenAgentSession={(sessionId) => {
            showCreateSession(sessionId)
            setView({ kind: 'platformcreate' })
          }}
        />
      )
    }
    if (view.kind === 'bpprocesses') {
      return (
        <BpProcessesPage
          onBack={() => setView({ kind: 'tab', key: 'create' })}
          onOpenProcess={(processId, title) => setView({ kind: 'bpprocess', processId, title })}
        />
      )
    }
    if (view.kind === 'bpprocess') {
      return (
        <BpProcessPage
          processId={view.processId}
          title={view.title}
          onBack={() => setView({ kind: 'bpprocesses' })}
          onOpenAgentSession={(sessionId) => {
            showCreateSession(sessionId)
            setView({ kind: 'platformcreate', fromProcess: { processId: view.processId, title: view.title } })
          }}
        />
      )
    }
    if (view.kind === 'reghistory') {
      return (
        <RegulationCreationHistoryPage
          onBack={() => setView({ kind: 'tab', key: 'create' })}
          onContinue={(draftId) => void continueRegulationHistoryDraft(draftId)}
        />
      )
    }
    if (view.kind === 'rolematch' && roleMatch) {
      return (
        <RoleMatchPage
          result={roleMatch}
          regulation={regulation}
          busy={busy}
          onBack={() =>
            regulation
              ? setView({ kind: 'review', result: regulation })
              : setView({ kind: 'tab', key: 'create' })
          }
          onDecide={async (matchId, status) => {
            if (!regulation || !roleMatch) {
              throw new Error('Нет данных регламента или проверки функций')
            }
            const regulationId = roleMatch.regulationId || regulation.regulationId
            const runId = roleMatch.runId
            if (!regulationId || !runId) {
              throw new Error('Нет данных регламента или проверки функций')
            }
            setBusy(true)
            try {
              const updated = await api.decideRoleMatch(
                regulationId,
                runId,
                matchId,
                status
              )
              setRoleMatch(updated)
            } finally {
              setBusy(false)
            }
          }}
          onFinish={finishRoleMatch}
        />
      )
    }
    if (view.kind === 'readiness' && draft) {
      return (
        <ReadinessPage
          draft={draft}
          busy={busy}
          onBack={() => setView({ kind: 'rolematch' })}
          onComplete={completeReadiness}
        />
      )
    }
    if (view.kind === 'suggestions') {
      return (
        <SuggestionsPage
          suggestions={suggestions}
          busy={busy}
          onBack={() => setView({ kind: 'readiness' })}
          onCreate={openPassport}
        />
      )
    }
    if (view.kind === 'passport' && suggestion) {
      return (
        <PassportPage
          suggestion={suggestion}
          session={passport}
          error={passportError}
          busy={busy}
          onBack={() => setView({ kind: 'suggestions' })}
          onAnswer={answerPassport}
          onFinish={startWorkflowFromPassport}
        />
      )
    }
    if (view.kind === 'studio') {
      return (
        <AgentStudioPage
          workflowId={view.workflowId}
          title={view.title}
          formation={formation}
          onBack={() => setView({ kind: 'tab', key: 'agents' })}
          onGoSchedule={(workflowId, title) =>
            setView({ kind: 'schedule', workflowId, title, published: false })
          }
        />
      )
    }
    if (view.kind === 'platformcreate') {
      return (
        <PlatformCreatePage
          onBack={() =>
            setView(view.fromProcess ? { kind: 'bpprocess', ...view.fromProcess } : { kind: 'tab', key: 'create' })
          }
          onOpenAgent={(agentId, title) => setView({ kind: 'platformagent', agentId, title })}
        />
      )
    }
    if (view.kind === 'platformagent') {
      return (
        <PlatformAgentPage
          workflowId={platformWorkflowId(view.agentId)}
          source={{ kind: 'platform', agentId: view.agentId }}
          title={view.title}
          onBack={() => setView({ kind: 'tab', key: 'agents' })}
        />
      )
    }
    if (view.kind === 'agentrun') {
      return (
        <AgentRunRouter
          workflowId={view.workflowId}
          title={view.title}
          autoStart={view.autoStart}
          onBack={() => setView({ kind: 'tab', key: 'agents' })}
          onOpenHistory={(workflowId, title) => setView({ kind: 'history', workflowId, title })}
        />
      )
    }
    if (view.kind === 'schedule') {
      if (view.published) {
        return (
          <AgentSchedulePage
            workflowId={view.workflowId}
            title={view.title}
            published
            onBack={() => setView({ kind: 'tab', key: 'agents' })}
            onNext={() => setView({ kind: 'tab', key: 'agents' })}
          />
        )
      }
      return (
        <AgentSchedulePage
          workflowId={view.workflowId}
          title={view.title}
          onBack={() => setView({ kind: 'studio', workflowId: view.workflowId, title: view.title })}
          onNext={(draft) =>
            setView({ kind: 'kpi', workflowId: view.workflowId, title: view.title, draft })
          }
        />
      )
    }
    if (view.kind === 'kpi') {
      return (
        <AgentKpiPreviewPage
          workflowId={view.workflowId}
          title={view.title}
          draft={view.draft}
          onBack={() => setView({ kind: 'schedule', workflowId: view.workflowId, title: view.title })}
          onPublished={() => setView({ kind: 'tab', key: 'agents' })}
        />
      )
    }
    if (view.kind === 'history') {
      return (
        <AgentHistoryPage
          workflowId={view.workflowId}
          title={view.title}
          initialRunId={view.runId}
          onBack={() => setView({ kind: 'tab', key: 'agents' })}
          onOpenLive={() =>
            setView({ kind: 'agentrun', workflowId: view.workflowId, title: view.title })
          }
        />
      )
    }
    if (view.kind !== 'tab') {
      return renderCreatePage()
    }
    switch (view.key) {
      case 'create':
        return renderCreatePage()
      case 'agents':
        return (
          <AgentsPage
            onCreateAgent={() => setView({ kind: 'tab', key: 'create' })}
            onOpenRun={(workflowId, runId, autoStart) =>
              void openAgentRun(workflowId, runId, autoStart)
            }
            onFormDraftSuggestion={formDraftSuggestion}
            onContinueDraft={continueDraft}
            onContinueForming={(workflowId, title) =>
              setView({ kind: 'studio', workflowId, title })
            }
            onOpenSchedule={(workflowId, title) =>
              setView({ kind: 'schedule', workflowId, title, published: true })
            }
          />
        )
      case 'library':
        return <InstructionLibraryPage />
      case 'files':
        if (CONSTRUCTOR_ORCHESTRATOR_TABS) {
          return (
            <FilesPage
              ownerName={user?.fio || ''}
              onOpenRun={(workflowId, runId) => void openAgentRun(workflowId, runId)}
            />
          )
        }
        return (
          <AgentsPage
            onCreateAgent={() => setView({ kind: 'tab', key: 'create' })}
            onOpenRun={(workflowId, runId, autoStart) =>
              void openAgentRun(workflowId, runId, autoStart)
            }
            onFormDraftSuggestion={formDraftSuggestion}
            onContinueDraft={continueDraft}
          />
        )
      case 'kpi':
        if (CONSTRUCTOR_ORCHESTRATOR_TABS) {
          return <KpiPage />
        }
        return (
          <AgentsPage
            onCreateAgent={() => setView({ kind: 'tab', key: 'create' })}
            onOpenRun={(workflowId, runId, autoStart) =>
              void openAgentRun(workflowId, runId, autoStart)
            }
            onFormDraftSuggestion={formDraftSuggestion}
            onContinueDraft={continueDraft}
          />
        )
      case 'support':
        return canOpenSupportDesk(user) ? (
          <SupportDeskPage me={user!} onOpenThread={openChat} />
        ) : (
          renderCreatePage()
        )
      case 'orchestrator':
        if (CONSTRUCTOR_ORCHESTRATOR_TABS) {
          return <OrchestratorPage user={user!} />
        }
        return (
          <AgentsPage
            onCreateAgent={() => setView({ kind: 'tab', key: 'create' })}
            onOpenRun={(workflowId, runId, autoStart) =>
              void openAgentRun(workflowId, runId, autoStart)
            }
            onFormDraftSuggestion={formDraftSuggestion}
            onContinueDraft={continueDraft}
          />
        )
      default:
        return renderCreatePage()
    }
  }

  function closeRegulationChat(): void {
    setRegChat(null)
    setRegChatBusy(false)
    setRegChatBusyKind('question')
    setView((prev) => (prev.kind === 'regchat' ? { kind: 'tab', key: 'create' } : prev))
  }

  async function stopRegulationChat(): Promise<void> {
    const confirmed = window.confirm(
      'Остановить составление регламента?\n\nИИ прекратит работу, черновик будет закрыт. Начать заново можно будет с главной страницы.'
    )
    if (!confirmed) return
    closeRegulationChat()
    try {
      await api.terminateRegulationCreationSessions()
    } catch (err) {
      window.alert(
        `Составление остановлено на этом компьютере, но сервер не закрыл черновик: ${
          err instanceof Error ? err.message : String(err)
        }`
      )
    }
  }

  const bannerEntries: BannerEntry[] = []
  if (
    formation.inProgress &&
    !(view.kind === 'studio' && view.workflowId === formation.workflowId)
  ) {
    bannerEntries.push({
      id: `formation:${formation.workflowId}`,
      title: formation.title,
      output: formation.latestOutput,
      running: formation.running,
      awaiting: formation.awaiting,
      mode: 'formation',
      onOpen: () =>
        setView({ kind: 'studio', workflowId: formation.workflowId, title: formation.title })
    })
  }
  for (const entry of Object.values(runs.entries)) {
    const active =
      entry.state.running || Boolean(entry.state.pendingQuestion) || Boolean(entry.state.pendingHitl)
    if (!active) continue
    if (view.kind === 'agentrun' && view.workflowId === entry.workflowId) continue
    bannerEntries.push({
      id: `run:${entry.workflowId}`,
      title: entry.title,
      output: deriveLatestOutput(entry.state.items),
      running: entry.state.running,
      awaiting: Boolean(entry.state.pendingQuestion || entry.state.pendingHitl),
      mode: 'run',
      onOpen: () =>
        setView({ kind: 'agentrun', workflowId: entry.workflowId, title: entry.title })
    })
  }
  if (regChat && isOpenRegulationDraft(regChat) && view.kind !== 'regchat') {
    bannerEntries.push({
      id: `regchat:${regChat.draftId}`,
      title: 'Создание регламента',
      output: regChatBusy
        ? regChatBusyKind === 'document'
          ? 'Формирую регламент...'
          : regChatBusyKind === 'reading'
            ? 'Читаю документ...'
            : 'Готовлю вопрос...'
        : regulationDraftPreview(regChat) || 'Ответьте на вопрос ИИ',
      running: regChatBusy,
      awaiting: !regChatBusy,
      mode: 'formation',
      onOpen: () => setView({ kind: 'regchat' }),
      onStop: () => void stopRegulationChat()
    })
  }

  return (
    <div className="app-root">
      <Sidebar
        active={activeKey}
        activeThreadId={view.kind === 'chat' ? view.thread.id : ''}
        currentUserId={user?.id || ''}
        onNavigate={(key) => {
          if (key === 'files' || key === 'kpi' || key === 'orchestrator') {
            setView({ kind: 'tab', key: 'agents' })
            return
          }
          setView({ kind: 'tab', key })
        }}
        onOpenThread={openChat}
        onOpenFio={(fio, picked) => void openChatByFio(fio, picked)}
        refreshAt={chatRefreshAt}
        showSupport={canOpenSupportDesk(user)}
      />
      <main className="content">
        <div className={view.kind === 'chat' ? 'content-inner messenger-mode' : 'content-inner'}>
          <div className="app-page-header">
            <UserMenu
              user={user}
              avatarUrl={avatarUrl}
              unread={unread}
              onUnreadChange={setUnread}
              onLogout={onLogout}
              showLogout={showLogout}
              onOpenAgent={(workflowId, runId) => void openAgentRun(workflowId, runId)}
            />
          </div>
          {view.kind === 'regchat' ? null : <RunBannerCarousel entries={bannerEntries} />}
          {regChat ? (
            <div
              className={view.kind === 'regchat' ? 'regchat-host' : 'regchat-host is-parked'}
              hidden={view.kind !== 'regchat'}
            >
              <RegulationChatPage
                key={regChat.draftId}
                session={regChat}
                active={view.kind === 'regchat'}
                onSessionChange={setRegChat}
                onBusyChange={(busy, kind) => {
                  setRegChatBusy(busy)
                  if (kind) setRegChatBusyKind(kind)
                }}
                onStopped={closeRegulationChat}
                onStopCreation={() => void stopRegulationChat()}
                banner={
                  view.kind === 'regchat' ? <RunBannerCarousel entries={bannerEntries} /> : undefined
                }
                onReady={async (session) => {
                  let result = session.resultRegulation
                  if (!result?.regulationId) {
                    const latest = await api.getRegulationCreationSession(session.draftId)
                    setRegChat(latest)
                    result = latest.resultRegulation
                  }
                  if (result?.regulationId) {
                    setRegulation(result)
                    setView({ kind: 'review', result })
                    return
                  }
                  throw new Error(
                    'Карточка регламента не собралась. Скачайте файл из чата или нажмите «Создать принудительно».'
                  )
                }}
                onBack={() => setView({ kind: 'tab', key: 'create' })}
              />
            </div>
          ) : null}
          {view.kind === 'regchat' ? null : renderContent()}
        </div>
      </main>
      <SupportBubble key={user.id} meId={user.id} reveal={supportReveal} onOpenTicket={openChat} />
    </div>
  )
}
