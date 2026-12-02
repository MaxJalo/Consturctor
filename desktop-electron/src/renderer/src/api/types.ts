export interface UserProfile {
  id: string
  fio: string
  department: string
  position: string
  role: string
  isAdmin: boolean
  adminPanel: string | null
  adminPages: string[]
  /** Логин 1С (v8users.Name) → Outlook: {nameMail}@turbo-don.ru */
  nameMail: string
  avatarUrl: string | null
  canChangeDepartment: boolean
  activityStatus: string
  isSupport: boolean
  /** Ref_Key Catalog_Пользователи — только для записи в 1С, в UI не показывается. */
  onecCatalogRefKey?: string
}

export interface LoginResult {
  accessToken: string
  user: UserProfile
}

export interface RegulationStyleRun {
  text?: string
  fontName?: string
  fontSize?: number
  isBold?: boolean
  isItalic?: boolean
  underline?: boolean
  color?: number
  bbox?: number[]
  origin?: number[]
}

export interface RegulationTable {
  headers: string[]
  rows: string[][]
}

export interface FragmentEntityTag {
  entityId: string
  kind: 'role' | 'process'
  title: string
  shortTitle: string
}

export interface RegulationEntityLegendItem {
  entityId: string
  kind: 'role' | 'process'
  title: string
  shortTitle: string
  fragmentIds: string[]
}

export interface RegulationFragment {
  fragmentId: string
  page: number
  section: string
  sectionPath: string[]
  kind: string
  blockType: string
  text: string
  table: RegulationTable | null
  fontSize: number | null
  isBold: boolean
  numbering: string | null
  style: string
  styleRuns: RegulationStyleRun[]
  location: Record<string, unknown>
  bbox: number[] | null
  entities: FragmentEntityTag[]
}

export interface RegulationParseResult {
  regulationId: string
  fileName: string
  pageCount: number
  tableCount: number
  sectionCount: number
  recognitionQuality: number
  isScan: boolean
  sections: string[]
  fragments: RegulationFragment[]
  entityLegend: RegulationEntityLegendItem[]
}

export interface WorkflowListItem {
  id: string
  title: string
  phase: string
  documentName?: string
  updatedAt?: string
  paused?: boolean
  autoRun?: boolean
}

export interface WorkflowFileItem {
  id: string
  name: string
  sizeBytes: number
  mime?: string
  downloadUrl?: string
  createdAt?: string
  workflowId?: string
  runId?: string
  source?: string
  origin?: string
  scope?: string
  agentTitle?: string
  summary?: string
}

export interface AgentKpiRow {
  label: string
  value: string
}

export interface BoardStats {
  activeAgents: number
  runsToday: number
  errorsToday: number
  needsAttention: number
  nextRunAt: string
}

export interface BoardAgent {
  id: string
  kind: string
  title: string
  description: string
  status: string
  lastRunAt: string
  lastRunStatus: string
  nextRunAt: string
  nextRunLabel: string
  triggerSummary: string
  triggerKind: string
  paused: boolean
  phase: string
  draftId: string
  documentName?: string
}

export interface CalendarEvent {
  id: string
  workflowId: string
  title: string
  subtitle: string
  startAt: string
  status: string
  source: string
  isFuture: boolean
  runId: string
  triggerId: string
}

export interface WorkflowBoard {
  stats: BoardStats
  agents: BoardAgent[]
  events: CalendarEvent[]
}

export interface AgentRunHistoryItem {
  runId: string
  workflowId: string
  status: string
  source: string
  message: string
  triggerKind: string
  triggerReason: string
  startedAt: string
  finishedAt: string
  summary: string
  answer: string
  agentWorkMs: number
  humanWaitMs: number
  openSegment: string
  openSegmentAt: string
  calendarMeetings: Array<{
    title: string
    start: string
    end: string
    mark: string
    reason: string
  }>
}

export interface RegulationCreationMessage {
  messageId: string
  draftId: string
  role: string
  content: string
  structured: Record<string, unknown>
  createdAt: string
}

export interface RegulationCreationSession {
  draftId: string
  status: string
  messages: RegulationCreationMessage[]
  resultRegulation: RegulationParseResult | null
  resultDocumentPath: string
}

export interface MatchEvidence {
  fragmentId: string
  quote: string
}

export interface MatchSignal {
  matchType: string
  confidence: number
  fragmentId: string
  quote: string
  explanation: string
}

export interface ContextLinkedBlock {
  blockId: string
  relation: string
  text: string
  evidence: string
  confidence: number
}

