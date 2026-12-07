import assert from 'node:assert/strict'
import test from 'node:test'
import { acceptsSource, addPending, formatSize, sourceStatusLabel, sourcesBusy } from './salarySources.ts'

function source(status, described_by = '') {
  return {
    id: 1,
    company: 'ИТЦ',
    file_name: 'план.xlsx',
    size_bytes: 10,
    status,
    description: '',
    described_by,
    question: '',
    error: '',
    activity: '',
    author: '',
    created_at: '',
    finished_at: ''
  }
}

test('принимает документы положения и csv', () => {
  assert.equal(acceptsSource('План.XLSX'), true)
  assert.equal(acceptsSource('выгрузка.csv'), true)
  assert.equal(acceptsSource('архив.zip'), false)
})

test('выбранные файлы добавляются без повторов, неподходящие отклоняются', () => {
  const first = addPending([], [
    { name: 'план.xlsx', path: 'C:\\docs\\план.xlsx', size: 100 },
    { name: 'архив.zip', path: 'C:\\docs\\архив.zip', size: 100 },
    { name: 'огромный.pdf', path: 'C:\\docs\\огромный.pdf', size: 31 * 1024 * 1024 },
    { name: 'без пути.docx', path: '', size: 100 }
  ])
  assert.deepEqual(
    first.pending.map((item) => item.name),
    ['план.xlsx']
  )
  assert.equal(first.rejected.length, 3)
  const again = addPending(first.pending, [
    { name: 'план.xlsx', path: 'c:\\DOCS\\план.xlsx', size: 100 },
    { name: 'нормы.docx', path: 'C:\\docs\\нормы.docx', size: 100 }
  ])
  assert.deepEqual(
    again.pending.map((item) => item.name),
    ['план.xlsx', 'нормы.docx']
  )
  assert.deepEqual(again.rejected, [])
})

test('подпись статуса и опрос, пока агент описывает документ', () => {
  assert.equal(sourceStatusLabel(source('needs_input')), 'Нужно описание')
  assert.equal(sourceStatusLabel(source('ready', 'user')), 'Описание ваше')
  assert.equal(sourceStatusLabel(source('ready', 'agent')), 'Описание агента')
  assert.equal(sourcesBusy([source('ready'), source('processing')]), true)
  assert.equal(sourcesBusy([source('ready'), source('needs_input')]), false)
})

test('размер файла по-русски', () => {
  assert.equal(formatSize(512), '512 Б')
  assert.equal(formatSize(2048), '2 КБ')
  assert.equal(formatSize(1.5 * 1024 * 1024), '1,5 МБ')
})
