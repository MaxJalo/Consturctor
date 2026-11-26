import type { ReactNode } from 'react'
import type { UserProfile } from '../api/types'
import type { PageKey } from '../components/Sidebar'
import type { PassportTab } from '../pages/AgentPassportPage'
import { InDevelopmentTab } from './inDevelopment/InDevelopmentTab'
import { ExternalOrderTab } from './externalOrder/ExternalOrderTab'
import { AssignmentsRegistryGridTab } from '../tabs/grid/AssignmentsRegistryGridTab'
import { AgentLibraryGridTab } from '../tabs/grid/AgentLibraryGridTab'
import { AgentFilesGridTab } from '../tabs/grid/AgentFilesGridTab'
import { ProjectsGridTab } from '../tabs/grid/ProjectsGridTab'
import { SubordinateTasksGridTab } from '../tabs/grid/SubordinateTasksGridTab'
import type { AssignmentRegistryTileId } from '../workplace/assignmentRegistryTypes'
import type { SubordinateKpiNav } from '../workplace/workplaceNav'
import type { ExtensionPositionFilter } from './extensionAudience'
import {
  canUseAgentLibrary,
  canUseAssignmentsRegistry,
  canUseSubordinateTasks,
  isChairmanBoardAssistant,
  isPromptEngineer
} from './extensionAccess'

/** Контекст вкладки расширения (общие колбэки приложения). */
export type ExtensionTabContext = {
  user: UserProfile
  onAskOrchestrator: (message: string, appContext: string) => void
  /** Open the agent run page and send the task message to that agent. */
  onRunAgent: (workflowId: string, title: string, message: string) => void
  /** Open one finished run (feed, answer, files) without starting the agent. */
  onOpenRun: (workflowId: string, title: string, runId: string) => void
  onNavigate: (pageKey: PageKey) => void
  onOpenPassport: (workflowId: string, title: string, tab?: PassportTab) => void
  registryTile?: AssignmentRegistryTileId | 'all' | null
  subordinateKpi?: SubordinateKpiNav | null
}

/**
 * Модуль расширения — добавьте объект в EXTENSION_MODULES, pageKey в Sidebar UserPageKey
 * и иконку в navIcons (или общую Puzzle).
 */
export type ExtensionModule = {
  id: string
  pageKey: PageKey
  navLabel: string
  title: string
  description: string
  subtitle: string
  /** В каких фильтрах по должности показывать карточку в каталоге «Расширения». */
  positionGroups: ExtensionPositionFilter[]
  canAccess: (user: UserProfile) => boolean
  renderTab: (ctx: ExtensionTabContext) => ReactNode
}

export const EXTENSION_MODULES: ExtensionModule[] = [
  {
    id: 'turboproject',
    pageKey: 'projects',
    navLabel: 'Turboproject',
    title: 'Turboproject',
    subtitle: 'Портфель проектов, задачи, сроки и запуск настольного приложения',
    description:
      'Работа с портфелем TurboProject: проекты, роли, задачи, сроки, риски и открытие установленного приложения.',
    positionGroups: ['all'],
    canAccess: () => true,
    renderTab: ({ user }) => <ProjectsGridTab user={user} />
  },
  {
    id: 'assignments_registry',
    pageKey: 'assignments_registry',
    navLabel: 'Реестр поручений',
    title: 'Реестр поручений',
    subtitle: 'Журнал поручений АСТ00: контроль сроков, статусов и проверка закрытия через ИИ',
    description:
      'Журнал поручений АСТ00: плитки, фильтр по датам, таблица с сортировкой и проверка незакрытых поручений через ИИ-агента.',
    positionGroups: ['director_assistants'],
    canAccess: canUseAssignmentsRegistry,
    renderTab: ({ user, onRunAgent, onOpenRun, registryTile }) => (
      <AssignmentsRegistryGridTab
        user={user}
        onRunAgent={onRunAgent}
        onOpenRun={onOpenRun}
        navTile={registryTile}
      />
    )
  },
  {
    id: 'subordinate_tasks',
    pageKey: 'subordinate_tasks',
    navLabel: 'Задачи подчинённых',
    title: 'Поставленные задачи подчиненным в 1С',
    subtitle: 'Загрузка и сроки задач, поставленных подчинённым в общей базе 1С',
    description:
      'Ежедневный контроль загрузки и сроков подчинённых по общей базе 1С. Каскадную задачу видно по исполнителю, без дубля на рабочем столе руководителя. За период можно выгрузить сводку для KPI.',
    positionGroups: ['department_heads'],
    canAccess: canUseSubordinateTasks,
    renderTab: ({ user, subordinateKpi }) => <SubordinateTasksGridTab user={user} navKpi={subordinateKpi} />
  },
  {
    id: 'agent_library',
    pageKey: 'agent_library',
    navLabel: 'Библиотека агентов',
    title: 'Библиотека агентов',
    subtitle: 'Опубликованные ИИ-агенты всех сотрудников: добавьте к себе и откройте паспорт',
    description:
      'Сбор агентов со всех пользователей, карточки agent_card, добавление копии в ваши процессы и открытие паспорта.',
    positionGroups: ['all', 'director_assistants'],
    canAccess: canUseAgentLibrary,
    renderTab: ({ user, onOpenPassport }) => (
      <AgentLibraryGridTab user={user} onOpenPassport={onOpenPassport} />
    )
  },
  {
    id: 'agent_files',
    pageKey: 'agent_files',
    navLabel: 'Файлы агентов',
    title: 'Файлы агентов',
    subtitle: 'Документы и регламенты, которые сформировали ваши агенты и запуски с этого аккаунта',
    description:
      'Файлы, которые агент создал в запуске. Показываются только агенты этого пользователя и те запуски, которые начаты с его аккаунта.',
    positionGroups: ['all'],
    canAccess: () => true,
    renderTab: ({ user }) => <AgentFilesGridTab user={user} />
  },
  {
    id: 'in_development',
    pageKey: 'in_development',
    navLabel: 'Закупки',
    title: 'Закупки',
    subtitle: 'Закупки',
    description: 'Закупки',
    positionGroups: ['all'],
    canAccess: () => true,
    renderTab: () => <InDevelopmentTab />
  },
  {
    id: 'external_order',
    pageKey: 'external_order',
    navLabel: 'Внешний заказ',
    title: 'Внешний заказ',
    subtitle: 'Карточка, сверка, чек-листы и решение Комитета',
    description:
      'Электронное дело внешнего несерийного заказа: стадии, сверка ТКП и договора, чек-листы и протокол Комитета. Агент готовит черновики, решение остаётся за человеком.',
    positionGroups: ['all'],
    canAccess: () => true,
    renderTab: ({ user, onRunAgent }) => <ExternalOrderTab user={user} onRunAgent={onRunAgent} />
  }
]

export const EXTENSION_MODULE_BY_ID: Record<string, ExtensionModule> = Object.fromEntries(
  EXTENSION_MODULES.map((item) => [item.id, item])
)

export const EXTENSION_MODULE_BY_PAGE: Record<string, ExtensionModule> = Object.fromEntries(
  EXTENSION_MODULES.map((item) => [item.pageKey, item])
)

export function registeredExtensionIds(): string[] {
  return EXTENSION_MODULES.map((item) => item.id)
}

export function extensionModuleForPage(pageKey: string): ExtensionModule | undefined {
  return EXTENSION_MODULE_BY_PAGE[pageKey]
}

export function listAccessibleExtensions(user: UserProfile): ExtensionModule[] {
  return EXTENSION_MODULES.filter((item) => item.canAccess(user))
}

export { isPromptEngineer, isChairmanBoardAssistant }
