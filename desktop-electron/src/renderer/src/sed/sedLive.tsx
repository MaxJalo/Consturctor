import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, emptySedSummary, type SedTodayPayload } from '../api/client'

const EMPTY: SedTodayPayload = {
  ok: false,
  detail: '',
  summary: emptySedSummary(),
  tasks: [],
  notifications: []
}

const SedLiveContext = createContext<SedTodayPayload>(EMPTY)

export function SedLiveProvider({ children }: { children: ReactNode }): React.JSX.Element {
  const [payload, setPayload] = useState<SedTodayPayload>(EMPTY)
  useEffect(() => {
    let alive = true
    const load = (): void => {
      void api.sedToday().then((next) => {
        if (alive) setPayload(next)
      })
    }
    load()
    const timer = window.setInterval(load, 30_000)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [])
  return <SedLiveContext.Provider value={payload}>{children}</SedLiveContext.Provider>
}

export function useSedLive(): SedTodayPayload {
  return useContext(SedLiveContext)
}
