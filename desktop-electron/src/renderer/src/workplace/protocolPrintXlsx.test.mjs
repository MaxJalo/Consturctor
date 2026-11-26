import assert from 'node:assert/strict'
import { writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import {
  buildProtocolPrintLines,
  buildProtocolXlsx,
  protocolPrintPreviewHtml,
  protocolWorkbookName,
  shortPersonName
} from './protocolPrintXlsx.ts'

function task(patch) {
  return {
    line: 1,
    n: 1,
    text: patch.text,
    responsible: 'Соломичева Светлана Викторовна',
    responsibleKey: '',
    author: '',
    setAt: '2026-10-09',
    due: '2026-10-16',
    overdue: false,
    status: '',
    priority: '',
    sent: false,
    note: 'уточнение',
    comment: 'Перенос срока',
    completed: true,
    confirmed: true,
    files: [],
    executed: true,
    doneAt: '',
    ...patch
  }
}

function card() {
  return {
    protocol: {
      id: 'p',
      number: 'ПСД_001_О_263',
      date: '2026-10-15T15:28:44',
      time: '15:00–16:00',
      timeStart: '15:00',
      timeEnd: '16:00',
      status: 'Закрыт',
      statusCode: 'Закрыт',
      closed: true,
      kind: 'Отчётное',
      kindCode: 'Отчетное',
      topic: 'Еженедельное ДПИ',
      head: 'Амураль Игорь Борисович',
      preparedBy: 'Ильченко Екатерина Александровна',
      responsible: 'Мегрелишвили Михаил Эмзарович',
      department: 'Председатель Совета Директоров',
      room: 'малый конференц-зал',
      project: '',
      access: 'Общий',
      secret: false,
      nextMeeting: '2026-10-22',
      tasksSent: true,
      posted: true,
      comment: '',
      participants: ['Гапонова Ксения Святославовна']
    },
    agenda: [],
    decisions: [
      {
        n: 1,
        text: 'Проект перенести на 15.04.2026',
        result: '',
        start: '',
        finish: '',
        doneAt: '',
        sent: false,
        cancelled: false,
        cancelReason: '',
        cancelledBy: ''
      }
    ],
    controlTasks: [],
    assignedTasks: [],
    controlDocflow: [],
    assignedDocflow: [],
    controlRegister: [task({ n: 2, text: 'Подготовить документ', source: 'register' })],
    assignedRegister: [task({ n: 1, text: 'Проверить заявки', source: 'register', responsible: 'Жалыбин М.Д.' })],
    baseProtocol: { id: 'b', number: 'ПСД_001_О_249', date: '2026-10-08' },
    docflowNote: '',
    files: [],
    periodDone: [],
    periodPlan: [],
    planFact: [],
    edit: { author: false, allowed: false, reason: '', controlBlock: '', assignedBlock: '', accessOptions: [] },
    stats: {
      decisions: 1,
      decisionsDone: 0,
      decisionsCancelled: 0,
      controlTasks: 1,
      controlOverdue: 0,
      controlDone: 1,
      assignedTasks: 1,
      assignedOverdue: 0,
      assignedDone: 1,
      files: 0
    }
  }
}

function texts(lines) {
  return lines.flatMap((line) => line.cells.map((cell) => cell.text)).filter(Boolean)
}

test('short person name keeps initials and shortens a full name', () => {
  assert.equal(shortPersonName('Соломичева С.В.'), 'Соломичева С.В.')
  assert.equal(shortPersonName('Соломичева Светлана Викторовна'), 'Соломичева С.В.')
})

test('ordinary print has tasks and signatures, and skips decisions', () => {
  const lines = texts(buildProtocolPrintLines(card(), false))
  assert.ok(lines.includes('ПРОТОКОЛ № ПСД_001_О_263 от 15.10.2026 (Отчётное)'))
  assert.ok(lines.includes('Время проведения: с 15:00 по 16:00'))
  assert.ok(lines.includes('1. Гапонова Ксения Святославовна'))
  assert.ok(lines.includes('Задачи для контроля'))
  assert.ok(lines.includes('Поставленные задачи'))
  assert.ok(lines.includes('Соломичева С.В.'))
  assert.ok(lines.includes('ПСД_001_О_249 от 08.10.2026'))
  assert.ok(lines.includes('Жалыбин М.Д.'))
  const assigned = buildProtocolPrintLines(card(), false).find((line) =>
    line.cells.some((cell) => cell.text === 'Проверить заявки')
  )
  assert.equal(assigned?.cells[7]?.text, '')
  assert.ok(lines.includes('Секретарь: Ильченко Екатерина Александровна'))
  assert.equal(lines.includes('Решения:'), false)
  assert.equal(lines.includes('Решение №1'), false)
})

test('preview html follows the chosen print variant', () => {
  const plain = protocolPrintPreviewHtml(card(), false)
  assert.match(plain, /<h1>ПРОТОКОЛ № ПСД_001_О_263/)
  assert.match(plain, /<th[^>]*>Задача<\/th>/)
  assert.equal(plain.includes('Решения:'), false)
  const withDecisions = protocolPrintPreviewHtml(card(), true)
  assert.match(withDecisions, /<p>Решение №1<br \/>Проект перенести на 15\.04\.2026<\/p>/)
})

test('print with decisions adds the decisions block', () => {
  const lines = texts(buildProtocolPrintLines(card(), true))
  assert.ok(lines.includes('Решения:'))
  assert.ok(lines.some((line) => line.includes('Решение №1') && line.includes('Проект перенести на 15.04.2026')))
})

test('workbook is an xlsx package and the file name follows the variant', () => {
  const bytes = buildProtocolXlsx(card(), true)
  assert.equal(bytes[0], 0x50)
  assert.equal(bytes[1], 0x4b)
  const xml = new TextDecoder().decode(bytes)
  assert.match(xml, /ПРОТОКОЛ № ПСД_001_О_263/)
  assert.match(xml, /Решение №1/)
  assert.equal(protocolWorkbookName(card(), false), 'Протокол ПСД_001_О_263.xlsx')
  assert.equal(protocolWorkbookName(card(), true), 'Протокол ПСД_001_О_263 с решениями.xlsx')
  writeFileSync(join(tmpdir(), 'protocol-print-sample.xlsx'), bytes)
})
