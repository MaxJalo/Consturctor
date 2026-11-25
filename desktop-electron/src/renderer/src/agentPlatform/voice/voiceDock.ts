import { useSyncExternalStore } from 'react'

/**
 * Где показан голосовой разговор с Настей. Сам разговор живёт на уровне приложения (OneCVoice в App),
 * а вкладка «1С Чат-бот» и кнопка «Чат» только дают ему места: composer — в поле ввода диалога,
 * corner — рядом с кнопкой «Чат». Здесь же открытый диалог чат-бота: голос и лента работают с одним.
 */
export interface VoiceDock {
  composer: HTMLElement | null
  corner: HTMLElement | null
  /** Поле ввода пустое и агент не работает: кнопка-волна стоит на месте стрелки отправки. */
  idle: boolean
  sessionId: string | null
}

let dock: VoiceDock = { composer: null, corner: null, idle: false, sessionId: null }
const listeners = new Set<() => void>()

export function updateVoiceDock(patch: Partial<VoiceDock>): void {
  const keys = Object.keys(patch) as (keyof VoiceDock)[]
  if (keys.every((key) => dock[key] === patch[key])) return
  dock = { ...dock, ...patch }
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function voiceDock(): VoiceDock {
  return dock
}

export function useVoiceDock(): VoiceDock {
  return useSyncExternalStore(subscribe, voiceDock)
}

export function openOneCDialog(sessionId: string | null): void {
  updateVoiceDock({ sessionId })
}
