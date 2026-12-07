import assert from 'node:assert/strict'
import test from 'node:test'
import {
  analysisLine,
  confidenceTone,
  defaultPeriod,
  employeeResult,
  formatPercent,
  isWorking,
  kpiTone,
  latestPeriod,
  markLabel,
  markOf,
  sameMark
} from './salaryKpi.ts'

function source(computable, reason = '') {
  return {
    kpi_no: 1,
    computable,
    reason,
    plan_instruction: computable ? 'План из Document_ПланПроизводства' : '',
    fact_instruction: computable ? 'Факт из AccumulationRegister_ВыпускПродукции' : '',
    plan_sources: [],
    fact_sources: [],
    formula: '',
    employee_link: ''
  }
}

function analysis(status) {
  return { id: 1, status, activity: 'Ищет таблицы в 1С ИТЦ', error: 'нет связи с 1С' }
}

function employee(confidence, computed, percent = null) {
  return { fio: 'Иванов И. И.', confidence, computed, percent }
}

test('KPI считают по прошлому месяцу, а текущий месяц — последний доступный', () => {
  assert.equal(defaultPeriod(new Date(2026, 11, 1)), '2026-11')
  assert.equal(defaultPeriod(new Date(2026, 0, 15)), '2025-12')
  assert.equal(latestPeriod(new Date(2026, 11, 1)), '2026-12')
})

test('плитка красная, когда разбор не нашёл план или факт', () => {
  assert.equal(kpiTone(null), 'unknown')
  assert.equal(kpiTone(source(false, 'В 1С нет журнала инструктажей')), 'blocked')
  assert.equal(kpiTone(source(true)), 'ready')
})

test('страницу опрашивают, пока работает разбор или расчёт какого-то KPI', () => {
  assert.equal(isWorking(null), false)
  assert.equal(isWorking({ analysis: analysis('processing'), kpis: [] }), true)
  assert.equal(isWorking({ analysis: analysis('done'), kpis: [{ no: 1, source: null, calc: null }] }), false)
  assert.equal(
    isWorking({ analysis: analysis('done'), kpis: [{ no: 1, source: source(true), calc: { status: 'processing' } }] }),
    true
  )
})

test('отметка в списке говорит, сколько KPI нельзя посчитать', () => {
  assert.equal(markLabel(null), '')
  assert.equal(markLabel({ status: 'done', blocked: 0 }), 'разобрана')
  assert.equal(markLabel({ status: 'done', blocked: 2 }), 'разобрана · не посчитать: 2')
  assert.equal(markLabel({ status: 'processing', blocked: 0 }), 'разбирается')
  assert.equal(markLabel({ status: 'error', blocked: 0 }), 'разбор не удался')
})

test('список обновляют, когда отметка должности разошлась с её разбором', () => {
  const kpis = [
    { no: 1, source: source(true), calc: null },
    { no: 2, source: source(false, 'нет данных'), calc: null }
  ]
  assert.equal(markOf({ analysis: null, kpis }), null)
  assert.deepEqual(markOf({ analysis: analysis('done'), kpis }), { status: 'done', blocked: 1 })
  assert.equal(sameMark(null, null), true)
  assert.equal(sameMark({ status: 'processing', blocked: 0 }, null), false)
  assert.equal(sameMark({ status: 'processing', blocked: 2 }, { status: 'processing', blocked: 0 }), true)
  assert.equal(sameMark({ status: 'done', blocked: 2 }, { status: 'processing', blocked: 2 }), false)
  assert.equal(sameMark({ status: 'done', blocked: 2 }, { status: 'done', blocked: 1 }), false)
})

test('строка разбора показывает ход агента и итог', () => {
  const kpis = [
    { no: 1, source: source(true), calc: null },
    { no: 2, source: source(false, 'нет данных'), calc: null }
  ]
  assert.match(analysisLine(null, kpis), /Не разобрана/)
  assert.equal(analysisLine(analysis('processing'), kpis), 'Ищет таблицы в 1С ИТЦ')
  assert.equal(analysisLine(analysis('error'), kpis), 'Разбор не удался: нет связи с 1С')
  assert.equal(analysisLine(analysis('done'), kpis), 'Разобрана: посчитать можно 1 из 2 KPI')
})

test('сотрудника с сомнительным совпадением не считают', () => {
  assert.equal(confidenceTone(95), 'high')
  assert.equal(confidenceTone(60), 'medium')
  assert.equal(confidenceTone(55), 'low')
  assert.equal(employeeResult(employee(55, false)), 'не считали')
  assert.equal(employeeResult(employee(90, false)), 'считается…')
  assert.equal(employeeResult(employee(90, true, 104.5)), formatPercent(104.5))
  assert.equal(formatPercent(null), '—')
})
