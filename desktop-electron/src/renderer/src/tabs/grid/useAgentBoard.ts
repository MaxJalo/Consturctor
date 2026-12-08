import { useEffect, useState } from 'react'
import { apiGet, backendUrl } from '../../agentPlatform/api/client'
import { boardPath, type AgentBoard } from './agentBoard'

const RETRY_MS = 5_000
/** Сервис агента может писать данные часто: чаще этого лист не перечитываем. */
const MIN_GAP_MS = 250

export type AgentBoardState = { board: AgentBoard | null; base: string; error: string }

function pause(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

/** Лист агентов, пока он открыт: запрос ждёт изменений на платформе и сразу приносит новый лист. */
export function useAgentBoard(active: boolean): AgentBoardState {
  const [state, setState] = useState<AgentBoardState>({ board: null, base: '', error: '' })

  useEffect(() => {
    if (!active) return
    let alive = true
    let rev = 0
    const loop = async (): Promise<void> => {
      while (alive) {
        try {
          const board = await apiGet<AgentBoard>(boardPath(rev))
          if (!alive) return
          const base = backendUrl()
          const changed = board.rev !== rev
          rev = board.rev
          setState((prev) => (changed || prev.error || prev.base !== base ? { board, base, error: '' } : prev))
          if (changed) await pause(MIN_GAP_MS)
        } catch (error) {
          if (!alive) return
          rev = 0
          const message = error instanceof Error ? error.message : String(error)
          setState((prev) => ({ ...prev, error: message || 'Платформа агентов не ответила' }))
          await pause(RETRY_MS)
        }
      }
    }
    void loop()
    return () => {
      alive = false
    }
  }, [active])

  return state
}
