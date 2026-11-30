function fioKey(value: string): string {
  return value.replace(/ё/gi, 'е').trim().toLowerCase().replace(/\s+/g, ' ')
}

function partsOf(fio: string): Set<string> {
  return new Set(fioKey(fio).split(' ').filter(Boolean))
}

/** Мангсарян, Карташова и Жалыбин — администраторы поддержки конструктора. */
export function isNamedSupportAdmin(fio: string): boolean {
  const parts = partsOf(fio)
  if (parts.has('давид') && (parts.has('мангсарян') || parts.has('мангасарян'))) return true
  if (parts.has('анастасия') && parts.has('карташова')) return true
  if (parts.has('максим') && parts.has('жалыбин')) return true
  return false
}

export function isDefaultSupportAssignee(fio: string): boolean {
  const parts = partsOf(fio)
  return parts.has('давид') && (parts.has('мангсарян') || parts.has('мангасарян'))
}

export function isKartashova(fio: string): boolean {
  const parts = partsOf(fio)
  return parts.has('анастасия') && parts.has('карташова')
}

export function isZhalybin(fio: string): boolean {
  const parts = partsOf(fio)
  return parts.has('максим') && parts.has('жалыбин')
}

export function canOpenSupportDesk(user: { fio?: string } | null): boolean {
  return isNamedSupportAdmin(user?.fio || '')
}
