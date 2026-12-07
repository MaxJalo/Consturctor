import assert from 'node:assert/strict'
import test from 'node:test'
import { DEFAULT_SALARY_COMPANY, selectSalaryCompany } from './salaryCompany.ts'
import { subordinateMonthPay } from './salaryPay.ts'

test('salary opens on ITC and turbulence cannot be selected', () => {
  assert.equal(DEFAULT_SALARY_COMPANY, 'itc')
  assert.equal(selectSalaryCompany('itc', 'turbulence'), 'itc')
  assert.equal(selectSalaryCompany('itc', 'itc'), 'itc')
})

test('month pay is salary plus base bonus', () => {
  assert.equal(subordinateMonthPay(100000, 25000.5), 125000.5)
  assert.equal(subordinateMonthPay(0, 0), 0)
})

test('month pay stays empty until both amounts are known', () => {
  assert.equal(subordinateMonthPay(null, 1000), null)
  assert.equal(subordinateMonthPay(1000, null), null)
  assert.equal(subordinateMonthPay(Number.NaN, 1000), null)
})
