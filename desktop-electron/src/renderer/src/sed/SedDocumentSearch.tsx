import { useEffect } from 'react'
import { api } from '../api/client'
import { useGlobalSearch, type GlobalSearchEntry } from '../layout/globalSearch'
import { useSedLive } from './sedLive'

export function SedDocumentSearch(): null {
  const { query, register } = useGlobalSearch()
  const live = useSedLive()
  useEffect(() => {
    const text = query.trim().toLowerCase()
    if (text.length < 2) {
      register('sed-docs', [])
      return
    }
    const fromTasks: GlobalSearchEntry[] = live.tasks
      .filter((task) => task.title.toLowerCase().includes(text) && task.document_id)
      .map((task) => ({
        id: `sed-doc:${task.document_id}`,
        source: 'sed-docs',
        pageKey: 'sed',
        kind: 'entity',
        targetId: task.document_id,
        title: task.title,
        subtitle: 'СЭД',
        keywords: [task.state]
      }))
    let alive = true
    const timer = window.setTimeout(() => {
      void api
        .sedSearch(text)
        .then((items) => {
          if (!alive) return
          const fromDocs: GlobalSearchEntry[] = items.map((item) => ({
            id: `sed-doc:${item.id}`,
            source: 'sed-docs',
            pageKey: 'sed',
            kind: 'entity',
            targetId: item.id,
            title: item.title,
            subtitle: item.reg_number ? `СЭД · ${item.reg_number}` : 'СЭД',
            keywords: [item.status || '']
          }))
          const seen = new Set<string>()
          register(
            'sed-docs',
            [...fromTasks, ...fromDocs].filter((entry) => {
              if (seen.has(entry.id)) return false
              seen.add(entry.id)
              return true
            })
          )
        })
        .catch(() => {
          if (alive) register('sed-docs', fromTasks)
        })
    }, 300)
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [query, register, live.tasks])
  return null
}
