import { contextBridge, ipcRenderer, webUtils } from 'electron'

export interface ApiResponse<T = unknown> {
  ok: boolean
  status: number
  data?: T
  error?: string
}

export interface ScreenWatchStatus {
  armed: boolean
  campaignId: string
  /** agent — запись процесса для ИИ-агента; пусто — наблюдение для регламента. */
  purpose: string
  recording: boolean
  paused: boolean
  pausedAt: number
  pausedComment: string
  locked: boolean
  day: string
  daysTotal: number
  days: string[]
  /** «Прочее»: последний день записи включительно. */
  untilDay: string
  /** Запись остановлена до завтра, если совпадает с day. */
  restDay: string
  queued: number
  uploaded: number
  lastUploadAt: number
  error: string
  autostart: boolean
}

export interface ProfileCache {
  userId: string
  fio: string
  department: string
  position: string
  cachedAt: string
}

const api = {
  getConfig: (): Promise<{ backendUrl: string; testUser: boolean }> =>
    ipcRenderer.invoke('app:getConfig'),
  loadProfileCache: (): Promise<ProfileCache | null> => ipcRenderer.invoke('profile:load'),
  saveProfileCache: (profile: {
    userId: string
    fio: string
    department: string
    position: string
  }): Promise<ProfileCache> => ipcRenderer.invoke('profile:save', profile),
  request: <T = unknown>(opts: {
    method?: string
    path: string
    body?: unknown
    params?: Record<string, string | number | boolean | undefined | null>
    token?: string | null
    timeoutMs?: number
    filePaths?: string[]
    extraFields?: Record<string, string>
  }): Promise<ApiResponse<T>> => ipcRenderer.invoke('api:request', opts),
  upload: <T = unknown>(opts: {
    endpoint: string
    filePath: string
    fieldName?: string
    token?: string | null
    extraFields?: Record<string, string>
    timeoutMs?: number
  }): Promise<ApiResponse<T>> => ipcRenderer.invoke('api:upload', opts),
  fetchDataUrl: (opts: {
    url: string
    token?: string | null
  }): Promise<{ ok: boolean; dataUrl?: string; error?: string }> =>
    ipcRenderer.invoke('api:fetchDataUrl', opts),
  download: (opts: {
    url: string
    defaultName?: string
    token?: string | null
  }): Promise<{ ok: boolean; canceled?: boolean; path?: string; error?: string }> =>
    ipcRenderer.invoke('api:download', opts),
  createWorkflow: <T = unknown>(opts: {
    notes: string
    draftId?: string
    token?: string | null
  }): Promise<ApiResponse<T>> => ipcRenderer.invoke('api:createWorkflow', opts),
  stream: <T = unknown>(opts: {
    method?: string
    path: string
    body?: unknown
    token?: string | null
    filePaths?: string[]
    extraFields?: Record<string, string>
  }): Promise<ApiResponse<T>> => ipcRenderer.invoke('api:stream', opts),
  onStreamEvent: (callback: (payload: Record<string, unknown>) => void): (() => void) => {
    const listener = (_event: unknown, payload: Record<string, unknown>): void => {
      callback(payload)
    }
    ipcRenderer.on('api:stream-event', listener)
    return () => {
      ipcRenderer.removeListener('api:stream-event', listener)
    }
  },
  getPathForFile: (file: unknown): string => {
    try {
      return webUtils.getPathForFile(file as File)
    } catch {
      return ''
    }
  },
  openFile: (options: {
    title?: string
    filters?: { name: string; extensions: string[] }[]
    properties?: string[]
  }): Promise<string[]> => ipcRenderer.invoke('dialog:openFile', options),
  saveClipboardImage: (): Promise<string> => ipcRenderer.invoke('clipboard:saveImage'),
  readLocalImage: (filePath: string): Promise<string> => ipcRenderer.invoke('local:imageDataUrl', filePath),
  startNotifications: (token: string): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('notifications:start', token),
  stopNotifications: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('notifications:stop'),
  showNotification: (payload: {
    title: string
    body?: string
    workflowId?: string
    runId?: string
    requestId?: string
    draftId?: string
  }): Promise<{ ok: boolean }> => ipcRenderer.invoke('notify:show', payload),
  onNotificationOpen: (
    callback: (payload: { workflowId: string; runId: string; draftId?: string }) => void
  ): (() => void) => {
    const listener = (
      _event: unknown,
      payload: { workflowId: string; runId: string; draftId?: string }
    ): void => {
      callback(payload)
    }
    ipcRenderer.on('notification:open', listener)
    return () => {
      ipcRenderer.removeListener('notification:open', listener)
    }
  },
  onNotificationHitl: (
    callback: (payload: {
      requestId: string
      approved: boolean
      workflowId: string
      runId: string
    }) => void
  ): (() => void) => {
    const listener = (
      _event: unknown,
      payload: { requestId: string; approved: boolean; workflowId: string; runId: string }
    ): void => {
      callback(payload)
    }
    ipcRenderer.on('notification:hitl', listener)
    return () => {
      ipcRenderer.removeListener('notification:hitl', listener)
    }
  },
  onInboxChanged: (callback: (payload: { id: string }) => void): (() => void) => {
    const listener = (_event: unknown, payload: { id: string }): void => {
      callback(payload)
    }
    ipcRenderer.on('inbox:changed', listener)
    return () => {
      ipcRenderer.removeListener('inbox:changed', listener)
    }
  },
  onBoardUpdated: (callback: (payload: Record<string, unknown>) => void): (() => void) => {
    const listener = (_event: unknown, payload: Record<string, unknown>): void => {
      callback(payload)
    }
    ipcRenderer.on('board:updated', listener)
    return () => {
      ipcRenderer.removeListener('board:updated', listener)
    }
  },
  onSessionKicked: (callback: (payload: { message: string }) => void): (() => void) => {
    const listener = (_event: unknown, payload: { message: string }): void => {
      callback(payload)
    }
    ipcRenderer.on('session:kicked', listener)
    return () => {
      ipcRenderer.removeListener('session:kicked', listener)
    }
  },
  consumeHandoff: (): Promise<string> => ipcRenderer.invoke('session:consumeHandoff'),
  takeHandoffPassword: (): Promise<{ login: string; password: string } | null> =>
    ipcRenderer.invoke('session:takeHandoffPassword'),
  ackHandoff: (code: string): Promise<{ ok: boolean }> => ipcRenderer.invoke('session:ackHandoff', code),
  onSessionHandoff: (callback: (code: string) => void): (() => void) => {
    const listener = (_event: unknown, code: string): void => {
      callback(String(code || ''))
    }
    ipcRenderer.on('session:handoff', listener)
    return () => {
      ipcRenderer.removeListener('session:handoff', listener)
    }
  },
  onChatEvent: (callback: (payload: Record<string, unknown>) => void): (() => void) => {
    const listener = (_event: unknown, payload: Record<string, unknown>): void => {
      callback(payload)
    }
    ipcRenderer.on('chat:event', listener)
    return () => {
      ipcRenderer.removeListener('chat:event', listener)
    }
  },
  getUpdateStatus: (): Promise<{
    state: 'idle' | 'available' | 'downloading' | 'installing' | 'error'
    currentVersion: string
    availableVersion: string
    percent: number
    error: string
  }> => ipcRenderer.invoke('updater:getStatus'),
  installUpdate: (): Promise<{ ok: boolean; error?: string }> => ipcRenderer.invoke('updater:install'),
  onUpdateStatus: (
    callback: (payload: {
      state: 'idle' | 'available' | 'downloading' | 'installing' | 'error'
      currentVersion: string
      availableVersion: string
      percent: number
      error: string
    }) => void
  ): (() => void) => {
    const listener = (
      _event: unknown,
      payload: {
        state: 'idle' | 'available' | 'downloading' | 'installing' | 'error'
        currentVersion: string
        availableVersion: string
        percent: number
        error: string
      }
    ): void => {
      callback(payload)
    }
    ipcRenderer.on('updater:status', listener)
    return () => {
      ipcRenderer.removeListener('updater:status', listener)
    }
  },
  observe: {
    open: (payload: {
      processId: string
      title: string
      token: string
      backendUrl: string
    }): Promise<{ ok: boolean; error?: string }> => ipcRenderer.invoke('observe:open', payload),
    onClosed: (callback: (payload: { error: string }) => void): (() => void) => {
      const listener = (_event: unknown, payload: { error: string }): void => {
        callback(payload || { error: '' })
      }
      ipcRenderer.on('observe:closed', listener)
      return () => {
        ipcRenderer.removeListener('observe:closed', listener)
      }
    },
    init: (): Promise<{ processId: string; title: string; token: string; backendUrl: string } | null> =>
      ipcRenderer.invoke('observe:init'),
    watch: (sessionId: string): Promise<{ available: boolean; uia: boolean }> =>
      ipcRenderer.invoke('observe:watch', sessionId),
    sources: (): Promise<{
      primary: string
      list: { id: string; bounds: { x: number; y: number; width: number; height: number }; scaleFactor: number; primary: boolean }[]
    }> => ipcRenderer.invoke('observe:sources'),
    started: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('observe:started'),
    failed: (reason: string): Promise<{ ok: boolean }> => ipcRenderer.invoke('observe:failed', reason),
    close: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('observe:close'),
    resize: (height: number): Promise<{ ok: boolean }> => ipcRenderer.invoke('observe:resize', height),
    bounds: (): Promise<{ x: number; y: number; width: number; height: number } | null> =>
      ipcRenderer.invoke('observe:bounds'),
    moveTo: (x: number, y: number): Promise<{ ok: boolean }> => ipcRenderer.invoke('observe:moveTo', x, y),
    dragStart: (): Promise<{ ok: boolean; id: number }> => ipcRenderer.invoke('observe:dragStart'),
    dragEnd: (id: number): Promise<{ moved: boolean }> => ipcRenderer.invoke('observe:dragEnd', id),
    onDragEnded: (callback: () => void): (() => void) => {
      const listener = (): void => callback()
      ipcRenderer.on('observe:dragEnded', listener)
      return () => ipcRenderer.removeListener('observe:dragEnded', listener)
    },
    showMain: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('observe:showMain')
  },
  screenWatch: {
    arm: (payload: {
      campaignId: string
      key: string
      backendUrl: string
      daysTotal: number
      days: string[]
      untilDay?: string
      purpose?: string
    }): Promise<ScreenWatchStatus> => ipcRenderer.invoke('screenWatch:arm', payload),
    disarm: (campaignId?: string): Promise<ScreenWatchStatus> => ipcRenderer.invoke('screenWatch:disarm', campaignId),
    status: (): Promise<ScreenWatchStatus> => ipcRenderer.invoke('screenWatch:status'),
    pause: (on: boolean, comment = ''): Promise<ScreenWatchStatus> =>
      ipcRenderer.invoke('screenWatch:pause', on, comment),
    /** Развернуть плашку, чтобы написать, куда сотрудник отлучается. */
    pausePrompt: (open: boolean): Promise<{ ok: boolean }> => ipcRenderer.invoke('screenWatch:pausePrompt', open),
    onAskPause: (callback: () => void): (() => void) => {
      const listener = (): void => callback()
      ipcRenderer.on('screenWatch:askPause', listener)
      return () => {
        ipcRenderer.removeListener('screenWatch:askPause', listener)
      }
    },
    /** Остановить запись с вопросом о регламенте — из плашки записи. */
    stop: (): Promise<ScreenWatchStatus> => ipcRenderer.invoke('screenWatch:stop'),
    /** Остановить запись до завтра или продолжить сегодня. */
    rest: (on: boolean): Promise<ScreenWatchStatus> => ipcRenderer.invoke('screenWatch:rest', on),
    /** Сервер завершил наблюдение по просьбе о регламенте: дописать фрагмент и снять запись. */
    finished: (campaignId: string): Promise<ScreenWatchStatus> => ipcRenderer.invoke('screenWatch:finished', campaignId),
    openMain: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('screenWatch:openMain'),
    bounds: (): Promise<{ x: number; y: number; width: number; height: number } | null> =>
      ipcRenderer.invoke('screenWatch:bounds'),
    moveTo: (x: number, y: number): Promise<{ ok: boolean }> => ipcRenderer.invoke('screenWatch:moveTo', x, y),
    dragStart: (): Promise<{ ok: boolean; id: number }> => ipcRenderer.invoke('screenWatch:dragStart'),
    dragEnd: (id: number): Promise<{ moved: boolean }> => ipcRenderer.invoke('screenWatch:dragEnd', id),
    onDragEnded: (callback: () => void): (() => void) => {
      const listener = (): void => callback()
      ipcRenderer.on('screenWatch:dragEnded', listener)
      return () => ipcRenderer.removeListener('screenWatch:dragEnded', listener)
    },
    onStatus: (callback: (payload: ScreenWatchStatus) => void): (() => void) => {
      const listener = (_event: unknown, payload: ScreenWatchStatus): void => callback(payload)
      ipcRenderer.on('screenWatch:status', listener)
      return () => {
        ipcRenderer.removeListener('screenWatch:status', listener)
      }
    },
    /** Запись процесса для ИИ-агента остановили из трея или плашки — открыть её страницу с вопросами. */
    onAgentRecorded: (callback: (campaignId: string) => void): (() => void) => {
      const listener = (_event: unknown, campaignId: string): void => callback(campaignId)
      ipcRenderer.on('screenWatch:agentRecorded', listener)
      return () => {
        ipcRenderer.removeListener('screenWatch:agentRecorded', listener)
      }
    },
    recorderInit: (): Promise<{
      sourceId: string
      screens: { id: string; bounds: { x: number; y: number; width: number; height: number }; scaleFactor: number; primary: boolean }[]
      fps: number
      bitrate: number
      fragmentMs: number
      maxWidth: number
      maxHeight: number
      compositeMaxWidth: number
      compositeMaxHeight: number
    } | null> => ipcRenderer.invoke('screenWatch:recorderInit'),
    fragment: (data: ArrayBuffer, meta: { startedAt: number; durationMs: number; mime: string }): Promise<{ ok: boolean }> =>
      ipcRenderer.invoke('screenWatch:fragment', data, meta),
    recorderState: (state: { recording: boolean; error?: string; restart?: boolean }): Promise<{ ok: boolean }> =>
      ipcRenderer.invoke('screenWatch:recorderState', state),
    onRecorderStop: (callback: () => void): (() => void) => {
      const listener = (): void => callback()
      ipcRenderer.on('screenWatch:recorderStop', listener)
      return () => {
        ipcRenderer.removeListener('screenWatch:recorderStop', listener)
      }
    }
  }
}

