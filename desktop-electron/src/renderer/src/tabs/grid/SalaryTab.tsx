import { useEffect, useMemo, useState } from 'react'
import { OrchSlotMain } from '../../layout/GridSlots'
import { textMatchesPageSearch, usePageSearchOptional } from '../../layout/pageSearchContext'
import {
  DEFAULT_SALARY_COMPANY,
  SALARY_COMPANIES,
  selectSalaryCompany,
  type SalaryCompanyId
} from './salaryCompany'
import { MotivationPanel } from './MotivationPanel'
import { subordinateMonthPay } from './salaryPay'
import './salaryTab.css'

type Subordinate = {
  fio: string
  position: string
  department: string
}

function currentMonth(): string {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
}

function monthLabel(value: string): string {
  const [year, month] = value.split('-')
  const date = new Date(Number(year), Number(month) - 1, 1)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('ru-RU', { month: 'long', year: 'numeric' }).format(date)
}

function formatRub(amount: number): string {
  return new Intl.NumberFormat('ru-RU', {
    style: 'currency',
    currency: 'RUB',
    minimumFractionDigits: 2
  }).format(amount)
}

export function SalaryTab(): React.JSX.Element {
  const pageSearch = usePageSearchOptional()
  const query = pageSearch?.query ?? ''
  const [people, setPeople] = useState<Subordinate[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selectedFio, setSelectedFio] = useState('')
  const [month, setMonth] = useState(currentMonth)
  const [company, setCompany] = useState<SalaryCompanyId>(DEFAULT_SALARY_COMPANY)
  const [section, setSection] = useState<'staff' | 'motivation'>('staff')

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    void window.api
      .itcStaff()
      .then((response) => {
        if (!alive) return
        if (!response.ok) {
          setPeople([])
          setError(response.error || 'Не удалось прочитать сотрудников 1С ИТЦ')
          return
        }
        setPeople(response.people)
      })
      .catch(() => {
        if (!alive) return
        setPeople([])
        setError('Не удалось прочитать подчинённых')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [])

  const visible = useMemo(
    () => people.filter((person) => textMatchesPageSearch(`${person.fio} ${person.position} ${person.department}`, query)),
    [people, query]
  )
  const selected = people.find((person) => person.fio === selectedFio) ?? null
  const total = subordinateMonthPay(null, null)
  const companyLabel = SALARY_COMPANIES.find((item) => item.id === company)?.label ?? ''

  return (
    <OrchSlotMain spanAll heavyEmbed>
      <div className="salary-tab">
        <div className="salary-company" role="radiogroup" aria-label="Организация">
          {SALARY_COMPANIES.map((item) => (
            <button
              key={item.id}
              type="button"
              role="radio"
              aria-checked={item.id === company}
              disabled={!item.enabled}
              title={item.enabled ? item.label : 'Пока нельзя выбрать'}
              onClick={() => setCompany((current) => selectSalaryCompany(current, item.id))}
            >
              {item.label}
            </button>
          ))}
        </div>
        <div className="salary-sections" role="tablist" aria-label="Разделы зарплаты">
          <button type="button" role="tab" aria-selected={section === 'staff'} onClick={() => setSection('staff')}>
            Подчинённые
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={section === 'motivation'}
            onClick={() => setSection('motivation')}
          >
            Мотивация
          </button>
        </div>
        {section === 'motivation' ? <MotivationPanel company={companyLabel} /> : null}
        {section === 'staff' ? (
        <>
        <section className="salary-list" aria-label="Подчинённые">
          <header className="salary-list-head">
            <h2>Подчинённые</h2>
            <span>{loading ? '…' : people.length}</span>
          </header>
          {error ? <p className="salary-note">{error}</p> : null}
          {!loading && !error && !people.length ? (
            <p className="salary-note">В 1С ИТЦ нет действующих сотрудников.</p>
          ) : null}
          {!loading && people.length > 0 && !visible.length ? (
            <p className="salary-note">Никто не подошёл под поиск.</p>
          ) : null}
          <ul>
            {visible.map((person) => (
              <li key={person.fio}>
                <button
                  type="button"
                  className={person.fio === selectedFio ? 'is-active' : ''}
                  onClick={() => setSelectedFio(person.fio)}
                >
                  <strong>{person.fio}</strong>
                  <span>{[person.position, person.department].filter(Boolean).join(' · ') || 'Должность не указана'}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>

        <section className="salary-sheet" aria-label="Расчёт зарплаты">
          {selected ? (
            <>
              <header>
                <h2>{selected.fio}</h2>
                <p>{[selected.position, selected.department].filter(Boolean).join(' · ')}</p>
              </header>
              <label className="salary-month">
                Месяц
                <input
                  type="month"
                  value={month}
                  onChange={(event) => setMonth(event.target.value)}
                />
              </label>
              <p className="salary-period">Расчёт за {monthLabel(month)}</p>
              <dl>
                <div>
                  <dt>Оклад</dt>
                  <dd>из 1С:ЗУП</dd>
                </div>
                <div>
                  <dt>Базовая премия</dt>
                  <dd>из 1С:ЗУП</dd>
                </div>
                <div className="salary-total">
                  <dt>К выплате</dt>
                  <dd>{total == null ? '—' : formatRub(total)}</dd>
                </div>
              </dl>
              <p className="salary-formula">
                К выплате = оклад + базовая премия. Сумма появляется, когда оба показателя есть на конец месяца.
              </p>
            </>
          ) : (
            <p className="salary-empty">Выберите подчинённого, чтобы посчитать зарплату за месяц.</p>
          )}
        </section>
        </>
        ) : null}
      </div>
    </OrchSlotMain>
  )
}
