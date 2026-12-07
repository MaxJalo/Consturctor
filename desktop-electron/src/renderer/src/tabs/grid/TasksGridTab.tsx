import { Fragment, useEffect, useMemo, useState } from 'react'
import { Archive, ChevronDown, ChevronRight, X } from 'lucide-react'
import { OneCReconnectDialog, OneCReconnectInline } from '../../workplace/OneCReconnectDialog'
import type { UserProfile } from '../../api/types'
import { StandardTabChrome, summaryTilesAsChrome } from './TabChromeGrid'
import { DEFAULT_WIDE_MAIN_LAYOUT } from './useTabChromeLayout'
import { SpecPill } from '../../workplace/specV04Components'
import { TaskSourceActionsPanel } from '../../workplace/TaskSourceActionsPanel'
import { taskActionContextFromTaskRow } from '../../workplace/taskSourceKind'
import { runDocflowAction } from '../../workplace/taskSourceActions'
import { formatSurnameInitials, isDocflowToMe } from '../../workplace/tileFilters'
import { useGridDataRefreshContext } from '../../workplace/GridDataRefreshContext'
import { sessionOneCEmptyText, userFacingOneCError } from '../../workplace/onecSessionHints'
import { isTechnicalTurboMessage } from '../../workplace/turboSession'
import { buildTaskTiles, useSpecV04Sources } from '../../workplace/useSpecV04Data'
import {
  applyTaskTileClick,
  buildTaskCatalog,
  compareTasksByUrgency,
  TODAY_ONEC_TASK_FILTER,
  filterTaskRows,
  isDeadTaskSource,
  isOverdueTask,
  parseTaskDueDate,
  taskTileActiveIds,
  type TaskSourceFilter,
  type TaskTileFilter
} from '../../workplace/tileFilters'
import {
  CREATE_TASK_CHANNEL_LABEL,
  ORCH_CREATE_TASK,
  type CreateTaskChannel
} from '../../workplace/workplaceNav'
import { GridFilterBar, toFilterOptions, uniqueFilterValues } from './gridFilters'
import { useWorkplacePeriod } from '../../workplace/workplacePeriod'
import { deadlineInWorkplacePeriod } from '../../workplace/workplacePeriodFilter'
import { isNewOneCTask } from '../../workplace/onecTaskSnapshot'
import { NewOneCTaskMark } from '../../workplace/specV04Components'
import {
  DOCFLOW_GROUP_ORDER,
  DOCFLOW_KIND_LABEL,
  DOCFLOW_KIND_TONE,
  docflowGroupKey,
  docflowGroupLabel,
  docflowPrimaryAction,
  docflowTaskKind,
  type DocflowGroupKey,
  type DocflowTaskKind
} from '../../workplace/docflowTaskKind'
import { isPlatformTaskMine, needsPlatformReview } from '../../workplace/platformTasks'
import { acceptPlatformTask, completePlatformTask, PlatformTaskDetail } from './PlatformTaskDetail'
import { ClosedOneCTasksModal } from './ClosedOneCTasksModal'
import { TaskStatementText, taskTableStatementLine } from './taskStatementView'
import { TaskDocumentPane } from './TaskDocumentPane'
import { DocflowAttachments } from './DocflowAttachments'
import { attachedFilesEntity } from '../../workplace/docflowAttachments'
import { TaskDocflowRoute, TaskStagePanel, taskRouteTarget, taskRowStageTarget } from '../../pages/TaskStagePanel'
import { onecRowImportance } from '../../workplace/onecTaskImportance'
import { usePageSearch } from '../../layout/pageSearchContext'
import { useRegisterGlobalSearch, type GlobalSearchEntry } from '../../layout/globalSearch'

type FocusableTask = {
  id: string
  title: string
  process: string
  refKey?: string
  taskUid?: string
  taskName?: string
  documentTitle?: string
  statement?: string
  targetId?: string
  step?: string
  taskNumber?: string
  status?: string
  docflowKind?: string
}

function sameTaskKey(left: string, right: string): boolean {
  const a = left.trim().toLowerCase()
  const b = right.trim().toLowerCase()
  if (!a || !b) return false
  if (a === b) return true
  const ak = a.replace(/[{}-]/g, '')
  const bk = b.replace(/[{}-]/g, '')
  return ak.length >= 8 && ak === bk
}

