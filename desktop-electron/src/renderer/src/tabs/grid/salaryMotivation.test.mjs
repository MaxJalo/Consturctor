import assert from 'node:assert/strict'
import test from 'node:test'
import {
  acceptsDocument,
  failedUpload,
  filterPositions,
  groupsOf,
  motivationVersions,
  placeLine,
  servicesOf
} from './salaryMotivation.ts'

function position(card_no, name, service, group = '', unit = '', kpi = 'Выполнение плана') {
  return {
    card_no,
    code: `5.${card_no}`,
    position: name,
    department: [service, group, unit].filter(Boolean).join(' / '),
    service,
    group,
    unit,
    kpis: [{ no: 1, name: kpi, weight_pct: 100, formula: 'Факт / План', source: '' }]
  }
}

const positions = [
  position(1, 'Директор', 'Руководство Общества'),
  position(2, 'Главный бухгалтер', 'Финансовая служба', 'Группа бухгалтерии', '', 'Сдача отчётности в срок'),
  position(3, 'Экономист', 'Финансовая служба', 'Группа планирования'),
  position(4, 'Начальник участка', 'Производство', '', 'Производственный участок')
]

function upload(id, status) {
  return {
    id,
    company: 'ИТЦ',
    file_name: `${id}.docx`,
    document_title: '',
    calculation_rule: '',
    status,
    error: status === 'error' ? 'Агент не записал ни одной должности' : '',
    author: '',
    activity: '',
    created_at: '',
    published_at: '',
    archived_at: '',
    positions: 0,
    kpis: 0
  }
}

test('service filter lists every top level, production included', () => {
  assert.deepEqual(servicesOf(positions), ['Производство', 'Руководство Общества', 'Финансовая служба'])
})

test('group filter narrows to the chosen service', () => {
  assert.deepEqual(groupsOf(positions, ''), ['Группа бухгалтерии', 'Группа планирования'])
  assert.deepEqual(groupsOf(positions, 'Производство'), [])
})

test('search matches position, place and KPI names, ё as е', () => {
  const names = (filter) => filterPositions(positions, filter).map((item) => item.position)
  assert.deepEqual(names({ service: 'Финансовая служба', group: '', query: '' }), ['Главный бухгалтер', 'Экономист'])
  assert.deepEqual(names({ service: '', group: '', query: 'отчетн' }), ['Главный бухгалтер'])
  assert.deepEqual(names({ service: '', group: '', query: 'участок' }), ['Начальник участка'])
})

test('place line shows service, group and unit, or the raw department', () => {
  assert.equal(placeLine(positions[1]), 'Финансовая служба · Группа бухгалтерии')
  assert.equal(placeLine({ ...positions[0], service: '', department: 'Дирекция' }), 'Дирекция')
})

test('only current and archived uploads can be opened', () => {
  const uploads = [upload(4, 'processing'), upload(3, 'error'), upload(2, 'current'), upload(1, 'archived')]
  assert.deepEqual(motivationVersions(uploads).map((item) => item.id), [2, 1])
})

test('a failed upload is reported only while it is the latest one', () => {
  assert.equal(failedUpload([upload(3, 'error'), upload(2, 'current')])?.id, 3)
  assert.equal(failedUpload([upload(3, 'cancelled'), upload(2, 'current')])?.id, 3)
  assert.equal(failedUpload([upload(4, 'processing'), upload(3, 'error')]), null)
  assert.equal(failedUpload([upload(2, 'current'), upload(1, 'error')]), null)
  assert.equal(failedUpload([]), null)
})

test('regulation accepts word, pdf, excel, text and scans', () => {
  assert.equal(acceptsDocument('Положение.DOCX'), true)
  assert.equal(acceptsDocument('скан.jpg'), true)
  assert.equal(acceptsDocument('старый.doc'), false)
  assert.equal(acceptsDocument('расчёт.xlsm'), false)
})
