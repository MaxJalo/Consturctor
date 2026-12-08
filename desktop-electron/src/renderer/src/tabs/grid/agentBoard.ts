/** Лист «ИИ-агенты» на вкладке «Сегодня»: что приходит с платформы агентов и как это показать. */

export type BoardTone = 'green' | 'yellow' | 'red' | ''

export type BoardAgent = { key: string; title: string }

export type BoardTile = {
  id: string
  agent: BoardAgent
  kind: 'plan_fact' | 'value'
  title: string
  description: string
  unit: string
  plan?: number
  fact?: number
  value?: string | number
  bad_when?: 'less' | 'more'
  thresholds?: { green: number; yellow: number }
  tone: BoardTone
  percent: number | null
  updated_at: string
}

export type BoardService = {
  state: 'none' | 'stopped' | 'starting' | 'running' | 'error'
  url: string
  port: number
  error: string
}

export type BoardArea = {
  id: string
  agent: BoardAgent
  title: string
  width: 'half' | 'full'
  height: number
  code_rev: number
  data_rev: number
  data: unknown
  service: BoardService
  frame_url: string
  updated_at: string
}

export type AgentBoard = { rev: number; owner: string; tiles: BoardTile[]; areas: BoardArea[] }

/** Сколько ждать изменений листа в одном запросе, секунд: платформа держит не дольше 30. */
export const BOARD_WAIT_S = 25

export function boardPath(rev: number): string {
  return rev ? `/api/v1/board?rev=${rev}&wait=${BOARD_WAIT_S}` : '/api/v1/board'
}

const numbers = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 })

export function formatBoardNumber(value: number): string {
  return Number.isFinite(value) ? numbers.format(value) : '—'
}

function withUnit(text: string, unit: string): string {
  return unit ? `${text} ${unit}` : text
}

/** Крупное число плитки и то, что пишется после него мельче. */
export function tileFigures(tile: BoardTile): { main: string; rest: string } {
  if (tile.kind === 'plan_fact') {
    return {
      main: formatBoardNumber(tile.fact ?? Number.NaN),
      rest: withUnit(`из ${formatBoardNumber(tile.plan ?? Number.NaN)}`, tile.unit)
    }
  }
  const value = tile.value
  return { main: typeof value === 'number' ? formatBoardNumber(value) : String(value ?? '—'), rest: tile.unit }
}

export function tileHint(tile: BoardTile): string {
  if (tile.description) return tile.description
  if (tile.kind === 'plan_fact' && tile.percent !== null) return `выполнено ${formatBoardNumber(tile.percent)}%`
  return ''
}

function thresholdRule(tile: BoardTile): string {
  const limits = tile.thresholds
  if (!limits || !tile.bad_when) return ''
  const sign = tile.kind === 'plan_fact' ? '%' : tile.unit ? ` ${tile.unit}` : ''
  const green = `${formatBoardNumber(limits.green)}${sign}`
  const yellow = `${formatBoardNumber(limits.yellow)}${sign}`
  const what = tile.kind === 'plan_fact' ? 'выполнение' : 'значение'
  return tile.bad_when === 'less'
    ? `Плохо, когда ${what} ниже: зелёный от ${green}, жёлтый от ${yellow}`
    : `Плохо, когда ${what} выше: зелёный до ${green}, жёлтый до ${yellow}`
}

export function tileTooltip(tile: BoardTile): string {
  const lines = [tile.title, tile.description]
  if (tile.kind === 'plan_fact') {
    const percent = tile.percent === null ? '' : ` (${formatBoardNumber(tile.percent)}%)`
    lines.push(
      `План ${formatBoardNumber(tile.plan ?? Number.NaN)}, факт ${formatBoardNumber(tile.fact ?? Number.NaN)}${percent}`
    )
  }
  lines.push(thresholdRule(tile), `Агент: ${tile.agent.title}`)
  return lines.filter(Boolean).join('\n')
}

export function serviceNote(service: BoardService): string {
  if (service.state === 'error') return `Сервис агента не работает: ${service.error || 'нет ответа'}`
  if (service.state === 'stopped') {
    return service.error
      ? `${service.error} — показаны сохранённые данные`
      : 'Сервис агента сейчас не запущен — показаны сохранённые данные'
  }
  return ''
}

export const FRAME_MIN_HEIGHT = 48

/** Фрейм по высоте содержимого, но не выше height области. Пока страница не сообщила размер — height. */
export function frameHeight(content: number | null, limit: number): number {
  if (content === null) return limit
  return Math.min(limit, Math.max(FRAME_MIN_HEIGHT, Math.ceil(content)))
}

export function frameSrc(base: string, area: BoardArea): string {
  return `${base.replace(/\/+$/, '')}${area.frame_url}`
}

export function boardIsEmpty(board: AgentBoard): boolean {
  return !board.tiles.length && !board.areas.length
}

/** Ошибки скрипта области уходят агенту, но не потоком: одинаковые и сверх лимита за версию кода — отбрасываем. */
export class FrameErrorGate {
  private readonly seen = new Map<string, Set<string>>()
  private readonly limit: number

  constructor(limit = 10) {
    this.limit = limit
  }

  allow(areaId: string, codeRev: number, message: string): boolean {
    const key = `${areaId}:${codeRev}`
    const text = message.trim()
    if (!text) return false
    const sent = this.seen.get(key) ?? new Set<string>()
    if (sent.has(text) || sent.size >= this.limit) return false
    sent.add(text)
    this.seen.set(key, sent)
    return true
  }
}
