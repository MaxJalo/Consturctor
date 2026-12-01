export function supportStatusLabel(status: string, assigneeFio = ''): string {
  if (status === 'rejected') return 'Отклонена'
  if (status === 'done' || status === 'closed' || status === 'confirmed') return 'Выполнено'
  if (status === 'assigned') {
    return assigneeFio ? `исполнитель назначен · ${assigneeFio}` : 'исполнитель назначен'
  }
  return 'ждет ответа'
}

export function supportOriginLabel(origin: string): string {
  if (origin === 'constructor') return 'Конструктор'
  if (origin === 'orchestrator') return 'Оркестратор'
  return ''
}

export function formatDueDate(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!match) return '—'
  return `${match[3]}.${match[2]}.${match[1]}`
}
