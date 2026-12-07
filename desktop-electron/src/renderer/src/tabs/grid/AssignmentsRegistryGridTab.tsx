import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { FileDown, Plus, Printer, Sparkles } from 'lucide-react'
import { buildRegistryReportHtml } from '../../workplace/registryPrint'
import type { UserProfile } from '../../api/types'
import { StandardTabChrome, summaryTilesAsChrome } from './TabChromeGrid'
import { DEFAULT_ASSIGNMENTS_REGISTRY_LAYOUT } from './useTabChromeLayout'
import { KpiDayPicker } from '../../pages/KpiRangePicker'
import { filterRegistryRowsByPeriod } from '../../workplace/assignmentRegistryRange'
import { useAssignmentRegistry } from '../../workplace/useAssignmentRegistry'
import { usePsdRegistryBook } from '../../workplace/usePsdRegistryBook'
import {
  isRegistryOrgId,
  REGISTRY_ORG_OPTIONS,
  type RegistryOrgId
} from '../../workplace/registryOrganizations'
import { isCompletedAssignment, isDueWithinDays, parseRegistryDay } from '../../workplace/assignmentRegistryMappers'
import { selectRegistryReportRows } from '../../workplace/registryReportRows'
import {
  fetchAssignmentLines,
  fetchAssignmentLinesBatch,
  mergeRowsWithLines,
  readCachedLines
} from '../../workplace/assignmentRegistryLazyLoad'
import type {
  AssignmentRegistryLine,
  AssignmentRegistryRow,
  AssignmentRegistryTileId
} from '../../workplace/assignmentRegistryTypes'
import { toFilterOptions, uniqueFilterValues } from './gridFilters'
import { usePageSearch, valuesMatchPageSearch } from '../../layout/pageSearchContext'
import { canUseExtension } from '../../extensions/extensionRegistry'
import { AssignmentsRegistryReportTable, AssignmentsRegistryTable } from './AssignmentsRegistryTable'
import { AssignmentsRegistryDetailPanel } from './AssignmentsRegistryDetailPanel'
import { DocflowCreateDialog } from './DocflowCreateDialog'
import {
  assignmentSchemaCurrent,
  loadDocflowCreateSchema,
  type DocflowFormRequest,
  type DocflowKindSchema
} from '../../workplace/docflowDocumentCreate'
import { useRuns } from '../../store/runs'
import {
  buildClosureCheckMessage,
  CLOSURE_AGENT_TITLE,
  findClosureAgentWorkflowId,
  resolveClosureAgentWorkflowId
} from '../../workplace/assignmentClosureAgent'
import { useClosureAutoClose, useClosureCheckResult } from '../../workplace/closureCheckResult'
import { ClosureCheckDialog } from '../../workplace/ClosureCheckPanels'
import type { SpecSummaryTile } from '../../workplace/specV04Shell'
import { useRegisterGlobalSearch, type GlobalSearchEntry } from '../../layout/globalSearch'
import './extensionsGrid.css'
import './registryGrid.css'

const TILE_FILTER_IDS = new Set<string>(['done', 'overdue', 'due_soon', 'in_work', 'report'])

type RegistryColumnFilterKey = 'reporter' | 'secretary' | 'status' | 'manager'

const REGISTRY_COLUMN_FILTERS: { id: RegistryColumnFilterKey }[] = [
  { id: 'reporter' },
  { id: 'secretary' },
  { id: 'status' },
  { id: 'manager' }
]

function emptyRegistryColumnFilters(): Record<RegistryColumnFilterKey, string> {
  return { reporter: '', secretary: '', status: '', manager: '' }
}

function readRegistryColumnFilters(raw: unknown): Record<RegistryColumnFilterKey, string> {
  const next = emptyRegistryColumnFilters()
  if (!raw || typeof raw !== 'object') return next
  const record = raw as Partial<Record<RegistryColumnFilterKey, string>>
  for (const { id } of REGISTRY_COLUMN_FILTERS) {
    const value = String(record[id] || '').trim()
    if (value) next[id] = value
  }
  return next
}

function registryRowSearchValues(row: AssignmentRegistryRow): string[] {
  return [
    row.date,
    row.number,
    row.topic,
    row.basis,
    row.weeklyReportDate,
    row.fullRemediationDue,
    row.reporter,
    row.secretary,
    row.finalReportDate,
    row.status,
    row.organization,
    row.manager,
    ...row.lines.flatMap((line) => [line.text, line.executor, line.priority, line.due])
  ]
}

function isoDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function startOfYear(now = new Date()): string {
  return isoDate(new Date(now.getFullYear(), 0, 1))
}

function legacySixMonthStart(now = new Date()): string {
  return isoDate(new Date(now.getFullYear(), now.getMonth() - 6, now.getDate()))
}

/** Старый период «минус полгода» мог остаться в sessionStorage. */
function isLegacyPeriodStart(saved: string, now = new Date()): boolean {
  for (let shift = 0; shift <= 21; shift += 1) {
    const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() - shift)
    if (legacySixMonthStart(day) === saved) return true
  }
  return false
}

function defaultRange(): { from: string; to: string } {
  return { from: startOfYear(), to: isoDate(new Date()) }
}

function dueHasArrived(row: { fullRemediationDue: string }, today = new Date()): boolean {
  const due = parseRegistryDay(row.fullRemediationDue)
  if (!due) return false
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  return due.getTime() <= start.getTime()
}

function percentOf(part: number, total: number): string {
  if (total <= 0) return '0%'
  return `${Math.round((part / total) * 100)}%`
}

function formatClosureAt(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return 'Готово'
  return date.toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
}

function buildRegistryTiles(
  rows: ReturnType<typeof useAssignmentRegistry>['rows']
): SpecSummaryTile[] {
  const open = rows.filter((row) => row.open)
  const done = rows.filter((row) => isCompletedAssignment(row))
  const overdue = open.filter((row) => row.overdue)
  const dueSoon = open.filter((row) => isDueWithinDays(row, 3))
  // Белые: открытые, но не просроченные и без срока в ближайшие 3 рабочих дня.
  const inWork = open.filter((row) => !row.overdue && !isDueWithinDays(row, 3))
  const dueReached = rows.filter((row) => dueHasArrived(row))
  const doneOfDue = dueReached.filter((row) => isCompletedAssignment(row))
  return [
    {
      id: 'all',
      label: 'Все',
      value: String(rows.length),
      tooltip: 'Все поручения за выбранный период',
      tone: 'blue'
    },
    {
      id: 'overdue',
      label: 'Просроченные',
      value: String(overdue.length),
      note: `(${percentOf(overdue.length, done.length)})`,
      tooltip: 'Открытые с истёкшим сроком. В скобках — доля от выполненных',
      tone: overdue.length ? 'red' : 'neutral'
    },
    {
      id: 'due_soon',
      label: 'Подходит срок',
      value: String(dueSoon.length),
      hint: '3 рабочих дня от сегодня',
      tone: dueSoon.length ? 'orange' : 'neutral'
    },
    {
      id: 'in_work',
      label: 'В работе',
      value: String(inWork.length),
      tone: 'neutral'
    },
    {
      id: 'done',
      label: 'Выполненные',
      value: String(done.length),
      note: `(${percentOf(doneOfDue.length, dueReached.length)})`,
      tooltip: 'Выполненные и отменённые. В скобках — доля среди поручений, у которых срок уже наступил',
      tone: 'green'
    }
  ]
}

