import type { ProtocolCard, ProtocolRow, ProtocolTask } from './fetchDocflowProtocols'

/** Колонки печатной формы: задачи для контроля и поставленные задачи. */
const COLUMNS = [
  '№',
  'Задача',
  'Ответственный',
  'Дата постановки',
  'Срок исполнения',
  'Комментарий',
  'Примечание',
  'Протокол',
  'Выполнена',
  'Подтверждена'
] as const

const WIDTH = COLUMNS.length

const COLUMN_WIDTHS = [8, 42, 22, 16, 16, 38, 24, 24, 14, 16]

/** 0 default, 1 title, 2 topic, 3 section, 4 meta, 5 table head, 6 body, 7 center. */
type StyleId = 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7

type PrintCell = { text: string; style: StyleId }

export type ProtocolPrintLine = {
  cells: PrintCell[]
  height: number
  /** Склеить ячейки с этой колонки до конца строки. */
  mergeFrom?: number
}

function xmlEscape(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function htmlText(value: string): string {
  return xmlEscape(value).replace(/\r?\n/g, '<br />')
}

function isTableLine(line: ProtocolPrintLine): boolean {
  return line.cells.some((cell) => cell.style >= 5)
}

function plain(value: string): string {
  return value.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '').slice(0, 32000)
}

function ruDay(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value.trim())
  if (!match) return value.trim()
  return `${match[3]}.${match[2]}.${match[1]}`
}

function looksLikeInitials(part: string): boolean {
  const letters = part.replace(/\./g, '')
  return letters.length > 0 && letters.length <= 3 && letters.length < part.length
}

/** «Соломичева Светлана Викторовна» → «Соломичева С.В.». Уже короткая форма не меняется. */
export function shortPersonName(value: string): string {
  const parts = value.trim().split(/\s+/).filter(Boolean)
  if (parts.length < 2) return value.trim()
  const given = parts.slice(1)
  if (given.every(looksLikeInitials)) return parts.join(' ')
  const initials = given
    .slice(0, 2)
    .map((part) => (part[0] ? `${part[0].toUpperCase()}.` : ''))
    .join('')
  return `${parts[0]} ${initials}`.trim()
}

function span(text: string, style: StyleId, height: number): ProtocolPrintLine {
  const cells: PrintCell[] = [{ text: plain(text), style }]
  while (cells.length < WIDTH) cells.push({ text: '', style: 0 })
  return { cells, height, mergeFrom: 0 }
}

function blank(): ProtocolPrintLine {
  return { cells: Array.from({ length: WIDTH }, () => ({ text: '', style: 0 as StyleId })), height: 10 }
}

const CENTER_COLUMNS = new Set([0, 3, 4, 8, 9])

function tableRow(values: string[], header: boolean, height: number, mergeFrom?: number): ProtocolPrintLine {
  const cells = values.slice(0, WIDTH).map((text, index) => ({
    text: plain(text),
    style: (header ? 5 : CENTER_COLUMNS.has(index) ? 7 : 6) as StyleId
  }))
  while (cells.length < WIDTH) cells.push({ text: '', style: header ? 5 : 6 })
  return mergeFrom == null ? { cells, height } : { cells, height, mergeFrom }
}

function listed(primary: ProtocolTask[], fallback: ProtocolTask[], extra: ProtocolTask[]): ProtocolTask[] {
  if (primary.length) return primary
  if (fallback.length) return fallback
  return extra
}

function yesNo(known: boolean, value: boolean): string {
  if (!known) return ''
  return value ? 'Да' : 'Нет'
}

function taskComment(task: ProtocolTask): string {
  if (task.comment.trim()) return task.comment.trim()
  if (!task.note.trim()) return ''
  return task.note.trim()
}

function taskRemark(task: ProtocolTask): string {
  if (!task.comment.trim()) return ''
  return task.note.trim()
}

function taskCells(task: ProtocolTask, protocol: string): string[] {
  const flagsKnown = task.source === 'register'
  return [
    task.n ? String(task.n) : '',
    task.text.trim(),
    shortPersonName(task.responsible),
    ruDay(task.setAt),
    ruDay(task.due),
    taskComment(task),
    taskRemark(task),
    protocol,
    yesNo(flagsKnown, task.completed),
    yesNo(flagsKnown || task.source === 'docflow', flagsKnown ? task.confirmed : task.executed)
  ]
}

function rowHeight(values: string[], widthOverride?: number): number {
  const lines = values.reduce((max, text, index) => {
    const width = widthOverride ?? Math.max(8, COLUMN_WIDTHS[index] ?? 20)
    const count = text.split(/\r?\n/).reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / width)), 0)
    return Math.max(max, count)
  }, 1)
  return Math.min(96, Math.max(18, lines * 15))
}