const agent = {
  ready: (
    token: string | null,
    credentials?: { login?: string; password?: string }
  ): Promise<{ ok: boolean }> => ipcRenderer.invoke('agent:ready', token, credentials),
  start: (command: Record<string, unknown>): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('agent:start', command),
  answer: (command: Record<string, unknown>): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('agent:answer', command),
  hitl: (command: Record<string, unknown>): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('agent:hitl', command),
  skip: (command: Record<string, unknown>): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('agent:skip', command),
  cancel: (command: Record<string, unknown>): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('agent:cancel', command),
  readCalendar: (command: Record<string, unknown>): Promise<{ ok: boolean }> =>
    ipcRenderer.invoke('agent:read-calendar', command),
  searchOutlookMail: (
    command: Record<string, unknown>
  ): Promise<{ ok: boolean; queued?: boolean; error?: string; reason?: string }> =>
    ipcRenderer.invoke('agent:search-mail', command),
  invokeAcTool: (
    command: Record<string, unknown>
  ): Promise<{ ok: boolean; queued?: boolean; error?: string; reason?: string }> =>
    ipcRenderer.invoke('agent:invoke-ac-tool', command),
  sidecarStatus: (): Promise<Record<string, unknown>> => ipcRenderer.invoke('agent:status'),
  onEvent: (callback: (payload: Record<string, unknown>) => void): (() => void) => {
    const listener = (_event: unknown, payload: Record<string, unknown>): void => {
      callback(payload)
    }
    ipcRenderer.on('agent:event', listener)
    return () => {
      ipcRenderer.removeListener('agent:event', listener)
    }
  }
}

export interface AgentPlatformStatus {
  ok: boolean
  url: string
  starting: boolean
  error: string
  root: string
}

const platform = {
  ensure: (): Promise<AgentPlatformStatus> => ipcRenderer.invoke('platform:ensure'),
  status: (): Promise<AgentPlatformStatus> => ipcRenderer.invoke('platform:status')
}

contextBridge.exposeInMainWorld('api', api)
contextBridge.exposeInMainWorld('agent', agent)
contextBridge.exposeInMainWorld('platform', platform)

export type ExposedApi = typeof api
export type ExposedAgent = typeof agent
export type ExposedPlatform = typeof platform