export interface FunctionActor {
  text: string
  canonicalPosition: string
  sourceBlockId: string
}

export interface FunctionDependency {
  type: string
  blockId: string
  description: string
}

export interface RoleFunction {
  functionId: string
  title: string
  action: string
  object: string
  recipient: string
  explanation: string
  confidence: number
  requiresConfirmation: boolean
  conditions: string[]
  targetBlockId: string
  actor: FunctionActor
  dependencies: FunctionDependency[]
  evidence: MatchEvidence[]
  proofChain: ContextLinkedBlock[]
}

export interface RoleMatch {
  matchId: string
  status: string
  explanation: string
  confidence: number
  requiresConfirmation: boolean
  function: RoleFunction | null
  fragmentId: string
  fragment: RegulationFragment | null
  signals: MatchSignal[]
  evidence: MatchEvidence[]
}

export interface RoleMatchResult {
  runId: string
  regulationId: string
  canonicalTitle: string
  department: string
  matches: RoleMatch[]
  functions: RoleFunction[]
}

export interface ReadinessQuestion {
  questionId: string
  functionId: string
  targetField: string
  severity: string
  question: string
  reason: string
  answerType: string
  options: string[]
  answered: boolean
  answer: string
}

export interface ReadinessChange {
  changeId: string
  operation: string
  before: string
  after: string
  reason: string
  status: string
}

export interface AgentReadinessResult {
  readinessRunId: string
  regulationId: string
  roleMatchRunId: string
  score: number
  questions: ReadinessQuestion[]
  changes: ReadinessChange[]
  status: string
}

export interface AgentSuggestion {
  agentId: string
  title: string
  description: string
  regulationId: string
  roleMatchRunId: string
  functionId: string
  sourceBlockId: string
}

export interface AgentDraft {
  draftId: string
  regulationId: string
  roleMatchRunId: string
  readinessRunId: string
  title: string
  position: string
  department: string
  status: string
  progress: number
  readiness: AgentReadinessResult | null
  agentSuggestions: AgentSuggestion[]
}

export interface AgentDraftFile {
  fileId: string
  draftId: string
  functionId: string
  filename: string
  mimeType: string
  kind: string
  size: number
  sha256: string
  summary: string
  textPreview: string
}

export interface QuestionChatMessage {
  messageId: string
  sessionId: string
  role: string
  content: string
  structured: Record<string, unknown>
}

export interface QuestionChatSession {
  sessionId: string
  draftId: string
  questionId: string
  status: string
  messages: QuestionChatMessage[]
}

export interface AgentPassport {
  name: string
  goal: string
  trigger: string
  receives: string
  checks: string
  decisions: string
  canAutonomous: string
  needsHumanApproval: string
  forbidden: string
  result: string
  missingFields: string[]
  questions: Record<string, unknown>[]
  source: string
  text: string
  autonomyLevel: number
}

export interface PassportFunction {
  name: string
  description: string
  actionLevel: string
  requiresHumanApproval: boolean
  automationKind: string
}

export interface PassportSession {
  passport: AgentPassport
  bpName: string
  excerpt: string
  functions: PassportFunction[]
  draftId: string
  llmError: string
  qaHistory: { prompt: string; answer: string; files: string[] }[]
}

export interface WorkflowPlanStep {
  id: string
  title: string
  action: string
  doneWhen: string
}

export interface WorkflowOpenQuestion {
  id: string
  question: string
  why: string
  answer: string
  options: string[]
}

export interface WorkflowPlan {
  title: string
  goal: string
  constraints: string[]
  outOfScope: string[]
  steps: WorkflowPlanStep[]
  testCriteria: string[]
  openQuestions: WorkflowOpenQuestion[]
  rawText: string
}

export interface WorkflowRecord {
  id: string
  title: string
  phase: string
  notes: string
  localRun: Record<string, unknown>
  plan: WorkflowPlan | null
  lastResult: string
}

export type TriggerKind = 'interval' | 'event' | 'datetime'
export type IntervalUnit = 'minutes' | 'hours' | 'days'

export interface ScheduleTriggerSpec {
  kind: TriggerKind
  message: string
  intervalValue: number
  intervalUnit: IntervalUnit
  condition: string
  at: string
  once: boolean
  weekdays?: number[]
  windowStart?: string
  windowEnd?: string
}

export interface ScheduleDraft {
  name: string
  goal: string
  summary: string
  triggers: ScheduleTriggerSpec[]
}

export interface KpiSide {
  label: string
  value: number | string | null
  unit: string
  description: string
}

export interface KpiMeasure {
  kind: string
  params: Record<string, unknown>
  formula: string
}

