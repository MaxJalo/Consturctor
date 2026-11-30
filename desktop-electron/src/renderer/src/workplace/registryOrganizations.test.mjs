import assert from 'node:assert/strict'
import test from 'node:test'
import { groupPsdAssignments, registryOrgOfSource } from './registryOrganizations.ts'

test('excel series land in ИТЦ, Авион and Другие', () => {
  assert.equal(registryOrgOfSource('itc'), 'itc')
  assert.equal(registryOrgOfSource('avion'), 'avion')
  assert.equal(registryOrgOfSource('gk'), 'other')
  assert.equal(registryOrgOfSource(''), 'other')

  const buckets = groupPsdAssignments([
    { number: 'ИЦЦБ-1', source: 'itc', organization: 'ИТЦ', topic: 'учёт', open: true, status: 'В работе' },
    { number: 'АВЦБ-2', source: 'avion', organization: 'Авион', topic: 'закупка', open: true, status: 'В работе' },
    { number: 'ГКЦБ-3', source: 'gk', organization: 'Авион ГК', topic: 'план', open: false, status: 'Принято и закрыто' }
  ])
  assert.deepEqual(buckets.itc.map((row) => row.number), ['ИЦЦБ-1'])
  assert.deepEqual(buckets.avion.map((row) => row.number), ['АВЦБ-2'])
  assert.deepEqual(buckets.other.map((row) => row.organization), ['Авион ГК'])
})
