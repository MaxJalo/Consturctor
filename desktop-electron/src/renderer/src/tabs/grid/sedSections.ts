import {
  Archive,
  BadgeCheck,
  Calendar,
  Factory,
  FileSignature,
  FileText,
  FolderOpen,
  Home,
  Inbox,
  ListChecks,
  PenTool,
  Plus,
  Route,
  Send,
  Shield,
  ShoppingBag,
  ShoppingCart,
  UserCog,
  Users,
  type LucideIcon
} from 'lucide-react'

export type SedGroupId = 'work' | 'documents' | 'contours' | 'processes'

export type SedSectionId =
  | 'home'
  | 'create'
  | 'tasks'
  | 'calendar'
  | 'cards'
  | 'incoming'
  | 'outgoing'
  | 'internal'
  | 'contracts'
  | 'cases'
  | 'active'
  | 'sales'
  | 'purchase'
  | 'production'
  | 'kb'
  | 'quality'
  | 'hr'
  | 'projects'
  | 'structure'
  | 'profile'
  | 'routes'
  | 'rights'
  | 'requisites'

export interface SedSection {
  id: SedSectionId
  label: string
  path: string
  group: SedGroupId
  icon: LucideIcon
}

export const SED_SECTIONS: SedSection[] = [
  { id: 'home', label: 'Обзор', path: '/home', group: 'work', icon: Home },
  { id: 'create', label: 'Создать', path: '/create', group: 'work', icon: Plus },
  { id: 'tasks', label: 'Мои задачи', path: '/tasks/to_me', group: 'work', icon: ListChecks },
  { id: 'calendar', label: 'Календарь', path: '/calendar', group: 'work', icon: Calendar },
  { id: 'cards', label: 'Картотека', path: '/registries/all', group: 'documents', icon: FolderOpen },
  { id: 'incoming', label: 'Входящие', path: '/registries/incoming', group: 'documents', icon: Inbox },
  { id: 'outgoing', label: 'Исходящие', path: '/registries/outgoing', group: 'documents', icon: Send },
  { id: 'internal', label: 'Внутренние', path: '/registries/internal', group: 'documents', icon: FileText },
  { id: 'contracts', label: 'Договоры и счета', path: '/registries/contracts', group: 'documents', icon: FileSignature },
  { id: 'cases', label: 'Дела и архив', path: '/cases', group: 'documents', icon: Archive },
  { id: 'active', label: 'Действующие', path: '/active-documents', group: 'documents', icon: BadgeCheck },
  { id: 'sales', label: 'Продажи', path: '/domains/продажи', group: 'contours', icon: ShoppingBag },
  { id: 'purchase', label: 'Закупки', path: '/domains/закупки', group: 'contours', icon: ShoppingCart },
  { id: 'production', label: 'Производство', path: '/domains/производство', group: 'contours', icon: Factory },
  { id: 'kb', label: 'Конструкторское бюро', path: '/domains/кб', group: 'contours', icon: PenTool },
  { id: 'quality', label: 'Служба качества', path: '/domains/качество', group: 'contours', icon: BadgeCheck },
  { id: 'hr', label: 'Кадры', path: '/domains/кадры', group: 'contours', icon: Users },
  { id: 'projects', label: 'Проекты', path: '/domains/проекты', group: 'contours', icon: FolderOpen },
  { id: 'structure', label: 'Структура', path: '/hr/structure', group: 'contours', icon: Users },
  { id: 'profile', label: 'Заместительства и профиль', path: '/profile', group: 'processes', icon: UserCog },
  { id: 'routes', label: 'Маршруты', path: '/route-templates', group: 'processes', icon: Route },
  { id: 'rights', label: 'Права', path: '/admin', group: 'processes', icon: Shield },
  { id: 'requisites', label: 'Реквизиты', path: '/requisites', group: 'processes', icon: FileText }
]

export type SedHostSection = { path: string; label: string; group: string }

export const SED_GROUP_LABEL: Record<string, string> = {
  work: 'Работа',
  documents: 'Документы',
  contours: 'Контуры',
  processes: 'Процессы'
}

export function sedGroupLabel(group: string): string {
  return SED_GROUP_LABEL[group] || group
}

export const SED_DOCK_GROUPS: { id: SedGroupId; label: string }[] = [
  { id: 'work', label: 'Работа' },
  { id: 'documents', label: 'Документы' },
  { id: 'contours', label: 'Контуры' }
]

export const SED_DOCK_SECTIONS = SED_SECTIONS.filter((item) => item.group !== 'processes')
export const SED_PROCESS_SECTIONS = SED_SECTIONS.filter((item) => item.group === 'processes')

export function sedSection(id: SedSectionId): SedSection {
  return SED_SECTIONS.find((item) => item.id === id) ?? SED_SECTIONS[0]
}

export function sedDockIdForPath(path: string): SedSectionId | null {
  const clean = path.split('?')[0].split('#')[0]
  const found = SED_DOCK_SECTIONS.find((item) => item.path === clean)
  return found ? found.id : null
}
