export type OutlookPerson = {
  name: string
  email: string
}

const REQUEST_TIMEOUT_MS = 25_000

/** Адресная книга Exchange текущего Windows-пользователя. */
export function searchOutlookPeople(query: string): Promise<{
  ok: boolean
  people: OutlookPerson[]
  error?: string
}> {
  const text = query.trim()
  if (text.length < 2) return Promise.resolve({ ok: true, people: [] })
  return new Promise((resolve) => {
    const requestId = `gal-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
    let settled = false
    const finish = (result: { ok: boolean; people: OutlookPerson[]; error?: string }): void => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      unsubscribe()
      resolve(result)
    }
    const timer = setTimeout(
      () => finish({ ok: false, people: [], error: 'Outlook не ответил вовремя' }),
      REQUEST_TIMEOUT_MS
    )
    const unsubscribe = window.agent.onEvent((payload) => {
      if (String(payload.type || '') !== 'outlook_names_result') return
      if (String(payload.requestId || '') !== requestId) return
      if (!payload.ok) {
        finish({
          ok: false,
          people: [],
          error: String(payload.error || 'Не удалось прочитать адресную книгу Outlook')
        })
        return
      }
      const people = (Array.isArray(payload.people) ? payload.people : [])
        .map((item) => {
          const row = (item || {}) as { name?: unknown; email?: unknown }
          return {
            name: String(row.name || '').trim(),
            email: String(row.email || '').trim()
          }
        })
        .filter((item) => item.name || item.email)
      finish({ ok: true, people })
    })
    void window.agent.resolveOutlookNames({ requestId, query: text })
  })
}
