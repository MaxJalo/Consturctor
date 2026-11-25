import type { SpecMailRow } from './specV04DemoData'

/**
 * Письмо, которое нужно открыть на вкладке «Письма» при переходе из «Сегодня».
 * Вкладка монтируется заново, поэтому карточка передаётся через модульное значение.
 */
let requested: SpecMailRow | null = null

export function requestMailFocus(mail: SpecMailRow): void {
  const id = String(mail.entryId || mail.id || '').trim()
  if (!id) {
    requested = null
    return
  }
  requested = mail
}

export function peekRequestedMail(): SpecMailRow | null {
  return requested
}