function protocolTitle(row: ProtocolRow): string {
  let title = 'ПРОТОКОЛ'
  if (row.number.trim()) title += ` № ${row.number.trim()}`
  const day = ruDay(row.date)
  if (day) title += ` от ${day}`
  if (row.kind.trim()) title += ` (${row.kind.trim()})`
  return title
}

function timeLine(row: ProtocolRow): string {
  if (row.timeStart && row.timeEnd) return `Время проведения: с ${row.timeStart} по ${row.timeEnd}`
  if (row.time.trim()) return `Время проведения: ${row.time.trim()}`
  return ''
}

function originProtocol(card: ProtocolCard): string {
  const base = card.baseProtocol
  if (!base?.number.trim()) return ''
  const day = ruDay(base.date)
  return day ? `${base.number.trim()} от ${day}` : base.number.trim()
}

function taskBlock(title: string, tasks: ProtocolTask[], protocolForRow: (task: ProtocolTask) => string): ProtocolPrintLine[] {
  const lines: ProtocolPrintLine[] = [span(title, 3, 22), tableRow([...COLUMNS], true, 32)]
  if (!tasks.length) {
    lines.push(tableRow(['', 'Нет задач', '', '', '', '', '', '', '', ''], false, 18, 1))
    return lines
  }
  for (const task of tasks) {
    const values = taskCells(task, protocolForRow(task))
    lines.push(tableRow(values, false, rowHeight(values)))
  }
  return lines
}

/** Строки заготовки. Второй аргумент включает блок «Решения» перед подписями. */
export function buildProtocolPrintLines(card: ProtocolCard, withDecisions: boolean): ProtocolPrintLine[] {
  const row = card.protocol
  const lines: ProtocolPrintLine[] = []
  if (row.department.trim()) lines.push(span(row.department.trim(), 4, 18))
  lines.push(span(protocolTitle(row), 1, 24))
  if (row.topic.trim()) lines.push(span(row.topic.trim(), 2, 20))
  for (const meta of [
    timeLine(row),
    row.nextMeeting ? `Дата следующего совещания: ${ruDay(row.nextMeeting)}` : '',
    row.room.trim() ? `Место проведения: ${row.room.trim()}` : '',
    row.head.trim() ? `Руководитель совещания: ${row.head.trim()}` : ''
  ]) {
    if (meta) lines.push(span(meta, 4, 18))
  }

  lines.push(blank(), span('Присутствующие:', 3, 20))
  if (row.participants.length) {
    row.participants.forEach((name, index) => {
      lines.push(span(`${index + 1}. ${name.trim()}`, 4, 18))
    })
  } else {
    lines.push(span('Нет', 4, 18))
  }

  lines.push(blank())
  lines.push(
    ...taskBlock('Задачи для контроля', listed(card.controlRegister, card.controlTasks, card.controlDocflow), () =>
      originProtocol(card)
    )
  )
  lines.push(blank())
  lines.push(
    ...taskBlock('Поставленные задачи', listed(card.assignedRegister, card.assignedTasks, card.assignedDocflow), () => '')
  )

  if (withDecisions) {
    lines.push(blank(), span('Решения:', 3, 22))
    const pageWidth = COLUMN_WIDTHS.reduce((sum, width) => sum + width, 0)
    if (card.decisions.length) {
      card.decisions.forEach((item, index) => {
        const number = item.n || index + 1
        let text = item.text.trim()
        if (item.cancelled) {
          const reason = item.cancelReason.trim()
          text = `${text}${text ? ' ' : ''}(отменено${reason ? `: ${reason}` : ''})`.trim()
        }
        const body = text ? `Решение №${number}\n${text}` : `Решение №${number}`
        lines.push(span(body, 4, rowHeight([body], pageWidth)))
      })
    } else {
      lines.push(span('Нет решений', 4, 18))
    }
  }

  lines.push(blank())
  if (row.head.trim()) lines.push(span(`Руководитель: ${row.head.trim()}`, 4, 18))
  if (row.preparedBy.trim()) lines.push(span(`Секретарь: ${row.preparedBy.trim()}`, 4, 18))
  return lines
}

