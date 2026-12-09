import type { ReactNode } from 'react'
import { PAGE_LABELS } from '../components/Sidebar'
import {
  SpecProcessMapButton,
  SpecQuickLaunchButton,
  SpecTodayQuickLaunchButton
} from '../workplace/specV04Components'
import { CreateTaskHeaderButton } from './CreateTaskHeaderButton'
import { DocflowRefreshButton } from './DocflowRefreshButton'
import { SedRefreshButton } from '../tabs/grid/SedFrame'
import { TasksRefreshButton } from './TasksRefreshButton'
import { KpiExportReportButton } from './KpiExportReportButton'

export type WorkplaceTabKey =
  | 'today'
  | 'changes'
  | 'processes'
  | 'tasks'
  | 'projects'
  | 'mail'
  | 'docflow'
  | 'sed'
  | 'meetings'
  | 'decisions'
  | 'kpi'
  | 'salary'
  | 'history'
  | 'knowledge'
  | 'onec_chatbot'
  | 'extensions'
  | 'assignments_registry'
  | 'subordinate_tasks'
  | 'agent_library'
  | 'agent_files'
  | 'in_development'
  | 'external_order'
  | 'task_create'
  | 'platform_task_create'

export interface TabRegistryEntry {
  title: string
  subtitle: string
  headerActions?: ReactNode
  /** Логотип в шапке вкладки вместо стандартной иконки навигации */
  titleLogoSrc?: string
}

export const TAB_REGISTRY: Record<WorkplaceTabKey, TabRegistryEntry> = {
  today: {
    title: PAGE_LABELS.today,
    subtitle: 'Ваше рабочее место в Оркестраторе должности',
    headerActions: <SpecTodayQuickLaunchButton />
  },
  changes: {
    title: PAGE_LABELS.changes,
    subtitle: 'Новости и предложения доступа к документам базы знаний'
  },
  processes: {
    title: PAGE_LABELS.processes,
    subtitle: 'Все процессы вашей должности. Статус, задачи, регламенты и результаты.',
    headerActions: (
      <>
        <SpecQuickLaunchButton />
        <SpecProcessMapButton />
      </>
    )
  },
  tasks: {
    title: PAGE_LABELS.tasks,
    subtitle: 'Единый центр управления задачами сотрудника',
    headerActions: (
      <>
        <TasksRefreshButton />
        <CreateTaskHeaderButton />
      </>
    )
  },
  projects: {
    title: PAGE_LABELS.projects,
    subtitle: 'Ваши проекты, роли, задачи, сроки и результаты',
    headerActions: <SpecQuickLaunchButton />
  },
  mail: {
    title: PAGE_LABELS.mail,
    subtitle: 'Ваши письма в Outlook и связанные процессы',
    headerActions: <SpecQuickLaunchButton />
  },
  docflow: {
    title: PAGE_LABELS.docflow,
    subtitle: 'Корреспонденция, служебные записки, приказы, поручения и протоколы',
    headerActions: <DocflowRefreshButton />
  },
  sed: {
    title: PAGE_LABELS.sed,
    subtitle: 'Работа, документы и контуры',
    headerActions: <SedRefreshButton />
  },
  meetings: {
    title: PAGE_LABELS.meetings,
    subtitle: 'Календарь, подготовка и материалы',
    headerActions: <SpecQuickLaunchButton />
  },
  decisions: {
    title: PAGE_LABELS.decisions,
    subtitle: 'Рекомендации ИИ и подтверждение решений по процессам',
    headerActions: <SpecQuickLaunchButton />
  },
  kpi: {
    title: PAGE_LABELS.kpi,
    subtitle: 'Ключевые показатели сотрудника и ИИ-агентов',
    headerActions: <KpiExportReportButton />
  },
  salary: {
    title: PAGE_LABELS.salary,
    subtitle: 'Оклад и базовая премия подчинённых за выбранный месяц'
  },
  history: {
    title: PAGE_LABELS.history,
    subtitle: 'Журнал действий пользователя, процессов и ИИ-агентов',
    headerActions: <SpecQuickLaunchButton />
  },
  knowledge: {
    title: PAGE_LABELS.knowledge,
    subtitle: 'Ваши зашифрованные файлы и файлы, к которым вам выдали ключ'
  },
  onec_chatbot: {
    title: PAGE_LABELS.onec_chatbot,
    subtitle: ''
  },
  extensions: {
    title: 'Расширения',
    subtitle: 'Дополнительные вкладки для вашей панели навигации'
  },
  assignments_registry: {
    title: 'Реестр поручений',
    subtitle: 'НПО, ИТЦ, Авион и другие организации: сроки, статусы и проверка закрытия'
  },
  subordinate_tasks: {
    title: PAGE_LABELS.subordinate_tasks,
    subtitle: 'Загрузка и сроки задач, поставленных подчинённым в общей базе 1С'
  },
  task_create: {
    title: PAGE_LABELS.task_create,
    subtitle: 'Запуск задачи в 1С:Документооборот'
  },
  platform_task_create: {
    title: PAGE_LABELS.platform_task_create,
    subtitle: 'Постановка задачи сотруднику внутри Оркестратора'
  },
  agent_library: {
    title: 'Библиотека агентов',
    subtitle: 'Опубликованные ИИ-агенты всех сотрудников: добавьте к себе и откройте паспорт'
  },
  agent_files: {
    title: 'Файлы агентов',
    subtitle: 'Документы и регламенты, которые сформировали ваши агенты и запуски с этого аккаунта'
  },
  in_development: {
    title: 'Закупки',
    subtitle: 'Закупки'
  },
  external_order: {
    title: 'Внешний заказ',
    subtitle: 'Карточка, сверка, чек-листы и решение Комитета'
  }
}
