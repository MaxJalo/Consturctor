/** Постановка в списке задач: документ и его номер, затем текст задачи. */

const DOCUMENT_HEAD = /^(протокол|приказ|распоряжен|служебн|входящ|исходящ|поручен)/i

function fold(value: string): string {
  return value.toLowerCase().replace(/ё/g, 'е').replace(/\s+/g, ' ').trim()
}

function tidy(value: string | undefined): string {
  return String(value || '').replace(/\s+/g, ' ').trim()
}

/** «Протокол ПСД_062_В_004 от 19.11.2026 9:06:13» → «Протокол ПСД_062_В_004». */
export function documentCaption(raw: string | undefined): string {
  return tidy(raw).replace(
    /\s+от\s+\d{1,2}[./]\d{1,2}[./]\d{2,4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?.*$/i,
    ''
  ).trim()
}

function sameDocument(left: string, right: string): boolean {
  const a = fold(documentCaption(left))
  const b = fold(documentCaption(right))
  return Boolean(a && b && a === b)
}

const TASK_POINT = /задач[ауи]\s*№\s*(\d+)/i

/** «Проверить: Задача №6» и «Исполнить задачу №5» → «задача №6». */
export function taskPointLabel(...sources: Array<string | undefined>): string {
  for (const source of sources) {
    const match = TASK_POINT.exec(tidy(source))
    if (match) return `задача №${match[1]}`
  }
  return ''
}

function withoutPointPrefix(text: string, point: string): string {
  if (!point || !text) return text
  const number = point.replace(/\D/g, '')
  return text
    .replace(new RegExp(`^задач[ауи]\\s*№\\s*${number}\\s*[,.:;—–-]*\\s*`, 'i'), '')
    .trim()
}

export function taskTableStatement(row: {
  title?: string
  documentTitle?: string
  statement?: string
  taskName?: string
}): { document: string; point: string; text: string } {
  const title = tidy(row.title)
  const statement = tidy(row.statement)
  const named = documentCaption(row.documentTitle)
  const document = named || (DOCUMENT_HEAD.test(title) ? documentCaption(title) : '')
  const point = taskPointLabel(row.taskName, title, statement)
  let text = statement || title
  if (document && sameDocument(text, document)) {
    text = statement && !sameDocument(statement, document) ? statement : ''
    if (!text && title && !sameDocument(title, document)) text = title
  }
  if (document && text && fold(text).startsWith(fold(document))) {
    text = text.slice(document.length).replace(/^[\s,.:;—–-]+/, '').trim()
  }
  text = withoutPointPrefix(text, point)
  if (!document && !point && !text) text = title
  return { document, point, text }
}

export function taskTableStatementLine(row: {
  title?: string
  documentTitle?: string
  statement?: string
  taskName?: string
}): string {
  const { document, point, text } = taskTableStatement(row)
  return [document, point, text].filter(Boolean).join(', ')
}

export function TaskStatementText({
  title,
  documentTitle,
  statement,
  taskName
}: {
  title: string
  documentTitle?: string
  statement?: string
  taskName?: string
}): React.JSX.Element {
  const parts = taskTableStatement({ title, documentTitle, statement, taskName })
  const bits: React.ReactNode[] = []
  if (parts.document) bits.push(<span key="doc" className="task-statement-doc">{parts.document}</span>)
  if (parts.point) bits.push(<span key="point" className="task-statement-no">{parts.point}</span>)
  if (parts.text) bits.push(<span key="text">{parts.text}</span>)
  if (!bits.length) return <>{title}</>
  return (
    <>
      {bits.map((bit, index) => (
        <span key={index}>
          {index ? ', ' : null}
          {bit}
        </span>
      ))}
    </>
  )
}
