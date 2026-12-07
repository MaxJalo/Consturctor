import { existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { app } from 'electron'

export type ItcEmployee = {
  fio: string
  position: string
  department: string
}

const EMPTY_KEY = '00000000-0000-0000-0000-000000000000'
const PAGE = 1000

function envPath(): string {
  const roots = [process.cwd(), app.getAppPath(), dirname(app.getAppPath())]
  const relative = ['..', '..', '..', 'Constructor', 'Constructor', 'backend', '.env']
  for (const root of roots) {
    const path = join(root, ...relative)
    if (existsSync(path)) return path
  }
  return ''
}

function readEnv(path: string): Record<string, string> {
  const env: Record<string, string> = {}
  for (const line of readFileSync(path, 'utf8').split(/\r?\n/)) {
    const trimmed = line.trim()
    if (!trimmed || trimmed.startsWith('#') || !trimmed.includes('=')) continue
    const eq = trimmed.indexOf('=')
    env[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1).trim()
  }
  return env
}

async function readPage(
  url: string,
  authorization: string,
  timeoutSec: number
): Promise<Record<string, unknown>[]> {
  const response = await fetch(url, {
    headers: { Authorization: authorization, Accept: 'application/json' },
    signal: AbortSignal.timeout(timeoutSec * 1000)
  })
  if (!response.ok) {
    throw new Error(`1С ИТЦ ответила ${response.status}`)
  }
  const payload = (await response.json()) as { value?: Record<string, unknown>[] }
  return Array.isArray(payload.value) ? payload.value : []
}

async function readAll(
  root: string,
  authorization: string,
  timeoutSec: number,
  entity: string,
  select: string,
  suffix = ''
): Promise<Record<string, unknown>[]> {
  const rows: Record<string, unknown>[] = []
  let skip = 0
  let previousFirst = ''
  while (skip < 20000) {
    const params = new URLSearchParams({
      $format: 'json',
      $select: select,
      $top: String(PAGE),
      $skip: String(skip)
    })
    const page = await readPage(
      `${root}${encodeURIComponent(entity)}${suffix}?${params}`,
      authorization,
      timeoutSec
    )
    const first = JSON.stringify(page[0] ?? null)
    if (!page.length || first === previousFirst) break
    previousFirst = first
    rows.push(...page)
    if (page.length < PAGE) break
    skip += page.length
  }
  return rows
}

function text(row: Record<string, unknown>, key: string): string {
  return String(row[key] ?? '').trim()
}

export async function loadItcEmployees(): Promise<{ ok: boolean; people: ItcEmployee[]; error?: string }> {
  const path = envPath()
  if (!path) return { ok: false, people: [], error: 'Не найден локальный файл подключения 1С ИТЦ' }
  const env = readEnv(path)
  const root = (env.ITC_ONEC_ODATA_URL || '').replace(/\/+$/, '')
  const user = env.ITC_ONEC_ODATA_USER || ''
  const password = env.ITC_ONEC_ODATA_PASSWORD || ''
  if (!root || !user || !password) {
    return { ok: false, people: [], error: 'В локальном файле нет адреса или логина 1С ИТЦ' }
  }
  const timeoutSec = Math.max(5, Number(env.ITC_ONEC_ODATA_TIMEOUT || 15) || 15)
  const authorization = `Basic ${Buffer.from(`${user}:${password}`).toString('base64')}`
  const base = `${root}/`
  try {
    const [history, employees, departments, positions] = await Promise.all([
      readAll(
        base,
        authorization,
        timeoutSec,
        'InformationRegister_КадроваяИсторияСотрудников_RecordType',
        'Сотрудник_Key,Подразделение_Key,Должность_Key,ВидСобытия',
        '/SliceLast'
      ),
      readAll(base, authorization, timeoutSec, 'Catalog_Сотрудники', 'Ref_Key,Description,DeletionMark'),
      readAll(base, authorization, timeoutSec, 'Catalog_ПодразделенияОрганизаций', 'Ref_Key,Description'),
      readAll(base, authorization, timeoutSec, 'Catalog_Должности', 'Ref_Key,Description')
    ])
    const names = new Map(employees.map((row) => [text(row, 'Ref_Key'), text(row, 'Description')]))
    const departmentNames = new Map(departments.map((row) => [text(row, 'Ref_Key'), text(row, 'Description')]))
    const positionNames = new Map(positions.map((row) => [text(row, 'Ref_Key'), text(row, 'Description')]))
    const people = new Map<string, ItcEmployee>()
    for (const row of history) {
      if (text(row, 'ВидСобытия') === 'Увольнение') continue
      const fio = names.get(text(row, 'Сотрудник_Key')) || ''
      if (!fio) continue
      const departmentKey = text(row, 'Подразделение_Key')
      const positionKey = text(row, 'Должность_Key')
      people.set(fio, {
        fio,
        department: departmentKey && departmentKey !== EMPTY_KEY ? departmentNames.get(departmentKey) || '' : '',
        position: positionKey && positionKey !== EMPTY_KEY ? positionNames.get(positionKey) || '' : ''
      })
    }
    return {
      ok: true,
      people: [...people.values()].sort((left, right) => left.fio.localeCompare(right.fio, 'ru'))
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Не удалось прочитать 1С ИТЦ'
    return { ok: false, people: [], error: message }
  }
}
