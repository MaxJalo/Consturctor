import assert from 'node:assert/strict'
import test from 'node:test'
import {
  boardIsEmpty,
  boardPath,
  FrameErrorGate,
  FRAME_MIN_HEIGHT,
  frameHeight,
  frameSrc,
  serviceNote,
  tileFigures,
  tileHint,
  tileTooltip
} from './agentBoard.ts'

const agent = { key: 'custom:anna', title: 'Анна' }

function planFact(extra = {}) {
  return {
    id: 't1',
    agent,
    kind: 'plan_fact',
    title: 'Выручка',
    description: '',
    unit: 'млн',
    plan: 120,
    fact: 95.5,
    bad_when: 'less',
    thresholds: { green: 100, yellow: 90 },
    tone: 'red',
    percent: 79.6,
    updated_at: '',
    ...extra
  }
}

test('plan-fact tile shows fact of plan, percent and the light rule', () => {
  const tile = planFact()
  assert.deepEqual(tileFigures(tile), { main: '95,5', rest: 'из 120 млн' })
  assert.equal(tileHint(tile), 'выполнено 79,6%')
  assert.equal(tileHint(planFact({ description: 'за неделю' })), 'за неделю')
  assert.equal(
    tileTooltip(tile),
    'Выручка\nПлан 120, факт 95,5 (79,6%)\nПлохо, когда выполнение ниже: зелёный от 100%, жёлтый от 90%\nАгент: Анна'
  )
  const costs = planFact({ bad_when: 'more', thresholds: { green: 100, yellow: 110 }, percent: null, plan: 0 })
  assert.match(tileTooltip(costs), /Плохо, когда выполнение выше: зелёный до 100%, жёлтый до 110%/)
  assert.equal(tileHint(costs), '')
})

test('value tile shows a string or a number with its unit', () => {
  const text = { ...planFact(), kind: 'value', value: 'в работе', unit: '', thresholds: undefined, bad_when: undefined }
  assert.deepEqual(tileFigures(text), { main: 'в работе', rest: '' })
  assert.equal(tileTooltip(text), 'Выручка\nАгент: Анна')
  const number = { ...planFact(), kind: 'value', value: 1234.5, unit: 'шт.', bad_when: 'more', thresholds: { green: 0, yellow: 5 } }
  assert.deepEqual(tileFigures(number), { main: '1\u00a0234,5', rest: 'шт.' })
  assert.match(tileTooltip(number), /значение выше: зелёный до 0 шт\., жёлтый до 5 шт\./)
})

test('board path waits for changes only after the first read', () => {
  assert.equal(boardPath(0), '/api/v1/board')
  assert.equal(boardPath(17), '/api/v1/board?rev=17&wait=25')
})

test('service note explains stale data', () => {
  assert.equal(serviceNote({ state: 'running', url: 'http://127.0.0.1:1', port: 1, error: '' }), '')
  assert.equal(serviceNote({ state: 'none', url: '', port: 0, error: '' }), '')
  assert.match(serviceNote({ state: 'stopped', url: '', port: 0, error: '' }), /сохранённые данные/)
  assert.equal(
    serviceNote({ state: 'stopped', url: '', port: 0, error: 'Сервис запускали на компьютере PC-2' }),
    'Сервис запускали на компьютере PC-2 — показаны сохранённые данные'
  )
  assert.equal(serviceNote({ state: 'error', url: '', port: 0, error: 'упал' }), 'Сервис агента не работает: упал')
})

test('frame source and empty board', () => {
  assert.equal(
    frameSrc('http://127.0.0.1:9000/', { frame_url: '/api/v1/board/areas/a/frame?v=1&s=0' }),
    'http://127.0.0.1:9000/api/v1/board/areas/a/frame?v=1&s=0'
  )
  assert.equal(boardIsEmpty({ rev: 1, owner: 'x', tiles: [], areas: [] }), true)
  assert.equal(boardIsEmpty({ rev: 1, owner: 'x', tiles: [planFact()], areas: [] }), false)
})

test('frame fits its content but never grows past the area height', () => {
  assert.equal(frameHeight(null, 360), 360)
  assert.equal(frameHeight(228.4, 360), 229)
  assert.equal(frameHeight(1200, 360), 360)
  assert.equal(frameHeight(0, 360), FRAME_MIN_HEIGHT)
})

test('frame errors are deduplicated and limited per code version', () => {
  const gate = new FrameErrorGate(2)
  assert.equal(gate.allow('a', 1, 'boom'), true)
  assert.equal(gate.allow('a', 1, 'boom'), false)
  assert.equal(gate.allow('a', 1, 'bang'), true)
  assert.equal(gate.allow('a', 1, 'third'), false)
  assert.equal(gate.allow('a', 2, 'boom'), true)
  assert.equal(gate.allow('b', 1, 'boom'), true)
  assert.equal(gate.allow('b', 1, '  '), false)
})
