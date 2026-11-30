export function supportStatusLabel(status: string, assigneeFio = ''): string {
  if (status === 'confirmed') return 'Подтверждена'
  if (status === 'done' || status === 'closed') return 'Выполнено'
  if (status === 'assigned') {
    return assigneeFio ? `исполнитель назначен · ${assigneeFio}` : 'исполнитель назначен'
  }
  return 'ждет ответа'
}
