"""Выгрузка паспортов в Word и Excel."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .schema import BASIS, PASSPORT_FIELDS


def _selected(project: dict[str, Any], process_ids: list[str] | None) -> list[dict[str, Any]]:
    processes = project["processes"]
    if process_ids:
        processes = [p for p in processes if p["id"] in process_ids]
    return [p for p in processes if p["passport"]["fields"]]


def export_docx(project: dict[str, Any], dest: Path, process_ids: list[str] | None = None) -> Path:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    processes = _selected(project, process_ids)
    if not processes:
        raise ValueError("Нет заполненных паспортов для выгрузки")
    document = Document()
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, Cm(1.6))
    style = document.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(11)

    def shade(cell, color: str) -> None:
        props = cell._tc.get_or_add_tcPr()
        fill = OxmlElement("w:shd")
        fill.set(qn("w:val"), "clear")
        fill.set(qn("w:color"), "auto")
        fill.set(qn("w:fill"), color)
        props.append(fill)

    for index, process in enumerate(processes):
        if index:
            document.add_page_break()
        document.add_heading(f"Паспорт бизнес-процесса {process['code']}", level=1)
        document.add_paragraph(process["name"]).runs[0].bold = True
        table = document.add_table(rows=1, cols=4)
        table.style = "Table Grid"
        widths = (Cm(1.0), Cm(5.0), Cm(13.5), Cm(6.5))
        for cell, title, width in zip(table.rows[0].cells, ("№", "Характеристика", "Значение", "Основание"), widths):
            cell.text = title
            cell.width = width
            cell.paragraphs[0].runs[0].bold = True
            shade(cell, "D9E2F3")
        fields = process["passport"]["fields"]
        for number, field in enumerate(PASSPORT_FIELDS, start=1):
            item = fields.get(field["key"]) or {}
            row = table.add_row().cells
            for cell, width in zip(row, widths):
                cell.width = width
            row[0].text = str(number)
            row[1].text = field["title"]
            value_cell = row[2]
            value_cell.text = ""
            lines = (item.get("value") or "").splitlines() or [""]
            for line_index, line in enumerate(lines):
                paragraph = value_cell.paragraphs[0] if line_index == 0 else value_cell.add_paragraph()
                run = paragraph.add_run(line)
                if item.get("basis") == "inferred":
                    run.italic = True
                if item.get("basis") == "missing":
                    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
            basis = BASIS.get(item.get("basis", ""), "")
            source = item.get("source") or ""
            row[3].text = f"{basis}. {source}".strip(" .") if source else basis
            for run in row[3].paragraphs[0].runs:
                run.font.size = Pt(9)
            if item.get("basis") == "inferred":
                shade(row[2], "FFF8E1")
            elif item.get("basis") == "missing":
                shade(row[2], "F2F2F2")
    note = document.add_paragraph()
    note.add_run(
        "Курсив на жёлтом фоне — значение выведено агентом из контекста документов; "
        "серым — данных в документах нет."
    ).font.size = Pt(9)
    dest.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(dest))
    return dest


def export_instruction_docx(title: str, markdown: str, dest: Path) -> Path:
    """Простая отрисовка Markdown-инструкции в .docx: заголовки, списки, таблицы, абзацы."""
    import re

    from docx import Document
    from docx.shared import Pt

    document = Document()
    style = document.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)

    def add_runs(paragraph, text: str) -> None:
        # Жирный (**...**) и курсив (*...*); остальное — обычным текстом.
        for chunk in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*)", text):
            if not chunk:
                continue
            if chunk.startswith("**") and chunk.endswith("**"):
                paragraph.add_run(chunk[2:-2]).bold = True
            elif chunk.startswith("*") and chunk.endswith("*"):
                paragraph.add_run(chunk[1:-1]).italic = True
            else:
                paragraph.add_run(chunk)

    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        stripped = line.strip()
        if not stripped:
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            document.add_heading(heading.group(2).strip(), level=min(4, len(heading.group(1))))
            index += 1
            continue
        if stripped.startswith("|") and index + 1 < len(lines) and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[index + 1]):
            rows = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                rows.append(cells)
                index += 1
            rows = [rows[0]] + rows[2:] if len(rows) >= 2 else rows
            cols = max(len(row) for row in rows)
            table = document.add_table(rows=0, cols=cols)
            table.style = "Table Grid"
            for number, cells in enumerate(rows):
                cells = cells + [""] * (cols - len(cells))
                cell_row = table.add_row().cells
                for cell, value in zip(cell_row, cells):
                    cell.text = ""
                    add_runs(cell.paragraphs[0], value)
                    if number == 0:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
            continue
        bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
        numbered = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if bullet:
            add_runs(document.add_paragraph(style="List Bullet"), bullet.group(1))
        elif numbered:
            add_runs(document.add_paragraph(style="List Number"), numbered.group(1))
        else:
            add_runs(document.add_paragraph(), stripped)
        index += 1

    dest.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(dest))
    return dest


def export_xlsx(project: dict[str, Any], dest: Path, process_ids: list[str] | None = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    processes = _selected(project, process_ids)
    if not processes:
        raise ValueError("Нет заполненных паспортов для выгрузки")
    workbook = Workbook()
    header_fill = PatternFill("solid", fgColor="D9E2F3")
    wrap = Alignment(wrap_text=True, vertical="top")

    registry = workbook.active
    registry.title = "Реестр процессов"
    titles = [field["title"] for field in PASSPORT_FIELDS]
    registry.append(titles)
    for process in processes:
        fields = process["passport"]["fields"]
        registry.append([(fields.get(f["key"]) or {}).get("value", "") for f in PASSPORT_FIELDS])
    for cell in registry[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = wrap
    for column in registry.columns:
        registry.column_dimensions[column[0].column_letter].width = 40
        for cell in column[1:]:
            cell.alignment = wrap
    registry.column_dimensions["A"].width = 12
    registry.freeze_panes = "C2"

    detail = workbook.create_sheet("Паспорта")
    detail.append(["Код", "Процесс", "№", "Характеристика", "Значение", "Основание", "Источник"])
    for process in processes:
        fields = process["passport"]["fields"]
        for number, field in enumerate(PASSPORT_FIELDS, start=1):
            item = fields.get(field["key"]) or {}
            detail.append(
                [
                    process["code"],
                    process["name"],
                    number,
                    field["title"],
                    item.get("value", ""),
                    BASIS.get(item.get("basis", ""), ""),
                    item.get("source", ""),
                ]
            )
    for cell in detail[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
    for letter, width in zip("ABCDEFG", (10, 40, 5, 28, 80, 16, 40)):
        detail.column_dimensions[letter].width = width
    for row in detail.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = wrap
    detail.freeze_panes = "E2"
    detail.auto_filter.ref = detail.dimensions

    dest.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(str(dest))
    return dest
