export type AgentRunStatus = 'processing' | 'done' | 'error' | 'cancelled'

/** Отметка у должности в списке: разобрана ли и сколько её KPI нельзя посчитать. */
export type PositionMark = {
  status: AgentRunStatus
  blocked: number
}

export type KpiSourceRef = {
  entity: string
  fields: string
  filter: string
  note: string
}

/** Вывод разбора по KPI: можно ли посчитать и откуда в 1С брать план и факт. */
export type KpiSource = {
  kpi_no: number
  computable: boolean
  reason: string
  plan_instruction: string
  fact_instruction: string
  plan_sources: KpiSourceRef[]
  fact_sources: KpiSourceRef[]
  formula: string
  employee_link: string
}

export type KpiEvidence = {
  entity: string
  filter: string
  value: string | number | null
  note: string
}

export type KpiEmployee = {
  employee_key: string
  fio: string
  position: string
  department: string
  confidence: number
  match_reason: string
  computed: boolean
  plan: number | null
  fact: number | null
  percent: number | null
  unit: string
  explanation: string
  evidence: KpiEvidence[]
}

export type KpiCalc = {
  id: number
  kpi_no: number
  period: string
  status: AgentRunStatus
  activity: string
  error: string
  summary: string
  author: string
  created_at: string
  finished_at: string
  employees: KpiEmployee[]
}

export type PositionAnalysis = {
  id: number
  upload_id: number
  card_no: number
  status: AgentRunStatus
  activity: string
  error: string
  summary: string
  position_hint: string
  author: string
  created_at: string
  finished_at: string
}

export type PositionKpiState = {
  no: number
  source: KpiSource | null
  calc: KpiCalc | null
}

export type PositionState = {
  upload_id: number
  card_no: number
  analysis: PositionAnalysis | null
  kpis: PositionKpiState[]
}

/** Ответ кнопки расчёта: started — агент разбора запущен, ready — должность уже разобрана. */
export type AnalysisStart = PositionState & {
  started: boolean
  ready: boolean
}

export type KpiTone = 'unknown' | 'blocked' | 'ready'

/** Прошлый месяц: KPI считают по закрытому периоду. */
export function defaultPeriod(today: Date): string {
  const previous = new Date(today.getFullYear(), today.getMonth() - 1, 1)
  return `${previous.getFullYear()}-${String(previous.getMonth() + 1).padStart(2, '0')}`
}

/** Месяц, который ещё не начался, посчитать нельзя. */
export function latestPeriod(today: Date): string {
  return `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}`
}

export function periodLabel(period: string): string {
  const [year, month] = period.split('-').map(Number)
  if (!year || !month) return period
  return new Intl.DateTimeFormat('ru-RU', { month: 'long', year: 'numeric' }).format(new Date(year, month - 1, 1))
}

/** Красная плитка — KPI, для которого разбор не нашёл план или факт. */
export function kpiTone(source: KpiSource | null): KpiTone {
  if (!source) return 'unknown'
  return source.computable ? 'ready' : 'blocked'
}

/** Агент ещё работает над должностью: страницу надо опрашивать. */
export function isWorking(state: PositionState | null): boolean {
  if (!state) return false
  if (state.analysis?.status === 'processing') return true
  return state.kpis.some((kpi) => kpi.calc?.status === 'processing')
}

/** Отметка, которую должность должна иметь в списке по её текущему разбору. */
export function markOf(state: PositionState): PositionMark | null {
  if (!state.analysis) return null
  const blocked = state.kpis.filter((kpi) => kpi.source && !kpi.source.computable).length
  return { status: state.analysis.status, blocked }
}

/** Пока агент работает, число красных KPI растёт с каждым выводом — сверяем только статус. */
export function sameMark(actual: PositionMark | null, shown: PositionMark | null): boolean {
  if (!actual || !shown) return actual === shown
  if (actual.status !== shown.status) return false
  return actual.status === 'processing' || actual.blocked === shown.blocked
}

export function markLabel(mark: PositionMark | null | undefined): string {
  if (!mark) return ''
  if (mark.status === 'processing') return 'разбирается'
  if (mark.status === 'error') return 'разбор не удался'
  if (mark.status === 'cancelled') return 'разбор остановлен'
  return mark.blocked ? `разобрана · не посчитать: ${mark.blocked}` : 'разобрана'
}

export function analysisLine(analysis: PositionAnalysis | null, kpis: PositionKpiState[]): string {
  if (!analysis) return 'Не разобрана: агент ещё не искал в 1С, откуда считать её KPI'
  if (analysis.status === 'processing') return analysis.activity || 'Агент ищет в 1С таблицы плана и факта…'
  if (analysis.status === 'error') return `Разбор не удался: ${analysis.error}`
  if (analysis.status === 'cancelled') return 'Разбор остановлен'
  const ready = kpis.filter((kpi) => kpi.source?.computable).length
  return `Разобрана: посчитать можно ${ready} из ${kpis.length} KPI`
}

export function formatNumber(value: number | null): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('ru-RU', { maximumFractionDigits: 2 })
}

export function formatPercent(value: number | null): string {
  return value === null || value === undefined ? '—' : `${formatNumber(value)}%`
}

/** Сотрудников с уверенностью ниже 60 агент не считает: их совпадение с должностью сомнительно. */
export const CALC_CONFIDENCE = 60

export function confidenceTone(confidence: number): 'high' | 'medium' | 'low' {
  if (confidence >= 85) return 'high'
  if (confidence >= CALC_CONFIDENCE) return 'medium'
  return 'low'
}

export function employeeResult(employee: KpiEmployee): string {
  if (employee.computed) return formatPercent(employee.percent)
  return employee.confidence < CALC_CONFIDENCE ? 'не считали' : 'считается…'
}
