import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { api, emptySedSummary, type SedTodayPayload } from '../api/client'

const EMPTY: SedTodayPayload = {
  ok: false,
  detail: '',
  summary: emptySedSummary(),
  tasks: [],
  notifications: []
}

export type SedLiveValue = SedTodayPayload & { loaded: boolean }

const INITIAL: SedLiveValue = { ...EMPTY, loaded: false }

const SedLiveContext = createContext<SedLiveValue>(INITIAL)

export function SedLiveProvider({ children }: { children: ReactNode }): React.JSX.Element {
  const [payload, setPayload] = useState<SedLiveValue>(INITIAL)
  useEffect(() => {
    let alive = true
    const load = (): void => {
      void api.sedToday().then((next) => {
        if (alive) setPayload({ ...next, loaded: true })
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

export function useSedLive(): SedLiveValue {
  return useContext(SedLiveContext)
}
