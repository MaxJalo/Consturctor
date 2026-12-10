import type { TaskTileFilter } from './tileFilters'
import type { AssignmentRegistryTileId } from './assignmentRegistryTypes'
import type { GlobalSearchTarget } from '../layout/globalSearch'

export const ORCH_OPEN_TAB = 'orchestrator:open-tab'
export const ORCH_CREATE_TASK = 'orchestrator:create-task'
export const ORCH_LAUNCH_AGENT = 'orchestrator:launch-agent'

/** Агент TurboTester (turbotest.agents), которого запускает «Запустить процесс». */
export const MEETING_PLANNER_AGENT = {
  id: 'd4324cdc-e330-4c66-9e60-0427cdccbb72',
  title: 'Планировщик совещаний из 1С'
} as const

export type LaunchAgentDetail = {
  agentId: string
  title: string
}

export function launchPlatformAgent(agentId: string, title: string): void {
  window.dispatchEvent(new CustomEvent<LaunchAgentDetail>(ORCH_LAUNCH_AGENT, { detail: { agentId, title } }))
}

export type CreateTaskChannel = 'onec' | 'platform'

export const CREATE_TASK_CHANNEL_LABEL: Record<CreateTaskChannel, string> = {
  onec: '1С',
  platform: 'В платформе'
}

/** Сводка KPI на вкладке задач подчинённых: вид графика и чьё подразделение оставить. */
export type SubordinateKpiNav = {
  mode: 'people' | 'groups' | 'all'
  unit: string
}

/** Optional filter applied after App switches the workplace tab. */
export type WorkplaceTabIntent = {
  taskFilter?: TaskTileFilter
  processTab?: string
  searchTarget?: GlobalSearchTarget
  /** Плитка реестра поручений: все, просроченные или подходящие ко сроку. */
  registryTile?: AssignmentRegistryTileId | 'all'
  subordinateKpi?: SubordinateKpiNav
  /** Открыть форму исходящей на вкладке писем. token отличает повторный клик. */
  composeOutgoing?: { token: number }
  /** Задача со «Сегодня» или из чата: выбрать эту строку на вкладке «Задачи», а не первую в списке. */
  focusTaskId?: string
  /** Документ поручения или протокола, если в списке задач id — это задача документооборота. */
  focusTaskRef?: string
  /** Текст мероприятия: запасной поиск, когда id задачи ещё не совпал. */
  focusTaskText?: string
  /** Номер поручения, например АСТ00-00123. */
  focusTaskNumber?: string
  /** Письмо со «Сегодня»: выбрать эту строку на вкладке «Письма». */
  focusMailId?: string
  /** Карточка СЭД, которую надо открыть во вкладке. */
  sedDocumentId?: string
  /** Раздел вкладки СЭД. */
  sedSection?: 'home' | 'tasks' | 'create'
}

export type OpenWorkplaceTabDetail = {
  key: string
  intent?: WorkplaceTabIntent
}

export function openWorkplaceTab(key: string, intent?: WorkplaceTabIntent): void {
  window.dispatchEvent(new CustomEvent(ORCH_OPEN_TAB, { detail: { key, intent } }))
}

export function requestCreateTask(channel: CreateTaskChannel): void {
  window.dispatchEvent(new CustomEvent(ORCH_CREATE_TASK, { detail: { channel } }))
}

export function isHttpUrl(value: string): boolean {
  return /^https?:\/\//i.test(value.trim())
}

export function openHttpUrl(url: string): boolean {
  const href = url.trim()
  if (!isHttpUrl(href)) return false
  window.open(href, '_blank', 'noopener,noreferrer')
  return true
}