/** То же содержимое, что в книге Excel, для окна предпросмотра. */
export function protocolPrintPreviewHtml(card: ProtocolCard, withDecisions: boolean): string {
  const parts: string[] = []
  let table: ProtocolPrintLine[] = []
  const flush = (): void => {
    if (!table.length) return
    const total = COLUMN_WIDTHS.reduce((sum, width) => sum + width, 0)
    const cols = COLUMN_WIDTHS.map(
      (width) => `<col style="width:${((width / total) * 100).toFixed(2)}%" />`
    ).join('')
    const head = table.filter((line) => line.cells[0]?.style === 5)
    const body = table.filter((line) => line.cells[0]?.style !== 5)
    const renderRows = (items: ProtocolPrintLine[], tag: 'th' | 'td'): string =>
      items
        .map((line) => {
          const cells = line.cells
            .map((cell, column) => {
              if (line.mergeFrom != null && column > line.mergeFrom) return ''
              const colspan = line.mergeFrom != null && column === line.mergeFrom ? WIDTH - line.mergeFrom : 1
              const span = colspan > 1 ? ` colspan="${colspan}"` : ''
              const align = cell.style === 5 || cell.style === 7 ? ' style="text-align:center"' : ''
              return `<${tag}${span}${align}>${htmlText(cell.text) || '&nbsp;'}</${tag}>`
            })
            .join('')
          return `<tr>${cells}</tr>`
        })
        .join('')
    parts.push(
      `<table><colgroup>${cols}</colgroup>${head.length ? `<thead>${renderRows(head, 'th')}</thead>` : ''}<tbody>${renderRows(body, 'td')}</tbody></table>`
    )
    table = []
  }
  for (const line of buildProtocolPrintLines(card, withDecisions)) {
    if (isTableLine(line)) {
      table.push(line)
      continue
    }
    flush()
    const text = line.cells[0]?.text ?? ''
    if (!text) continue
    const style = line.cells[0]?.style
    if (style === 1) parts.push(`<h1>${htmlText(text)}</h1>`)
    else if (style === 2) parts.push(`<h2>${htmlText(text)}</h2>`)
    else if (style === 3) parts.push(`<h3>${htmlText(text)}</h3>`)
    else parts.push(`<p>${htmlText(text)}</p>`)
  }
  flush()
  return parts.join('')
}