function folded(value: string): string {
  return value.toLowerCase().replace(/ё/g, 'е')
}

function textHits(row: FocusableTask, text: string): boolean {
  const needle = folded(text.trim())
  if (needle.length < 4) return false
  const hay = folded(
    `${taskTableStatementLine(row)} ${row.title} ${row.process} ${row.taskName || ''} ${row.taskNumber || ''}`
  )
  return hay.includes(needle)
}

/** Строка вкладки «Задачи», соответствующая карточке из чата или переходу со «Сегодня». */
function resolveFocusedTaskRow(
  rows: FocusableTask[],
  focus: { id: string; refKey: string; text: string; number: string }
): FocusableTask | undefined {
  const id = focus.id.trim()
  if (id) {
    const byId = rows.find(
      (row) =>
        sameTaskKey(row.id, id) || sameTaskKey(row.refKey || '', id) || sameTaskKey(row.taskUid || '', id)
    )
    if (byId) return byId
  }
  const ref = focus.refKey.trim()
  const pool = ref ? rows.filter((row) => sameTaskKey(row.targetId || '', ref)) : rows
  const execute = pool.filter(
    (row) => row.docflowKind === 'execute' || /исполн/i.test(`${row.step || ''} ${row.taskName || ''}`)
  )
  const ranked = execute.length ? execute : pool
  const text = focus.text.trim()
  const number = focus.number.trim()
  if (text) {
    const byText = ranked.filter((row) => textHits(row, text))
    if (byText.length === 1) return byText[0]
  }
  if (number) {
    const byNumber = ranked.filter((row) => textHits(row, number))
    if (byNumber.length === 1) return byNumber[0]
  }
  const openOnes = ranked.filter((row) => !/выполн|закры|заверш/i.test(row.status || ''))
  if (ref && openOnes.length === 1) return openOnes[0]
  if (ref && ranked.length === 1) return ranked[0]
  return undefined
}

