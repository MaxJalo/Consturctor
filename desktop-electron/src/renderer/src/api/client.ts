import {
  ApiError,
  type AgentDraft,
  type AgentDraftFile,
  type AgentPassport,
  type AgentReadinessResult,
  type AgentRunHistoryItem,
  type AgentRunnerEvent,
  type AgentSuggestion,
  type BoardAgent,
  type BoardStats,
  type CalendarEvent,
  type LoginResult,
  type WorkflowBoard,
  type PassportSession,
  type QuestionChatSession,
  type RegulationCreationMessage,
  type RegulationCreationSession,
  type FragmentEntityTag,
  type RegulationEntityLegendItem,
  type RegulationFragment,
  type RegulationParseResult,
  type RegulationStyleRun,
  type RegulationTable,
  type ContextLinkedBlock,
  type FunctionActor,
  type FunctionDependency,
  type MatchEvidence,
  type MatchSignal,
  type RoleFunction,
  type RoleMatch,
  type RoleMatchResult,
  type StreamEvent,
  type UserProfile,
  type WorkflowFileItem,
  type WorkflowListItem,
  type WorkflowRecord,
  type ScheduleDraft,
  type ScheduleTriggerSpec,
  type TriggerKind,
  type IntervalUnit,
  type AgentKpi,
  type PositionKpiBuildSession,
  type PositionKpiCompensation,
  type PositionKpiDaily,
  type PositionKpiMethodology,
  type PositionKpiTile,
  type PositionKpiBuildMessage,
  type PositionKpiMetricDetail,
  type KpiRunClaim,
  type KpiRunProfile,
  type KpiTodayRun,
  type KpiTodayRunStatus,
  type PositionKpiFactBreakdown,
  type PositionOrchestrator,
  type KpiTile,
  type KpiSide,
  type KpiMethod,
  type AgentSharePayload,
  type ChatAttachment,
  type ChatMessage,
  type ChatThread,
  type DirectoryUser,
  type InboxNotification,
  type AppHealth,
  type WorkflowHealthInfo,
  type ToolStatus,
  type SupportTicketItem
} from './types'
import type {
  ExternalOnecSearch,
  ExternalOrder,
  ExternalOrderMatrix,
  ExternalOrderReview,
  ExternalOrderBrief,
  ExternalOrderMeta
} from '../extensions/externalOrder/externalOrderTypes'
import type { MotivationResponse, MotivationUpload } from '../tabs/grid/salaryMotivation'
import type { AnalysisStart, PositionState } from '../tabs/grid/salaryKpi'
import type { SalarySource } from '../tabs/grid/salarySources'
import { decodeAgentMessage, previewText } from './chatCodec'
import { loadSession } from '../store/session'
import { formatGatewayToolError } from '../workplace/onecSessionHints'

type Params = Record<string, string | number | boolean | undefined | null>

export type ExplorerAccessMode = 'private' | 'users' | 'department' | 'all'
export type ExplorerRight = 'read' | 'write'

export type ExplorerAccessUser = {
  id: string
  fio: string
  permission: ExplorerRight
  department: string
}

export type ExplorerAccess = {
  mode: ExplorerAccessMode
  users: ExplorerAccessUser[]
  departments: string[]
  allPermission: ExplorerRight
}

export type ExplorerItem = {
  id: string
  kind: 'folder' | 'file'
  name: string
  parentId: string | null
  ownerFio: string
  isOwner: boolean
  isVirtual: boolean
  size: number
  accessMode: ExplorerAccessMode | ''
  createdAt: string
  updatedAt: string
}

export type ExplorerListing = {
  path: { id: string; name: string }[]
  parentId: string | null
  items: ExplorerItem[]
}

export type ExplorerAccessSuggestion = {
  id: string
  fileId: string
  fileName: string
  documentKind: string
  kind: 'user' | 'department' | 'all' | 'private'
  label: string
  position: string
  department: string
  permission: 'read' | 'write' | ''
  quote: string
  reason: string
}

export type SuccessfulAgentResult = {
  id: string
  source: string
  workflowId: string
  agentTitle: string
  result: string
  finishedAt: string
  files: { id: string; name: string; downloadUrl: string }[]
}

export type TodayNews = {
  id: string
  title: string
  /** Коротко на карточке: какой процесс и что изменилось. */
  body: string
  /** Подробно, что изменилось. Открывается по «Подробнее». */
  detail: string
  /** Почему изменение касается этого человека. */
  why: string
  kind: 'info' | 'process_change'
  author: string
  fileId: string
  fileName: string
  taskIds: string[]
  /** Путь на бэкенде; пусто — карточка без фото. */
  imageUrl: string
  showUntil: string
  createdAt: string
}

function parseExplorerItem(item: Record<string, unknown>): ExplorerItem {
  const mode = String(item.access_mode || '')
  return {
    id: String(item.id || ''),
    kind: item.kind === 'folder' ? 'folder' : 'file',
    name: String(item.name || ''),
    parentId: item.parent_id ? String(item.parent_id) : null,
    ownerFio: String(item.owner_fio || ''),
    isOwner: Boolean(item.is_owner),
    isVirtual: Boolean(item.virtual),
    size: Number(item.size || 0),
    accessMode: (['private', 'users', 'department', 'all'].includes(mode) ? mode : '') as ExplorerItem['accessMode'],
    createdAt: String(item.created_at || ''),
    updatedAt: String(item.updated_at || '')
  }
}

function parseRight(value: unknown, fallback: ExplorerRight = 'write'): ExplorerRight {
  return value === 'read' || value === 'write' ? value : fallback
}

function parseExplorerAccess(data: Record<string, unknown>): ExplorerAccess {
  const mode = String(data.mode || 'private')
  return {
    mode: (['private', 'users', 'department', 'all'].includes(mode) ? mode : 'private') as ExplorerAccessMode,
    users: ((data.users as Record<string, unknown>[]) ?? []).map((u) => ({
      id: String(u.id || ''),
      fio: String(u.fio || ''),
      permission: parseRight(u.permission, 'read'),
      department: String(u.department || '')
    })),
    departments: ((data.departments as unknown[]) ?? []).map((d) => String(d)),
    allPermission: parseRight(data.all_permission, 'write')
  }
}

function accessPayload(access: ExplorerAccess): Record<string, unknown> {
  return {
    mode: access.mode,
    users: access.users.map((user) => ({
      id: user.id,
      fio: user.fio,
      permission: user.permission || 'read',
      department: user.department || ''
    })),
    departments: access.departments,
    all_permission: access.allPermission || 'read'
  }
}

function optionalUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  return text || null
}

function parseWorkflowList(data: unknown): WorkflowListItem[] {
  const rows = Array.isArray(data)
    ? data
    : data && typeof data === 'object' && Array.isArray((data as { items?: unknown[] }).items)
      ? ((data as { items: unknown[] }).items)
      : []
  return rows
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      id: String(item.id ?? ''),
      title: String(item.title ?? ''),
      phase: String(item.phase ?? ''),
      documentName: String(item.document_name ?? item.documentName ?? ''),
      updatedAt: String(item.updatedAt ?? item.updated_at ?? ''),
      paused: Boolean(item.paused),
      autoRun: Boolean(item.auto_run ?? item.autoRun)
    }))
    .filter((item) => item.id)
}

function parsePlatformFile(item: Record<string, unknown>): WorkflowFileItem {
  const id = String(item.id ?? '')
  const workflowId = String(item.workflow_id ?? item.workflowId ?? '')
  const downloadUrl =
    String(item.downloadUrl ?? item.download_url ?? '') ||
    (id && workflowId ? `/api/v1/workflows/${workflowId}/files/${id}/download` : '')
  return {
    id,
    name: String(item.filename ?? item.name ?? item.fileName ?? ''),
    sizeBytes: Number(item.size ?? item.sizeBytes ?? item.size_bytes ?? 0),
    mime: String(item.mime_type ?? item.mime ?? ''),
    downloadUrl,
    createdAt: String(item.created_at ?? item.createdAt ?? ''),
    workflowId,
    runId: String(item.run_id ?? item.runId ?? ''),
    source: String(item.source ?? 'user'),
    origin: String(item.origin ?? ''),
    scope: String(item.scope ?? ''),
    agentTitle: String(item.agent_title ?? item.agentTitle ?? ''),
    summary: String(item.summary ?? item.text_preview ?? item.textPreview ?? '')
  }
}

function normalizeFioKey(value: string): string {
  return (value || '').toLowerCase().replace(/[ьъ\u0301]/g, '')
}

const PROFILE_OVERRIDES: Array<{ needle: string; position: string; department: string }> = [
  {
    needle: 'комарков',
    position: 'Офис-менеджер',
    department: 'Управление делами'
  },
  {
    needle: 'мангасарян',
    position: 'Помощник Председателя совета директоров',
    department: 'Управление делами'
  }
]

function applyProfileOverrides(user: UserProfile): UserProfile {
  const key = normalizeFioKey(user.fio)
  for (const item of PROFILE_OVERRIDES) {
    if (key.includes(item.needle)) {
      return { ...user, position: item.position, department: item.department || user.department }
    }
  }
  return user
}

function parseUser(data: Record<string, unknown>): UserProfile {
  const fio = String(data.fio ?? '')
  const role = String(data.role ?? '')
  const adminFlag = data.is_admin ?? data.isAdmin
  const isAdmin = adminFlag === true || role === 'admin'
  const rawAdminPages = data.admin_pages ?? data.adminPages
  return applyProfileOverrides({
    id: String(data.id ?? ''),
    fio,
    nameMail: String(data.name_mail ?? data.nameMail ?? '').trim(),
    department: String(data.department ?? ''),
    position: String(data.position ?? ''),
    role: isAdmin ? 'admin' : role || 'user',
    isAdmin,
    adminPanel: String(data.admin_panel ?? data.adminPanel ?? '').trim() || null,
    adminPages: Array.isArray(rawAdminPages) ? rawAdminPages.map(String) : [],
    avatarUrl: optionalUrl(data.avatarUrl) ?? optionalUrl(data.avatar_url),
    canChangeDepartment:
      (data.canChangeDepartment as boolean) ?? (data.can_change_department as boolean) ?? true,
    activityStatus:
      (data.activityStatus as string) ?? (data.activity_status as string) ?? 'online',
    isSupport: (data.isSupport as boolean) ?? (data.is_support as boolean) ?? false,
    onecCatalogRefKey:
      String(data.onecCatalogRefKey ?? data.onec_catalog_ref_key ?? '').trim() || undefined
  })
}

function parseCreationSession(data: Record<string, unknown>): RegulationCreationSession {
  const rawMessages = (data.messages as Record<string, unknown>[]) ?? []
  const messages: RegulationCreationMessage[] = rawMessages.map((item) => ({
    messageId: String(item.messageId ?? ''),
    draftId: String(item.draftId ?? ''),
    role: String(item.role ?? ''),
    content: String(item.content ?? ''),
    structured:
      item.structured && typeof item.structured === 'object'
        ? (item.structured as Record<string, unknown>)
        : {},
    createdAt: String(item.createdAt ?? item.created_at ?? '')
  }))
  const resultRaw = data.resultRegulation
  return {
    draftId: String(data.draftId ?? ''),
    status: String(data.status ?? ''),
    messages,
    resultRegulation:
      resultRaw && typeof resultRaw === 'object'
        ? parseRegulation(resultRaw as Record<string, unknown>)
        : null,
    resultDocumentPath: String(data.resultDocumentPath ?? '')
  }
}

function parseRegulation(data: Record<string, unknown>): RegulationParseResult {
  const rawFragments = Array.isArray(data.fragments) ? data.fragments : []
  return {
    regulationId: String(data.regulationId ?? ''),
    fileName: String(data.fileName ?? ''),
    pageCount: Number(data.pageCount ?? 0),
    tableCount: Number(data.tableCount ?? 0),
    sectionCount: Number(data.sectionCount ?? 0),
    recognitionQuality: Number(data.recognitionQuality ?? 0),
    isScan: Boolean(data.isScan),
    sections: (data.sections as string[]) ?? [],
    fragments: rawFragments.map(parseFragment),
    entityLegend: Array.isArray(data.entityLegend)
      ? data.entityLegend.map(parseLegendItem)
      : []
  }
}

function parseFragment(value: unknown): RegulationFragment {
  const data = asRecord(value)
  const tableRaw = data.table && typeof data.table === 'object' ? asRecord(data.table) : null
  const table: RegulationTable | null = tableRaw
    ? {
        headers: Array.isArray(tableRaw.headers) ? tableRaw.headers.map((item) => String(item ?? '')) : [],
        rows: Array.isArray(tableRaw.rows)
          ? tableRaw.rows.map((row) =>
              Array.isArray(row) ? row.map((cell) => String(cell ?? '')) : []
            )
          : []
      }
    : null
  const styleRuns = Array.isArray(data.styleRuns)
    ? data.styleRuns.map((item) => parseStyleRun(item))
    : []
  return {
    fragmentId: String(data.fragmentId ?? ''),
    page: Number(data.page ?? 1),
    section: String(data.section ?? ''),
    sectionPath: Array.isArray(data.sectionPath) ? data.sectionPath.map((item) => String(item)) : [],
    kind: String(data.kind ?? 'text'),
    blockType: String(data.blockType ?? 'paragraph'),
    text: String(data.text ?? ''),
    table,
    fontSize: data.fontSize == null || data.fontSize === '' ? null : Number(data.fontSize),
    isBold: Boolean(data.isBold),
    numbering: data.numbering == null || data.numbering === '' ? null : String(data.numbering),
    style: String(data.style ?? ''),
    styleRuns,
    location: asRecord(data.location),
    bbox: Array.isArray(data.bbox) ? data.bbox.map((item) => Number(item)) : null,
    entities: Array.isArray(data.entities) ? data.entities.map(parseEntityTag) : []
  }
}

function parseEntityTag(value: unknown): FragmentEntityTag {
  const data = asRecord(value)
  const kind = data.kind === 'process' ? 'process' : 'role'
  return {
    entityId: String(data.entityId ?? ''),
    kind,
    title: String(data.title ?? ''),
    shortTitle: String(data.shortTitle ?? '')
  }
}

function parseLegendItem(value: unknown): RegulationEntityLegendItem {
  const data = asRecord(value)
  const kind = data.kind === 'process' ? 'process' : 'role'
  return {
    entityId: String(data.entityId ?? ''),
    kind,
    title: String(data.title ?? ''),
    shortTitle: String(data.shortTitle ?? ''),
    fragmentIds: Array.isArray(data.fragmentIds) ? data.fragmentIds.map((item) => String(item)) : []
  }
}