export function AssignmentsRegistryGridTab({
  user,
  onRunAgent,
  onOpenRun,
  navTile = null
}: {
  user: UserProfile
  onRunAgent: (workflowId: string, title: string, message: string) => void
  onOpenRun?: (workflowId: string, title: string, runId: string) => void
  navTile?: AssignmentRegistryTileId | 'all' | null
}): React.JSX.Element {
  const allowed = canUseExtension(user, 'assignments_registry')
  const storagePrefix = `orch-registry:${user.id || 'default'}`
  const filtersKey = `${storagePrefix}:filters`
  const tableStateKey = `${storagePrefix}:table`

  const initialFilters = useMemo(() => {
    const range = defaultRange()
    const fallback = {
      from: range.from,
      to: range.to,
      tile: 'all' as AssignmentRegistryTileId | 'all',
      columns: emptyRegistryColumnFilters(),
      org: 'npo' as RegistryOrgId
    }
    try {
      const raw = sessionStorage.getItem(filtersKey)
      if (!raw) return fallback
      const parsed = JSON.parse(raw) as {
        from?: string
        to?: string
        tile?: string
        columns?: unknown
        org?: string
      }
      const savedOrg = String(parsed.org || '')
      return {
        from:
          /^\d{4}-\d{2}-\d{2}$/.test(parsed.from || '') && !isLegacyPeriodStart(String(parsed.from))
            ? String(parsed.from)
            : fallback.from,
        to: /^\d{4}-\d{2}-\d{2}$/.test(parsed.to || '') ? String(parsed.to) : fallback.to,
        tile: TILE_FILTER_IDS.has(parsed.tile || '')
          ? (parsed.tile as AssignmentRegistryTileId)
          : ('all' as const),
        columns: readRegistryColumnFilters(parsed.columns),
        org: isRegistryOrgId(savedOrg) ? savedOrg : fallback.org
      }
    } catch {
      return fallback
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filtersKey])

  const [dateFrom, setDateFrom] = useState(initialFilters.from)
  const [dateTo, setDateTo] = useState(initialFilters.to)
  const [tileFilter, setTileFilter] = useState<AssignmentRegistryTileId | 'all'>(
    navTile ?? initialFilters.tile
  )
  const [columnFilters, setColumnFilters] = useState(initialFilters.columns)
  const [org, setOrg] = useState<RegistryOrgId>(initialFilters.org)
  const [fileReload, setFileReload] = useState(0)
  const { query: pageQuery, setQuery: setPageQuery } = usePageSearch()

  const persistFilters = (
    from: string,
    to: string,
    tile: AssignmentRegistryTileId | 'all',
    columns: Record<RegistryColumnFilterKey, string> = columnFilters,
    nextOrg: RegistryOrgId = org
  ): void => {
    try {
      sessionStorage.setItem(filtersKey, JSON.stringify({ from, to, tile, columns, org: nextOrg }))
    } catch {
      /* ignore */
    }
  }
  const changeOrg = (next: RegistryOrgId): void => {
    setOrg(next)
    persistFilters(dateFrom, dateTo, 'all', columnFilters, next)
    setTileFilter('all')
  }
  const changeDateFrom = (value: string): void => {
    setDateFrom(value)
    persistFilters(value, dateTo, tileFilter)
  }
  useEffect(() => {
    if (!isLegacyPeriodStart(dateFrom)) return
    const next = startOfYear()
    setDateFrom(next)
    persistFilters(next, dateTo, tileFilter)
  }, [dateFrom, dateTo, tileFilter])
  const changeDateTo = (value: string): void => {
    setDateTo(value)
    persistFilters(dateFrom, value, tileFilter)
  }
  const changeTileFilter = (next: AssignmentRegistryTileId | 'all'): void => {
    setTileFilter(next)
    persistFilters(dateFrom, dateTo, next)
  }
  useEffect(() => {
    if (navTile == null) return
    setTileFilter(navTile)
    persistFilters(dateFrom, dateTo, navTile)
    // dateFrom/dateTo на момент перехода; смена дат не должна затирать выбранную плитку.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [navTile])
  const changeColumnFilter = (key: RegistryColumnFilterKey, value: string): void => {
    setColumnFilters((current) => {
      const next = { ...current, [key]: value }
      persistFilters(dateFrom, dateTo, tileFilter, next)
      return next
    })
  }

  const selectionKey = `orch-registry-selection:${user.id || 'default'}`
  const [selectedId, setSelectedId] = useState<string | null>(() => {
    try {
      return sessionStorage.getItem(selectionKey)
    } catch {
      return null
    }
  })
  const { rows, loading, refreshing, loadingMore, firstRowReady, error, refresh } = useAssignmentRegistry(
    user.id || '',
    dateFrom,
    dateTo
  )
  const book = usePsdRegistryBook(fileReload)
  const refreshRegistry = (): void => {
    refresh()
    setFileReload((value) => value + 1)
  }
  const [lineOverlay, setLineOverlay] = useState<Record<string, AssignmentRegistryLine[]>>({})
  const [detailLinesLoading, setDetailLinesLoading] = useState(false)

  const sourceRows = useMemo(() => {
    if (org === 'npo') return rows
    return filterRegistryRowsByPeriod(book.buckets[org], dateFrom, dateTo)
  }, [org, rows, book.buckets, dateFrom, dateTo])

  const orgCounts = useMemo(() => {
    const count = (id: RegistryOrgId): number | null => {
      if (id === 'npo') return firstRowReady ? rows.length : null
      if (!book.ready) return null
      return filterRegistryRowsByPeriod(book.buckets[id], dateFrom, dateTo).length
    }
    return {
      npo: count('npo'),
      itc: count('itc'),
      avion: count('avion'),
      other: count('other')
    }
  }, [firstRowReady, rows.length, book.ready, book.buckets, dateFrom, dateTo])

  const rowsHydrated = useMemo(
    () => mergeRowsWithLines(sourceRows, new Map(Object.entries(lineOverlay))),
    [sourceRows, lineOverlay]
  )

  const pickRow = (row: { id: string } | null): void => {
    setSelectedId((current) => {
      const next = row ? (current === row.id ? null : row.id) : null
      try {
        if (next) sessionStorage.setItem(selectionKey, next)
        else sessionStorage.removeItem(selectionKey)
      } catch {
        /* ignore */
      }
      return next
    })
  }
  const runs = useRuns()

  const [closureAgentId, setClosureAgentId] = useState('')
  const [aiStarting, setAiStarting] = useState(false)
  const [aiError, setAiError] = useState('')
  const [closureNotice, setClosureNotice] = useState('')
  const [checkedIds, setCheckedIds] = useState<Set<string>>(() => new Set())
  useEffect(() => {
    let cancelled = false
    void findClosureAgentWorkflowId()
      .then((id) => {
        if (!cancelled && id) setClosureAgentId(id)
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [])
  const aiRun = closureAgentId ? runs.entries[closureAgentId] : undefined
  const aiBusy = aiStarting || Boolean(aiRun?.state?.running)
  const closureResult = useClosureCheckResult(closureAgentId, aiRun)
  const aiWasRunning = useRef(false)
  useEffect(() => {
    const running = Boolean(aiRun?.state?.running)
    if (aiWasRunning.current && !running && !closureResult) {
      setClosureNotice('Проверка завершена, но агент не вернул разбор по поручениям — откройте «Ход работы».')
    }
    aiWasRunning.current = running
  }, [aiRun?.state?.running, closureResult])
  const isRegistryRowOpen = useCallback(
    (number: string) => rowsHydrated.find((row) => row.number === number)?.open ?? false,
    [rowsHydrated]
  )
  const autoClose = useClosureAutoClose(
    closureResult,
    Boolean(aiRun?.state?.running),
    user,
    isRegistryRowOpen,
    () => refresh()
  )
  const closureByNumber = useMemo(
    () => new Map((closureResult?.assignments ?? []).map((item) => [item.number, item])),
    [closureResult]
  )
  const openClosureFeed = (): void => {
    if (!closureAgentId) return
    const running = Boolean(aiRun?.state?.running)
    if (!running && closureResult?.runId && onOpenRun) onOpenRun(closureAgentId, CLOSURE_AGENT_TITLE, closureResult.runId)
    else onRunAgent(closureAgentId, CLOSURE_AGENT_TITLE, '')
  }
  const [closureDialogOpen, setClosureDialogOpen] = useState(false)
  const topicByNumber = useMemo(() => new Map(rowsHydrated.map((row) => [row.number, row.topic || ''])), [rowsHydrated])
  const tiles = useMemo(() => buildRegistryTiles(rowsHydrated), [rowsHydrated])

  const columnFilterOptions = useMemo(
    () => ({
      reporter: toFilterOptions(uniqueFilterValues(rowsHydrated.map((row) => row.reporter))),
      secretary: toFilterOptions(uniqueFilterValues(rowsHydrated.map((row) => row.secretary))),
      status: toFilterOptions(uniqueFilterValues(rowsHydrated.map((row) => row.status))),
      manager: toFilterOptions(uniqueFilterValues(rowsHydrated.map((row) => row.manager)))
    }),
    [rowsHydrated]
  )

  const tableColumnFilters = Object.fromEntries(
    REGISTRY_COLUMN_FILTERS.map(({ id }) => [
      id,
      {
        value: columnFilters[id],
        options: columnFilterOptions[id],
        onChange: (value: string) => changeColumnFilter(id, value)
      }
    ])
  )

  const filteredRows = useMemo(() => {
    let list = rowsHydrated
    if (tileFilter === 'report') list = selectRegistryReportRows(list).all
    else if (tileFilter === 'done') list = list.filter((row) => isCompletedAssignment(row))
    else if (tileFilter === 'overdue') list = list.filter((row) => row.open && row.overdue)
    else if (tileFilter === 'in_work')
      list = list.filter((row) => row.open && !row.overdue && !isDueWithinDays(row, 3))
    else if (tileFilter === 'due_soon') list = list.filter((row) => row.open && isDueWithinDays(row, 3))

    for (const { id } of REGISTRY_COLUMN_FILTERS) {
      const picked = columnFilters[id]
      if (!picked) continue
      list = list.filter((row) => String(row[id] || '').trim() === picked)
    }

    if (pageQuery.trim()) {
      list = list.filter((row) => valuesMatchPageSearch(registryRowSearchValues(row), pageQuery))
    }
    return list
  }, [rowsHydrated, tileFilter, columnFilters, pageQuery])
  const globalSearchEntries = useMemo<GlobalSearchEntry[]>(
    () =>
      filteredRows.map((row) => ({
        id: `assignments_registry:${row.id}`,
        source: 'grid:assignments_registry',
        pageKey: 'assignments_registry',
        kind: 'entity',
        targetId: row.id,
        title: [row.number, row.topic].filter(Boolean).join(' · '),
        subtitle: [row.status, row.manager, row.fullRemediationDue].filter(Boolean).join(' · '),
        keywords: registryRowSearchValues(row)
      })),
    [filteredRows]
  )
  useRegisterGlobalSearch('grid:assignments_registry', globalSearchEntries)

  const [reportLinesLoading, setReportLinesLoading] = useState(false)
  useEffect(() => {
    if (tileFilter !== 'report') return
    const refKeys = filteredRows
      .filter((row) => row.refKey && !row.lines.length)
      .map((row) => row.refKey)
    if (!refKeys.length) return
    let cancelled = false
    setReportLinesLoading(true)
    void fetchAssignmentLinesBatch(refKeys)
      .then((batch) => {
        if (cancelled) return
        const patch: Record<string, AssignmentRegistryLine[]> = {}
        for (const [refKey, lines] of batch) {
          if (lines.length) patch[refKey] = lines
        }
        if (Object.keys(patch).length) {
          setLineOverlay((current) => ({ ...current, ...patch }))
        }
      })
      .finally(() => {
        if (!cancelled) setReportLinesLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [tileFilter, filteredRows])

  const startClosureCheck = async (): Promise<void> => {
    if (aiStarting) return
    setAiStarting(true)
    setAiError('')
    try {
      const workflowId = closureAgentId || (await resolveClosureAgentWorkflowId())
      setClosureAgentId(workflowId)
      if (runs.entries[workflowId]?.state?.running) return
      const numbers = rowsHydrated.filter((row) => checkedIds.has(row.id)).map((row) => row.number)
      const message = buildClosureCheckMessage(dateFrom, dateTo, numbers)
      setClosureNotice('')
      runs.startRun({
        workflowId,
        title: CLOSURE_AGENT_TITLE,
        message,
        shownMessage: message,
        forceRestart: true
      })
    } catch (err) {
      setAiError(err instanceof Error ? err.message : 'Не удалось запустить проверку поручений')
    } finally {
      setAiStarting(false)
    }
  }

  const onTileSelect = (id: string): void => {
    if (id === 'all') {
      changeTileFilter('all')
      return
    }
    changeTileFilter(tileFilter === id ? 'all' : (id as AssignmentRegistryTileId))
  }

  const activeTileId = tileFilter === 'report' ? null : tileFilter

  const resetRegistryFilters = (): void => {
    const next = defaultRange()
    setDateFrom(next.from)
    setDateTo(next.to)
    setTileFilter('all')
    setColumnFilters(emptyRegistryColumnFilters())
    setPageQuery('')
    setSelectedId(null)
    try {
      sessionStorage.removeItem(filtersKey)
      sessionStorage.removeItem(tableStateKey)
      sessionStorage.removeItem(selectionKey)
    } catch {
      /* ignore */
    }
  }

  const [printBusy, setPrintBusy] = useState(false)
  const [printError, setPrintError] = useState('')
  const [createNotice, setCreateNotice] = useState('')
  const [formError, setFormError] = useState('')
  const [formRequest, setFormRequest] = useState<DocflowFormRequest | null>(null)
  const [createSchemas, setCreateSchemas] = useState<DocflowKindSchema[]>([])
  const [savedWhileOpen, setSavedWhileOpen] = useState(false)

  useEffect(() => {
    if (assignmentSchemaCurrent(createSchemas)) return
    let alive = true
    void loadDocflowCreateSchema(user)
      .then((schemas) => {
        if (!alive) return
        if (!assignmentSchemaCurrent(schemas) && createSchemas.length) return
        setCreateSchemas(schemas)
      })
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [user, createSchemas])

  const openForm = (next: DocflowFormRequest): void => {
    setCreateNotice('')
    setFormError('')
    const cached = createSchemas.some((item) => item.id === next.kind)
    if (cached && (next.kind !== 'assignment' || assignmentSchemaCurrent(createSchemas))) {
      setFormRequest(next)
      return
    }
    void loadDocflowCreateSchema(user)
      .then((schemas) => {
        setCreateSchemas(schemas)
        if (schemas.some((item) => item.id === next.kind)) setFormRequest(next)
        else setFormError('Форма поручения в 1С недоступна')
      })
      .catch((err: unknown) =>
        setFormError(err instanceof Error ? err.message : 'Не удалось открыть форму поручения')
      )
  }

  const openAssignmentForm = (row: AssignmentRegistryRow): void => {
    const refKey = row.refKey.trim()
    if (!refKey) {
      setFormError('У поручения нет ссылки 1С')
      return
    }
    openForm({ mode: 'edit', kind: 'assignment', refKey })
  }

  const closeForm = (): void => {
    setFormRequest(null)
    if (savedWhileOpen) refresh()
    setSavedWhileOpen(false)
  }

  const hydrateReportRows = async (): Promise<typeof rowsHydrated> => {
    const { all } = selectRegistryReportRows(rowsHydrated)
    const refKeys = all.filter((row) => row.refKey && !row.lines.length).map((row) => row.refKey)
    if (!refKeys.length) return rowsHydrated
    const batch = await fetchAssignmentLinesBatch(refKeys)
    const merged = mergeRowsWithLines(rowsHydrated, batch)
    const patch: Record<string, AssignmentRegistryLine[]> = {}
    for (const [refKey, lines] of batch) {
      if (lines.length) patch[refKey] = lines
    }
    if (Object.keys(patch).length) {
      setLineOverlay((current) => ({ ...current, ...patch }))
    }
    return merged
  }

  /** Отчёт по строкам периода; задачи догружаются пакетом только для попавших в отчёт. */
  const buildCurrentReportHtml = (sourceRows: typeof rowsHydrated): string =>
    buildRegistryReportHtml(sourceRows, {
      periodFrom: dateFrom,
      periodTo: dateTo
    })

  const PRINT_RESTART_HINT =
    'Модуль печати обновился — полностью перезапустите приложение (закрыть и открыть заново).'

  /** «PDF»: сохранение отчёта через диалог, файл открывается после сохранения. */
  const exportRegistryPdf = async (): Promise<void> => {
    if (printBusy) return
    setPrintBusy(true)
    setPrintError('')
    try {
      if (typeof window.api.printToPdf !== 'function') {
        setPrintError(PRINT_RESTART_HINT)
        return
      }
      const reportRows = await hydrateReportRows()
      const result = await window.api.printToPdf({
        html: buildCurrentReportHtml(reportRows),
        landscape: true,
        openAfter: true
      })
      if (!result.ok && !result.canceled) {
        setPrintError(result.error || 'Не удалось сохранить PDF')
      }
    } catch (err) {
      setPrintError(err instanceof Error ? err.message : 'Не удалось сохранить PDF')
    } finally {
      setPrintBusy(false)
    }
  }

  /**
   * «Печать»: сразу системный диалог печати готового отчёта
   * (выполненные / в работе / просроченные) из уже загруженных строк.
   */
  const printRegistry = async (): Promise<void> => {
    if (printBusy) return
    setPrintBusy(true)
    setPrintError('')
    try {
      if (typeof window.api.printDialog !== 'function') {
        setPrintError(PRINT_RESTART_HINT)
        return
      }
      const reportRows = await hydrateReportRows()
      const result = await window.api.printDialog({
        html: buildCurrentReportHtml(reportRows),
        landscape: true
      })
      if (!result.ok && !result.canceled) {
        setPrintError(result.error || 'Не удалось выполнить печать')
      }
    } catch (err) {
      setPrintError(err instanceof Error ? err.message : 'Не удалось выполнить печать')
    } finally {
      setPrintBusy(false)
    }
  }

  const selectedRow = useMemo(
    () =>
      filteredRows.find((row) => row.id === selectedId) ??
      rowsHydrated.find((row) => row.id === selectedId) ??
      null,
    [filteredRows, rowsHydrated, selectedId]
  )

  useEffect(() => {
    const refKey = selectedRow?.refKey?.trim()
    if (!selectedRow || !refKey) {
      setDetailLinesLoading(false)
      return
    }
    if (selectedRow.lines.length) {
      setDetailLinesLoading(false)
      return
    }
    const cached = readCachedLines(refKey) ?? lineOverlay[refKey]
    if (cached?.length) {
      setLineOverlay((current) =>
        current[refKey]?.length ? current : { ...current, [refKey]: cached }
      )
      setDetailLinesLoading(false)
      return
    }
    let alive = true
    setDetailLinesLoading(true)
    void fetchAssignmentLines(refKey).then((lines) => {
      if (!alive) return
      setLineOverlay((current) => ({ ...current, [refKey]: lines }))
      setDetailLinesLoading(false)
    })
    return () => {
      alive = false
    }
  }, [selectedRow?.refKey, selectedRow?.lines.length])

  if (!allowed) {
    return (
      <div className="wp-card extensions-access-denied">
        <h2>Реестр поручений</h2>
        <p>Раздел доступен промпт-инженерам и помощнику Председателя совета директоров.</p>
      </div>
    )
  }

  return (
    <>
    <DocflowCreateDialog
      user={user}
      request={formRequest}
      schemas={createSchemas}
      onClose={closeForm}
      onRequest={openForm}
      onSaved={(message) => {
        setCreateNotice(message)
        setSavedWhileOpen(true)
      }}
    />
    <StandardTabChrome
      tabId="assignments_registry"
      userId={user.id || ''}
      defaults={DEFAULT_ASSIGNMENTS_REGISTRY_LAYOUT}
      hideGlobalPeriod
      labels={{ main: 'Таблица', side: 'Карточка поручения' }}
      lead={
        <div className="registry-org-switch" role="tablist" aria-label="Организация реестра">
          {REGISTRY_ORG_OPTIONS.map((option) => {
            const count = orgCounts[option.id]
            const active = org === option.id
            return (
              <button
                key={option.id}
                type="button"
                role="tab"
                aria-selected={active}
                className={`registry-org-switch-btn${active ? ' is-active' : ''}`}
                title={option.title}
                onClick={() => {
                  changeOrg(option.id)
                  setSelectedId(null)
                }}
              >
                <span>{option.label}</span>
                <span className="registry-org-switch-count">{count == null ? '…' : count}</span>
              </button>
            )
          })}
          {org !== 'npo' && book.fileName ? (
            <span className="registry-org-switch-file" title={book.fileName}>
              {book.fileName}
            </span>
          ) : null}
        </div>
      }
      chromeTiles={summaryTilesAsChrome(tiles, activeTileId, onTileSelect)}
      filterToolbarExtra={
        <div className="registry-filter-toolbar-actions">
          <button
            type="button"
            className="registry-filter-icon-btn"
            title="Сохранить отчёт в PDF"
            disabled={printBusy}
            onClick={() => void exportRegistryPdf()}
          >
            <FileDown size={16} aria-hidden />
            <span className="sr-only">PDF</span>
          </button>
          <button
            type="button"
            className="registry-filter-icon-btn registry-filter-icon-btn--primary"
            title="Печать готового отчёта"
            disabled={printBusy}
            onClick={() => void printRegistry()}
          >
            <Printer size={16} aria-hidden />
            <span className="sr-only">Печать</span>
          </button>
        </div>
      }
      widgets={{
        filters: (
          <div className="registry-filter-panel">
          <div
            className="registry-filter-strip registry-filter-one-row"
            role="toolbar"
            aria-label="Фильтры реестра поручений"
          >
            <div className="registry-date-filters">
              <KpiDayPicker
                prefixLabel="С"
                value={dateFrom}
                onChange={changeDateFrom}
                ariaLabel="Дата начала периода"
              />
              <KpiDayPicker
                prefixLabel="По"
                value={dateTo}
                onChange={changeDateTo}
                ariaLabel="Дата окончания периода"
              />
              <button type="button" className="today-link-btn" onClick={() => refreshRegistry()}>
                Обновить
              </button>
              <button
                type="button"
                className={`today-filter-layout-btn registry-report-filter-btn${tileFilter === 'report' ? ' is-active' : ''}`}
                aria-pressed={tileFilter === 'report'}
                title="Таблица для отчёта: просроченные, закрытые за неделю и срок в 3 рабочих дня, с мероприятиями"
                onClick={() => changeTileFilter(tileFilter === 'report' ? 'all' : 'report')}
              >
                Отчёт
              </button>
              <button
                type="button"
                className="today-filter-layout-btn registry-create-open-btn"
                title="Создать поручение"
                onClick={() => openForm({ mode: 'create', kind: 'assignment' })}
              >
                <Plus size={14} aria-hidden /> Создать
              </button>
              <button
                type="button"
                className="today-filter-layout-btn"
                title="Результат последней проверки поручений к закрытию"
                onClick={() => setClosureDialogOpen(true)}
              >
                <Sparkles size={14} aria-hidden />{' '}
                {aiBusy ? 'Идёт проверка…' : 'Проверка к закрытию'}
                {!aiBusy && closureResult ? ` · ${formatClosureAt(closureResult.at)}` : ''}
              </button>
              {closureDialogOpen ? (
                <ClosureCheckDialog
                  result={closureResult}
                  running={aiBusy}
                  status={aiRun?.state?.status ?? ''}
                  checkedCount={checkedIds.size}
                  autoClose={autoClose}
                  topicOf={(number) => topicByNumber.get(number) ?? ''}
                  onPick={(number) => {
                    const row = rowsHydrated.find((item) => item.number === number)
                    if (row) pickRow(row)
                    setClosureDialogOpen(false)
                  }}
                  onStart={() => void startClosureCheck()}
                  onOpenFeed={() => {
                    setClosureDialogOpen(false)
                    openClosureFeed()
                  }}
                  onClose={() => setClosureDialogOpen(false)}
                />
              ) : null}
            </div>
            <span className="registry-filter-strip-spacer" aria-hidden />
            <button type="button" className="spec-filter-reset" onClick={resetRegistryFilters}>
              Сбросить
            </button>
          </div>
          </div>
        ),
        main: (
          <div className="registry-board registry-widget-fill">
          <div className="wp-card registry-table-card registry-widget-fill">
            {(org === 'npo' ? error : book.error) ? (
              <p className="registry-table-error">{org === 'npo' ? error : book.error}</p>
            ) : null}
            {printError ? <p className="registry-table-error">{printError}</p> : null}
            {aiError ? <p className="registry-table-error">{aiError}</p> : null}
            {closureNotice ? (
              <p className="registry-table-hint">
                {closureNotice}{' '}
                <button type="button" className="closure-link" onClick={openClosureFeed}>
                  Ход работы
                </button>
              </p>
            ) : null}
            {formError ? <p className="registry-table-error">{formError}</p> : null}
            {createNotice ? <p className="registry-table-hint registry-table-success">{createNotice}</p> : null}
            {org === 'npo' && refreshing && rows.length && !loadingMore ? (
              <p className="registry-table-hint">Обновление данных…</p>
            ) : null}
            {org === 'npo' && loadingMore && rows.length ? (
              <p className="registry-table-hint registry-table-hint--progress">
                Загружено {rows.length}… подгружаем следующие поручения
              </p>
            ) : null}
            {tileFilter === 'report' ? (
              <AssignmentsRegistryReportTable
                rows={filteredRows}
                linesLoading={reportLinesLoading}
                selectedId={selectedId}
                onSelectRow={(row) => pickRow(row)}
                onOpenForm={openAssignmentForm}
              />
            ) : (
              <AssignmentsRegistryTable
                rows={filteredRows}
                loading={
                  org === 'npo'
                    ? (!firstRowReady && !error) || (loading && !rows.length)
                    : book.loading && !sourceRows.length
                }
                loadingText={
                  org === 'npo' ? 'Загружаем реестр из 1С… (до 1 мин)' : 'Загружаем реестр из файла…'
                }
                selectedId={selectedId}
                stateKey={tableStateKey}
                checkedIds={checkedIds}
                onToggleChecked={(row, checked) =>
                  setCheckedIds((current) => {
                    const next = new Set(current)
                    if (checked) next.add(row.id)
                    else next.delete(row.id)
                    return next
                  })
                }
                onSelectRow={(row) => pickRow(row)}
                onOpenForm={openAssignmentForm}
                columnFilters={tableColumnFilters}
                emptyText={
                  pageQuery.trim() || Object.values(columnFilters).some(Boolean)
                    ? 'Нет поручений по фильтрам и поиску'
                    : tileFilter !== 'all'
                      ? 'Нет поручений по выбранной плитке'
                      : 'Нет поручений за период'
                }
              />
            )}
          </div>
          {selectedRow ? (
            <div className="wp-card registry-side-card registry-widget-fill">
              <AssignmentsRegistryDetailPanel
                user={user}
                row={selectedRow}
                linesLoading={detailLinesLoading}
                onClose={() => pickRow(null)}
                onOpenForm={() => openAssignmentForm(selectedRow)}
                check={closureByNumber.get(selectedRow.number)}
              />
            </div>
          ) : null}
          </div>
        )
      }}
    />
    </>
  )
}