export interface KpiSchedule {
  kind: string
  intervalSeconds: number
  at: string
}

export interface KpiMethod {
  how: string
  when: string
  planUpdate: string
  factUpdate: string
  percentFormula: string
  planExplanation: string
  factExplanation: string
  scoreExplanation: string
  system: string
  greenMin: number
  yellowMin: number
  schedule: KpiSchedule | null
}

export interface KpiTile {
  id: string
  name: string
  plan: KpiSide
  fact: KpiSide
  measure: KpiMeasure | null
  scorePercent: number | null
  color: string
  updatedAt: string
  nextRunAt: string
  evidence: string
  method: KpiMethod | null
}

export interface AgentKpi {
  status: string
  generatedAt: string
  summary: string
  title: string
  workflowId: string
  tiles: KpiTile[]
}

export interface OrchestratorAgentBrief {
  id: string
  title: string
  goal: string
  steps: Array<Record<string, unknown>>
}

export interface PositionOrchestrator {
  status: string
  locked: boolean
  summary: string
  tiles: KpiTile[]
  sourceFingerprint: string
  currentFingerprint: string
  sourceAgentIds: string[]
  needsForm: boolean
  needsCalc: boolean
  dueTileIds: string[]
  sdkAgentId: string
  formedAt: string
  formPrompt: string
  calcPrompt: string
  agents: OrchestratorAgentBrief[]
  user: { id: string; fio: string; position: string }
}

export interface StreamEvent {
  type: string
  text?: string
  message?: string
  tool?: string
}

/** A raw runner event payload forwarded by the sidecar inside {type:'event'}. */
export interface AgentRunnerEvent {
  type: string
  text?: string
  message?: string
  answer?: string
  tool?: string
  title?: string
  requestId?: string
  arguments?: Record<string, unknown>
  result?: unknown
  ok?: boolean
  skipped?: boolean
  confirmOnly?: boolean
  error?: string
  status?: string
  agentId?: string
  run_id?: string
  question?: string
}

/** Top-level messages emitted by the Python agent sidecar. */
export interface AgentEvent {
  type:
    | 'ready'
    | 'ready_state'
    | 'event'
    | 'question'
    | 'hitl'
    | 'result'
    | 'error'
    | 'sidecar_exit'
    | 'log'
    | 'files_updated'
    | 'run_adopted'
  runId?: string
  linkedRunId?: string
  requestId?: string
  payload?: AgentRunnerEvent
  question?: string
  options?: string[]
  needsFile?: boolean
  accept?: string[]
  autoContinueSeconds?: number
  autoContinueAnswer?: string
  tool?: string
  arguments?: Record<string, unknown>
  kind?: 'design' | 'readiness' | 'demo' | 'run' | 'trigger' | 'form_orchestrator' | 'calc_orchestrator'
  workflowId?: string
  draftId?: string
  agentId?: string
  runRef?: string
  answer?: string
  status?: string
  fired?: boolean
  ok?: boolean
  code?: string | number
  message?: string
  text?: string
}

export interface ChatThread {
  id: string
  kind: string
  title: string
  position: string
  preview: string
  lastMessageAt: string
  unread: number
  pinned: boolean
  peerId: string
  activityStatus: string
  online: boolean
  ticketStatus: string
  avatarUrl: string | null
}

export interface ChatAttachment {
  id: string
  filename: string
  mime: string
  size: number
}

export interface AgentSharePayload {
  type: 'agent_card'
  workflowId: string
  title: string
  description: string
  goal: string
  triggerSummary: string
  triggerKind: string
  status: string
  phase: string
  tools: string[]
}

export interface ChatMessage {
  id: string
  threadId: string
  senderId: string
  mine: boolean
  text: string
  clientId: string
  createdAt: string
  editedAt: string
  deleted: boolean
  receipt: string
  attachments: ChatAttachment[]
  agent: AgentSharePayload | null
  replyLabel: string
  replyText: string
  replyKind: '' | 'comment' | 'done' | 'return' | 'check' | 'accepted'
}

export interface DirectoryUser {
  id: string
  fio: string
  position: string
  department: string
  activityStatus: string
  online: boolean
  isSupport: boolean
  avatarUrl: string | null
}

export interface InboxNotification {
  id: string
  title: string
  body: string
  unread: boolean
  senderFio: string
  createdAt: string
  workflowId: string
  runId?: string
}

export interface AppHealth {
  status: string
  erpReachable: boolean
  erpServer: string
  llmProvider: string
}