function parseStyleRun(value: unknown): RegulationStyleRun {
  const data = asRecord(value)
  return {
    text: String(data.text ?? ''),
    fontName: String(data.fontName ?? ''),
    fontSize: Number(data.fontSize ?? 0) || undefined,
    isBold: Boolean(data.isBold),
    isItalic: Boolean(data.isItalic),
    underline: Boolean(data.underline),
    color: Number(data.color ?? 0) || undefined,
    bbox: Array.isArray(data.bbox) ? data.bbox.map((item) => Number(item)) : undefined,
    origin: Array.isArray(data.origin) ? data.origin.map((item) => Number(item)) : undefined
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : {}
}

function parseSupportTicket(value: unknown): SupportTicketItem {
  const data = asRecord(value)
  const categoryRaw = String(data.category ?? '')
  const category = categoryRaw === 'wish' || categoryRaw === 'bug' ? categoryRaw : ''
  const originRaw = String(data.origin ?? '')
  const origin = originRaw === 'constructor' || originRaw === 'orchestrator' ? originRaw : ''
  const assigned = data.assignedTo ?? data.assigned_to
  return {
    id: String(data.id ?? ''),
    threadId: String(data.threadId ?? data.thread_id ?? ''),
    status: String(data.status ?? ''),
    category,
    origin,
    subject: String(data.subject ?? ''),
    priority: String(data.priority ?? ''),
    assignedTo: assigned == null ? '' : String(assigned),
    assigneeFio: data.assigneeFio == null && data.assignee_fio == null ? '' : String(data.assigneeFio ?? data.assignee_fio),
    assignedAt: data.assignedAt == null && data.assigned_at == null ? '' : String(data.assignedAt ?? data.assigned_at),
    authorId: String(data.authorId ?? data.author_id ?? ''),
    authorFio: String(data.authorFio ?? data.author_fio ?? ''),
    authorPosition: String(data.authorPosition ?? data.author_position ?? ''),
    preview: String(data.preview ?? ''),
    unread: Number(data.unread ?? 0) || 0,
    queuedAt: data.queuedAt == null && data.queued_at == null ? '' : String(data.queuedAt ?? data.queued_at),
    dueOn: data.dueOn == null && data.due_on == null ? '' : String(data.dueOn ?? data.due_on)
  }
}

function asNullableNumber(value: unknown): number | null {
  if (value == null || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

function parsePositionKpiDaily(raw: Record<string, unknown> | null | undefined): PositionKpiDaily {
  const data = raw && typeof raw === 'object' ? raw : {}
  const tiles = ((data.tiles as Record<string, unknown>[]) ?? [])
    .filter((item) => item && typeof item === 'object')
    .map((item) => {
      const row = asRecord(item)
      return {
        code: String(row.code ?? ''),
        name: String(row.name ?? ''),
        weight: asNullableNumber(row.weight) ?? 0,
        unit: String(row.unit ?? '%'),
        plan: asNullableNumber(row.plan),
        fact: asNullableNumber(row.fact),
        score: asNullableNumber(row.score),
        contrib: asNullableNumber(row.contrib),
        evidence: String(row.evidence ?? ''),
        history: (Array.isArray(row.history) ? row.history : [])
          .map((point) => asRecord(point))
          .map((point) => ({ day: String(point.day ?? ''), value: asNullableNumber(point.value) }))
          .filter((point): point is { day: string; value: number } => Boolean(point.day) && point.value != null)
      } satisfies PositionKpiTile
    })
  return {
    position: String(data.position ?? ''),
    profileId: String(data.profile_id ?? data.profileId ?? ''),
    periodFrom: String(data.period_from ?? data.periodFrom ?? ''),
    periodTo: String(data.period_to ?? data.periodTo ?? ''),
    asOf: String(data.as_of ?? data.asOf ?? ''),
    computedAt: String(data.computed_at ?? data.computedAt ?? ''),
    cached: Boolean(data.cached),
    stale: Boolean(data.stale),
    tiles
  }
}

function parsePositionKpiMethodology(
  raw: Record<string, unknown> | null | undefined
): PositionKpiMethodology {
  const data = raw && typeof raw === 'object' ? raw : {}
  const rawStatus = String(data.status ?? 'none')
  const status: PositionKpiMethodology['status'] =
    rawStatus === 'ready' || rawStatus === 'needs_modules' ? rawStatus : 'none'
  return {
    status,
    position: String(data.position ?? ''),
    department: String(data.department ?? ''),
    profileId: String(data.profile_id ?? data.profileId ?? ''),
    sourceTitle: String(data.source_title ?? data.sourceTitle ?? ''),
    effectiveFrom: String(data.effective_from ?? data.effectiveFrom ?? ''),
    metrics: (Array.isArray(data.metrics) ? data.metrics : []).map((item) => {
      const row = asRecord(item)
      return {
        code: String(row.code ?? ''),
        name: String(row.name ?? ''),
        weight: asNullableNumber(row.weight) ?? 0,
        formulaHuman: String(row.formula_human ?? row.formulaHuman ?? ''),
        moduleReady: Boolean(row.module_ready ?? row.moduleReady)
      }
    })
  }
}

const KPI_TODAY_STATUSES: KpiTodayRunStatus[] = [
  'ready',
  'running_here',
  'running_elsewhere',
  'missing',
  'failed',
  'no_modules',
  'no_profile'
]

function parseKpiRunProfile(raw: unknown): KpiRunProfile | null {
  if (!raw || typeof raw !== 'object') return null
  const item = raw as Record<string, unknown>
  const profileId = String(item.profile_id || '').trim()
  if (!profileId) return null
  return {
    profileId,
    position: String(item.position || '').trim(),
    department: String(item.department || '').trim()
  }
}

function parseKpiTodayRun(raw: Record<string, unknown>): KpiTodayRun {
  const status = String(raw.status || '') as KpiTodayRunStatus
  const run = raw.run && typeof raw.run === 'object' ? (raw.run as Record<string, unknown>) : null
  return {
    status: KPI_TODAY_STATUSES.includes(status) ? status : 'missing',
    day: String(raw.day || ''),
    fio: String(raw.fio || ''),
    profile: parseKpiRunProfile(raw.profile),
    reportAvailable: Boolean(raw.report_available),
    ownFacts: Boolean(raw.own_facts),
    run: run
      ? {
          status: String(run.status || ''),
          claimedByUserId: String(run.claimed_by_user_id || ''),
          claimedAt: String(run.claimed_at || ''),
          finishedAt: String(run.finished_at || ''),
          error: String(run.error || '')
        }
      : null
  }
}

function parseKpiRunClaim(raw: Record<string, unknown>): KpiRunClaim {
  const profiles = Array.isArray(raw.profiles)
    ? raw.profiles.map(parseKpiRunProfile).filter((item): item is KpiRunProfile => item !== null)
    : []
  return {
    granted: Boolean(raw.granted),
    scope: raw.scope === 'others' ? 'others' : 'own',
    day: String(raw.day || ''),
    profiles,
    reason: String(raw.reason || '')
  }
}

function parsePositionKpiCompensation(
  raw: Record<string, unknown> | null | undefined
): PositionKpiCompensation {
  const data = raw && typeof raw === 'object' ? raw : {}
  return {
    available: Boolean(data.available),
    unlocked: Boolean(data.unlocked),
    currency: String(data.currency ?? 'RUB'),
    effectiveFrom: String(data.effective_from ?? data.effectiveFrom ?? ''),
    salary: asNullableNumber(data.salary),
    bonus: asNullableNumber(data.bonus),
    total: asNullableNumber(data.total),
    history: (Array.isArray(data.history) ? data.history : []).map((item) => {
      const point = asRecord(item)
      return {
        effectiveFrom: String(point.effective_from ?? point.effectiveFrom ?? ''),
        salary: asNullableNumber(point.salary),
        bonus: asNullableNumber(point.bonus),
        total: asNullableNumber(point.total)
      }
    })
  }
}

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.map((item) => String(item ?? '')).filter(Boolean) : []
}

function parsePositionKpiFact(raw: Record<string, unknown>): PositionKpiFactBreakdown {
  const summary = (Array.isArray(raw.summary) ? raw.summary : [])
    .map((item) => asRecord(item))
    .map((item) => ({ label: String(item.label ?? ''), value: String(item.value ?? '') }))
    .filter((item) => item.label)
  const columns = (Array.isArray(raw.columns) ? raw.columns : []).map((item) => String(item ?? ''))
  const rows = (Array.isArray(raw.rows) ? raw.rows : []).map((item) =>
    Array.isArray(item) ? item.map((cell) => String(cell ?? '')) : []
  )
  const included = (Array.isArray(raw.included) ? raw.included : []).map((item) => Boolean(item))
  return {
    name: String(raw.name ?? ''),
    period: String(raw.period ?? ''),
    factText: String(raw.fact_text ?? raw.factText ?? ''),
    summary,
    columns,
    rows,
    included
  }
}

function parsePositionKpiMetric(raw: Record<string, unknown>): PositionKpiMetricDetail {
  const moduleRaw = raw.module && typeof raw.module === 'object' ? asRecord(raw.module) : null
  const ds = asRecord(raw.data_source)
  const validation = asRecord(ds.validation)
  const registry = ds.registry && typeof ds.registry === 'object' ? asRecord(ds.registry) : null
  const paramsRaw = registry ? asRecord(registry.params) : {}
  return {
    position: String(raw.position ?? ''),
    sharedNote: String(raw.shared_note ?? ''),
    code: String(raw.code ?? ''),
    name: String(raw.name ?? ''),
    weight: asNullableNumber(raw.weight) ?? 0,
    unit: String(raw.unit ?? '%'),
    plan: asNullableNumber(raw.plan),
    formulaKind: String(raw.formula_kind ?? ''),
    formulaHuman: String(raw.formula_human ?? ''),
    module: moduleRaw
      ? {
          name: String(moduleRaw.name ?? ''),
          origin: String(moduleRaw.origin ?? ''),
          code: String(moduleRaw.code ?? ''),
          tests: String(moduleRaw.tests ?? ''),
          updatedAt: String(moduleRaw.updated_at ?? '')
        }
      : null,
    dataSource: {
      source: String(ds.source ?? ''),
      params: asRecord(ds.params),
      legacy: asRecord(ds.legacy),
      registry: registry
        ? {
            name: String(registry.name ?? ''),
            title: String(registry.title ?? ''),
            description: String(registry.description ?? ''),
            kind: String(registry.kind ?? ''),
            params: Object.fromEntries(Object.entries(paramsRaw).map(([key, value]) => [key, String(value ?? '')])),
            perEmployee: Boolean(registry.per_employee)
          }
        : null,
      ok: Boolean(validation.ok),
      errors: stringList(validation.errors),
      warnings: stringList(validation.warnings)
    },
    sources: (Array.isArray(raw.sources) ? raw.sources : []).map((item) => {
      const row = asRecord(item)
      return {
        role: String(row.role ?? ''),
        kind: String(row.kind ?? ''),
        title: String(row.title ?? ''),
        detail: String(row.detail ?? ''),
        updateRule: String(row.update_rule ?? '')
      }
    })
  }
}

function parsePositionKpiBuild(raw: Record<string, unknown> | null | undefined): PositionKpiBuildSession {
  const data = raw && typeof raw === 'object' ? raw : {}
  const messages = ((data.messages as Record<string, unknown>[]) ?? [])
    .filter((item) => item && typeof item === 'object')
    .map((item) => {
      const row = asRecord(item)
      return {
        messageId: String(row.message_id ?? row.messageId ?? ''),
        role: String(row.role ?? ''),
        content: String(row.content ?? ''),
        structured: asRecord(row.structured ?? row.structured_json),
        createdAt: String(row.created_at ?? row.createdAt ?? '')
      } satisfies PositionKpiBuildMessage
    })
  const modules = ((data.modules as Record<string, unknown>[]) ?? []).filter(
    (item) => item && typeof item === 'object'
  )
  return {
    buildId: String(data.build_id ?? data.buildId ?? ''),
    position: String(data.position ?? ''),
    subjectFio: String(data.subject_fio ?? data.subjectFio ?? ''),
    status: String(data.status ?? ''),
    cursorAgentId: String(data.cursor_agent_id ?? data.cursorAgentId ?? ''),
    extracted: asRecord(data.extracted),
    catalogDraft: asRecord(data.catalog_draft ?? data.catalogDraft),
    modules,
    profileId: String(data.profile_id ?? data.profileId ?? ''),
    sdkPrompt: String(data.sdk_prompt ?? data.sdkPrompt ?? ''),
    messages,
    createdAt: String(data.created_at ?? data.createdAt ?? ''),
    updatedAt: String(data.updated_at ?? data.updatedAt ?? '')
  }
}

function parseInboxNotification(value: unknown): InboxNotification {
  const data = asRecord(value)
  return {
    id: String(data.id ?? ''),
    title: String(data.title ?? ''),
    body: String(data.body ?? ''),
    unread: Boolean(data.unread),
    senderFio: String(data.senderFio ?? data.sender_fio ?? ''),
    createdAt: String(data.createdAt ?? data.created_at ?? data.sendAt ?? data.send_at ?? ''),
    workflowId: String(data.workflowId ?? data.workflow_id ?? ''),
    runId: String(data.runId ?? data.run_id ?? '')
  }
}

function parseAgentShare(value: unknown): AgentSharePayload | null {
  const data = asRecord(value)
  if (!data.type && !data.workflowId && !data.workflow_id && !data.title) return null
  const tools = Array.isArray(data.tools) ? data.tools.map((item) => String(item)) : []
  return {
    type: 'agent_card',
    workflowId: String(data.workflowId ?? data.workflow_id ?? ''),
    title: String(data.title ?? 'ИИ-агент'),
    description: String(data.description ?? ''),
    goal: String(data.goal ?? ''),
    triggerSummary: String(data.triggerSummary ?? data.trigger_summary ?? ''),
    triggerKind: String(data.triggerKind ?? data.trigger_kind ?? ''),
    status: String(data.status ?? 'active'),
    phase: String(data.phase ?? ''),
    tools
  }
}

export function parseChatThread(value: unknown): ChatThread {
  const data = asRecord(value)
  return {
    id: String(data.id ?? ''),
    kind: String(data.kind ?? 'dm'),
    title: String(data.title ?? 'Диалог'),
    position: String(data.position ?? ''),
    preview: previewText(String(data.preview ?? '')),
    lastMessageAt: String(data.lastMessageAt ?? data.last_message_at ?? ''),
    unread: Number(data.unread ?? 0),
    pinned: Boolean(data.pinned),
    peerId: String(data.peerId ?? data.peer_id ?? ''),
    activityStatus: String(data.activityStatus ?? data.activity_status ?? ''),
    online: Boolean(data.online),
    ticketStatus: String(data.ticketStatus ?? data.ticket_status ?? ''),
    avatarUrl: optionalUrl(data.avatarUrl) ?? optionalUrl(data.avatar_url)
  }
}

export function parseChatMessage(value: unknown): ChatMessage {
  const data = asRecord(value)
  const rawText = String(data.text ?? '')
  const decoded = decodeAgentMessage(rawText)
  const embedded = parseAgentShare(data.agent)
  const files = Array.isArray(data.attachments) ? data.attachments : []
  return {
    id: String(data.id ?? ''),
    threadId: String(data.threadId ?? data.thread_id ?? ''),
    senderId: String(data.senderId ?? data.sender_id ?? ''),
    mine: Boolean(data.mine),
    text: decoded.text,
    clientId: String(data.clientId ?? data.client_id ?? ''),
    createdAt: String(data.createdAt ?? data.created_at ?? ''),
    editedAt: String(data.editedAt ?? data.edited_at ?? ''),
    deleted: Boolean(data.deleted),
    receipt: String(data.receipt ?? 'delivered'),
    attachments: files.map((item) => {
      const row = asRecord(item)
      return {
        id: String(row.id ?? ''),
        filename: String(row.filename ?? ''),
        mime: String(row.mime ?? ''),
        size: Number(row.size ?? 0)
      }
    }),
    agent: embedded ?? decoded.agent,
    replyLabel: String(data.replyLabel ?? data.reply_label ?? ''),
    replyText: String(data.replyText ?? data.reply_text ?? ''),
    replyKind: parseReplyKind(data.replyKind ?? data.reply_kind)
  }
}

function parseReplyKind(value: unknown): '' | 'comment' | 'done' | 'return' | 'check' | 'accepted' {
  const kind = String(value ?? '').trim().toLowerCase()
  return kind === 'comment' || kind === 'done' || kind === 'return' || kind === 'check' || kind === 'accepted'
    ? kind
    : ''
}

function parseDirectoryUsers(data: unknown): DirectoryUser[] {
  const raw = Array.isArray(data) ? data : ((asRecord(data).items as unknown[]) ?? [])
  const users: DirectoryUser[] = []
  for (const item of raw) {
    if (typeof item === 'string') {
      const fio = item.trim()
      if (fio) {
        users.push({
          id: '',
          fio,
          position: '',
          department: '',
          activityStatus: 'online',
          online: false,
          isSupport: false,
          avatarUrl: null
        })
      }
      continue
    }
    const row = asRecord(item)
    const fio = String(row.fio ?? row.name ?? '').trim()
    if (!fio) continue
    const id = String(row.id ?? row.user_id ?? row.userId ?? '').trim()
    users.push({
      id,
      fio,
      position: String(row.position ?? ''),
      department: String(row.department ?? ''),
      activityStatus: String(row.activityStatus ?? row.activity_status ?? 'online'),
      online: Boolean(row.online),
      isSupport: Boolean(row.isSupport ?? row.is_support),
      avatarUrl:
        optionalUrl(row.avatarUrl) ??
        optionalUrl(row.avatar_url) ??
        (id ? `/api/v1/auth/users/${id}/avatar` : null)
    })
  }
  return users
}

function parseEvidence(value: unknown): MatchEvidence {
  const data = asRecord(value)
  return {
    fragmentId: String(data.fragmentId ?? ''),
    quote: String(data.quote ?? '')
  }
}

function parseSignal(value: unknown): MatchSignal {
  const data = asRecord(value)
  return {
    matchType: String(data.matchType ?? ''),
    confidence: Number(data.confidence ?? 0),
    fragmentId: String(data.fragmentId ?? ''),
    quote: String(data.quote ?? ''),
    explanation: String(data.explanation ?? '')
  }
}

function parseProofBlock(value: unknown): ContextLinkedBlock {
  const data = asRecord(value)
  return {
    blockId: String(data.blockId ?? ''),
    relation: String(data.relation ?? ''),
    text: String(data.text ?? ''),
    evidence: String(data.evidence ?? ''),
    confidence: Number(data.confidence ?? 0)
  }
}

function parseActor(value: unknown): FunctionActor {
  const data = asRecord(value)
  return {
    text: String(data.text ?? ''),
    canonicalPosition: String(data.canonicalPosition ?? ''),
    sourceBlockId: String(data.sourceBlockId ?? '')
  }
}

function parseDependency(value: unknown): FunctionDependency {
  const data = asRecord(value)
  return {
    type: String(data.type ?? ''),
    blockId: String(data.blockId ?? ''),
    description: String(data.description ?? '')
  }
}

function parseRoleFunction(data: unknown): RoleFunction | null {
  if (!data || typeof data !== 'object') return null
  const item = data as Record<string, unknown>
  return {
    functionId: String(item.functionId ?? ''),
    title: String(item.title ?? ''),
    action: String(item.action ?? ''),
    object: String(item.object ?? ''),
    recipient: String(item.recipient ?? ''),
    explanation: String(item.explanation ?? ''),
    confidence: Number(item.confidence ?? 0),
    requiresConfirmation: Boolean(item.requiresUserConfirmation),
    conditions: ((item.conditions as unknown[]) ?? []).map((x) => String(x)),
    targetBlockId: String(item.targetBlockId ?? ''),
    actor: parseActor(item.actor),
    dependencies: ((item.dependencies as unknown[]) ?? []).map(parseDependency),
    evidence: ((item.evidence as unknown[]) ?? []).map(parseEvidence),
    proofChain: ((item.proofChain as unknown[]) ?? []).map(parseProofBlock)
  }
}

function parseMatch(item: Record<string, unknown>): RoleMatch {
  const fragmentRaw = item.fragment
  return {
    matchId: String(item.matchId ?? ''),
    status: String(item.status ?? 'pending'),
    explanation: String(item.explanation ?? ''),
    confidence: Number(item.confidence ?? 0),
    requiresConfirmation: Boolean(item.requiresUserConfirmation),
    function: parseRoleFunction(item.function),
    fragmentId: String(item.fragmentId ?? ''),
    fragment: fragmentRaw && typeof fragmentRaw === 'object' ? parseFragment(fragmentRaw) : null,
    signals: ((item.signals as unknown[]) ?? []).map(parseSignal),
    evidence: ((item.evidence as unknown[]) ?? []).map(parseEvidence)
  }
}

export function parseRoleMatch(data: Record<string, unknown>): RoleMatchResult {
  const profile = asRecord(data.profile)
  return {
    runId: String(data.runId ?? ''),
    regulationId: String(data.regulationId ?? ''),
    canonicalTitle: String(profile.canonicalTitle ?? ''),
    department: String(profile.department ?? ''),
    matches: ((data.matches as Record<string, unknown>[]) ?? []).map((item) => parseMatch(item)),
    functions: ((data.functions as unknown[]) ?? [])
      .map(parseRoleFunction)
      .filter((item): item is RoleFunction => item !== null)
  }
}

export function parseReadiness(data: Record<string, unknown>): AgentReadinessResult {
  return {
    readinessRunId: String(data.readinessRunId ?? ''),
    regulationId: String(data.regulationId ?? ''),
    roleMatchRunId: String(data.roleMatchRunId ?? ''),
    score: Number(data.score ?? 0),
    questions: ((data.questions as Record<string, unknown>[]) ?? []).map((item) => ({
      questionId: String(item.questionId ?? ''),
      functionId: String(item.functionId ?? ''),
      targetField: String(item.targetField ?? ''),
      severity: String(item.severity ?? ''),
      question: String(item.question ?? ''),
      reason: String(item.reason ?? ''),
      answerType: String(item.answerType ?? 'text'),
      options: ((item.options as unknown[]) ?? []).map((x) => String(x)),
      answered: Boolean(item.answered),
      answer: String(item.answer ?? '')
    })),
    changes: ((data.changes as Record<string, unknown>[]) ?? []).map((item) => ({
      changeId: String(item.changeId ?? ''),
      operation: String(item.operation ?? ''),
      before: String(item.before ?? ''),
      after: String(item.after ?? ''),
      reason: String(item.reason ?? ''),
      status: String(item.status ?? 'pending')
    })),
    status: String(data.status ?? '')
  }
}

export function parseSuggestion(data: Record<string, unknown>): AgentSuggestion {
  return {
    agentId: String(data.agentId ?? ''),
    title: String(data.title ?? ''),
    description: String(data.description ?? ''),
    regulationId: String(data.regulationId ?? ''),
    roleMatchRunId: String(data.roleMatchRunId ?? ''),
    functionId: String(data.functionId ?? ''),
    sourceBlockId: String(data.sourceBlockId ?? '')
  }
}

export function parseBoard(data: Record<string, unknown>): WorkflowBoard {
  const rawStats = asRecord(data.stats)
  const stats: BoardStats = {
    activeAgents: Number(rawStats.active_agents ?? rawStats.activeAgents ?? 0),
    runsToday: Number(rawStats.runs_today ?? rawStats.runsToday ?? 0),
    errorsToday: Number(rawStats.errors_today ?? rawStats.errorsToday ?? 0),
    needsAttention: Number(rawStats.needs_attention ?? rawStats.needsAttention ?? 0),
    nextRunAt: String(rawStats.next_run_at ?? rawStats.nextRunAt ?? '')
  }
  const agents: BoardAgent[] = (Array.isArray(data.agents) ? data.agents : [])
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      id: String(item.id ?? ''),
      kind: String(item.kind ?? 'workflow'),
      title: String(item.title ?? ''),
      description: String(item.description ?? ''),
      status: String(item.status ?? 'active'),
      lastRunAt: String(item.last_run_at ?? item.lastRunAt ?? ''),
      lastRunStatus: String(item.last_run_status ?? item.lastRunStatus ?? ''),
      nextRunAt: String(item.next_run_at ?? item.nextRunAt ?? ''),
      nextRunLabel: String(item.next_run_label ?? item.nextRunLabel ?? ''),
      triggerSummary: String(item.trigger_summary ?? item.triggerSummary ?? ''),
      triggerKind: String(item.trigger_kind ?? item.triggerKind ?? ''),
      paused: Boolean(item.paused),
      phase: String(item.phase ?? ''),
      draftId: String(item.draft_id ?? item.draftId ?? ''),
      documentName: String(item.document_name ?? item.documentName ?? '')
    }))
  const events: CalendarEvent[] = (Array.isArray(data.events) ? data.events : [])
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      id: String(item.id ?? ''),
      workflowId: String(item.workflow_id ?? item.workflowId ?? ''),
      title: String(item.title ?? ''),
      subtitle: String(item.subtitle ?? ''),
      startAt: String(item.start_at ?? item.startAt ?? ''),
      status: String(item.status ?? 'scheduled'),
      source: String(item.source ?? 'schedule'),
      isFuture: Boolean(item.is_future ?? item.isFuture),
      runId: String(item.run_id ?? item.runId ?? ''),
      triggerId: String(item.trigger_id ?? item.triggerId ?? '')
    }))
  return { stats, agents, events }
}