export function protocolWorkbookName(card: ProtocolCard, withDecisions: boolean): string {
  const number = card.protocol.number.trim() || 'без номера'
  const safe = number.replace(/[<>:"/\\|?*]/g, '_').replace(/\s+/g, ' ')
  return `Протокол ${safe}${withDecisions ? ' с решениями' : ''}.xlsx`
}

function colName(index: number): string {
  let n = index + 1
  let name = ''
  while (n > 0) {
    const rem = (n - 1) % 26
    name = String.fromCharCode(65 + rem) + name
    n = Math.floor((n - 1) / 26)
  }
  return name
}

function crc32(buf: Uint8Array): number {
  let crc = 0xffffffff
  for (let i = 0; i < buf.length; i += 1) {
    crc ^= buf[i]
    for (let j = 0; j < 8; j += 1) {
      const mask = -(crc & 1)
      crc = (crc >>> 1) ^ (0xedb88320 & mask)
    }
  }
  return (crc ^ 0xffffffff) >>> 0
}

function u16(value: number): Uint8Array {
  return Uint8Array.from([value & 0xff, (value >>> 8) & 0xff])
}

function u32(value: number): Uint8Array {
  return Uint8Array.from([value & 0xff, (value >>> 8) & 0xff, (value >>> 16) & 0xff, (value >>> 24) & 0xff])
}

function concat(parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((sum, part) => sum + part.length, 0)
  const out = new Uint8Array(total)
  let offset = 0
  for (const part of parts) {
    out.set(part, offset)
    offset += part.length
  }
  return out
}

function zipStore(files: Array<{ name: string; data: Uint8Array }>): Uint8Array {
  const localParts: Uint8Array[] = []
  const centralParts: Uint8Array[] = []
  let offset = 0
  for (const file of files) {
    const nameBytes = new TextEncoder().encode(file.name)
    const crc = crc32(file.data)
    const local = concat([
      u32(0x04034b50),
      u16(20),
      u16(0),
      u16(0),
      u16(0),
      u16(0),
      u32(crc),
      u32(file.data.length),
      u32(file.data.length),
      u16(nameBytes.length),
      u16(0),
      nameBytes,
      file.data
    ])
    localParts.push(local)
    centralParts.push(
      concat([
        u32(0x02014b50),
        u16(20),
        u16(20),
        u16(0),
        u16(0),
        u16(0),
        u16(0),
        u32(crc),
        u32(file.data.length),
        u32(file.data.length),
        u16(nameBytes.length),
        u16(0),
        u16(0),
        u16(0),
        u16(0),
        u32(0),
        u32(offset),
        nameBytes
      ])
    )
    offset += local.length
  }
  const central = concat(centralParts)
  const end = concat([
    u32(0x06054b50),
    u16(0),
    u16(0),
    u16(files.length),
    u16(files.length),
    u32(central.length),
    u32(offset),
    u16(0)
  ])
  return concat([...localParts, central, end])
}

const STYLES_XML = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="7">
    <font><sz val="11"/><name val="Calibri"/></font>
    <font><b/><sz val="16"/><name val="Calibri"/></font>
    <font><b/><sz val="13"/><name val="Calibri"/></font>
    <font><b/><sz val="12"/><name val="Calibri"/></font>
    <font><sz val="11"/><name val="Calibri"/></font>
    <font><b/><sz val="9"/><name val="Calibri"/></font>
    <font><sz val="9"/><name val="Calibri"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFD9E2F3"/><bgColor rgb="FFD9E2F3"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FF8EA0B5"/></left>
      <right style="thin"><color rgb="FF8EA0B5"/></right>
      <top style="thin"><color rgb="FF8EA0B5"/></top>
      <bottom style="thin"><color rgb="FF8EA0B5"/></bottom>
      <diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
  <cellXfs count="8">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment wrapText="1" vertical="center"/></xf>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment wrapText="1" vertical="center"/></xf>
    <xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment wrapText="1" vertical="center"/></xf>
    <xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1"><alignment wrapText="1" vertical="center"/></xf>
    <xf numFmtId="0" fontId="5" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment wrapText="1" horizontal="center" vertical="center"/></xf>
    <xf numFmtId="0" fontId="6" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf>
    <xf numFmtId="0" fontId="6" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1"><alignment wrapText="1" horizontal="center" vertical="center"/></xf>
  </cellXfs>
</styleSheet>`

function sheetXml(lines: ProtocolPrintLine[]): string {
  const merges: string[] = []
  const rows = lines.map((line, rowIndex) => {
    const rowNumber = rowIndex + 1
    const cells = line.cells
      .map((cell, column) => {
        const ref = `${colName(column)}${rowNumber}`
        if (!cell.text) return cell.style ? `<c r="${ref}" s="${cell.style}"/>` : ''
        return `<c r="${ref}" s="${cell.style}" t="inlineStr"><is><t xml:space="preserve">${xmlEscape(cell.text)}</t></is></c>`
      })
      .join('')
    if (line.mergeFrom != null) {
      merges.push(`${colName(line.mergeFrom)}${rowNumber}:${colName(WIDTH - 1)}${rowNumber}`)
    }
    return `<row r="${rowNumber}" ht="${line.height}" customHeight="1">${cells}</row>`
  })
  const last = `${colName(WIDTH - 1)}${Math.max(lines.length, 1)}`
  const cols = COLUMN_WIDTHS.map(
    (width, index) => `<col min="${index + 1}" max="${index + 1}" width="${width}" customWidth="1"/>`
  ).join('')
  const mergeXml = merges.length
    ? `<mergeCells count="${merges.length}">${merges.map((ref) => `<mergeCell ref="${ref}"/>`).join('')}</mergeCells>`
    : ''
  return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>
  <dimension ref="A1:${last}"/>
  <sheetFormatPr defaultRowHeight="18"/>
  <cols>${cols}</cols>
  <sheetData>${rows.join('')}</sheetData>
  ${mergeXml}
  <pageMargins left="0.4" right="0.4" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>
  <pageSetup paperSize="9" orientation="landscape" fitToWidth="1" fitToHeight="0"/>
</worksheet>`
}

export function buildProtocolXlsx(card: ProtocolCard, withDecisions: boolean): Uint8Array {
  const encoder = new TextEncoder()
  const lines = buildProtocolPrintLines(card, withDecisions)
  return zipStore([
    {
      name: '[Content_Types].xml',
      data: encoder.encode(`<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>`)
    },
    {
      name: '_rels/.rels',
      data: encoder.encode(`<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>`)
    },
    {
      name: 'xl/workbook.xml',
      data: encoder.encode(`<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="Протокол" sheetId="1" r:id="rId1"/></sheets>
</workbook>`)
    },
    {
      name: 'xl/_rels/workbook.xml.rels',
      data: encoder.encode(`<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>`)
    },
    { name: 'xl/styles.xml', data: encoder.encode(STYLES_XML) },
    { name: 'xl/worksheets/sheet1.xml', data: encoder.encode(sheetXml(lines)) }
  ])
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

/** Диалог сохранения и открытие книги в Excel. Отмена диалога ошибкой не считается. */
export async function saveProtocolWorkbook(card: ProtocolCard, withDecisions: boolean): Promise<void> {
  if (typeof window.api?.saveLocalFile !== 'function') {
    throw new Error('Сохранение файла недоступно — перезапустите приложение.')
  }
  const result = await window.api.saveLocalFile({
    defaultName: protocolWorkbookName(card, withDecisions),
    base64: bytesToBase64(buildProtocolXlsx(card, withDecisions)),
    filters: [{ name: 'Excel', extensions: ['xlsx'] }]
  })
  if (result.canceled) return
  if (!result.ok) throw new Error(result.error || 'Не удалось сохранить файл')
  if (result.path && typeof window.api.openPath === 'function') {
    await window.api.openPath(result.path)
  }
}
