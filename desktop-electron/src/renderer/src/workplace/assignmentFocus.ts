/**
 * Поручение, которое нужно открыть в журнале документооборота из цитаты в чате.
 * Вкладка монтируется заново, поэтому ссылка передаётся через модульное значение.
 */
export type AssignmentFocus = {
  number: string
  text: string
}

let requested: AssignmentFocus | null = null

export function requestAssignmentFocus(focus: AssignmentFocus): void {
  const number = focus.number.trim()
  if (!number) {
    requested = null
    return
  }
  requested = { number, text: focus.text.trim() }
}

export function peekAssignmentFocus(): AssignmentFocus | null {
  return requested
}

export function clearAssignmentFocus(): void {
  requested = null
}
