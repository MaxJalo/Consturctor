export type SalaryCompanyId = 'itc' | 'turbulence'

export type SalaryCompany = {
  id: SalaryCompanyId
  label: string
  enabled: boolean
}

/** ИТЦ выбрана сразу. Турбулентность есть в переключателе, но выбрать её нельзя. */
export const SALARY_COMPANIES: readonly SalaryCompany[] = [
  { id: 'itc', label: 'ИТЦ', enabled: true },
  { id: 'turbulence', label: 'Турбулентность', enabled: false }
]

export const DEFAULT_SALARY_COMPANY: SalaryCompanyId = 'itc'

export function selectSalaryCompany(current: SalaryCompanyId, next: SalaryCompanyId): SalaryCompanyId {
  const company = SALARY_COMPANIES.find((item) => item.id === next)
  if (!company?.enabled) return current
  return next
}
