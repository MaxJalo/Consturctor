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

export function taskTableStatement(row: {
  title?: string
  documentTitle?: string
  statement?: string
}): { document: string; text: string } {
  const title = tidy(row.title)
  const statement = tidy(row.statement)
  const named = documentCaption(row.documentTitle)
  const document = named || (DOCUMENT_HEAD.test(title) ? documentCaption(title) : '')
  let text = statement || title
  if (document && sameDocument(text, document)) {
    text = statement && !sameDocument(statement, document) ? statement : ''
    if (!text && title && !sameDocument(title, document)) text = title
  }
  if (document && text && fold(text).startsWith(fold(document))) {
    text = text.slice(document.length).replace(/^[\s,.:;—–-]+/, '').trim()
  }
  if (!document && !text) text = title
  return { document, text }
}

export function taskTableStatementLine(row: {
  title?: string
  documentTitle?: string
  statement?: string
}): string {
  const { document, text } = taskTableStatement(row)
  if (document && text) return `${document}, ${text}`
  return document || text
}

export function TaskStatementText({
  title,
  documentTitle,
  statement
}: {
  title: string
  documentTitle?: string
  statement?: string
}): React.JSX.Element {
  const parts = taskTableStatement({ title, documentTitle, statement })
  if (!parts.document) return <>{parts.text}</>
  if (!parts.text) return <span className="task-statement-doc">{parts.document}</span>
  return (
    <>
      <span className="task-statement-doc">{parts.document}</span>
      {', '}
      {parts.text}
    </>
  )
}
