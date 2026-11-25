import { api } from '../api/client'
import { adoptAgentFromLibrary, fetchAgentLibrary } from './agentLibraryApi'

export const CLOSURE_SOURCE_WORKFLOW_ID = '068a363f-c394-4e33-b349-79e09946eb44'
export const CLOSURE_AGENT_TITLE = 'Проверка поручений к закрытию'

/** The user's own copy of the agent, without adopting it from the library. */
export async function findClosureAgentWorkflowId(): Promise<string> {
  const workflows = await api.listWorkflows()
  return workflows.find((item) => item.title.trim() === CLOSURE_AGENT_TITLE)?.id || ''
}

/**
 * Resolve the workflow id of the assignment closure check agent:
 * adopted copy by title → catalog source (adopt if needed) → listWorkflows by title.
 */
export async function resolveClosureAgentWorkflowId(): Promise<string> {
  const library = await fetchAgentLibrary({ force: true })

  const adopted = library.adopted.find((entry) => entry.title.trim() === CLOSURE_AGENT_TITLE)
  const adoptedId = (adopted?.adoptedWorkflowId || adopted?.workflowId || '').trim()
  if (adoptedId) return adoptedId

  const catalog = library.catalog.find(
    (entry) => entry.workflowId === CLOSURE_SOURCE_WORKFLOW_ID || entry.title.trim() === CLOSURE_AGENT_TITLE
  )
  if (catalog?.workflowId) {
    if (catalog.alreadyAdded && catalog.adoptedWorkflowId?.trim()) {
      return catalog.adoptedWorkflowId.trim()
    }
    const adoptedCopy = await adoptAgentFromLibrary(catalog.workflowId)
    const id = (adoptedCopy.workflowId || '').trim()
    if (id) return id
  }

  const workflows = await api.listWorkflows()
  const byTitle = workflows.find((item) => item.title.trim() === CLOSURE_AGENT_TITLE)
  if (byTitle?.id) return byTitle.id

  throw new Error(
    `Агент «${CLOSURE_AGENT_TITLE}» не найден в библиотеке. Добавьте его из каталога или обратитесь к администратору.`
  )
}

/**
 * The registry reads per-task verdicts saved by report.closure_check; the sidecar appends the block.
 * Writing the whole JSON in the final message took longer than the run limit.
 */
export const CLOSURE_CHECK_LINE =
  'Выводы для реестра сохраняй инструментом report.closure_check по 2–3 поручения сразу после того, как дописал их в Word, по формату шага 8 регламента: все проверенные поручения, и закрытые тоже, и все их задачи ДО (tasks). По каждой задаче вердикт: «Можно закрывать», «Вернуть на доработку» или «Не выполнено». task — только text постановки, не комментарий и не перенос. comment развёрнутый: постановка, ответ и файлы, что сделал проверяющий, чего не хватает. Блок ```closure-check в ответ не пиши.'

function ruDate(iso: string): string {
  const [y, m, d] = iso.split('-')
  return y && m && d ? `${d}.${m}.${y}` : iso
}

function isoToday(): string {
  const now = new Date()
  const dd = String(now.getDate()).padStart(2, '0')
  const mm = String(now.getMonth() + 1).padStart(2, '0')
  return `${now.getFullYear()}-${mm}-${dd}`
}

/** Проверка одной задачи из шапки чата. Поручение АСТ00 идёт тем же текстом, что журнал. */
export function buildPeerTaskCheckMessage(task: {
  kind: string
  number: string
  text: string
  due: string
  refKey: string
}): string {
  const today = isoToday()
  const number = task.number.trim()
  if (task.kind !== 'protocol' && number) {
    const due = task.due.slice(0, 10)
    const from = due && due < today ? due : '2020-01-01'
    const to = due && due > today ? due : today
    return buildClosureCheckMessage(from, to, [number])
  }
  const kindLabel = task.kind === 'protocol' ? 'протокола' : 'поручения'
  const lines = [
    'Проверь одну задачу из чата. В 1С ничего не меняй.',
    `Это задача ${kindLabel}${number ? ` ${number}` : ''}.`,
    `Текст: ${task.text.trim()}`
  ]
  if (task.refKey.trim()) lines.push(`ref_key: ${task.refKey.trim()}`)
  if (task.due.trim()) lines.push(`Срок в чате: ${task.due.trim().slice(0, 10)}`)
  lines.push(
    'Прочитай карточку и задачи документооборота. Вердикт: «Можно закрывать», «Вернуть на доработку» или «Не выполнено», и коротко почему. Этот текст увидит только автор задачи.'
  )
  return lines.join('\n')
}

/** Task message for the closure check. Selected numbers limit the check to those assignments. */
export function buildClosureCheckMessage(
  dateFrom: string,
  dateTo: string,
  numbers: string[] = []
): string {
  const period =
    dateFrom && dateTo
      ? `за период ${ruDate(dateFrom)} — ${ruDate(dateTo)} (date_from=${dateFrom}, date_to=${dateTo})`
      : 'все открытые, без ограничения периода'
  const picked = numbers.map((item) => item.trim()).filter(Boolean)
  const scope = picked.length
    ? `Только поручения с номерами: ${picked.join(', ')}.`
    : 'Если номера не перечислены, проверь все открытые за период.'
  return [
    'Проверь поручения журнала АСТ00 в 1С ERP.',
    `Период: ${period}.`,
    scope,
    'Сначала onec.erp_assignments action=reviewed. Не проверяй повторно только закрытые (numbers и closed_numbers). Незакрытые проверь заново, даже если отчёт уже есть (open_numbers): новый отчёт заменяет предыдущий. Затем action=list only_open=false, include_tasks=false, include_files=false: из списка нужны только number и ref_key.',
    'Задачи, ответ исполнителя и файлы читай из onec.docflow_assignment_card по ref_key каждого поручения. Это та же карточка, что на экране. У задачи уже есть performer, title, state, result и свои files. Файл одной задачи не переноси на другую. Пароль в вызов не передавай.',
    'По каждой задаче карточки, включая уже принятые автором, дай вердикт: «Можно закрывать», «Вернуть на доработку» или «Не выполнено». В поле task пиши только title постановки, не ответ исполнителя и не перенос срока. comment — развёрнуто по result и files этой задачи: что поручено, что ответил исполнитель и какие файлы, что сделал проверяющий и когда, чего не хватает.',
    'Общий вывод «можно закрыть» — только если автор принял все задачи поручения; иначе «нельзя закрыть» и в обосновании почему, у кого задачи открыты и чего не хватает.',
    'Сохрани отчёт Word «Проверка артефактов по незакрытым поручениям АСТ00» через report.export_document — частями (append), чтобы раздел задач вошёл целиком.',
    picked.length === 1
      ? 'В чат автору напиши вердикт этой задачи дословно: «Можно закрывать», «Вернуть на доработку» или «Не выполнено», и заключение: что ответил исполнитель, какие файлы на задаче и чего не хватает до постановки. Фразу «автор не принял, закрывать поручение нельзя» вердиктом не подменяй. Служебные FILES и TESTS в чат не пиши.'
      : 'В чате — только короткий итог для автора, исполнитель этот текст не увидит: сколько проверено, какие можно закрыть и по строке «<номер> — <вывод> (принято N из M задач)» на поручение; задачи по отдельности в чат не выписывай.',
    CLOSURE_CHECK_LINE
  ].join('\n')
}