export function parseDraft(data: Record<string, unknown>): AgentDraft {
  const readinessRaw = data.readiness
  return {
    draftId: String(data.draftId ?? ''),
    regulationId: String(data.regulationId ?? ''),
    roleMatchRunId: String(data.roleMatchRunId ?? ''),
    readinessRunId: String(data.readinessRunId ?? ''),
    title: String(data.title ?? ''),
    position: String(data.position ?? ''),
    department: String(data.department ?? ''),
    status: String(data.status ?? 'draft'),
    progress: Number(data.progress ?? 0),
    readiness:
      readinessRaw && typeof readinessRaw === 'object'
        ? parseReadiness(readinessRaw as Record<string, unknown>)
        : null,
    agentSuggestions: ((data.agentSuggestions as Record<string, unknown>[]) ?? []).map(
      parseSuggestion
    )
  }
}

function parseDraftFile(data: Record<string, unknown>): AgentDraftFile {
  return {
    fileId: String(data.fileId ?? ''),
    draftId: String(data.draftId ?? ''),
    functionId: String(data.functionId ?? ''),
    filename: String(data.filename ?? 'file'),
    mimeType: String(data.mimeType ?? ''),
    kind: String(data.kind ?? 'text'),
    size: Number(data.size ?? 0),
    sha256: String(data.sha256 ?? ''),
    summary: String(data.summary ?? ''),
    textPreview: String(data.textPreview ?? '')
  }
}

function parseQuestionChat(data: Record<string, unknown>): QuestionChatSession {
  return {
    sessionId: String(data.sessionId ?? ''),
    draftId: String(data.draftId ?? ''),
    questionId: String(data.questionId ?? ''),
    status: String(data.status ?? ''),
    messages: ((data.messages as Record<string, unknown>[]) ?? []).map((item) => ({
      messageId: String(item.messageId ?? ''),
      sessionId: String(item.sessionId ?? ''),
      role: String(item.role ?? ''),
      content: String(item.content ?? ''),
      structured: asRecord(item.structured)
    }))
  }
}

export function parsePassportSession(data: Record<string, unknown>): PassportSession {
  const raw = asRecord(data.passport)
  return {
    passport: {
      name: String(raw.name ?? ''),
      goal: String(raw.goal ?? ''),
      trigger: String(raw.trigger ?? ''),
      receives: String(raw.receives ?? ''),
      checks: String(raw.checks ?? ''),
      decisions: String(raw.decisions ?? ''),
      canAutonomous: String(raw.can_autonomous ?? raw.canAutonomous ?? ''),
      needsHumanApproval: String(raw.needs_human_approval ?? raw.needsHumanApproval ?? ''),
      forbidden: String(raw.forbidden ?? ''),
      result: String(raw.result ?? ''),
      missingFields: ((raw.missing_fields ?? raw.missingFields ?? []) as unknown[]).map((x) =>
        String(x)
      ),
      questions: ((raw.questions as Record<string, unknown>[]) ?? []).filter(
        (item) => item && typeof item === 'object'
      ),
      source: String(raw.source ?? 'heuristic'),
      text: String(raw.text ?? ''),
      autonomyLevel: Number(raw.autonomy_level ?? raw.autonomyLevel ?? 1) || 1
    },
    bpName: String(data.bp_name ?? data.bpName ?? ''),
    excerpt: String(data.excerpt ?? ''),
    functions: ((data.functions as Record<string, unknown>[]) ?? [])
      .filter((item) => String(item.name ?? '').trim())
      .map((item) => ({
        name: String(item.name ?? ''),
        description: String(item.description ?? ''),
        actionLevel: String(item.action_level ?? item.actionLevel ?? 'read'),
        requiresHumanApproval: Boolean(
          item.requires_human_approval ?? item.requiresHumanApproval
        ),
        automationKind: String(item.automation_kind ?? item.automationKind ?? 'auto')
      })),
    draftId: String(data.draftId ?? ''),
    llmError: String(data.llmError ?? raw.llm_error ?? ''),
    qaHistory: ((data.qaHistory as Record<string, unknown>[]) ?? []).map((item) => ({
      prompt: String(item.prompt ?? ''),
      answer: String(item.answer ?? ''),
      files: ((item.files as unknown[]) ?? []).map((x) => String(x))
    }))
  }
}

export function parseWorkflow(data: Record<string, unknown>): WorkflowRecord {
  const planData = asRecord(data.plan)
  const hasPlan = Boolean(data.plan && typeof data.plan === 'object')
  return {
    id: String(data.id ?? ''),
    title: String(data.title ?? 'Без названия'),
    phase: String(data.phase ?? 'document'),
    notes: String(data.notes ?? ''),
    localRun: asRecord(data.local_run ?? data.localRun),
    lastResult: String(data.last_result ?? data.lastResult ?? ''),
    plan: hasPlan
      ? {
          title: String(planData.title ?? ''),
          goal: String(planData.goal ?? ''),
          constraints: ((planData.constraints as unknown[]) ?? []).map((x) => String(x)),
          outOfScope: ((planData.out_of_scope ?? planData.outOfScope ?? []) as unknown[]).map((x) =>
            String(x)
          ),
          steps: ((planData.steps as Record<string, unknown>[]) ?? []).map((s) => ({
            id: String(s.id ?? ''),
            title: String(s.title ?? ''),
            action: String(s.action ?? ''),
            doneWhen: String(s.done_when ?? s.doneWhen ?? '')
          })),
          testCriteria: ((planData.test_criteria ?? planData.testCriteria ?? []) as unknown[]).map(
            (x) => String(x)
          ),
          openQuestions: (
            (planData.open_questions ?? planData.openQuestions ?? []) as Record<string, unknown>[]
          ).map((q) => ({
            id: String(q.id ?? ''),
            question: String(q.question ?? ''),
            why: String(q.why ?? ''),
            answer: String(q.answer ?? ''),
            options: ((q.options as unknown[]) ?? []).map((x) => String(x))
          })),
          rawText: String(planData.raw_text ?? planData.rawText ?? '')
        }
      : null
  }
}

export function parseScheduleTrigger(raw: Record<string, unknown>): ScheduleTriggerSpec {
  const kindRaw = String(raw.kind ?? 'event').toLowerCase()
  const kind: TriggerKind =
    kindRaw === 'interval' || kindRaw === 'datetime' ? (kindRaw as TriggerKind) : 'event'
  const unitRaw = String(raw.interval_unit ?? raw.intervalUnit ?? 'hours').toLowerCase()
  const intervalUnit: IntervalUnit =
    unitRaw === 'minutes' || unitRaw === 'days' ? (unitRaw as IntervalUnit) : 'hours'
  const weekdaysRaw = raw.weekdays ?? raw.active_days
  const weekdays = Array.isArray(weekdaysRaw)
    ? weekdaysRaw
        .map((day) => Number(day))
        .filter((day) => Number.isInteger(day) && day >= 0 && day <= 6)
    : []
  return {
    kind,
    message: String(raw.message ?? ''),
    intervalValue: Number(raw.interval_value ?? raw.intervalValue ?? 0) || 0,
    intervalUnit,
    condition: String(raw.condition ?? ''),
    at: String(raw.at ?? ''),
    once: Boolean(raw.once),
    weekdays,
    windowStart: String(raw.window_start ?? raw.windowStart ?? ''),
    windowEnd: String(raw.window_end ?? raw.windowEnd ?? '')
  }
}

export function parseScheduleDraft(raw: Record<string, unknown>): ScheduleDraft {
  const triggers = ((raw.triggers as Record<string, unknown>[]) ?? [])
    .filter((t) => t && typeof t === 'object')
    .map((t) => parseScheduleTrigger(t))
  return {
    name: String(raw.name ?? ''),
    goal: String(raw.goal ?? ''),
    summary: String(raw.summary ?? raw.description ?? raw.recommendation ?? ''),
    triggers
  }
}

function parseAgentRunItem(item: Record<string, unknown>, workflowId: string): AgentRunHistoryItem {
  return {
    runId: String(item.run_id ?? item.runId ?? item.id ?? ''),
    workflowId: String(item.workflow_id ?? item.workflowId ?? workflowId),
    status: String(item.status ?? ''),
    source: String(item.source ?? ''),
    message: String(item.message ?? ''),
    triggerKind: String(item.trigger_kind ?? item.triggerKind ?? ''),
    triggerReason: String(item.trigger_reason ?? item.triggerReason ?? ''),
    startedAt: String(item.started_at ?? item.startedAt ?? ''),
    finishedAt: String(item.finished_at ?? item.finishedAt ?? ''),
    summary: String(item.summary ?? item.answer ?? item.result ?? ''),
    answer: String(item.answer ?? item.summary ?? item.result ?? ''),
    agentWorkMs: Math.max(0, Number(item.agent_work_ms ?? item.agentWorkMs ?? 0) || 0),
    humanWaitMs: Math.max(0, Number(item.human_wait_ms ?? item.humanWaitMs ?? 0) || 0),
    openSegment: String(item.open_segment ?? item.openSegment ?? ''),
    openSegmentAt: String(item.open_segment_at ?? item.openSegmentAt ?? ''),
    calendarMeetings: parseCalendarMeetings(item.calendar_meetings ?? item.calendarMeetings)
  }
}

