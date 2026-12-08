import { useEffect, useRef, useState } from 'react'
import { api } from '../../api/client'
import { SalaryNotice } from './SalaryNotice'
import type { MotivationKpi, MotivationPosition } from './salaryMotivation'
import {
  analysisLine,
  confidenceTone,
  defaultPeriod,
  employeeResult,
  formatNumber,
  isWorking,
  kpiTone,
  latestPeriod,
  markOf,
  periodLabel,
  sameMark,
  type KpiCalc,
  type KpiEmployee,
  type KpiSource,
  type KpiSourceRef,
  type PositionState
} from './salaryKpi'

const POLL_MS = 2500
const READY_NOTE =
  'Должность уже разобрана. Следующий шаг — агент расчёта зарплаты по ней — будет описан позже. ' +
  'Пока можно посчитать KPI по сотрудникам значком ▶ у показателя.'

function message(reason: unknown, fallback: string): string {
  return reason instanceof Error && reason.message ? reason.message : fallback
}

function Sources({ title, instruction, refs }: { title: string; instruction: string; refs: KpiSourceRef[] }) {
  return (
    <div className="salary-kpi-source">
      <span>{title}</span>
      <p>{instruction || '—'}</p>
      {refs.length ? (
        <ul>
          {refs.map((ref, index) => (
            <li key={`${ref.entity}-${index}`}>
              <code>{ref.entity}</code>
              {ref.fields ? ` · ${ref.fields}` : ''}
              {ref.filter ? <small>отбор: {ref.filter}</small> : null}
              {ref.note ? <small>{ref.note}</small> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

function SourceDetails({ source }: { source: KpiSource }) {
  return (
    <details className="salary-kpi-details">
      <summary>Откуда считать в 1С</summary>
      <Sources title="План" instruction={source.plan_instruction} refs={source.plan_sources} />
      <Sources title="Факт" instruction={source.fact_instruction} refs={source.fact_sources} />
      {source.formula ? (
        <div className="salary-kpi-source">
          <span>Процент</span>
          <p>{source.formula}</p>
        </div>
      ) : null}
      {source.employee_link ? (
        <div className="salary-kpi-source">
          <span>Как найти строки сотрудника</span>
          <p>{source.employee_link}</p>
        </div>
      ) : null}
    </details>
  )
}

function EmployeeWhy({ employee }: { employee: KpiEmployee }) {
  return (
    <div className="salary-why">
      <dl>
        <div>
          <dt>План</dt>
          <dd>
            {formatNumber(employee.plan)} {employee.unit}
          </dd>
        </div>
        <div>
          <dt>Факт</dt>
          <dd>
            {formatNumber(employee.fact)} {employee.unit}
          </dd>
        </div>
        <div>
          <dt>Совпадение с должностью</dt>
          <dd>
            {employee.confidence}% · {employee.position || 'должность в 1С не указана'}
          </dd>
        </div>
      </dl>
      {employee.match_reason ? <p className="salary-why-match">{employee.match_reason}</p> : null}
      <p>{employee.explanation || 'Процент ещё не посчитан.'}</p>
      {employee.evidence.length ? (
        <ul>
          {employee.evidence.map((item, index) => (
            <li key={index}>
              <code>{item.entity || '1С'}</code>
              {item.value !== null && item.value !== '' ? (
                <strong> = {typeof item.value === 'number' ? formatNumber(item.value) : item.value}</strong>
              ) : null}
              {item.note ? <span> — {item.note}</span> : null}
              {item.filter ? <small>отбор: {item.filter}</small> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}

function CalcResult({ calc, onStop }: { calc: KpiCalc; onStop: () => void }) {
  const [open, setOpen] = useState('')
  const working = calc.status === 'processing'
  return (
    <section className="salary-calc" aria-label={`Расчёт за ${periodLabel(calc.period)}`}>
      <header>
        {working ? <span className="salary-agent-pulse" aria-hidden /> : null}
        <strong>
          {working ? 'Считаю' : 'Расчёт'} за {periodLabel(calc.period)}
        </strong>
        <span>
          {working
            ? calc.activity || 'Агент работает…'
            : calc.status === 'done'
              ? `Сотрудников: ${calc.employees.length}`
              : calc.status === 'cancelled'
                ? 'Остановлен'
                : `Не удался: ${calc.error}`}
        </span>
        {working ? (
          <button type="button" onClick={onStop}>
            Остановить
          </button>
        ) : null}
      </header>
      {calc.employees.length ? (
        <table>
          <thead>
            <tr>
              <th>Сотрудник</th>
              <th>Должность в 1С</th>
              <th>Уверенность</th>
              <th>KPI</th>
            </tr>
          </thead>
          <tbody>
            {calc.employees.map((employee) => {
              const key = employee.employee_key || employee.fio
              const expanded = open === key
              return [
                <tr
                  key={key}
                  className={expanded ? 'is-open' : ''}
                  tabIndex={0}
                  title="Почему такой процент"
                  onClick={() => setOpen(expanded ? '' : key)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' || event.key === ' ') setOpen(expanded ? '' : key)
                  }}
                >
                  <td>{employee.fio}</td>
                  <td>{employee.position}</td>
                  <td>
                    <span className={`salary-confidence is-${confidenceTone(employee.confidence)}`}>
                      {employee.confidence}%
                    </span>
                  </td>
                  <td className="salary-calc-percent">{employeeResult(employee)}</td>
                </tr>,
                expanded ? (
                  <tr key={`${key}-why`} className="salary-why-row">
                    <td colSpan={4}>
                      <EmployeeWhy employee={employee} />
                    </td>
                  </tr>
                ) : null
              ]
            })}
          </tbody>
        </table>
      ) : !working ? (
        <p className="salary-note">{calc.summary || 'Сотрудников на этой должности агент не нашёл.'}</p>
      ) : null}
    </section>
  )
}

function KpiTile({
  kpi,
  state,
  period,
  busy,
  onRun,
  onStop
}: {
  kpi: MotivationKpi
  state: PositionState | null
  period: string
  busy: boolean
  onRun: (kpiNo: number) => void
  onStop: (calcId: number) => void
}) {
  const item = state?.kpis.find((entry) => entry.no === kpi.no)
  const source = item?.source ?? null
  const calc = item?.calc ?? null
  const tone = kpiTone(source)
  const running = calc?.status === 'processing'
  return (
    <li className={`salary-kpi is-${tone}`}>
      <div className="salary-kpi-head">
        <strong>
          {kpi.no}. {kpi.name}
        </strong>
        <span>{kpi.weight_pct.toLocaleString('ru-RU')}%</span>
        {tone === 'ready' ? (
          <button
            type="button"
            className="salary-kpi-run"
            disabled={busy || running}
            title={`Найти сотрудников должности и посчитать KPI за ${periodLabel(period)}`}
            aria-label={`Посчитать «${kpi.name}» по сотрудникам`}
            onClick={() => onRun(kpi.no)}
          >
            ▶
          </button>
        ) : null}
      </div>
      {kpi.formula ? (
        <p>
          <span>Как считать</span>
          {kpi.formula}
        </p>
      ) : null}
      <p>
        <span>Откуда брать</span>
        {kpi.source || 'В положении источник отдельно не указан.'}
      </p>
      {tone === 'blocked' ? (
        <p className="salary-kpi-reason">
          <span>Нельзя посчитать</span>
          {source?.reason}
        </p>
      ) : null}
      {source?.computable ? <SourceDetails source={source} /> : null}
      {calc ? <CalcResult calc={calc} onStop={() => onStop(calc.id)} /> : null}
    </li>
  )
}

export function MotivationCard({
  uploadId,
  position,
  calculationRule,
  editable,
  request,
  onRequestHandled,
  onChanged
}: {
  uploadId: number
  position: MotivationPosition
  calculationRule: string
  /** Разбирать и считать можно только должности действующего положения. */
  editable: boolean
  /** Растёт, когда у должности в списке нажали «Рассчитать». */
  request: number
  onRequestHandled: () => void
  onChanged: () => void
}): React.JSX.Element {
  const [state, setState] = useState<PositionState | null>(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [period, setPeriod] = useState(() => defaultPeriod(new Date()))
  const [wake, setWake] = useState(0)
  const handled = useRef(0)

  useEffect(() => {
    let alive = true
    let timer = 0
    const tick = async (): Promise<void> => {
      try {
        const next = await api.getSalaryPosition(uploadId, position.card_no)
        if (!alive) return
        setState(next)
        if (isWorking(next)) timer = window.setTimeout(() => void tick(), POLL_MS)
      } catch (reason) {
        if (alive) setNotice(message(reason, 'Не удалось прочитать разбор должности'))
      }
    }
    void tick()
    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [uploadId, position.card_no, wake])

  const mark = state ? markOf(state) : undefined
  const shownMark = position.analysis ?? null
  useEffect(() => {
    if (mark === undefined || sameMark(mark, shownMark)) return
    onChanged()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mark?.status, mark?.blocked, shownMark?.status, shownMark?.blocked])

  async function analyse(force: boolean): Promise<void> {
    setBusy(true)
    setNotice('')
    try {
      const result = await api.analyseSalaryPosition(uploadId, position.card_no, force)
      setState(result)
      if (result.ready && !result.started) setNotice(READY_NOTE)
      setWake((value) => value + 1)
    } catch (reason) {
      setNotice(message(reason, 'Не удалось запустить разбор должности'))
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    if (!request || request === handled.current || !editable) return
    handled.current = request
    onRequestHandled()
    void analyse(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request])

  async function act(run: () => Promise<PositionState>, fallback: string): Promise<void> {
    setBusy(true)
    setNotice('')
    try {
      setState(await run())
      setWake((value) => value + 1)
    } catch (reason) {
      setNotice(message(reason, fallback))
    } finally {
      setBusy(false)
    }
  }

  const analysis = state?.analysis ?? null
  const analysing = analysis?.status === 'processing'
  const done = analysis?.status === 'done'

  return (
    <>
      <header>
        <h2>{position.position}</h2>
        {position.code ? <p>{position.code}</p> : null}
        {position.service ? <p>Служба: {position.service}</p> : null}
        {position.group ? <p>Группа: {position.group}</p> : null}
        {position.unit ? <p>Подразделение: {position.unit}</p> : null}
        {!position.service && !position.group && !position.unit && position.department ? (
          <p>{position.department}</p>
        ) : null}
      </header>
      {editable ? (
        <section className={`salary-analysis is-${analysis?.status ?? 'none'}`} aria-label="Разбор должности">
          {analysing ? <span className="salary-agent-pulse" aria-hidden /> : null}
          <p>{state ? analysisLine(analysis, state.kpis) : 'Читаю разбор должности…'}</p>
          {analysing ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => void act(() => api.cancelSalaryAnalysis(analysis.id), 'Не удалось остановить агента')}
            >
              Остановить
            </button>
          ) : (
            <button type="button" disabled={busy || !state} onClick={() => void analyse(done)}>
              {done ? 'Разобрать заново' : 'Рассчитать'}
            </button>
          )}
        </section>
      ) : null}
      {notice ? <SalaryNotice onClose={() => setNotice('')}>{notice}</SalaryNotice> : null}
      {done && analysis.position_hint ? <p className="salary-note">В 1С: {analysis.position_hint}</p> : null}
      {done && analysis.summary ? (
        <details className="salary-kpi-details">
          <summary>Итог разбора</summary>
          <p>{analysis.summary}</p>
        </details>
      ) : null}
      {calculationRule ? <p className="salary-formula">{calculationRule}</p> : null}
      {done && editable ? (
        <label className="salary-month">
          Период расчёта KPI
          <input
            type="month"
            value={period}
            max={latestPeriod(new Date())}
            onChange={(event) => setPeriod(event.target.value || defaultPeriod(new Date()))}
          />
        </label>
      ) : null}
      <ol>
        {position.kpis.map((kpi) => (
          <KpiTile
            key={kpi.no}
            kpi={kpi}
            state={state}
            period={period}
            busy={busy || !editable}
            onRun={(kpiNo) =>
              void act(
                () => api.calculateSalaryKpi(analysis?.id ?? 0, kpiNo, period),
                'Не удалось запустить расчёт KPI'
              )
            }
            onStop={(calcId) => void act(() => api.cancelSalaryCalc(calcId), 'Не удалось остановить расчёт')}
          />
        ))}
      </ol>
    </>
  )
}
