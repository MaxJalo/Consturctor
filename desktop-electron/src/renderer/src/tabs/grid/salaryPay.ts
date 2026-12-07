/** К выплате подчинённому за месяц: оклад плюс базовая премия из 1С:ЗУП. */
export function subordinateMonthPay(oklad: number | null, baseBonus: number | null): number | null {
  if (oklad == null || baseBonus == null) return null
  if (!Number.isFinite(oklad) || !Number.isFinite(baseBonus)) return null
  return Math.round((oklad + baseBonus) * 100) / 100
}
