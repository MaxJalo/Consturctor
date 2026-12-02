import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { AssignmentRegistryRow } from './assignmentRegistryTypes'
import {
  emptyFileRegistryBuckets,
  groupPsdAssignments,
  type FileRegistryOrgId
} from './registryOrganizations'

export function usePsdRegistryBook(reloadToken: number): {
  buckets: Record<FileRegistryOrgId, AssignmentRegistryRow[]>
  loading: boolean
  ready: boolean
  error: string
  fileName: string
} {
  const [buckets, setBuckets] = useState(emptyFileRegistryBuckets)
  const [loading, setLoading] = useState(true)
  const [ready, setReady] = useState(false)
  const [error, setError] = useState('')
  const [fileName, setFileName] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    void api
      .getPsdAssignments()
      .then((payload) => {
        if (!alive) return
        setBuckets(groupPsdAssignments(payload.assignments))
        setFileName(payload.fileName)
        setReady(true)
      })
      .catch((exc: unknown) => {
        if (!alive) return
        setBuckets(emptyFileRegistryBuckets())
        setReady(true)
        setError(exc instanceof Error ? exc.message : 'Не удалось прочитать файл реестра')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [reloadToken])

  return { buckets, loading, ready, error, fileName }
}
