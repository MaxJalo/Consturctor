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

/** Руководитель сектора ИИ по должности из 1С. */
export function isSectorHeadPosition(position: string): boolean {
  const text = fioKey(position)
  const tokens = new Set(text.split(' ').filter(Boolean))
  return tokens.has('руководитель') && text.includes('сектор') && (tokens.has('ии') || text.includes('искусствен'))
}

/** Промпт-инженер по должности из 1С. */
export function isPromptEngineerPosition(position: string): boolean {
  const text = fioKey(position)
  return text.includes('промпт') && text.includes('инжен')
}

type Staff = { fio?: string; position?: string } | null

/** Исполнитель и руководитель: берёт заявки и может перенаправить подчинённым. */
export function isSupportLead(user: Staff): boolean {
  return isSectorHeadPosition(user?.position || '') || isDefaultSupportAssignee(user?.fio || '')
}

/** Исполнитель: только забирает заявку себе. */
export function isSupportExecutor(user: Staff): boolean {
  if (isPromptEngineerPosition(user?.position || '')) return true
  const fio = user?.fio || ''
  return isKartashova(fio) || isZhalybin(fio)
}

export function canOpenSupportDesk(user: Staff): boolean {
  return isSupportLead(user) || isSupportExecutor(user)
}