export interface WorkflowHealthInfo {
  ok: boolean
  who: string
  message: string
}

export interface ToolStatus {
  name: string
  configured: boolean
  mode: string
}

export interface SupportTicketItem {
  id: string
  threadId: string
  status: string
  category: '' | 'wish' | 'bug'
  origin: '' | 'constructor' | 'orchestrator'
  subject: string
  priority: string
  assignedTo: string
  assigneeFio: string
  assignedAt: string
  authorId: string
  authorFio: string
  authorPosition: string
  preview: string
  unread: number
  queuedAt: string
  dueOn: string
}

export interface PositionKpiTile {
  code: string
  name: string
  weight: number
  unit: string
  plan: number | null
  fact: number | null
  score: number | null
  contrib: number | null
  evidence: string
  /** Факт по дням месяца из дневного кэша. */
  history: { day: string; value: number }[]
}

export interface PositionKpiDaily {
  position: string
  profileId: string
  periodFrom: string
  periodTo: string
  asOf: string
  computedAt: string
  cached: boolean
  stale: boolean
  tiles: PositionKpiTile[]
}

export interface PositionKpiMethodology {
  status: 'none' | 'needs_modules' | 'ready'
  position: string
  department: string
  profileId: string
  sourceTitle: string
  effectiveFrom: string
  metrics: Array<{
    code: string
    name: string
    weight: number
    formulaHuman: string
    moduleReady: boolean
  }>
}

export type KpiTodayRunStatus =
  | 'ready'
  | 'running_here'
  | 'running_elsewhere'
  | 'missing'
  | 'failed'
  | 'no_modules'
  | 'no_profile'

export interface KpiRunProfile {
  profileId: string
  position: string
  department: string
}

export interface KpiTodayRun {
  status: KpiTodayRunStatus
  day: string
  fio: string
  profile: KpiRunProfile | null
  reportAvailable: boolean
  ownFacts: boolean
  run: {
    status: string
    claimedByUserId: string
    claimedAt: string
    finishedAt: string
    error: string
  } | null
}

export interface KpiRunClaim {
  granted: boolean
  scope: 'own' | 'others'
  day: string
  profiles: KpiRunProfile[]
  reason: string
}

export interface PositionKpiSalaryPoint {
  effectiveFrom: string
  salary: number | null
  bonus: number | null
  total: number | null
}

export interface PositionKpiCompensation {
  available: boolean
  unlocked: boolean
  currency: string
  effectiveFrom: string
  salary: number | null
  bonus: number | null
  total: number | null
  /** Изменения оклада в 1С, от старого к актуальному. */
  history: PositionKpiSalaryPoint[]
}

export interface PositionKpiDataSourceInfo {
  name: string
  title: string
  description: string
  kind: string
  params: Record<string, string>
  perEmployee: boolean
}

/** Лист показателя из отчёта ИЦПП: как сложился факт. */
export interface PositionKpiFactBreakdown {
  name: string
  period: string
  factText: string
  summary: { label: string; value: string }[]
  columns: string[]
  rows: string[][]
  /** Строка вошла в факт. Пустой список — экран считает сам по колонкам листа. */
  included: boolean[]
}

/** Что считает плитку KPI: код модуля, источник и формула (кнопка «i»). */
export interface PositionKpiMetricDetail {
  position: string
  sharedNote: string
  code: string
  name: string
  weight: number
  unit: string
  plan: number | null
  formulaKind: string
  formulaHuman: string
  module: {
    name: string
    origin: 'generated' | 'builtin' | string
    code: string
    tests: string
    updatedAt: string
  } | null
  dataSource: {
    source: string
    params: Record<string, unknown>
    legacy: Record<string, unknown>
    registry: PositionKpiDataSourceInfo | null
    ok: boolean
    errors: string[]
    warnings: string[]
  }
  sources: { role: string; kind: string; title: string; detail: string; updateRule: string }[]
}

export interface PositionKpiBuildMessage {
  messageId: string
  role: string
  content: string
  structured: Record<string, unknown>
  createdAt: string
}

export interface PositionKpiBuildSession {
  buildId: string
  position: string
  subjectFio: string
  status: string
  cursorAgentId: string
  extracted: Record<string, unknown>
  catalogDraft: Record<string, unknown>
  modules: Record<string, unknown>[]
  profileId: string
  sdkPrompt: string
  messages: PositionKpiBuildMessage[]
  createdAt: string
  updatedAt: string
}

export class ApiError extends Error {
  status: number
  constructor(message: string, status = 0) {
    super(message)
    this.status = status
    this.name = 'ApiError'
  }
}
