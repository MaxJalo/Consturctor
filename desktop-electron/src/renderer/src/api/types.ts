export interface UserProfile {
  id: string
  fio: string
  department: string
  position: string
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
  updatedAt?: string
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
  /** Иконка агента платформы (SVG), пусто — показывается буква названия. */
  iconSvg: string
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
  startedAt: string
  finishedAt: string
  summary: string
  answer: string
  calendarMeetings?: Array<{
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

export interface RegulationCreationProgress {
  answered: number
  remaining: number
  total: number
  currentProcessId: string
  currentProcessTitle: string
  currentProcessIndex: number
  processCount: number
  visible: boolean
}

export interface RegulationCreationSession {
  draftId: string
  status: string
  messages: RegulationCreationMessage[]
  resultRegulation: RegulationParseResult | null
  resultDocument: Record<string, unknown>
  resultDocumentPath: string
  sdkAgentId: string
  progress?: RegulationCreationProgress
}

export interface RegulationCreationHistoryItem {
  draftId: string
  status: string
  title: string
  preview: string
  messageCount: number
  hasResult: boolean
  canContinue: boolean
  createdAt: string
  updatedAt: string
}

export interface RegulationCreationTurn {
  session: RegulationCreationSession
  interview: Record<string, unknown>
  sdkPrompt: string
  sdkRules: string
  sdkAgentId: string
  forceCreate: boolean
  writeDocument: boolean
  useTools: boolean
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
  tool?: string
  requestId?: string
  arguments?: Record<string, unknown>
  result?: unknown
  ok?: boolean
  skipped?: boolean
  error?: string
  status?: string
  agentId?: string
  run_id?: string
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
  runId?: string
  requestId?: string
  payload?: AgentRunnerEvent
  question?: string
  options?: string[]
  needsFile?: boolean
  accept?: string[]
  context?: string
  blockTitle?: string
  tool?: string
  arguments?: Record<string, unknown>
  kind?:
    | 'design'
    | 'readiness'
    | 'regulation_creation'
    | 'demo'
    | 'run'
    | 'trigger'
    | 'form_orchestrator'
    | 'calc_orchestrator'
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
  receipt: string
  attachments: ChatAttachment[]
  agent: AgentSharePayload | null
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

// ---------- Анализ бизнес-процессов пользователя ----------

export interface BpDocument {
  id: string
  name: string
  /** extracting | extracted | analyzing | ready | error */
  status: string
  error: string
  type: string
  typeLabel: string
  title: string
  number: string
  summary: string
  chars: number
  pages: number | null
  analyzed: boolean
}

export interface BpProcessCard {
  id: string
  code: string
  name: string
  category: string
  summary: string
  trigger: string
  result: string
  automation: string
  /** Загруженные файлы, из которых агент выделил процесс. */
  sources: string[]
  /** empty | queued | running | done | error */
  passportStatus: string
  hasPassport: boolean
  recordings: number
  gapsStatus: string
  gaps: number
  openGaps: number
  instructionStatus: string
  hasInstruction: boolean
  /** По процессу сформирован ИИ-агент. */
  hasAgent: boolean
  busy: boolean
  liveSession: string
}

export interface BpLogEntry {
  time: string
  level: string
  text: string
}

export interface BpState {
  version: number
  fio: string
  position: string
  /** idle | analyzing | error */
  status: string
  /** analysis | processes */
  stage: string
  error: string
  busy: string
  activity: string
  documents: BpDocument[]
  processes: BpProcessCard[]
  log: BpLogEntry[]
  hasGemini: boolean
}

export interface BpPassportField {
  value: string
  /** doc | inferred | missing | manual | observed */
  basis: string
  source: string
}

export interface BpPassport {
  status?: string
  error?: string
  updated?: string
  fields?: Record<string, BpPassportField>
}

export interface BpGap {
  id: string
  kind: string
  priority: string
  step: string
  quote: string
  source: string
  problem: string
  question: string
  observe: string
  status: string
  resolution: string
  discrepancy?: string
}

export interface BpLayerStep {
  id: string
  n: string
  title: string
  actor: string
  source?: string
  status?: string
}

export interface BpBranch {
  id: string
  gateway: string
  question: string
  condition: string
  /** shown | told | unexplored */
  coverage: string
}

export interface BpProposal {
  id: string
  process: string
  kind: string
  current: string
  proposed: string
  reason: string
  evidence: string[]
  session: string
  timecode: string
  /** pending | approved | rework | rejected */
  status: string
}

export interface BpCompliance {
  time: string
  proposal_id: string
  text: string
}

export interface BpJournalEntry {
  session: string
  ts: number
  offset_s: number
  text: string
  step: string
}

export interface BpQuestion {
  id: string
  text: string
  asked_text?: string
  status: string
  kind?: string
  gap_id?: string
  answer?: { text: string; time?: string; author?: string }
}

export interface BpItem {
  id: string
  category: string
  text: string
  status: string
  time?: string
  author?: string
}

export interface BpRecording {
  id: string
  /** recording | done | aborted */
  status: string
  author: string
  started: string
  ended: string
  durationMs: number
  bytes: number
  hasVideo: boolean
  dialog: { who: string; text: string; time?: string }[]
}

export interface BpAgentTask {
  title: string
  prompt: string
  attachments: { name: string; mime: string; data: string }[]
}

export interface BpProcessView {
  version: number
  card: BpProcessCard
  regulationSections: string
  relatedDocs: string[]
  passport: BpPassport
  discovery: {
    summary: string
    steps: { n: string; title: string; actor: string; system: string; source: string }[]
    gaps: BpGap[]
    gapsStatus: string
    gapsError: string
    questions: BpQuestion[]
    items: BpItem[]
    model: Record<string, unknown> | null
    modelStatus: string
    modelError: string
    modelApplied: string
    instruction: { title: string; markdown: string; chars: number; updated: string; approved?: boolean } | null
    instructionStatus: string
    instructionError: string
    cardStatus: string
    documented: BpLayerStep[]
    actual: BpLayerStep[]
    proposed: BpLayerStep[]
    branches: BpBranch[]
    proposals: BpProposal[]
    compliance: BpCompliance[]
    journal: BpJournalEntry[]
    agent: { sessionId: string; agentId: string; created: string } | null
  }
  recordings: BpRecording[]
  activity: string
  hasGemini: boolean
}

export interface BpSchemaField {
  key: string
  title: string
  hint: string
}

/** «Видео экрана»: промежуток времени, отнесённый к процессу. */
export interface ScreenWatchInterval {
  day: string
  from: string
  to: string
  what: string
}

export interface ScreenWatchProcess {
  id: string
  name: string
  description: string
  apps: string[]
  steps: string[]
  intervals: ScreenWatchInterval[]
  minutes: number
}

export interface ScreenWatchPause {
  id: string
  day: string
  from: string
  to: string
  timeFrom: string
  timeTo: string
  minutes: number
  endedBy: string
  comment: string
}

export interface ScreenWatchDocument {
  id: string
  kind: 'instruction' | 'regulation'
  processId: string
  title: string
  status: 'pending' | 'running' | 'done' | 'error'
  error: string
  startedAt: string
  finishedAt: string
  file: boolean
}

/** Итог наблюдения: инструкции по процессам и регламент. «Далее» доступно, когда ready. */
export interface ScreenWatchDocuments {
  stage: 'recording' | 'incomplete' | 'settling' | 'empty' | 'ready'
  ready: boolean
  reason: string
  /** Запись остановлена ответом «Да, создать регламент»: документы начнутся сами после разбора. */
  requested: boolean
  status: '' | 'running' | 'done' | 'error'
  items: ScreenWatchDocument[]
}

export interface ScreenWatchCampaign {
  id: string
  status: 'active' | 'finished' | 'stopped'
  documents: ScreenWatchDocuments
  paused: boolean
  pausedAt: string
  pausedMinutes: number
  pauses: ScreenWatchPause[]
  daysTotal: number
  /** «Прочее»: последний день записи включительно. Пусто — срок в рабочих днях daysTotal. */
  untilDay: string
  /** Запись остановлена до завтра, если совпадает с today. */
  restDay: string
  days: string[]
  today: string
  createdAt: string
  finishedAt: string
  fragments: { total: number; done: number; pending: number; failed: number; lost: number; waitingAnalysis: number }
  recordedMinutes: number
  processes: ScreenWatchProcess[]
  summary: string
  analysis: { status: string; error: string; analyzedAt: string; nextAt: string }
  recent: { id: string; day: string; time: string; status: string; summary: string; error: string }[]
}

export interface ScreenWatchState {
  campaign: ScreenWatchCampaign | null
  ready: { gemini: boolean; agent: string }
}

/** Разбор записи процесса для ИИ-агента: процесс, вопросы сотруднику, инструкция, созданный агент. */
export interface ScreenAgentInfo {
  stage: '' | 'transcribing' | 'thinking' | 'questions' | 'ready' | 'creating' | 'done' | 'empty' | 'error'
  process: { name: string; description: string; apps: string[]; steps: string[] }
  questions: { id: string; text: string; why: string }[]
  /** Переписка по кругам: ход ИИ (реплика и вопросы), ответ сотрудника, note — «Сформировать агента». */
  chat: { role: 'ai' | 'user' | 'note'; text: string; questions: { text: string; why: string }[] }[]
  rounds: number
  maxRounds: number
  instruction: string
  error: string
  createError: string
  sessionId: string
  agentId: string
}

export type ScreenAgentCampaign = Omit<ScreenWatchCampaign, 'documents'> & { purpose: string; agent: ScreenAgentInfo }

export interface ScreenAgentState {
  campaign: ScreenAgentCampaign | null
  /** Идёт наблюдение для регламента — новая запись для агента не начнётся. */
  blocked: string
  ready: { gemini: boolean; agent: string }
}

/** Запись библиотеки инструкций: сведения, которые анализ регламентов получает у тех, кто её включил. */
export interface LibraryInstruction {
  id: string
  title: string
  description: string
  authorId: string
  authorFio: string
  createdAt: string
  updatedAt: string
  mine: boolean
  enabled: boolean
  /** Сколько сотрудников включили запись для себя. */
  users: number
}

export type LibrarySearchField = 'all' | 'title' | 'author'
export type LibraryScope = 'all' | 'enabled' | 'mine'

export interface LibraryList {
  items: LibraryInstruction[]
  enabledCount: number
}

export class ApiError extends Error {
  status: number
  constructor(message: string, status = 0) {
    super(message)
    this.status = status
    this.name = 'ApiError'
  }
}