export function TasksGridTab({
  user,
  navTaskFilter,
  navFocusTaskId,
  navFocusTaskRef,
  navFocusTaskText,
  navFocusTaskNumber
}: {
  user: UserProfile
  navTaskFilter?: TaskTileFilter | null
  /** Строка, с которой пришли со «Сегодня» или из чата. Пусто — как раньше, первая в списке. */
  navFocusTaskId?: string | null
  navFocusTaskRef?: string | null
  navFocusTaskText?: string | null
  navFocusTaskNumber?: string | null
}): React.JSX.Element {
  const data = useSpecV04Sources(user)
  const { softRefresh } = useGridDataRefreshContext()
  const [executedIds, setExecutedIds] = useState<Set<string>>(() => new Set())
  const { from: periodFrom, to: periodTo } = useWorkplacePeriod()
  const [tileFilter, setTileFilter] = useState(navTaskFilter ?? TODAY_ONEC_TASK_FILTER)
  const { query, setQuery } = usePageSearch()
  const [barSource, setBarSource] = useState('')
  const [barStatus, setBarStatus] = useState('')
  const [barProject, setBarProject] = useState('')
  const [barSort, setBarSort] = useState('urgent')
  const [barOverdue, setBarOverdue] = useState(false)
  useEffect(() => {
    if (navTaskFilter) setTileFilter(navTaskFilter)
  }, [navTaskFilter])
  const catalog = useMemo(
    () => buildTaskCatalog(data.erpTasks, data.turboTasks, data.processRows, data.platformTasks),
    [data.erpTasks, data.turboTasks, data.processRows, data.platformTasks]
  )
  const focusRow = useMemo(
    () =>
      resolveFocusedTaskRow(catalog.rows, {
        id: navFocusTaskId || '',
        refKey: navFocusTaskRef || '',
        text: navFocusTaskText || '',
        number: navFocusTaskNumber || ''
      }),
    [catalog.rows, navFocusTaskId, navFocusTaskRef, navFocusTaskText, navFocusTaskNumber]
  )
  const focusRowId = focusRow?.id || ''
  const effectiveTile = useMemo<TaskTileFilter>(
    () => ({
      source: (barSource as TaskSourceFilter) || tileFilter.source,
      overdueOnly: barOverdue || tileFilter.overdueOnly
    }),
    [barSource, tileFilter.source, barOverdue, tileFilter.overdueOnly]
  )
  const taskRows = useMemo(() => {
    const q = query.trim().toLowerCase()
    const filtered = filterTaskRows(catalog.rows, effectiveTile, catalog.erpIds, catalog.turboIds).filter(
      (row) => {
        if (executedIds.has(row.id)) return false
        if (!deadlineInWorkplacePeriod(row.deadline, periodFrom, periodTo)) return false
        if (barStatus && row.status !== barStatus) return false
        if (barProject && row.project !== barProject) return false
        if (
          q &&
          !`${taskTableStatementLine(row)} ${row.title} ${row.documentTitle || ''} ${row.source} ${row.process} ${row.project} ${row.author || ''} ${row.performer || ''} ${row.executorName || ''}`
            .toLowerCase()
            .includes(q)
        ) {
          return false
        }
        if (barOverdue && !isOverdueTask(row)) return false
        return true
      }
    )
    if (focusRow && !executedIds.has(focusRow.id) && !filtered.some((row) => row.id === focusRow.id)) {
      const focused = catalog.rows.find((row) => row.id === focusRow.id)
      if (focused) filtered.unshift(focused)
    }
    if (barSort === 'name') {
      return [...filtered].sort((left, right) =>
        taskTableStatementLine(left).localeCompare(taskTableStatementLine(right), 'ru')
      )
    }
    if (barSort === 'due') {
      return [...filtered].sort((left, right) => {
        const leftDue = parseTaskDueDate(left.deadline)?.getTime() ?? Number.POSITIVE_INFINITY
        const rightDue = parseTaskDueDate(right.deadline)?.getTime() ?? Number.POSITIVE_INFINITY
        return leftDue - rightDue
      })
    }
    return [...filtered].sort(compareTasksByUrgency)
  }, [catalog, effectiveTile, query, barStatus, barProject, barSort, barOverdue, periodFrom, periodTo, executedIds, focusRow])
  const onTileSelect = (id: string): void => {
    setTileFilter((current) => applyTaskTileClick(current, id, isDeadTaskSource(data, id)))
  }
  const soapBanner = userFacingOneCError(data.erpError)
  const turboBanner = isTechnicalTurboMessage(data.turboError)
    ? ''
    : userFacingOneCError(data.turboError)
  const showOneCReconnect = !data.erpLoading && data.oneCAuthFailure
  const emptyTableText =
    (data.erpLoading || data.turboLoading) && !taskRows.length
      ? data.erpLoading && data.erpFio
        ? `Загружаем задачи 1С для ${data.erpFio}…`
        : data.turboLoading
          ? 'Загружаем проектные задачи…'
          : 'Загружаем задачи…'
      : showOneCReconnect && !taskRows.length
        ? 'Нужно подключить 1С.'
        : catalog.rows.length && !taskRows.length
          ? 'Нет задач по выбранной плитке.'
        : soapBanner || turboBanner
          ? 'Нет открытых задач в таблице.'
          : sessionOneCEmptyText(data.erpFio)
  const reconnectHint = showOneCReconnect
    ? soapBanner || 'Не удалось загрузить задачи 1С.'
    : ''
  const [closedOpen, setClosedOpen] = useState(false)
  const [onecDialogOpen, setOnecDialogOpen] = useState(false)
  useEffect(() => {
    if (data.comPasswordInSession) {
      setOnecDialogOpen(false)
      return
    }
    if (data.erpLoading || !showOneCReconnect) return
    setOnecDialogOpen(true)
  }, [data.erpLoading, showOneCReconnect, data.comPasswordInSession])
  const navToken = [navFocusTaskId, navFocusTaskRef, navFocusTaskText, navFocusTaskNumber]
    .map((value) => (value || '').trim())
    .join('|')
  const [seenNavToken, setSeenNavToken] = useState(navToken)
  const [selectedId, setSelectedId] = useState('')
  const [panelClosed, setPanelClosed] = useState(false)
  if (navToken !== seenNavToken) {
    setSeenNavToken(navToken)
    setSelectedId('')
    setPanelClosed(false)
  }
  const liveFocusId = focusRowId && !executedIds.has(focusRowId) ? focusRowId : ''
  const [closingId, setClosingId] = useState('')
  const [closeNote, setCloseNote] = useState('')
  const partyColumn =
    effectiveTile.source === 'onec'
      ? 'От кого'
      : effectiveTile.source === 'onec-from-me'
        ? 'Кому'
        : effectiveTile.source === 'platform'
          ? 'От кого / кому'
          : 'Процесс'
  const platformAction = (row: (typeof taskRows)[number]): 'done' | 'accept' | null => {
    const task = row.platform
    if (!task) return null
    if (needsPlatformReview(task)) return 'accept'
    if (isPlatformTaskMine(task) && task.status === 'open') return 'done'
    return null
  }
  const runPlatformAction = (row: (typeof taskRows)[number]): void => {
    const action = platformAction(row)
    if (!row.platform || !action || closingId) return
    setClosingId(row.id)
    setCloseNote('')
    const call = action === 'accept' ? acceptPlatformTask(row.platform) : completePlatformTask(row.platform)
    void call
      .then((message) => {
        setCloseNote(message)
        softRefresh()
      })
      .catch((err: unknown) => setCloseNote(err instanceof Error ? err.message : 'Не удалось отметить задачу'))
      .finally(() => setClosingId(''))
  }
  const partyOf = (row: (typeof taskRows)[number]): string => {
    if (effectiveTile.source === 'onec') return row.author || '—'
    if (effectiveTile.source === 'onec-from-me') return row.performer || row.executor || '—'
    return row.process
  }
  const kindOf = (row: (typeof taskRows)[number]): DocflowTaskKind | null =>
    row.sourceKind === 'docflow' ? docflowTaskKind(row.step, row.taskName, row.docflowKind, row.title) : null
  const rowAction = (row: (typeof taskRows)[number]) => {
    const kind = kindOf(row)
    if (!kind || kind === 'postpone' || !isDocflowToMe(row) || /выполн|закры|заверш/i.test(row.status)) return null
    return docflowPrimaryAction(kind)
  }
  const hideExecuted = (id: string): void => {
    setExecutedIds((current) => new Set(current).add(id))
    setSelectedId('')
  }
  const runRowAction = (row: (typeof taskRows)[number]): void => {
    const action = rowAction(row)
    if (!action || closingId) return
    setClosingId(row.id)
    setCloseNote('')
    void runDocflowAction(user, taskActionContextFromTaskRow(row), action.id)
      .then((result) => {
        setCloseNote(result.message)
        if (result.ok) hideExecuted(row.id)
      })
      .catch((err: unknown) => {
        setCloseNote(err instanceof Error ? err.message : 'Документооборот не принял действие')
      })
      .finally(() => setClosingId(''))
  }
  const groups = DOCFLOW_GROUP_ORDER.map((key) => ({
    key,
    rows: taskRows.filter((row) => docflowGroupKey(kindOf(row)) === key)
  })).filter((group) => group.rows.length)
  const acquaintRows = groups.find((group) => group.key === 'acquaint')?.rows ?? []
  const acquaintTargets = acquaintRows.filter((row) => rowAction(row)?.id === 'acquaint')
  // Ознакомление свёрнуто: его много и оно не требует работы, остальные разделы открыты.
  const [collapsedGroups, setCollapsedGroups] = useState<Set<DocflowGroupKey>>(() => new Set(['acquaint']))
  useEffect(() => {
    if (!liveFocusId) return
    const row = catalog.rows.find((item) => item.id === liveFocusId)
    if (!row) return
    const key = docflowGroupKey(
      row.sourceKind === 'docflow' ? docflowTaskKind(row.step, row.taskName, row.docflowKind, row.title) : null
    )
    setCollapsedGroups((current) => {
      if (!current.has(key)) return current
      const next = new Set(current)
      next.delete(key)
      return next
    })
    let attemptTimer = 0
    let highlightTimer = 0
    let attempts = 0
    const tick = (): void => {
      const node = document.querySelector<HTMLElement>(`[data-search-id="${CSS.escape(liveFocusId)}"]`)
      if (!node && attempts < 8) {
        attempts += 1
        attemptTimer = window.setTimeout(tick, 50)
        return
      }
      if (!node) return
      node.scrollIntoView({ block: 'center' })
      node.classList.add('global-search-highlight')
      highlightTimer = window.setTimeout(() => node.classList.remove('global-search-highlight'), 1600)
    }
    attemptTimer = window.setTimeout(tick, 30)
    return () => {
      window.clearTimeout(attemptTimer)
      window.clearTimeout(highlightTimer)
      document
        .querySelector<HTMLElement>(`[data-search-id="${CSS.escape(liveFocusId)}"]`)
        ?.classList.remove('global-search-highlight')
    }
  }, [liveFocusId, catalog.rows])
  const toggleGroup = (key: DocflowGroupKey): void => {
    setCollapsedGroups((current) => {
      const next = new Set(current)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }
  const [bulkProgress, setBulkProgress] = useState('')
  const acquaintAll = async (): Promise<void> => {
    const targets = [...acquaintTargets]
    if (!targets.length || bulkProgress || closingId) return
    if (!window.confirm(`Отметить в 1С:Документооборот ознакомление по ${targets.length} задачам?`)) return
    setCloseNote('')
    let done = 0
    const failed: string[] = []
    for (const [index, row] of targets.entries()) {
      setBulkProgress(`${index + 1} из ${targets.length}`)
      try {
        const result = await runDocflowAction(user, taskActionContextFromTaskRow(row), 'acquaint')
        if (result.ok) {
          done += 1
          setExecutedIds((current) => new Set(current).add(row.id))
        } else {
          failed.push(`«${row.title}»: ${result.message}`)
        }
      } catch (err) {
        failed.push(`«${row.title}»: ${err instanceof Error ? err.message : 'ошибка'}`)
      }
    }
    setBulkProgress('')
    setCloseNote(
      failed.length
        ? `Ознакомление отмечено: ${done} из ${targets.length}. Не прошло — ${failed.join('; ')}`
        : `Ознакомление отмечено по всем задачам: ${done}.`
    )
    if (done) setSelectedId('')
  }
  const [createChannel, setCreateChannel] = useState<CreateTaskChannel | null>(null)
  const [cardTab, setCardTab] = useState<'task' | 'route' | 'files'>('task')
  const visibleRows = groups.flatMap((group) => (collapsedGroups.has(group.key) ? [] : group.rows))
  // groups пересобирается на каждом рендере; по ключу из id поиск не перерегистрируется зря.
  const visibleKey = visibleRows.map((row) => row.id).join('\n')
  const globalSearchEntries = useMemo<GlobalSearchEntry[]>(() => {
    const ids = new Set(visibleKey.split('\n'))
    return taskRows
      .filter((row) => ids.has(row.id))
      .map((row) => ({
        id: `tasks:${row.id}`,
        source: 'grid:tasks',
        pageKey: 'tasks',
        kind: 'entity',
        targetId: row.id,
        title: row.title,
        subtitle: [row.source, row.status, row.project].filter(Boolean).join(' · '),
        keywords: [row.process, row.author, row.performer, row.executor, row.deadline]
      }))
  }, [visibleKey, taskRows])
  useRegisterGlobalSearch('grid:tasks', globalSearchEntries)
  const effectiveId = selectedId || (panelClosed ? '' : liveFocusId)
  const selected = effectiveId ? taskRows.find((item) => item.id === effectiveId) : undefined
  const stageTarget = selected ? taskRowStageTarget(selected) : null
  const routeTarget = selected && !stageTarget ? taskRouteTarget(selected) : null
  const hasRoute = Boolean(stageTarget || routeTarget)
  const filesEntity = attachedFilesEntity(selected?.documentTitle || selected?.taskName || selected?.title || '')
  const filesOwner = selected?.targetId || ''
  const hasFiles = Boolean(filesEntity && filesOwner)
  useEffect(() => {
    setCardTab('task')
  }, [selected?.id])
  const closePanel = (): void => {
    setSelectedId('')
    setPanelClosed(true)
    setCreateChannel(null)
  }
  const toggleTask = (id: string): void => {
    if (effectiveId === id) {
      closePanel()
      return
    }
    setSelectedId(id)
    setPanelClosed(false)
  }
  const renderRow = (row: (typeof taskRows)[number]): React.JSX.Element => {
    const isNew = catalog.erpIds.has(row.id) && isNewOneCTask(data.newOneCTaskKeys, row)
    const kind = kindOf(row)
    const action = rowAction(row)
    const importance = onecRowImportance(row)
    return (
      <tr
        key={row.id}
        data-search-id={row.id}
        className={[
          effectiveId === row.id ? 'selected' : '',
          effectiveId === row.id && row.id === liveFocusId ? 'task-nav-focus' : '',
          isNew ? 'is-new-onec' : '',
          row.platform ? 'ptask-row' : '',
          row.platform?.status === 'open' ? `prio-${row.platform.priority}` : '',
          row.platform?.awaitingReview ? 'ptask-review' : '',
          importance ? `onec-row prio-${importance}` : ''
        ]
          .filter(Boolean)
          .join(' ')}
        onClick={() => toggleTask(row.id)}
      >
        <td>
          <strong>
            <TaskStatementText
              title={row.title}
              documentTitle={row.documentTitle}
              statement={row.statement}
              taskName={row.taskName}
            />
          </strong>
          {kind === 'check' && row.executorName ? (
            <span className="spec-row-executor">{row.executorName}</span>
          ) : null}
          {isNew ? <NewOneCTaskMark /> : null}
          {row.role === 'delegate' ? (
            <span className="spec-row-delegate">за {formatSurnameInitials(row.performer || row.executor)}</span>
          ) : null}
        </td>
        <td>
          {kind ? (
            <SpecPill tone={DOCFLOW_KIND_TONE[kind]}>{DOCFLOW_KIND_LABEL[kind]}</SpecPill>
          ) : row.platform ? (
            <SpecPill tone={row.priorityTone}>{row.priority}</SpecPill>
          ) : (
            '—'
          )}
        </td>
        <td>{partyOf(row)}</td>
        <td className={row.urgent ? 'spec-deadline-urgent' : undefined}>{row.deadline}</td>
        <td>
          <SpecPill tone={row.statusTone}>{row.status}</SpecPill>
        </td>
        <td>
          {action ? (
            <button
              type="button"
              className="spec-row-action"
              title={`${action.label} в 1С:Документооборот`}
              disabled={Boolean(closingId) || Boolean(bulkProgress)}
              onClick={(event) => {
                event.stopPropagation()
                runRowAction(row)
              }}
            >
              {closingId === row.id ? 'Отправляем…' : action.shortLabel}
            </button>
          ) : platformAction(row) ? (
            <button
              type="button"
              className="spec-row-action"
              title={
                platformAction(row) === 'accept'
                  ? 'Принять исполнение задачи платформы'
                  : 'Отметить задачу исполненной'
              }
              disabled={Boolean(closingId)}
              onClick={(event) => {
                event.stopPropagation()
                runPlatformAction(row)
              }}
            >
              {closingId === row.id
                ? 'Отправляем…'
                : platformAction(row) === 'accept'
                  ? 'Принять'
                  : 'Исполнено'}
            </button>
          ) : null}
        </td>
      </tr>
    )
  }

  useEffect(() => {
    if (!selected && !createChannel) return
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') closePanel()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selected, createChannel])

  useEffect(() => {
    const onCreate = (event: Event): void => {
      const channel = (event as CustomEvent<{ channel?: CreateTaskChannel }>).detail?.channel
      if (channel === 'platform') {
        setCreateChannel(channel)
      }
    }
    window.addEventListener(ORCH_CREATE_TASK, onCreate)
    return () => window.removeEventListener(ORCH_CREATE_TASK, onCreate)
  }, [])

  return (
    <>
      <StandardTabChrome
        tabId="tasks"
        userId={user.id || ''}
        defaults={DEFAULT_WIDE_MAIN_LAYOUT}
        overlay={
          createChannel || selected ? (
            <aside className="tasks-detail-drawer" aria-label="Карточка задачи">
              <button type="button" className="tasks-detail-close" aria-label="Скрыть карточку" onClick={closePanel}>
                <X size={16} aria-hidden />
              </button>
              {createChannel ? (
                <div className="spec-detail-card wp-card">
                  <h2>Создать задачу</h2>
                  <SpecPill tone="blue">{CREATE_TASK_CHANNEL_LABEL[createChannel]}</SpecPill>
                  <p className="spec-v04-muted">
                    Write-API для канала «{CREATE_TASK_CHANNEL_LABEL[createChannel]}» ещё не готов. Задача не
                    создана.
                  </p>
                  <button type="button" className="spec-btn-outline spec-btn-outline-block" onClick={closePanel}>
                    Закрыть
                  </button>
                </div>
              ) : selected?.platform ? (
                <PlatformTaskDetail
                  row={selected}
                  onChanged={(message) => {
                    setCloseNote(message)
                    softRefresh()
                  }}
                />
              ) : selected ? (
                <div className="spec-detail-card wp-card">
                  {hasRoute || hasFiles ? (
                    <div className="tasks-detail-tabs" role="tablist">
                      <button
                        type="button"
                        role="tab"
                        aria-selected={cardTab === 'task'}
                        className={`tasks-detail-tab${cardTab === 'task' ? ' is-active' : ''}`}
                        onClick={() => setCardTab('task')}
                      >
                        Задача
                      </button>
                      {hasFiles ? (
                        <button
                          type="button"
                          role="tab"
                          aria-selected={cardTab === 'files'}
                          className={`tasks-detail-tab${cardTab === 'files' ? ' is-active' : ''}`}
                          onClick={() => setCardTab('files')}
                        >
                          Файлы
                        </button>
                      ) : null}
                      {hasRoute ? (
                        <button
                          type="button"
                          role="tab"
                          aria-selected={cardTab === 'route'}
                          className={`tasks-detail-tab${cardTab === 'route' ? ' is-active' : ''}`}
                          onClick={() => setCardTab('route')}
                        >
                          Маршрут ДО
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                  {hasFiles && cardTab === 'files' ? (
                    <DocflowAttachments
                      user={user}
                      entity={filesEntity}
                      ownerId={filesOwner}
                      title="Присоединённые файлы"
                    />
                  ) : hasRoute && cardTab === 'route' ? (
                    stageTarget ? (
                      <TaskStagePanel user={user} task={stageTarget} embedded />
                    ) : routeTarget ? (
                      <TaskDocflowRoute user={user} target={routeTarget} />
                    ) : null
                  ) : (
                    <>
                      <h2>
                        <TaskStatementText
                          title={selected.title}
                          documentTitle={selected.documentTitle}
                          statement={selected.statement}
                          taskName={selected.taskName}
                        />
                      </h2>
                      <SpecPill tone={selected.statusTone}>{selected.status}</SpecPill>
                      {kindOf(selected) === 'check' ? (
                        <div className="tasks-check-report">
                          <span className="tasks-check-report-label">Комментарий исполнителя</span>
                          <p>{selected.executorComment?.trim() || 'Исполнитель не оставил комментарий'}</p>
                        </div>
                      ) : (
                        <p className="spec-v04-muted">{selected.process}</p>
                      )}
                      <TaskDocumentPane user={user} row={selected} />
                      <dl className="spec-detail-meta">
                        <div>
                          <dt>Автор</dt>
                          <dd>{selected.author || '—'}</dd>
                        </div>
                        <div>
                          <dt>Исполнитель</dt>
                          <dd>
                            {kindOf(selected) === 'check' && selected.executorName
                              ? selected.executorName
                              : selected.performer || selected.executor || '—'}
                          </dd>
                        </div>
                        <div>
                          <dt>Источник</dt>
                          <dd>{selected.source}</dd>
                        </div>
                        {selected.sourceKind === 'docflow' ? (
                          <div>
                            <dt>Шаг процесса</dt>
                            <dd>{selected.step || DOCFLOW_KIND_LABEL[kindOf(selected) ?? 'other']}</dd>
                          </div>
                        ) : null}
                        <div>
                          <dt>Кто</dt>
                          <dd>{selected.who}</dd>
                        </div>
                      </dl>
                      <TaskSourceActionsPanel
                        user={user}
                        ctx={taskActionContextFromTaskRow(selected)}
                        onCompleted={() => hideExecuted(selected.id)}
                      />
                    </>
                  )}
                </div>
              ) : null}
            </aside>
          ) : null
        }
        chromeTiles={summaryTilesAsChrome(buildTaskTiles(data), taskTileActiveIds(tileFilter), onTileSelect)}
        widgets={{
          filters: (
        <GridFilterBar
          search={{ value: query, onChange: setQuery, placeholder: 'Поиск по задачам…' }}
          selects={[
            {
              id: 'source',
              value: barSource,
              emptyLabel: 'Источник: все',
              onChange: setBarSource,
              options: [
                { value: 'onec', label: '1С' },
                { value: 'platform', label: 'Платформа' },
                { value: 'proj', label: 'TurboProject' },
                { value: 'reg', label: 'Регламент' }
              ]
            },
            {
              id: 'status',
              value: barStatus,
              emptyLabel: 'Статус: все',
              onChange: setBarStatus,
              options: toFilterOptions(uniqueFilterValues(catalog.rows.map((row) => row.status)))
            },
            {
              id: 'project',
              value: barProject,
              emptyLabel: 'Проект: все',
              onChange: setBarProject,
              options: toFilterOptions(uniqueFilterValues(catalog.rows.map((row) => row.project)))
            }
          ]}
          sort={{
            id: 'sort',
            value: barSort,
            emptyLabel: '',
            onChange: setBarSort,
            options: [
              { value: 'urgent', label: 'Сортировка: срочные сначала' },
              { value: 'due', label: 'Сортировка: по сроку' },
              { value: 'name', label: 'Сортировка: по названию' }
            ]
          }}
          toggles={[
            { id: 'overdue', label: 'Только просроченные', checked: barOverdue, onChange: setBarOverdue }
          ]}
          onReset={() => {
            setQuery('')
            setBarSource('')
            setBarStatus('')
            setBarProject('')
            setBarSort('urgent')
            setBarOverdue(false)
            setTileFilter(TODAY_ONEC_TASK_FILTER)
          }}
        />
          ),
          main: (
        <div className="spec-v04-table-wrap wp-card">
          {showOneCReconnect && taskRows.length ? (
            <OneCReconnectInline errorHint={reconnectHint} onOpen={() => setOnecDialogOpen(true)} />
          ) : null}
          {!soapBanner && !turboBanner && data.erpSecondaryHint ? (
            <p className="today-table-status today-table-banner">{data.erpSecondaryHint}</p>
          ) : null}
          {closeNote ? <p className="spec-v04-muted orch-process-close-note">{closeNote}</p> : null}
          <div className="tasks-table-toolbar">
            <button
              type="button"
              className="spec-btn-outline tasks-closed-btn"
              title="Исполненные задачи 1С за выбранный период"
              onClick={() => setClosedOpen(true)}
            >
              <Archive size={14} aria-hidden /> Закрытые задачи
            </button>
          </div>
          <table className="spec-v04-table">
            <thead>
              <tr>
                <th>Задача</th>
                <th>Тип</th>
                <th>{partyColumn}</th>
                <th>Срок</th>
                <th>Статус</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {!taskRows.length ? (
                <tr>
                  <td colSpan={6} className="spec-v04-empty">
                    {showOneCReconnect ? (
                      <OneCReconnectInline
                        errorHint={reconnectHint}
                        onOpen={() => setOnecDialogOpen(true)}
                      />
                    ) : (
                      emptyTableText
                    )}
                  </td>
                </tr>
              ) : null}
              {groups.map((group) => {
                const open = !collapsedGroups.has(group.key)
                // Скопом закрывается только ознакомление: остальное требует решения по каждой задаче.
                const bulkReady = group.key === 'acquaint' ? acquaintTargets.length : 0
                return (
                  <Fragment key={group.key}>
                    <tr className="spec-group-row" onClick={() => toggleGroup(group.key)}>
                      <td colSpan={6}>
                        <div className="spec-group-head">
                          <button type="button" className="spec-group-toggle" aria-expanded={open}>
                            {open ? <ChevronDown size={16} aria-hidden /> : <ChevronRight size={16} aria-hidden />}
                            {docflowGroupLabel(group.key)}
                            <em>{group.rows.length}</em>
                          </button>
                          {bulkReady ? (
                            <button
                              type="button"
                              className="spec-row-action"
                              disabled={Boolean(bulkProgress) || Boolean(closingId)}
                              onClick={(event) => {
                                event.stopPropagation()
                                void acquaintAll()
                              }}
                            >
                              {bulkProgress
                                ? `Ознакомление ${bulkProgress}…`
                                : `Ознакомиться со всеми (${bulkReady})`}
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                    {open ? group.rows.map(renderRow) : null}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
          )
        }}
      />
      <ClosedOneCTasksModal
        open={closedOpen}
        user={user}
        erpFio={data.erpFio}
        from={periodFrom}
        to={periodTo}
        onClose={() => setClosedOpen(false)}
      />
      <OneCReconnectDialog
        open={onecDialogOpen}
        onClose={() => setOnecDialogOpen(false)}
        user={user}
        errorHint={soapBanner}
      />
    </>
  )
}