function parseCalendarMeetings(raw: unknown): AgentRunHistoryItem['calendarMeetings'] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((item) => ({
      title: String(item.title ?? item.subject ?? ''),
      start: String(item.start ?? item.start_at ?? ''),
      end: String(item.end ?? item.end_at ?? ''),
      mark: String(item.mark ?? item.color ?? 'keep'),
      reason: String(item.reason ?? item.note ?? '')
    }))
    .filter((item) => item.title && item.start)
}

export function scheduleTriggerToApi(spec: ScheduleTriggerSpec): Record<string, unknown> {
  return {
    kind: spec.kind,
    message: spec.message,
    interval_value: spec.intervalValue,
    interval_unit: spec.intervalUnit,
    condition: spec.condition,
    at: spec.at,
    once: spec.once,
    weekdays: spec.weekdays ?? [],
    window_start: spec.windowStart ?? '',
    window_end: spec.windowEnd ?? ''
  }
}

export function scheduleDraftToApi(draft: ScheduleDraft): Record<string, unknown> {
  return {
    name: draft.name,
    goal: draft.goal,
    triggers: draft.triggers.map((t) => scheduleTriggerToApi(t))
  }
}

function parseKpiSide(raw: Record<string, unknown>): KpiSide {
  const value = raw.value
  return {
    label: String(raw.label ?? ''),
    value: value === null || value === undefined ? null : (value as number | string),
    unit: String(raw.unit ?? ''),
    description: String(raw.description ?? '')
  }
}

function parseKpiMethod(raw: Record<string, unknown>): KpiMethod {
  const schedule = asRecord(raw.schedule)
  const hasSchedule = Boolean(raw.schedule && typeof raw.schedule === 'object')
  return {
    how: String(raw.how ?? ''),
    when: String(raw.when ?? ''),
    planUpdate: String(raw.plan_update ?? raw.planUpdate ?? ''),
    factUpdate: String(raw.fact_update ?? raw.factUpdate ?? ''),
    percentFormula: String(raw.percent_formula ?? raw.percentFormula ?? ''),
    planExplanation: String(raw.plan_explanation ?? raw.planExplanation ?? ''),
    factExplanation: String(raw.fact_explanation ?? raw.factExplanation ?? ''),
    scoreExplanation: String(raw.score_explanation ?? raw.scoreExplanation ?? ''),
    system: String(raw.system ?? ''),
    greenMin: Number(raw.green_min ?? raw.greenMin ?? 90) || 90,
    yellowMin: Number(raw.yellow_min ?? raw.yellowMin ?? 70) || 70,
    schedule: hasSchedule
      ? {
          kind: String(schedule.kind ?? ''),
          intervalSeconds: Number(schedule.interval_seconds ?? schedule.intervalSeconds ?? 0) || 0,
          at: String(schedule.at ?? '')
        }
      : null
  }
}

export function parseKpiTile(raw: Record<string, unknown>): KpiTile {
  const measure = asRecord(raw.measure)
  const hasMeasure = Boolean(raw.measure && typeof raw.measure === 'object')
  const method = asRecord(raw.method)
  const hasMethod = Boolean(raw.method && typeof raw.method === 'object')
  const score = raw.score_percent ?? raw.scorePercent
  return {
    id: String(raw.id ?? ''),
    name: String(raw.name ?? ''),
    plan: parseKpiSide(asRecord(raw.plan)),
    fact: parseKpiSide(asRecord(raw.fact)),
    measure: hasMeasure
      ? {
          kind: String(measure.kind ?? ''),
          params: asRecord(measure.params),
          formula: String(measure.formula ?? '')
        }
      : null,
    scorePercent: score === null || score === undefined ? null : Number(score),
    color: String(raw.color ?? ''),
    updatedAt: String(raw.updated_at ?? raw.updatedAt ?? ''),
    nextRunAt: String(raw.next_run_at ?? raw.nextRunAt ?? ''),
    evidence: String(raw.evidence ?? ''),
    method: hasMethod ? parseKpiMethod(method) : null
  }
}

export function intervalSecondsFromUnit(value: number, unit: IntervalUnit): number {
  const amount = Math.max(0, Number(value) || 0)
  if (unit === 'minutes') return Math.round(amount * 60)
  if (unit === 'days') return Math.round(amount * 86400)
  return Math.round(amount * 3600)
}

export function kpiFromRecord(record: WorkflowRecord | null | undefined): AgentKpi | null {
  if (!record) return null
  const local = record.localRun ?? {}
  return parseAgentKpi(asRecord((local as Record<string, unknown>).kpi))
}

export function scheduleDraftFromRecord(
  record: WorkflowRecord | null | undefined
): ScheduleDraft | null {
  if (!record) return null
  const local = record.localRun ?? {}
  const raw = (local as Record<string, unknown>).schedule_draft
  if (!raw || typeof raw !== 'object') return null
  return parseScheduleDraft(asRecord(raw))
}

export function parsePositionOrchestrator(raw: Record<string, unknown> | null | undefined): PositionOrchestrator {
  const data = raw && typeof raw === 'object' ? raw : {}
  const tiles = ((data.tiles as Record<string, unknown>[]) ?? [])
    .filter((item) => item && typeof item === 'object')
    .map((item) => parseKpiTile(item))
  const agents = ((data.agents as Record<string, unknown>[]) ?? [])
    .filter((item) => item && typeof item === 'object')
    .map((item) => ({
      id: String(item.id ?? ''),
      title: String(item.title ?? ''),
      goal: String(item.goal ?? ''),
      steps: Array.isArray(item.steps) ? (item.steps as Array<Record<string, unknown>>) : []
    }))
  const user = asRecord(data.user)
  return {
    status: String(data.status ?? 'empty'),
    locked: Boolean(data.locked),
    summary: String(data.summary ?? ''),
    tiles,
    sourceFingerprint: String(data.source_fingerprint ?? data.sourceFingerprint ?? ''),
    currentFingerprint: String(data.current_fingerprint ?? data.currentFingerprint ?? ''),
    sourceAgentIds: Array.isArray(data.source_agent_ids)
      ? (data.source_agent_ids as unknown[]).map((item) => String(item))
      : [],
    needsForm: Boolean(data.needs_form ?? data.needsForm),
    needsCalc: Boolean(data.needs_calc ?? data.needsCalc),
    dueTileIds: Array.isArray(data.due_tile_ids)
      ? (data.due_tile_ids as unknown[]).map((item) => String(item))
      : [],
    sdkAgentId: String(data.sdk_agent_id ?? data.sdkAgentId ?? ''),
    formedAt: String(data.formed_at ?? data.formedAt ?? ''),
    formPrompt: String(data.form_prompt ?? data.formPrompt ?? ''),
    calcPrompt: String(data.calc_prompt ?? data.calcPrompt ?? ''),
    agents,
    user: {
      id: String(user.id ?? ''),
      fio: String(user.fio ?? ''),
      position: String(user.position ?? '')
    }
  }
}

export function parseAgentKpi(raw: Record<string, unknown> | null | undefined): AgentKpi | null {
  if (!raw || typeof raw !== 'object') return null
  const tiles = ((raw.tiles as Record<string, unknown>[]) ?? [])
    .filter((t) => t && typeof t === 'object')
    .map((t) => parseKpiTile(t))
  if (tiles.length === 0 && !raw.summary) return null
  return {
    status: String(raw.status ?? ''),
    generatedAt: String(raw.generated_at ?? raw.generatedAt ?? ''),
    summary: String(raw.summary ?? ''),
    title: String(raw.title ?? ''),
    workflowId: String(raw.workflow_id ?? raw.workflowId ?? ''),
    tiles
  }
}

export function passportToApi(passport: AgentPassport): Record<string, unknown> {
  return {
    name: passport.name,
    goal: passport.goal,
    trigger: passport.trigger,
    receives: passport.receives,
    checks: passport.checks,
    decisions: passport.decisions,
    can_autonomous: passport.canAutonomous,
    needs_human_approval: passport.needsHumanApproval,
    forbidden: passport.forbidden,
    result: passport.result,
    missing_fields: passport.missingFields,
    questions: passport.questions,
    source: passport.source,
    text: passport.text,
    autonomy_level: passport.autonomyLevel
  }
}

export function notesFromPassport(session: PassportSession): string {
  const p = session.passport
  if (p.text.trim()) return p.text.trim()
  return [
    `ИИ-агент: ${p.name || session.bpName || '—'}`,
    `Цель: ${p.goal || '—'}`,
    `Триггер: ${p.trigger || '—'}`,
    `Получает: ${p.receives || '—'}`,
    `Проверяет: ${p.checks || '—'}`,
    `Принимает решения: ${p.decisions || '—'}`,
    `Может самостоятельно: ${p.canAutonomous || '—'}`,
    `Требует подтверждения человека: ${p.needsHumanApproval || '—'}`,
    `Не может: ${p.forbidden || '—'}`,
    `Результат: ${p.result || '—'}`
  ].join('\n')
}

export function suggestionsFromRoleMatch(roleMatch: RoleMatchResult): AgentSuggestion[] {
  const functions =
    roleMatch.functions.length > 0
      ? roleMatch.functions
      : roleMatch.matches
          .filter((item) => item.status !== 'rejected')
          .map((item) => item.function)
          .filter((item): item is RoleFunction => item !== null)
  const seen = new Set<string>()
  const out: AgentSuggestion[] = []
  functions.forEach((fn, index) => {
    const key = fn.functionId || `${fn.action}:${fn.object}` || String(index)
    if (seen.has(key)) return
    seen.add(key)
    const titleBase = (fn.title.split('→', 1)[0] || '').trim()
    const title =
      titleBase ||
      [fn.action, fn.object].filter(Boolean).join(' ') ||
      `бизнес-процесса ${index + 1}`
    out.push({
      agentId: `agent-suggestion-${String(index + 1).padStart(3, '0')}`,
      title: `ИИ-агент: ${title}`.slice(0, 180),
      description: fn.explanation,
      regulationId: roleMatch.regulationId,
      roleMatchRunId: roleMatch.runId,
      functionId: fn.functionId,
      sourceBlockId: fn.targetBlockId
    })
  })
  return out
}


export type UnauthorizedHandler = (message: string, status: number) => void

export type SedDeadlineTone = 'overdue' | 'soon' | 'normal'

export type SedTodayTask = {
  id: string
  document_id: string
  title: string
  kind: string
  state: string
  tab: string
  plan_due_at: string
  tone: SedDeadlineTone
  can_accept: boolean
}

export type SedTodayNote = {
  id: string
  title: string
  body: string
  document_id: string
  unread: boolean
}

export type SedTodaySummary = {
  new_count: number
  overdue_count: number
  total_to_me: number
  pending_confirm: number
  on_control: number
  from_me: number
}

export type SedTodayPayload = {
  ok: boolean
  detail: string
  summary: SedTodaySummary
  tasks: SedTodayTask[]
  notifications: SedTodayNote[]
}

export type SedSearchHit = {
  id: string
  title: string
  reg_number?: string
  status?: string
}

export function emptySedSummary(): SedTodaySummary {
  return {
    new_count: 0,
    overdue_count: 0,
    total_to_me: 0,
    pending_confirm: 0,
    on_control: 0,
    from_me: 0
  }
}

const FIO_SUGGEST_CACHE_MS = 120_000
const fioSuggestCache = new Map<string, { at: number; items: string[] }>()

export class ApiClient {
  private token: string | null = null
  private unauthorizedHandler: UnauthorizedHandler | null = null

  setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
    this.unauthorizedHandler = handler
  }

  setToken(token: string | null): void {
    this.token = token
  }

  /** In-memory JWT; falls back to remembered session (survives Vite HMR). */
  private resolveToken(): string | null {
    const memory = (this.token || '').trim()
    if (memory) return memory
    const stored = (loadSession()?.accessToken || '').trim()
    if (stored) {
      this.token = stored
      return stored
    }
    return null
  }

  getToken(): string | null {
    return this.resolveToken()
  }

  private async request<T = unknown>(
    method: string,
    path: string,
    opts: { body?: unknown; params?: Params; timeoutMs?: number } = {}
  ): Promise<T> {
    const res = await window.api.request<T>({
      method,
      path,
      body: opts.body,
      params: opts.params,
      token: this.resolveToken(),
      timeoutMs: opts.timeoutMs
    })
    if (!res.ok) {
      const message = res.error || 'Ошибка backend'
      const status = res.status
      if (status === 401 && this.unauthorizedHandler) {
        this.unauthorizedHandler(message, status)
      }
      throw new ApiError(message, status)
    }
    return (res.data ?? ({} as T)) as T
  }

  // ---------- Auth ----------
  async createDesktopHandoff(): Promise<{ code: string; url: string }> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/auth/desktop-handoff', {
      timeoutMs: 30_000
    })
    const code = String(data.code || '').trim()
    const url = String(data.url || '').trim()
    if (!code || !url) throw new ApiError('Сервер не выдал код входа в конструктор')
    return { code, url }
  }

  async login(fio: string, password: string): Promise<LoginResult> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/auth/login', {
      body: { fio, password, client: 'orchestrator' },
      timeoutMs: 120_000
    })
    const token = String(data.access_token ?? '')
    this.token = token
    return { accessToken: token, user: parseUser((data.user as Record<string, unknown>) ?? {}) }
  }

  async getUiPrefs(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/me/ui', { timeoutMs: 15_000 })
  }

  async patchUiPrefs(body: Record<string, unknown>): Promise<void> {
    await this.request('PATCH', '/api/v1/me/ui', { body, timeoutMs: 15_000 })
  }

  async me(timeoutMs = 15_000): Promise<UserProfile> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/auth/me', {
      timeoutMs
    })
    return parseUser(data)
  }

  /** onlyShown: same people as the 1C login dialog ("Показывать в списке выбора"). */
  async searchUsers(search = '', limit?: number, onlyShown = false): Promise<string[]> {
    const key = `${search.trim().toLowerCase()}|${limit ?? ''}|${onlyShown ? 1 : 0}`
    const cached = fioSuggestCache.get(key)
    if (cached && Date.now() - cached.at < FIO_SUGGEST_CACHE_MS) {
      return cached.items
    }
    try {
      const params: Record<string, string> = {}
      if (search.trim()) params.search = search
      if (limit) params.limit = String(limit)
      if (onlyShown) params.only_shown = 'true'
      const data = await this.request<{ items?: unknown[] }>('GET', '/api/v1/auth/users', {
        params: Object.keys(params).length ? params : undefined,
        timeoutMs: limit ? 120_000 : 25_000
      })
      const items = (data.items ?? []).map((x) => String(x))
      fioSuggestCache.set(key, { at: Date.now(), items })
      return items
    } catch {
      return cached?.items ?? []
    }
  }

  // ---------- Regulations ----------
  async uploadRegulation(filePath: string): Promise<RegulationParseResult> {
    const res = await window.api.upload<Record<string, unknown>>({
      endpoint: '/api/v1/regulations/upload',
      filePath,
      token: this.resolveToken(),
      timeoutMs: 420_000
    })
    if (!res.ok) throw new ApiError(res.error || 'Ошибка распознавания', res.status)
    return parseRegulation(res.data ?? {})
  }

  async startRegulationCreation(): Promise<RegulationCreationSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      '/api/v1/regulation-creation/sessions',
      { timeoutMs: 120_000 }
    )
    return parseCreationSession(data)
  }

  async getRegulationCreationSession(draftId: string): Promise<RegulationCreationSession> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/regulation-creation/sessions/${draftId}`,
      { timeoutMs: 60_000 }
    )
    return parseCreationSession(data)
  }

  async sendRegulationCreationMessage(
    draftId: string,
    message: string
  ): Promise<RegulationCreationSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/regulation-creation/sessions/${draftId}/messages`,
      { body: { message }, timeoutMs: 600_000 }
    )
    return parseCreationSession(data)
  }

  async streamRegulationCreationMessage(
    draftId: string,
    message: string,
    filePaths: string[],
    onEvent: (event: StreamEvent) => void
  ): Promise<RegulationCreationSession> {
    const unsubscribe = window.api.onStreamEvent((payload) => {
      const type = String(payload.type || '')
      if (type === 'session') return
      onEvent({
        type,
        text: String(payload.text || payload.message || ''),
        message: String(payload.message || ''),
        tool: String(payload.tool || '')
      })
    })
    try {
      const hasFiles = Array.isArray(filePaths) && filePaths.length > 0
      const res = await window.api.stream<Record<string, unknown>>({
        method: 'POST',
        path: `/api/v1/regulation-creation/sessions/${draftId}/messages/stream`,
        body: hasFiles ? undefined : { message },
        filePaths: hasFiles ? filePaths : undefined,
        extraFields: hasFiles ? { message } : undefined,
        token: this.resolveToken()
      })
      if (!res.ok) throw new ApiError(res.error || 'Ошибка потока регламента', res.status)
      return parseCreationSession(res.data ?? {})
    } finally {
      unsubscribe()
    }
  }

  async terminateRegulationCreationSessions(): Promise<void> {
    try {
      await this.request('POST', '/api/v1/regulation-creation/sessions/terminate-active', {
        timeoutMs: 30_000
      })
    } catch {
      /* ignore */
    }
  }

  // ---------- Workflows / board ----------
  async listWorkflows(): Promise<WorkflowListItem[]> {
    const data = await this.request<unknown>('GET', '/api/v1/workflows')
    return parseWorkflowList(data)
  }

  async getWorkflowBoard(params?: {
    window_from?: string
    window_to?: string
    workflow_id?: string
  }): Promise<WorkflowBoard> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/workflows/board', {
      params,
      timeoutMs: 45_000
    })
    return parseBoard(data)
  }

  async createTimedTrigger(workflowId: string, at: string, message = ''): Promise<void> {
    await this.request('POST', '/api/v1/triggers', {
      body: { workflow_id: workflowId, at, once: true, message: message.trim() },
      timeoutMs: 30_000
    })
  }

  async cancelTrigger(triggerId: string): Promise<void> {
    await this.request('POST', `/api/v1/triggers/${triggerId}/cancel`, { timeoutMs: 30_000 })
  }

  async listTriggers(): Promise<
    Array<{ id: string; workflowId: string; enabled: boolean }>
  > {
    const data = await this.request<{ items?: Record<string, unknown>[] }>('GET', '/api/v1/triggers', {
      timeoutMs: 30_000
    })
    return (data.items ?? [])
      .filter((item) => item && typeof item === 'object')
      .map((item) => ({
        id: String(item.id ?? ''),
        workflowId: String(item.workflow_id ?? item.workflowId ?? ''),
        enabled: item.enabled !== false
      }))
      .filter((item) => item.id)
  }

  async applyPublishedSchedule(workflowId: string, draft: ScheduleDraft): Promise<void> {
    await this.persistScheduleDraft(workflowId, draft)
    const existing = await this.listTriggers()
    for (const item of existing) {
      if (item.workflowId !== workflowId || !item.enabled) continue
      await this.cancelTrigger(item.id)
    }
    for (const spec of draft.triggers) {
      await this.createTriggerFromSpec(workflowId, {
        ...spec,
        message: (spec.message || draft.goal || '').trim()
      })
    }
  }

  async skipTriggerSlot(triggerId: string, at: string): Promise<void> {
    await this.request('POST', `/api/v1/triggers/${triggerId}/skip-slot`, {
      body: { at },
      timeoutMs: 30_000
    })
  }

  async deleteWorkflow(workflowId: string): Promise<void> {
    await this.request('DELETE', `/api/v1/workflows/${workflowId}`, { timeoutMs: 60_000 })
  }

  async listAgentLibrary(): Promise<{
    catalog: Record<string, unknown>[]
    adopted: Record<string, unknown>[]
  }> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/agents/library', {
      timeoutMs: 12_000
    })
    const catalog = Array.isArray(data.catalog) ? (data.catalog as Record<string, unknown>[]) : []
    const adopted = Array.isArray(data.adopted) ? (data.adopted as Record<string, unknown>[]) : []
    return { catalog, adopted }
  }

  async adoptAgentFromLibrary(sourceWorkflowId: string): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/agents/library/${encodeURIComponent(sourceWorkflowId)}/adopt`,
      { timeoutMs: 120_000 }
    )
  }

  async stopWorkflowAutoRun(workflowId: string): Promise<void> {
    await this.request('POST', `/api/v1/workflows/${workflowId}/stop-auto-run`, {
      timeoutMs: 30_000
    })
  }

  async resumeWorkflowAutoRun(workflowId: string): Promise<void> {
    await this.request('POST', `/api/v1/workflows/${workflowId}/resume-auto-run`, {
      timeoutMs: 30_000
    })
  }

  async proposeScheduleDraft(workflowId: string): Promise<ScheduleDraft> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/workflows/${workflowId}/schedule-draft`,
      { timeoutMs: 90_000 }
    )
    return parseScheduleDraft(data ?? {})
  }

  async listAgentRuns(workflowId: string): Promise<AgentRunHistoryItem[]> {
    const data = await this.request<Record<string, unknown>[] | { items?: Record<string, unknown>[] }>(
      'GET',
      `/api/v1/workflows/${workflowId}/runs`,
      { timeoutMs: 60_000 }
    )
    const items = Array.isArray(data) ? data : (data.items ?? [])
    return (items as Record<string, unknown>[])
      .filter((item) => item && typeof item === 'object')
      .map((item) => parseAgentRunItem(item, workflowId))
  }

  async listAgentDrafts(): Promise<AgentDraft[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>(
      'GET',
      '/api/v1/agents/drafts',
      { timeoutMs: 60_000 }
    )
    return ((data.items ?? []) as Record<string, unknown>[]).map(parseDraft)
  }

  async extractRegulationFunctions(
    regulationId: string,
    position: string,
    department: string
  ): Promise<RoleMatchResult> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/regulations/${regulationId}/function-extraction`,
      { body: { position, department }, timeoutMs: 420_000 }
    )
    return parseRoleMatch(data)
  }

  async decideRoleMatch(
    regulationId: string,
    runId: string,
    matchId: string,
    status: string
  ): Promise<RoleMatchResult> {
    const data = await this.request<Record<string, unknown>>(
      'PATCH',
      `/api/v1/regulations/${regulationId}/role-matches/${runId}/${matchId}`,
      { body: { status }, timeoutMs: 60_000 }
    )
    return parseRoleMatch(data)
  }

  async createAgentDraft(regulationId: string, roleMatchRunId: string): Promise<AgentDraft> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/regulations/${regulationId}/role-matches/${roleMatchRunId}/draft`,
      { timeoutMs: 120_000 }
    )
    return parseDraft(data)
  }

  async ensureDraftReadiness(draftId: string): Promise<AgentDraft> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/agents/drafts/${draftId}/readiness`,
      { timeoutMs: 180_000 }
    )
    return parseDraft(data)
  }

  async updateAgentDraftStatus(draftId: string, status: string): Promise<AgentDraft> {
    const data = await this.request<Record<string, unknown>>(
      'PATCH',
      `/api/v1/agents/drafts/${draftId}/status`,
      { body: { status }, timeoutMs: 60_000 }
    )
    return parseDraft(data)
  }

  async getAgentDraft(draftId: string): Promise<AgentDraft> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/agents/drafts/${draftId}`,
      { timeoutMs: 60_000 }
    )
    return parseDraft(data)
  }

  async uploadAgentDraftFiles(
    draftId: string,
    filePaths: string[],
    functionId = ''
  ): Promise<AgentDraftFile[]> {
    const uploaded: AgentDraftFile[] = []
    for (const filePath of filePaths) {
      const res = await window.api.upload<Record<string, unknown>>({
        endpoint: `/api/v1/agents/drafts/${draftId}/files`,
        filePath,
        fieldName: 'files',
        token: this.resolveToken(),
        extraFields: functionId ? { functionId } : undefined,
        timeoutMs: 180_000
      })
      if (!res.ok) throw new ApiError(res.error || 'Не удалось прикрепить файл', res.status)
      const files = ((res.data?.files as Record<string, unknown>[]) ?? []).map(parseDraftFile)
      uploaded.splice(0, uploaded.length, ...files)
    }
    return uploaded
  }

  async createQuestionChat(draftId: string, questionId: string): Promise<QuestionChatSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/agents/drafts/${draftId}/questions/${questionId}/chat`,
      { timeoutMs: 120_000 }
    )
    return parseQuestionChat(data)
  }

  async latestQuestionChat(draftId: string): Promise<QuestionChatSession> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/agents/drafts/${draftId}/chat/latest`,
      { timeoutMs: 60_000 }
    )
    return parseQuestionChat(data)
  }

  async sendQuestionChatMessage(
    draftId: string,
    questionId: string,
    message: string
  ): Promise<QuestionChatSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/agents/drafts/${draftId}/questions/${questionId}/chat/messages`,
      { body: { message }, timeoutMs: 180_000 }
    )
    return parseQuestionChat(data)
  }

  async draftPassportFromSuggestion(
    suggestion: AgentSuggestion,
    draftId = '',
    agentId = ''
  ): Promise<PassportSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      '/api/v1/regulations/passport/draft-from-suggestion',
      {
        body: {
          regulationId: suggestion.regulationId,
          roleMatchRunId: suggestion.roleMatchRunId,
          functionId: suggestion.functionId,
          agentTitle: suggestion.title,
          agentDescription: suggestion.description,
          draftId,
          agentId
        },
        timeoutMs: 180_000
      }
    )
    return parsePassportSession(data)
  }

  async completePassport(
    session: PassportSession,
    answers: Record<string, string>,
    suggestion: AgentSuggestion,
    draftId = '',
    agentId = ''
  ): Promise<PassportSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      '/api/v1/regulations/passport/complete',
      {
        body: {
          passport: passportToApi(session.passport),
          answers: {},
          field_updates: answers,
          bp_name: session.bpName,
          excerpt: session.excerpt,
          functions: session.functions.map((item) => ({
            name: item.name,
            description: item.description,
            action_level: item.actionLevel,
            requires_human_approval: item.requiresHumanApproval,
            automation_kind: item.automationKind
          })),
          draftId: draftId || session.draftId,
          agentId,
          functionId: suggestion.functionId,
          regulationId: suggestion.regulationId,
          roleMatchRunId: suggestion.roleMatchRunId,
          qaHistory: session.qaHistory
        },
        timeoutMs: 180_000
      }
    )
    return parsePassportSession(data)
  }

  async createWorkflow(notes: string, draftId = ''): Promise<WorkflowRecord> {
    const res = await window.api.createWorkflow<Record<string, unknown>>({
      notes,
      draftId,
      token: this.resolveToken()
    })
    if (!res.ok) throw new ApiError(res.error || 'Ошибка создания workflow', res.status)
    return parseWorkflow(res.data ?? {})
  }

  async getWorkflow(workflowId: string): Promise<WorkflowRecord> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/workflows/${workflowId}`,
      { timeoutMs: 60_000 }
    )
    return parseWorkflow(data)
  }

  async updateWorkflowLocalRun(
    workflowId: string,
    localRun: Record<string, unknown>
  ): Promise<WorkflowRecord> {
    const data = await this.request<Record<string, unknown>>(
      'PATCH',
      `/api/v1/workflows/${workflowId}/local-run`,
      { body: { local_run: localRun }, timeoutMs: 60_000 }
    )
    return parseWorkflow(data)
  }

  async confirmWorkflowKpi(workflowId: string): Promise<WorkflowRecord> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/workflows/${workflowId}/kpi/confirm`,
      { timeoutMs: 180_000 }
    )
    return parseWorkflow(data)
  }

  streamGenerateWorkflowKpi(
    workflowId: string,
    onEvent: (event: StreamEvent) => void
  ): Promise<WorkflowRecord> {
    return this.streamWorkflow(`/api/v1/workflows/${workflowId}/kpi/generate/stream`, onEvent)
  }

  async persistScheduleDraft(workflowId: string, draft: ScheduleDraft): Promise<WorkflowRecord> {
    const current = await this.getWorkflow(workflowId)
    const merged: Record<string, unknown> = {
      ...(current.localRun ?? {}),
      schedule_draft: scheduleDraftToApi(draft)
    }
    return this.updateWorkflowLocalRun(workflowId, merged)
  }

  async getWorkflowKpi(workflowId: string): Promise<AgentKpi | null> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/workflows/${workflowId}/kpi`,
      { timeoutMs: 60_000 }
    )
    return parseAgentKpi(data ?? {})
  }

  async calculateWorkflowKpi(workflowId: string): Promise<AgentKpi | null> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/workflows/${workflowId}/kpi/calculate`,
      { timeoutMs: 180_000 }
    )
    return parseAgentKpi(data ?? {})
  }

  async getOrchestrator(): Promise<PositionOrchestrator> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/orchestrator/me', {
      timeoutMs: 60_000
    })
    return parsePositionOrchestrator(data ?? {})
  }

  async ensureOrchestrator(mode: 'form' | 'calc'): Promise<PositionOrchestrator> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/orchestrator/ensure', {
      body: { mode },
      timeoutMs: 60_000
    })
    return parsePositionOrchestrator(data ?? {})
  }

  async createTriggerFromSpec(workflowId: string, spec: ScheduleTriggerSpec): Promise<void> {
    if (spec.kind === 'interval') {
      await this.createTrigger({
        workflowId,
        message: spec.message,
        intervalSeconds: intervalSecondsFromUnit(spec.intervalValue, spec.intervalUnit),
        once: false,
        activeDays: spec.weekdays ?? [],
        windowStart: spec.windowStart ?? '',
        windowEnd: spec.windowEnd ?? ''
      })
      return
    }
    if (spec.kind === 'event') {
      await this.createTrigger({
        workflowId,
        message: spec.message,
        condition: spec.condition,
        once: Boolean(spec.once)
      })
      return
    }
    await this.createTrigger({
      workflowId,
      message: spec.message,
      at: spec.at,
      once: Boolean(spec.once)
    })
  }

  async createTrigger(spec: {
    workflowId: string
    message?: string
    once?: boolean
    at?: string
    intervalSeconds?: number
    condition?: string
    activeDays?: number[]
    windowStart?: string
    windowEnd?: string
  }): Promise<void> {
    const body: Record<string, unknown> = {
      workflow_id: spec.workflowId,
      message: (spec.message || '').trim(),
      once: Boolean(spec.once)
    }
    if (spec.at) body.at = spec.at
    if (spec.intervalSeconds) {
      body.interval_seconds = spec.intervalSeconds
      body.once = false
    }
    if (spec.condition) body.condition = spec.condition.trim()
    if (spec.activeDays && spec.activeDays.length) body.active_days = spec.activeDays
    if (spec.windowStart) body.window_start = spec.windowStart
    if (spec.windowEnd) body.window_end = spec.windowEnd
    await this.request('POST', '/api/v1/triggers', { body, timeoutMs: 30_000 })
  }

  async getAgentRunDetail(
    workflowId: string,
    runId: string
  ): Promise<{ item: AgentRunHistoryItem; events: AgentRunnerEvent[] }> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/workflows/${workflowId}/runs/${runId}`,
      { timeoutMs: 60_000 }
    )
    const rawEvents = Array.isArray(data.events) ? (data.events as Record<string, unknown>[]) : []
    const events: AgentRunnerEvent[] = rawEvents
      .filter((item) => item && typeof item === 'object')
      .map((item) => ({
        type: String(item.type ?? ''),
        text:
          item.text != null
            ? String(item.text)
            : item.answer != null
              ? String(item.answer)
              : undefined,
        message: item.message != null ? String(item.message) : undefined,
        answer: item.answer != null ? String(item.answer) : undefined,
        tool: item.tool != null ? String(item.tool) : undefined,
        title: item.title != null ? String(item.title) : undefined,
        requestId:
          item.requestId != null
            ? String(item.requestId)
            : item.request_id != null
              ? String(item.request_id)
              : undefined,
        arguments: (item.arguments as Record<string, unknown>) || undefined,
        result: item.result,
        ok: item.ok == null ? undefined : Boolean(item.ok),
        skipped: item.skipped == null ? undefined : Boolean(item.skipped),
        confirmOnly:
          item.confirm_only == null && item.confirmOnly == null
            ? undefined
            : Boolean(item.confirm_only ?? item.confirmOnly),
        error: item.error != null ? String(item.error) : undefined,
        status: item.status != null ? String(item.status) : undefined,
        question: item.question != null ? String(item.question) : undefined
      }))
    return {
      item: parseAgentRunItem({ ...data, id: data.run_id ?? data.runId ?? data.id ?? runId }, workflowId),
      events
    }
  }

  async getCalendarOverlay(workflowId: string): Promise<AgentRunHistoryItem['calendarMeetings']> {
    try {
      const data = await this.request<{ items?: Record<string, unknown>[] }>(
        'GET',
        '/api/v1/calendar/overlays',
        { timeoutMs: 20_000, params: { workflow_id: workflowId } }
      )
      const first = (data.items ?? []).find((item) => item && typeof item === 'object')
      return parseCalendarMeetings(first?.meetings)
    } catch {
      return []
    }
  }

  async finishLocalAgentRun(
    workflowId: string,
    runId: string,
    opts: { status: string; answer?: string }
  ): Promise<void> {
    await this.request('POST', `/api/v1/workflows/${workflowId}/runs/${runId}/finish`, {
      body: {
        status: opts.status,
        answer: opts.answer || '',
        events: [],
        message: ''
      },
      timeoutMs: 30_000
    })
  }

  async streamWorkflow(
    path: string,
    onEvent: (event: StreamEvent) => void,
    body?: unknown
  ): Promise<WorkflowRecord> {
    const unsubscribe = window.api.onStreamEvent((payload) => {
      const type = String(payload.type || '')
      const text = String(payload.text || payload.message || '')
      onEvent({ type, text, message: String(payload.message || ''), tool: String(payload.tool || '') })
    })
    try {
      const res = await window.api.stream<Record<string, unknown>>({
        method: 'POST',
        path,
        body,
        token: this.resolveToken()
      })
      if (!res.ok) throw new ApiError(res.error || 'Ошибка потока workflow', res.status)
      return parseWorkflow(res.data ?? {})
    } finally {
      unsubscribe()
    }
  }

  streamPlanWorkflow(workflowId: string, onEvent: (event: StreamEvent) => void): Promise<WorkflowRecord> {
    return this.streamWorkflow(`/api/v1/workflows/${workflowId}/plan/stream`, onEvent)
  }

  streamDemoWorkflow(workflowId: string, onEvent: (event: StreamEvent) => void): Promise<WorkflowRecord> {
    return this.streamWorkflow(`/api/v1/workflows/${workflowId}/demo/stream`, onEvent)
  }

  streamClarifyWorkflow(
    workflowId: string,
    answers: Record<string, string>,
    onEvent: (event: StreamEvent) => void
  ): Promise<WorkflowRecord> {
    return this.streamWorkflow(`/api/v1/workflows/${workflowId}/clarify/stream`, onEvent, {
      answers
    })
  }

  // ---------- Files ----------
  async listPlatformFiles(): Promise<WorkflowFileItem[]> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/workflows/files', {
      timeoutMs: 20_000
    })
    const raw = (data.files as Record<string, unknown>[]) ?? []
    return raw.map(parsePlatformFile)
  }

  async listWorkflowFiles(workflowId: string, runId = ''): Promise<WorkflowFileItem[]> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/workflows/${workflowId}/files`,
      { timeoutMs: 120_000, params: runId ? { run_id: runId } : undefined }
    )
    const userFiles = (data.user_files as Record<string, unknown>[]) ?? []
    const agentFiles = (data.agent_files as Record<string, unknown>[]) ?? []
    const runAttachments = (data.run_attachments as Record<string, unknown>[]) ?? []
    // Tag bucket when API omits source so callers can filter agent_files vs user uploads.
    return [
      ...userFiles.map((item) =>
        parsePlatformFile({ ...item, workflow_id: workflowId, source: item.source ?? 'user' })
      ),
      ...agentFiles.map((item) =>
        parsePlatformFile({ ...item, workflow_id: workflowId, source: item.source ?? 'agent' })
      ),
      ...runAttachments.map((item) =>
        parsePlatformFile({
          ...item,
          workflow_id: workflowId,
          source: item.source ?? 'attachment'
        })
      )
    ]
  }

  async uploadWorkflowFiles(workflowId: string, filePaths: string[]): Promise<WorkflowFileItem[]> {
    let latest: WorkflowFileItem[] = []
    for (const filePath of filePaths) {
      const res = await window.api.upload<Record<string, unknown>>({
        endpoint: `/api/v1/workflows/${workflowId}/files`,
        filePath,
        fieldName: 'files',
        token: this.resolveToken(),
        timeoutMs: 180_000
      })
      if (!res.ok) throw new ApiError(res.error || 'Не удалось загрузить файл', res.status)
      const userFiles = (res.data?.user_files as Record<string, unknown>[]) ?? []
      const agentFiles = (res.data?.agent_files as Record<string, unknown>[]) ?? []
      const runAttachments = (res.data?.run_attachments as Record<string, unknown>[]) ?? []
      latest = [...userFiles, ...agentFiles, ...runAttachments].map((item) =>
        parsePlatformFile({ ...item, workflow_id: workflowId })
      )
    }
    return latest
  }

  /** Временные вложения запуска на сервере: по их id серверные инструменты (audio.transcribe) находят файл. */
  async uploadRunAttachments(workflowId: string, runId: string, filePaths: string[]): Promise<WorkflowFileItem[]> {
    let latest: WorkflowFileItem[] = []
    for (const filePath of filePaths) {
      const res = await window.api.upload<Record<string, unknown>>({
        endpoint: `/api/v1/workflows/${encodeURIComponent(workflowId)}/runs/${encodeURIComponent(runId)}/attachments`,
        filePath,
        fieldName: 'files',
        token: this.resolveToken(),
        timeoutMs: 600_000
      })
      if (!res.ok) throw new ApiError(res.error || 'Не удалось загрузить файл на сервер', res.status)
      const stored = (res.data?.run_attachments as Record<string, unknown>[]) ?? []
      latest = stored.map((item) => parsePlatformFile({ ...item, workflow_id: workflowId }))
    }
    return latest
  }

  // ---------- Notifications ----------
  async listChatThreads(search = ''): Promise<ChatThread[]> {
    try {
      const data = await this.request<{ items?: Record<string, unknown>[] }>(
        'GET',
        '/api/v1/chat/threads',
        { params: search ? { search } : undefined }
      )
      return (data.items ?? []).map(parseChatThread)
    } catch {
      return []
    }
  }

  async listChatMessages(threadId: string): Promise<ChatMessage[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>(
      'GET',
      `/api/v1/chat/threads/${threadId}/messages`
    )
    return (data.items ?? []).map(parseChatMessage)
  }

  async listChatPeerTasks(peerId: string): Promise<Array<{
    id: string
    kind: string
    text: string
    due: string
    number: string
    refKey: string
    docflowTaskId: string
    statusLabel: string
    role: 'author' | 'executor'
    reported: boolean
  }>> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>(
      'GET',
      `/api/v1/chat/peers/${encodeURIComponent(peerId)}/tasks`
    )
    return (data.items ?? []).map((item) => ({
      id: String(item.id ?? ''),
      kind: String(item.kind ?? ''),
      text: String(item.text ?? ''),
      due: String(item.due ?? ''),
      number: String(item.number ?? ''),
      refKey: String(item.ref_key ?? item.refKey ?? ''),
      docflowTaskId: String(item.docflow_task_id ?? item.docflowTaskId ?? ''),
      statusLabel: String(item.status_label ?? item.statusLabel ?? ''),
      role: String(item.role ?? '') === 'author' ? 'author' as const : 'executor' as const,
      reported: item.reported === true
    }))
  }

  async completeChatTask(taskId: string): Promise<void> {
    await this.request('POST', `/api/v1/chat/tasks/${encodeURIComponent(taskId)}/done`)
  }

  async closeChatTask(taskId: string): Promise<void> {
    await this.request('POST', `/api/v1/chat/tasks/${encodeURIComponent(taskId)}/close`)
  }

  async changeChatTaskDue(
    taskId: string,
    due: string,
    session: Record<string, unknown>
  ): Promise<{ due: string; warning: string }> {
    const data = await this.request<{ due?: string; warning?: string }>(
      'POST',
      `/api/v1/chat/tasks/${encodeURIComponent(taskId)}/due`,
      { body: { due, ...session }, timeoutMs: 90_000 }
    )
    return { due: String(data.due ?? due), warning: String(data.warning ?? '') }
  }

  async listDirectoryUsers(search = ''): Promise<DirectoryUser[]> {
    const paths = [
      '/api/v1/notifications/users',
      '/api/v1/auth/directory',
      '/api/v1/chat/directory'
    ]
    const byFio = new Map<string, DirectoryUser>()
    for (const path of paths) {
      try {
        const data = await this.request<unknown>('GET', path, {
          params: search ? { search } : undefined
        })
        for (const user of parseDirectoryUsers(data)) {
          const key = user.fio.trim().toLowerCase()
          if (!key) continue
          const prev = byFio.get(key)
          if (!prev) {
            byFio.set(key, user)
            continue
          }
          const id = prev.id || user.id
          byFio.set(key, {
            ...prev,
            ...user,
            id,
            position: prev.position || user.position,
            department: prev.department || user.department,
            avatarUrl:
              prev.avatarUrl ||
              user.avatarUrl ||
              (id ? `/api/v1/auth/users/${id}/avatar` : null)
          })
        }
      } catch {
        /* try next directory source */
      }
    }
    return [...byFio.values()].sort((a, b) => a.fio.localeCompare(b.fio, 'ru'))
  }

  async chatCommand(payload: Record<string, unknown>): Promise<string> {
    const data = await this.request<{ client_id?: string; clientId?: string }>(
      'POST',
      '/api/v1/chat/commands',
      { body: payload, timeoutMs: 30_000 }
    )
    return String(data.clientId ?? data.client_id ?? '')
  }

  async uploadChatFile(filePath: string): Promise<ChatAttachment> {
    const res = await window.api.upload<Record<string, unknown>>({
      endpoint: '/api/v1/chat/files',
      filePath,
      fieldName: 'file',
      token: this.resolveToken(),
      timeoutMs: 60_000
    })
    if (!res.ok || !res.data) {
      throw new ApiError(res.error || 'Не удалось загрузить файл', res.status)
    }
    return {
      id: String(res.data.file_id ?? res.data.fileId ?? res.data.id ?? ''),
      filename: String(res.data.filename ?? ''),
      mime: String(res.data.mime ?? ''),
      size: Number(res.data.size ?? 0)
    }
  }

  // ---------- Задачи платформы ----------
  async listPlatformTasks(): Promise<import('../workplace/platformTasks').PlatformTask[]> {
    const data = await this.request<{ items?: unknown[] }>('GET', '/api/v1/platform-tasks')
    const { parsePlatformTask } = await import('../workplace/platformTasks')
    return (data.items ?? []).map(parsePlatformTask)
  }

  async listPlatformAssignees(
    search = ''
  ): Promise<{ fio: string; user_id: string; position: string; department: string }[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>('GET', '/api/v1/platform-tasks/assignees', {
      params: search.trim() ? { search } : undefined,
      timeoutMs: 60_000
    })
    return (data.items ?? []).map((item) => ({
      fio: String(item.fio ?? ''),
      user_id: String(item.user_id ?? ''),
      position: String(item.position ?? ''),
      department: String(item.department ?? '')
    }))
  }

  async syncPlatformOrg(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('POST', '/api/v1/platform-tasks/org/sync', { timeoutMs: 300_000 })
  }

  async createPlatformTask(body: {
    assignee_fio: string
    description: string
    priority: string
    due_at: string
    basis?: string
    recurrence?: string
    recurrence_until?: string
  }): Promise<import('../workplace/platformTasks').PlatformTask> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/platform-tasks', { body })
    const { parsePlatformTask } = await import('../workplace/platformTasks')
    return parsePlatformTask(data)
  }

  async setPlatformTaskStatus(
    taskId: string,
    action: 'done' | 'reject' | 'accept' | 'rework',
    comment = ''
  ): Promise<import('../workplace/platformTasks').PlatformTask> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/platform-tasks/${encodeURIComponent(taskId)}/${action}`,
      { body: { comment } }
    )
    const { parsePlatformTask } = await import('../workplace/platformTasks')
    return parsePlatformTask(data)
  }

  async uploadPlatformTaskFile(taskId: string, filePath: string): Promise<void> {
    const res = await window.api.upload<Record<string, unknown>>({
      endpoint: `/api/v1/platform-tasks/${encodeURIComponent(taskId)}/files`,
      filePath,
      fieldName: 'file',
      token: this.resolveToken(),
      timeoutMs: 120_000
    })
    if (!res.ok) throw new ApiError(res.error || 'Не удалось загрузить файл', res.status)
  }

  async downloadPlatformTaskFile(taskId: string, fileId: string, filename: string): Promise<boolean> {
    const res = await window.api.download({
      url: `/api/v1/platform-tasks/${encodeURIComponent(taskId)}/files/${encodeURIComponent(fileId)}`,
      defaultName: filename,
      token: this.resolveToken()
    })
    return Boolean(res.ok)
  }

  async markChatRead(threadId: string): Promise<void> {
    try {
      await this.chatCommand({ type: 'mark_read', thread_id: threadId })
    } catch {
      /* ignore */
    }
  }

  async openDirectChat(peerId: string): Promise<void> {
    await this.chatCommand({ type: 'open_dm', peer_id: peerId })
  }

  async listNotifications(): Promise<InboxNotification[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>(
      'GET',
      '/api/v1/notifications',
      { timeoutMs: 15_000 }
    )
    return ((data.items ?? []) as Record<string, unknown>[]).map(parseInboxNotification)
  }

  async createNotification(payload: {
    recipientUserId: string
    title: string
    body?: string
    workflowId?: string
    runId?: string
  }): Promise<InboxNotification> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/notifications', {
      body: {
        recipient_user_id: payload.recipientUserId,
        title: payload.title,
        body: payload.body || '',
        workflow_id: payload.workflowId || '',
        run_id: payload.runId || ''
      },
      timeoutMs: 15_000
    })
    return parseInboxNotification(data)
  }

  async markAllNotificationsRead(): Promise<void> {
    await this.request('POST', '/api/v1/notifications/read-all', { timeoutMs: 15_000 })
  }

  async markNotificationRead(notificationId: string): Promise<void> {
    await this.request(
      'POST',
      `/api/v1/notifications/${encodeURIComponent(notificationId)}/read`,
      { timeoutMs: 15_000 }
    )
  }

  async clearNotifications(): Promise<void> {
    await this.request('POST', '/api/v1/notifications/clear', { timeoutMs: 15_000 })
  }

  async deleteNotification(notificationId: string): Promise<void> {
    await this.request('DELETE', `/api/v1/notifications/${encodeURIComponent(notificationId)}`, {
      timeoutMs: 15_000
    })
  }

  async unreadNotificationCount(): Promise<number> {
    try {
      const data = await this.request<{ unread?: number; count?: number }>(
        'GET',
        '/api/v1/notifications/unread-count',
        { timeoutMs: 8_000 }
      )
      return Number(data.unread ?? data.count ?? 0)
    } catch {
      return 0
    }
  }

  async getHealth(): Promise<AppHealth> {
    const data = await this.request<Record<string, unknown>>('GET', '/health', { timeoutMs: 10_000 })
    return {
      status: String(data.status ?? ''),
      erpReachable: Boolean(data.erp_reachable ?? data.erpReachable),
      erpServer: String(data.erp_server ?? data.erpServer ?? ''),
      llmProvider: String(data.llm_provider ?? data.llmProvider ?? '')
    }
  }

  async getWorkflowHealth(): Promise<WorkflowHealthInfo> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/workflows/health', {
      timeoutMs: 15_000
    })
    return {
      ok: Boolean(data.ok),
      who: String(data.who ?? ''),
      message: String(data.message ?? '')
    }
  }

  async getToolStatus(kind: 'onec' | 'imap' | 'turboproject'): Promise<ToolStatus> {
    const data = await this.request<Record<string, unknown>>('GET', `/api/v1/tools/${kind}/status`, {
      timeoutMs: 10_000
    })
    return {
      name: kind,
      configured: Boolean(data.configured),
      mode: String(data.mode ?? (data.configured ? 'real' : 'stub'))
    }
  }

  async listAssignmentReviews(dateFrom = '', dateTo = ''): Promise<Record<string, unknown>[]> {
    const params = new URLSearchParams()
    if (dateFrom) params.set('date_from', dateFrom)
    if (dateTo) params.set('date_to', dateTo)
    const query = params.toString()
    const data = await this.request<{ reviews?: Record<string, unknown>[] }>(
      'GET',
      `/api/v1/assignment-reviews${query ? `?${query}` : ''}`,
      { timeoutMs: 30_000 }
    )
    return Array.isArray(data.reviews) ? data.reviews : []
  }

  async externalOrderMeta(asRole = ''): Promise<ExternalOrderMeta> {
    return this.request('GET', '/api/v1/external-orders/meta', {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async externalOrders(asRole = ''): Promise<ExternalOrderBrief[]> {
    const data = await this.request<{ orders?: ExternalOrderBrief[] }>('GET', '/api/v1/external-orders', {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
    return Array.isArray(data.orders) ? data.orders : []
  }

  async externalOrder(id: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('GET', `/api/v1/external-orders/${encodeURIComponent(id)}`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async createExternalOrder(
    body: { customer: string; product: string },
    asRole = ''
  ): Promise<ExternalOrder> {
    return this.request('POST', '/api/v1/external-orders', {
      body,
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async patchExternalOrder(id: string, body: unknown, asRole = ''): Promise<ExternalOrder> {
    return this.request('PATCH', `/api/v1/external-orders/${encodeURIComponent(id)}`, {
      body,
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async transitionExternalOrder(id: string, target: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/transition`, {
      body: { target },
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async confirmExternalCheck(id: string, checkId: string, evidence: string, asRole = ''): Promise<ExternalOrder> {
    return this.request(
      'POST',
      `/api/v1/external-orders/${encodeURIComponent(id)}/checks/${encodeURIComponent(checkId)}/confirm`,
      { body: { evidence }, params: asRole ? { as_role: asRole } : undefined, timeoutMs: 20_000 }
    )
  }

  async addExternalRisk(
    id: string,
    body: { title: string; impact: string; measure: string; source: string },
    asRole = ''
  ): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/risks`, {
      body,
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async closeExternalDiff(id: string, diffId: string, note: string, asRole = ''): Promise<ExternalOrder> {
    return this.request(
      'POST',
      `/api/v1/external-orders/${encodeURIComponent(id)}/diffs/${encodeURIComponent(diffId)}/close`,
      { body: { note }, params: asRole ? { as_role: asRole } : undefined, timeoutMs: 20_000 }
    )
  }

  async decideExternalOrder(
    id: string,
    body: {
      decision: string
      protocol: string
      base_version: string
      baseline_id?: string
      allowed_stage: string
      conditions: string
    },
    asRole = ''
  ): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/decisions`, {
      body,
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async acceptExternalFinding(id: string, findingId: string, asRole = ''): Promise<ExternalOrder> {
    return this.request(
      'POST',
      `/api/v1/external-orders/${encodeURIComponent(id)}/findings/${encodeURIComponent(findingId)}/accept`,
      { params: asRole ? { as_role: asRole } : undefined, timeoutMs: 20_000 }
    )
  }

  async externalOrderMatrix(orderId = ''): Promise<ExternalOrderMatrix> {
    return this.request('GET', '/api/v1/external-orders/matrix', {
      params: orderId ? { order_id: orderId } : undefined,
      timeoutMs: 20_000
    })
  }

  async linkExternalStrategy(id: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/strategy`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 90_000
    })
  }

  async externalOrderReview(id: string, asRole = ''): Promise<ExternalOrderReview> {
    return this.request('GET', `/api/v1/external-orders/${encodeURIComponent(id)}/review`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async recentExternalOnec(): Promise<ExternalOnecSearch> {
    return this.request('GET', '/api/v1/external-orders/onec/recent', { timeoutMs: 90_000 })
  }

  async importExternalTkp(refKey: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', '/api/v1/external-orders/onec/import-tkp', {
      body: { ref_key: refKey },
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 60_000
    })
  }

  async importExternalOnec(refKey: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', '/api/v1/external-orders/onec/import', {
      body: { ref_key: refKey },
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 45_000
    })
  }

  async searchExternalOnec(query = '', counterparty = ''): Promise<ExternalOnecSearch> {
    return this.request('GET', '/api/v1/external-orders/onec', {
      params: {
        ...(query ? { q: query } : {}),
        ...(counterparty ? { counterparty } : {})
      },
      timeoutMs: 45_000
    })
  }

  async linkExternalOrder(id: string, refKey: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/onec`, {
      body: { ref_key: refKey },
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 45_000
    })
  }

  async refreshExternalPayment(id: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/onec/refresh`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 45_000
    })
  }

  async uploadExternalFile(
    id: string,
    body: { kind: string; filename: string; content_base64: string },
    asRole = ''
  ): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/files`, {
      body,
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 60_000
    })
  }

  async approveExternalFile(id: string, documentId: string, asRole = ''): Promise<ExternalOrder> {
    return this.request(
      'POST',
      `/api/v1/external-orders/${encodeURIComponent(id)}/files/${encodeURIComponent(documentId)}/approve`,
      { params: asRole ? { as_role: asRole } : undefined, timeoutMs: 20_000 }
    )
  }

  async deleteExternalFile(id: string, documentId: string, asRole = ''): Promise<ExternalOrder> {
    return this.request(
      'DELETE',
      `/api/v1/external-orders/${encodeURIComponent(id)}/files/${encodeURIComponent(documentId)}`,
      { params: asRole ? { as_role: asRole } : undefined, timeoutMs: 20_000 }
    )
  }

  async createExternalBaseline(id: string, body: Record<string, string>, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/baselines`, {
      body,
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async buildExternalPlan(id: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/plan`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async approveExternalPlan(id: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/plan/approve`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async publishExternalPlan(id: string, asRole = ''): Promise<ExternalOrder> {
    return this.request('POST', `/api/v1/external-orders/${encodeURIComponent(id)}/plan/publish`, {
      params: asRole ? { as_role: asRole } : undefined,
      timeoutMs: 20_000
    })
  }

  async closeExternalConditions(id: string, decisionId: string, documentId: string, asRole = ''): Promise<ExternalOrder> {
    return this.request(
      'POST',
      `/api/v1/external-orders/${encodeURIComponent(id)}/decisions/${encodeURIComponent(decisionId)}/close-conditions`,
      { body: { document_id: documentId }, params: asRole ? { as_role: asRole } : undefined, timeoutMs: 20_000 }
    )
  }

  async externalOrderAgent(): Promise<{ workflow_id: string; title: string }> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/external-orders/agent', {
      timeoutMs: 20_000
    })
    return { workflow_id: String(data.workflow_id || ''), title: String(data.title || '') }
  }

  async getAssignmentReview(refKey: string): Promise<Record<string, unknown> | null> {
    try {
      return await this.request<Record<string, unknown>>(
        'GET',
        `/api/v1/assignment-reviews/${encodeURIComponent(refKey)}`,
        { timeoutMs: 20_000 }
      )
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return null
      return null
    }
  }

  async invokeServerTool(
    tool: string,
    args: Record<string, unknown> = {},
    timeoutMs = 120_000
  ): Promise<{ ok: boolean; tool?: string; result?: unknown; error?: string }> {
    try {
      const data = await this.request<Record<string, unknown>>('POST', '/api/v1/tools/invoke', {
        body: { tool, arguments: args },
        timeoutMs
      })
      return {
        ok: Boolean(data.ok ?? true),
        tool: String(data.tool ?? tool),
        result: data.result
      }
    } catch (err) {
      return {
        ok: false,
        error:
          err instanceof ApiError
            ? formatGatewayToolError(err.message, err.status)
            : 'Ошибка вызова инструмента'
      }
    }
  }

  async sedSession(): Promise<{ access_token: string; web_url: string }> {
    return this.request('POST', '/api/v1/sed/session', { body: {}, timeoutMs: 20_000 })
  }

  async sedToday(): Promise<SedTodayPayload> {
    try {
      return await this.request('GET', '/api/v1/sed/today', { timeoutMs: 20_000 })
    } catch {
      return { ok: false, detail: 'СЭД не отвечает', summary: emptySedSummary(), tasks: [], notifications: [] }
    }
  }

  async sedSearch(query: string): Promise<SedSearchHit[]> {
    const data = await this.request<{ items?: SedSearchHit[] }>('GET', '/api/v1/sed/documents', {
      params: { q: query },
      timeoutMs: 20_000
    })
    return data.items ?? []
  }

  async sedAccept(taskId: string): Promise<void> {
    await this.request('POST', `/api/v1/sed/tasks/${encodeURIComponent(taskId)}/accept`, {
      body: {},
      timeoutMs: 20_000
    })
  }

  async listSupportTickets(shelf: 'queue' | 'mine' | 'all' = 'all'): Promise<SupportTicketItem[]> {
    const data = await this.request<{ items?: unknown[] }>('GET', `/api/v1/chat/support/${shelf}`, {
      timeoutMs: 20_000
    })
    return (data.items ?? []).map(parseSupportTicket)
  }

  async listMySupportTickets(): Promise<SupportTicketItem[]> {
    const data = await this.request<{ items?: unknown[] }>('GET', '/api/v1/chat/support/my', {
      timeoutMs: 20_000
    })
    return (data.items ?? []).map(parseSupportTicket)
  }

  async claimSupportTicket(ticketId: string): Promise<void> {
    await this.chatCommand({ type: 'ticket_assign', ticket_id: ticketId })
  }

  async assignSupportTicket(
    ticketId: string,
    assignee: 'self' | 'kartashova' | 'zhalybin' | 'mangasaryan'
  ): Promise<void> {
    await this.chatCommand({
      type: 'ticket_assign',
      ticket_id: ticketId,
      assigned_to: assignee === 'self' ? '' : assignee
    })
  }

  async closeSupportTicket(ticketId: string): Promise<void> {
    await this.chatCommand({ type: 'ticket_close', ticket_id: ticketId })
  }

  async completeSupportTicket(ticketId: string): Promise<void> {
    await this.chatCommand({ type: 'ticket_done', ticket_id: ticketId })
  }

  async rejectSupportTicket(ticketId: string): Promise<void> {
    await this.chatCommand({ type: 'ticket_reject', ticket_id: ticketId })
  }

  async fetchDataUrl(url: string): Promise<string | null> {
    if (!url) return null
    const res = await window.api.fetchDataUrl({ url, token: this.resolveToken() })
    return res.ok && res.dataUrl ? res.dataUrl : null
  }

  async fetchFilePreview(
    url: string,
    fileName = ''
  ): Promise<
    | { ok: true; kind: 'text'; text: string; mime: string }
    | { ok: true; kind: 'embed'; dataUrl: string; mime: string }
    | { ok: true; kind: 'external'; hint: string; mime: string }
    | { ok: false; error: string; tooLarge?: boolean }
  > {
    if (!url) return { ok: false, error: 'Нет ссылки на файл' }
    return window.api.fetchFilePreview({ url, fileName, token: this.resolveToken() })
  }

  // ---------- Download ----------
  async download(url: string, defaultName: string): Promise<boolean> {
    const res = await window.api.download({ url, defaultName, token: this.resolveToken() })
    return Boolean(res.ok)
  }

  async getPositionKpi(position = ''): Promise<PositionKpiDaily> {
    const query = position.trim() ? `?position=${encodeURIComponent(position.trim())}` : ''
    const data = await this.request<Record<string, unknown>>('GET', `/api/v1/position-kpi${query}`, {
      timeoutMs: 60_000
    })
    return parsePositionKpiDaily(data ?? {})
  }

  async getPositionKpiMethodology(): Promise<PositionKpiMethodology> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      '/api/v1/position-kpi/methodology',
      { timeoutMs: 30_000 }
    )
    return parsePositionKpiMethodology(data ?? {})
  }

  // ---------- Salary motivation ----------
  async getSalaryMotivation(company: string, uploadId = 0): Promise<MotivationResponse> {
    return this.request<MotivationResponse>('GET', '/api/v1/salary/motivation', {
      params: { company, upload_id: uploadId || undefined },
      timeoutMs: 30_000
    })
  }

  async uploadSalaryMotivation(company: string, filePath: string): Promise<MotivationUpload> {
    const res = await window.api.upload<MotivationUpload>({
      endpoint: '/api/v1/salary/motivation/uploads',
      filePath,
      fieldName: 'file',
      token: this.resolveToken(),
      extraFields: { company },
      timeoutMs: 120_000
    })
    if (!res.ok || !res.data) throw new ApiError(res.error || 'Не удалось загрузить положение', res.status)
    return res.data
  }

  async cancelSalaryMotivation(uploadId: number): Promise<MotivationUpload> {
    return this.request<MotivationUpload>('POST', `/api/v1/salary/motivation/uploads/${uploadId}/cancel`, {
      timeoutMs: 30_000
    })
  }

  async getSalarySources(company: string): Promise<SalarySource[]> {
    const data = await this.request<SalarySource[]>('GET', '/api/v1/salary/motivation/sources', {
      params: { company },
      timeoutMs: 30_000
    })
    return Array.isArray(data) ? data : []
  }

  async attachSalarySource(company: string, filePath: string, description = ''): Promise<SalarySource> {
    const res = await window.api.upload<SalarySource>({
      endpoint: '/api/v1/salary/motivation/sources',
      filePath,
      fieldName: 'file',
      token: this.resolveToken(),
      extraFields: { company, description },
      timeoutMs: 120_000
    })
    if (!res.ok || !res.data) throw new ApiError(res.error || 'Не удалось прикрепить документ', res.status)
    return res.data
  }

  async describeSalarySource(company: string, sourceId: number, description: string): Promise<SalarySource> {
    return this.request<SalarySource>('PUT', `/api/v1/salary/motivation/sources/${sourceId}/description`, {
      params: { company },
      body: { description },
      timeoutMs: 30_000
    })
  }

  async detachSalarySource(company: string, sourceId: number): Promise<void> {
    await this.request<unknown>('DELETE', `/api/v1/salary/motivation/sources/${sourceId}`, {
      params: { company },
      timeoutMs: 30_000
    })
  }

  async getSalaryPosition(uploadId: number, cardNo: number): Promise<PositionState> {
    return this.request<PositionState>('GET', `/api/v1/salary/motivation/uploads/${uploadId}/positions/${cardNo}`, {
      timeoutMs: 30_000
    })
  }

  async analyseSalaryPosition(uploadId: number, cardNo: number, force = false): Promise<AnalysisStart> {
    return this.request<AnalysisStart>(
      'POST',
      `/api/v1/salary/motivation/uploads/${uploadId}/positions/${cardNo}/analysis`,
      { body: { force }, timeoutMs: 60_000 }
    )
  }

  async cancelSalaryAnalysis(analysisId: number): Promise<PositionState> {
    return this.request<PositionState>('POST', `/api/v1/salary/motivation/analyses/${analysisId}/cancel`, {
      timeoutMs: 30_000
    })
  }

  async calculateSalaryKpi(analysisId: number, kpiNo: number, period: string): Promise<PositionState> {
    return this.request<PositionState>(
      'POST',
      `/api/v1/salary/motivation/analyses/${analysisId}/kpis/${kpiNo}/calcs`,
      { body: { period }, timeoutMs: 60_000 }
    )
  }

  async cancelSalaryCalc(calcId: number): Promise<PositionState> {
    return this.request<PositionState>('POST', `/api/v1/salary/motivation/calcs/${calcId}/cancel`, {
      timeoutMs: 30_000
    })
  }

  async getPositionKpiCompensation(to = ''): Promise<PositionKpiCompensation> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/position-kpi/compensation', {
      params: { to: to || undefined },
      timeoutMs: 30_000
    })
    return parsePositionKpiCompensation(data ?? {})
  }

  async unlockPositionKpiCompensation(pin: string, from = '', to = ''): Promise<PositionKpiCompensation> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      '/api/v1/position-kpi/compensation/unlock',
      {
        body: { pin, period_from: from || null, period_to: to || null },
        timeoutMs: 60_000
      }
    )
    return parsePositionKpiCompensation(data ?? {})
  }

  async getKpiPin(): Promise<{ hasPin: boolean }> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/position-kpi/pin')
    return { hasPin: Boolean(data?.has_pin) }
  }

  async createKpiPin(pin: string, pinRepeat: string): Promise<{ hasPin: boolean }> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/position-kpi/pin', {
      body: { pin, pin_repeat: pinRepeat }
    })
    return { hasPin: Boolean(data?.has_pin) }
  }

  async changeKpiPin(currentPin: string, pin: string, pinRepeat: string): Promise<{ hasPin: boolean }> {
    const data = await this.request<Record<string, unknown>>('PUT', '/api/v1/position-kpi/pin', {
      body: { current_pin: currentPin, pin, pin_repeat: pinRepeat }
    })
    return { hasPin: Boolean(data?.has_pin) }
  }

  async getPositionKpiFact(position: string, code: string, month = ''): Promise<PositionKpiFactBreakdown> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/position-kpi/metrics/${encodeURIComponent(code)}/fact`,
      { params: { position: position.trim(), month: month.trim() }, timeoutMs: 30_000 }
    )
    return parsePositionKpiFact(data ?? {})
  }

  async getPositionKpiMetric(position: string, code: string): Promise<PositionKpiMetricDetail> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/position-kpi/metrics/${encodeURIComponent(code)}`,
      { params: { position: position.trim() }, timeoutMs: 30_000 }
    )
    return parsePositionKpiMetric(data ?? {})
  }

  async getPositionKpiSubject(fio: string): Promise<{ fio: string; position: string }> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/position-kpi/subject', {
      params: { fio: fio.trim() },
      timeoutMs: 30_000
    })
    return {
      fio: String(data?.fio || fio).trim(),
      position: String(data?.position || '').trim()
    }
  }

  /** Форма премирования «Индивидуальные целевые показатели» (xlsx) за месяц периода. */
  async downloadPositionKpiForm(
    fio: string,
    from = '',
    to = '',
    unlockToken = ''
  ): Promise<{ ok: boolean; canceled?: boolean; error?: string }> {
    const params = new URLSearchParams()
    if (fio.trim()) params.set('fio', fio.trim())
    if (from) params.set('from', from)
    if (to) params.set('to', to)
    if (unlockToken) params.set('unlock', unlockToken)
    const surname = fio.trim().split(/\s+/)[0] || 'сотрудник'
    const stamp = (from || '').slice(0, 7) || 'period'
    return window.api.download({
      url: `/api/v1/position-kpi/bonus-form?${params.toString()}`,
      defaultName: `ИЦПП_${surname}_${stamp}${unlockToken ? '_руб' : ''}.xlsx`,
      token: this.resolveToken()
    })
  }

  /** Есть ли сегодня расчёт и отчёт агента «Запуск модулей KPI» по должности пользователя. */
  async getKpiTodayRun(): Promise<KpiTodayRun> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/position-kpi/today-run', {
      timeoutMs: 30_000
    })
    return parseKpiTodayRun(data ?? {})
  }

  async claimKpiTodayRun(scope: 'own' | 'others', retryFailed = false): Promise<KpiRunClaim> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/position-kpi/today-run/claim', {
      body: { scope, retry_failed: retryFailed },
      timeoutMs: 60_000
    })
    return parseKpiRunClaim(data ?? {})
  }

  async downloadKpiTodayReport(fio: string, month: string): Promise<{ ok: boolean; canceled?: boolean; error?: string }> {
    const surname = fio.trim().split(/\s+/)[0] || 'сотрудник'
    return window.api.download({
      url: '/api/v1/position-kpi/today-run/report',
      defaultName: `ИЦПП_${surname}_${month || 'period'}.xlsx`,
      token: this.resolveToken()
    })
  }

  async getKpiProtection(): Promise<{ enabled: boolean; hasPassword: boolean }> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/position-kpi/protection')
    return { enabled: Boolean(data?.enabled), hasPassword: Boolean(data?.has_password) }
  }

  async updateKpiProtection(body: {
    enabled: boolean
    password?: string
    currentPassword?: string
  }): Promise<{ enabled: boolean; hasPassword: boolean }> {
    const data = await this.request<Record<string, unknown>>('PUT', '/api/v1/position-kpi/protection', {
      body: {
        enabled: body.enabled,
        password: body.password || null,
        current_password: body.currentPassword || null
      }
    })
    return { enabled: Boolean(data?.enabled), hasPassword: Boolean(data?.has_password) }
  }

  async unlockKpiMoney(password: string): Promise<{ token: string; expiresAt: number }> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/position-kpi/unlock', {
      body: { password }
    })
    return { token: String(data?.token || ''), expiresAt: Number(data?.expires_at || 0) }
  }

  async startPositionKpiBuild(position = ''): Promise<PositionKpiBuildSession> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/position-kpi/builds', {
      body: { position },
      timeoutMs: 60_000
    })
    return parsePositionKpiBuild(data ?? {})
  }

  async getPositionKpiBuild(buildId: string): Promise<PositionKpiBuildSession> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/position-kpi/builds/${buildId}`,
      { timeoutMs: 60_000 }
    )
    return parsePositionKpiBuild(data ?? {})
  }

  async uploadPositionKpiBuildFiles(buildId: string, filePaths: string[]): Promise<PositionKpiBuildSession> {
    let latest: PositionKpiBuildSession | null = null
    for (const filePath of filePaths) {
      const res = await window.api.upload<Record<string, unknown>>({
        endpoint: `/api/v1/position-kpi/builds/${buildId}/files`,
        filePath,
        fieldName: 'files',
        token: this.resolveToken(),
        timeoutMs: 180_000
      })
      if (!res.ok) throw new ApiError(res.error || 'Не удалось загрузить методику', res.status)
      latest = parsePositionKpiBuild(res.data ?? {})
    }
    if (!latest) throw new ApiError('Не удалось загрузить методику')
    return latest
  }

  async sendPositionKpiBuildTurn(buildId: string, message: string): Promise<PositionKpiBuildSession> {
    const data = await this.request<Record<string, unknown>>(
      'POST',
      `/api/v1/position-kpi/builds/${buildId}/turns`,
      { body: { message }, timeoutMs: 120_000 }
    )
    return parsePositionKpiBuild(data ?? {})
  }

  async getPsdAssignments(): Promise<{ fileName: string; assignments: Record<string, unknown>[] }> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/workplace/psd-assignments')
    const assignments = Array.isArray(data.assignments)
      ? data.assignments.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
      : []
    return { fileName: String(data.file_name || '').trim(), assignments }
  }

  async getWorkplaceKpi(params: { from?: string; to?: string } = {}): Promise<import('../workplace/workplaceKpiTypes').WorkplaceKpiDashboard> {
    const { parseWorkplaceKpiDashboard } = await import('../workplace/workplaceKpiTypes')
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/workplace/kpi', {
      params: { from: params.from, to: params.to }
    })
    return parseWorkplaceKpiDashboard(data)
  }

  async syncWorkplaceKpiDailyMetrics(body: {
    metrics: { day: string; tasksPct: number; slaPct: number }[]
  }): Promise<void> {
    await this.request<void>('POST', '/api/v1/workplace/kpi/daily-metrics', { body })
  }

  // ---------- Admin (orchestrator panel) ----------
  async adminOverview(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/overview')
  }

  async adminHistory(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/history')
  }

  async adminLaunchCalendar(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/launch-calendar')
  }

  async adminKpi(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/kpi')
  }

  async adminUsers(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/users')
  }

  async adminAiAgents(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/ai-agents')
  }

  async adminKnowledgeBase(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/knowledge-base')
  }

  async adminSettings(): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>('GET', '/api/v1/admin/settings')
  }

  // ---------- Admin finance panel ----------
  async adminFinanceSalarySource(): Promise<unknown> {
    return this.request<unknown>('GET', '/api/v1/admin/finance/salary-source')
  }

  async updateAdminFinanceSalarySource(mode: 'file' | 'onec'): Promise<unknown> {
    return this.request<unknown>('PUT', '/api/v1/admin/finance/salary-source', { body: { mode } })
  }

  async adminFinanceEmployees(): Promise<unknown> {
    return this.request<unknown>('GET', '/api/v1/admin/finance/employees')
  }

  async adminFinancePositions(): Promise<unknown> {
    return this.request<unknown>('GET', '/api/v1/admin/finance/positions')
  }

  async adminFinanceDepartments(): Promise<unknown> {
    return this.request<unknown>('GET', '/api/v1/admin/finance/departments')
  }

  async adminFinanceEmployeeKpi(employeeId: string): Promise<unknown> {
    return this.request<unknown>(
      'GET',
      `/api/v1/admin/finance/employees/${encodeURIComponent(employeeId)}/kpi`
    )
  }

  async adminFinanceEmployeeSalaries(employeeId: string): Promise<unknown> {
    return this.request<unknown>(
      'GET',
      `/api/v1/admin/finance/employees/${encodeURIComponent(employeeId)}/salaries`
    )
  }

  async adminFinanceImports(): Promise<unknown> {
    return this.request<unknown>('GET', '/api/v1/admin/finance/imports')
  }

  async adminFinanceImport(importId: string): Promise<unknown> {
    return this.request<unknown>(
      'GET',
      `/api/v1/admin/finance/imports/${encodeURIComponent(importId)}`
    )
  }

  async adminFinanceImportChanges(importId: string): Promise<unknown> {
    return this.request<unknown>(
      'GET',
      `/api/v1/admin/finance/imports/${encodeURIComponent(importId)}/changes`
    )
  }

  async uploadAdminFinanceImport(
    kind: 'salary' | 'material_incentive',
    filePath: string
  ): Promise<unknown> {
    const response = await window.api.upload<unknown>({
      endpoint: `/api/v1/admin/finance/imports?kind=${encodeURIComponent(kind)}`,
      filePath,
      fieldName: 'file',
      token: this.resolveToken(),
      timeoutMs: 120_000
    })
    if (!response.ok) throw new ApiError(response.error || 'Не удалось загрузить файл', response.status)
    return response.data ?? {}
  }

  async patchAdminFinanceImport(importId: string, body: unknown): Promise<unknown> {
    return this.request<unknown>(
      'PATCH',
      `/api/v1/admin/finance/imports/${encodeURIComponent(importId)}`,
      { body }
    )
  }

  async confirmAdminFinanceImport(importId: string): Promise<unknown> {
    return this.request<unknown>(
      'POST',
      `/api/v1/admin/finance/imports/${encodeURIComponent(importId)}/confirm`
    )
  }

  // ---------- Knowledge base explorer ----------
  async listExplorerItems(folderId: string | null): Promise<ExplorerListing> {
    const data = await this.request<Record<string, unknown>>('GET', '/api/v1/explorer/items', {
      params: folderId ? { folder_id: folderId } : undefined,
      timeoutMs: 30_000
    })
    const path = Array.isArray(data.path) ? (data.path as Record<string, unknown>[]) : []
    return {
      path: path.map((p) => ({ id: String(p.id || ''), name: String(p.name || '') })),
      parentId: data.parent_id ? String(data.parent_id) : null,
      items: ((data.items as Record<string, unknown>[]) ?? []).map(parseExplorerItem)
    }
  }

  async createExplorerFolder(name: string, parentId: string | null): Promise<ExplorerItem> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/explorer/folders', {
      body: { name, parent_id: parentId }
    })
    return parseExplorerItem(data)
  }

  async createExplorerBlankFile(
    name: string,
    parentId: string | null,
    access: ExplorerAccess
  ): Promise<ExplorerItem> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/explorer/files/blank', {
      body: { name, parent_id: parentId, access: accessPayload(access) },
      timeoutMs: 60_000
    })
    return parseExplorerItem(data)
  }

  async uploadExplorerFile(
    filePath: string,
    name: string,
    parentId: string | null,
    access: ExplorerAccess
  ): Promise<ExplorerItem> {
    const res = await window.api.upload<Record<string, unknown>>({
      endpoint: '/api/v1/explorer/files/upload',
      filePath,
      fieldName: 'file',
      token: this.resolveToken(),
      extraFields: { name, parent_id: parentId || '', access: JSON.stringify(accessPayload(access)) },
      timeoutMs: 600_000
    })
    if (!res.ok) throw new ApiError(res.error || 'Не удалось загрузить файл', res.status)
    return parseExplorerItem(res.data ?? {})
  }

  async getExplorerAccess(fileId: string): Promise<ExplorerAccess> {
    const data = await this.request<Record<string, unknown>>(
      'GET',
      `/api/v1/explorer/files/${encodeURIComponent(fileId)}/access`
    )
    return parseExplorerAccess(data)
  }

  async updateExplorerAccess(fileId: string, access: ExplorerAccess): Promise<ExplorerItem> {
    const data = await this.request<Record<string, unknown>>(
      'PUT',
      `/api/v1/explorer/files/${encodeURIComponent(fileId)}/access`,
      { body: accessPayload(access) }
    )
    return parseExplorerItem(data)
  }

  async deleteExplorerItem(id: string): Promise<void> {
    await this.request('DELETE', `/api/v1/explorer/items/${encodeURIComponent(id)}`)
  }

  async resolveExplorerPath(filePath: string): Promise<{ id: string; name: string }> {
    const data = await this.request<Record<string, unknown>>('POST', '/api/v1/explorer/open-path', {
      body: { path: filePath }
    })
    return { id: String(data.id || ''), name: String(data.name || '') }
  }

  async openExplorerFile(item: { id: string; name: string }): Promise<void> {
    const res = await window.api.openExplorerFile({
      fileId: item.id,
      name: item.name,
      token: this.resolveToken()
    })
    if (!res.ok) throw new ApiError(res.error || 'Не удалось открыть файл')
  }

  async listDepartmentPeople(name: string): Promise<DirectoryUser[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>(
      'GET',
      '/api/v1/explorer/department-people',
      { params: { name }, timeoutMs: 60_000 }
    )
    return (data.items ?? []).map((row) => ({
      id: String(row.id || ''),
      fio: String(row.fio || ''),
      position: String(row.position || ''),
      department: String(row.department || name),
      activityStatus: 'online',
      online: false,
      isSupport: false,
      avatarUrl: null
    }))
  }

  async listDepartmentNames(): Promise<string[]> {
    const data = await this.request<{ items?: unknown[] }>('GET', '/api/v1/auth/departments')
    return (data.items ?? []).map((x) => String(x)).filter(Boolean)
  }

  async listExplorerAccessSuggestions(): Promise<ExplorerAccessSuggestion[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>('GET', '/api/v1/explorer/access-suggestions')
    return (data.items ?? []).map((row) => ({
      id: String(row.id || ''),
      fileId: String(row.file_id || ''),
      fileName: String(row.file_name || ''),
      documentKind: String(row.document_kind || ''),
      kind: (['user', 'department', 'all', 'private'].includes(String(row.kind))
        ? String(row.kind)
        : 'user') as ExplorerAccessSuggestion['kind'],
      label: String(row.label || ''),
      position: String(row.position || ''),
      department: String(row.department || ''),
      permission: row.permission === 'read' || row.permission === 'write' ? row.permission : '',
      quote: String(row.quote || ''),
      reason: String(row.reason || '')
    }))
  }

  async decideExplorerAccessSuggestion(id: string, accept: boolean): Promise<void> {
    await this.request('POST', `/api/v1/explorer/access-suggestions/${encodeURIComponent(id)}`, {
      body: { accept }
    })
  }

  async listSuccessfulAgentResults(): Promise<SuccessfulAgentResult[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>('GET', '/api/v1/workflows/agent-results')
    return (data.items ?? []).map((row) => ({
      id: String(row.id || ''),
      source: String(row.source || ''),
      workflowId: String(row.workflow_id || ''),
      agentTitle: String(row.agent_title || 'ИИ-агент'),
      result: String(row.result || ''),
      finishedAt: String(row.finished_at || ''),
      files: Array.isArray(row.files)
        ? row.files.map((file) => {
            const item = file as Record<string, unknown>
            return {
              id: String(item.id || ''),
              name: String(item.name || 'file'),
              downloadUrl: String(item.download_url || '')
            }
          })
        : []
    }))
  }

  async listTodayNews(): Promise<TodayNews[]> {
    const data = await this.request<{ items?: Record<string, unknown>[] }>('GET', '/api/v1/today/news')
    return (data.items ?? []).map((row) => ({
      id: String(row.id || ''),
      title: String(row.title || ''),
      body: String(row.body || ''),
      detail: String(row.detail || ''),
      why: String(row.why || ''),
      kind: row.kind === 'process_change' ? 'process_change' : 'info',
      author: String(row.author || ''),
      fileId: String(row.file_id || ''),
      fileName: String(row.file_name || ''),
      taskIds: Array.isArray(row.task_ids) ? row.task_ids.map(String) : [],
      imageUrl: String(row.image_url || ''),
      showUntil: String(row.show_until || ''),
      createdAt: String(row.created_at || '')
    }))
  }

  async dismissTodayNews(id: string): Promise<void> {
    await this.request('POST', `/api/v1/today/news/${encodeURIComponent(id)}/dismiss`)
  }

  async downloadAdminFinanceImport(
    importId: string,
    defaultName = 'finance-import.xlsx'
  ): Promise<{ ok: boolean; canceled?: boolean; path?: string; error?: string }> {
    return window.api.download({
      url: `/api/v1/admin/finance/imports/${encodeURIComponent(importId)}/file`,
      defaultName,
      token: this.resolveToken()
    })
  }
}

export const api = new ApiClient()
