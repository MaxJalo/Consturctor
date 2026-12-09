import {
  Banknote,
  BarChart3,
  BookOpen,
  Bot,
  CalendarClock,
  CalendarDays,
  ClipboardCheck,
  Files,
  FolderKanban,
  FolderOpen,
  History,
  LayoutDashboard,
  Library,
  ListTodo,
  Network,
  Mail,
  MessageSquare,
  Newspaper,
  Puzzle,
  ScrollText,
  Rocket,
  ShoppingCart,
  Briefcase,
  Settings,
  Upload,
  Users,
  Workflow,
  type LucideIcon
} from 'lucide-react'
import type { PageKey } from '../components/Sidebar'

const NAV_ICON_PROPS = {
  className: 'nav-icon-svg',
  size: 16,
  strokeWidth: 1.8,
  absoluteStrokeWidth: true,
  'aria-hidden': true
} as const

const PAGE_ICONS: Record<PageKey, LucideIcon> = {
  today: CalendarDays,
  changes: Newspaper,
  processes: Workflow,
  tasks: ListTodo,
  projects: FolderKanban,
  mail: Mail,
  docflow: Files,
  sed: Files,
  meetings: CalendarClock,
  decisions: ClipboardCheck,
  kpi: BarChart3,
  salary: Banknote,
  history: History,
  knowledge: BookOpen,
  onec_chatbot: MessageSquare,
  extensions: Puzzle,
  assignments_registry: ScrollText,
  subordinate_tasks: Network,
  agent_library: Bot,
  agent_files: FolderOpen,
  in_development: ShoppingCart,
  external_order: Briefcase,
  task_create: ListTodo,
  platform_task_create: ListTodo,
  settings: Settings,
  overview: LayoutDashboard,
  launch_calendar: Rocket,
  users: Users,
  ai_agents: Bot,
  knowledge_base: Library,
  finance_employees: Users,
  finance_upload: Upload,
  finance_import_history: History
}

export function NavIcon({ page }: { page: PageKey }): React.JSX.Element {
  const Icon = PAGE_ICONS[page] ?? Settings
  return <Icon {...NAV_ICON_PROPS} />
}
