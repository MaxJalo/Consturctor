"""Извлечение текста документов в Markdown, который агент читает инструментами Read/Grep."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED_SUFFIXES = {".docx", ".doc", ".rtf", ".odt", ".pdf", ".txt", ".md", ".xlsx", ".xlsm"}

# Raise when extraction output changes: older documents get re-extracted on analysis.
EXTRACT_VERSION = 2

VISION_MAX_SIDE = 1600
SCAN_TEXT_CHARS = 80
FULL_PAGE_IMAGE = 0.6
FIGURE_IMAGE = 0.08
MIN_IMAGE_SIDE = 120
_SCHEME = re.compile(r"схем", re.IGNORECASE)


class ExtractError(RuntimeError):
    pass


def vision_placeholder(item_id: str) -> str:
    return f"[[ИЗОБРАЖЕНИЕ:{item_id}]]"


@dataclass
class Extracted:
    text: str
    pages: int | None = None
    vision: list[dict] = field(default_factory=list)


class _VisionSink:
    """Сохраняет страницы и рисунки, которые нужно распознать зрением модели.

    kind="scan"   — страница без текстового слоя: переписать целиком;
    kind="figure" — текст страницы уже есть, распознать только рисунки и схемы.
    """

    def __init__(self, directory: Path, prefix: str) -> None:
        self.directory = directory
        self.prefix = prefix
        self.items: list[dict] = []
        self._seen: set[str] = set()

    def add_pixmap(self, pix, item_id: str, kind: str, page: int | None) -> str:
        import fitz

        if pix.colorspace is not None and pix.colorspace.n not in (1, 3):
            pix = fitz.Pixmap(fitz.csRGB, pix)
        if pix.alpha:
            pix = fitz.Pixmap(pix, 0)
        while max(pix.width, pix.height) > VISION_MAX_SIDE * 2:
            pix.shrink(1)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{self.prefix}_{item_id}.jpg"
        pix.save(str(path), jpg_quality=80)
        self.items.append({"id": item_id, "kind": kind, "page": page, "image": str(path), "done": False})
        return vision_placeholder(item_id)

    def add_page(self, page, item_id: str, kind: str, number: int) -> str:
        import fitz

        zoom = min(2.0, VISION_MAX_SIDE / max(page.rect.width, page.rect.height))
        return self.add_pixmap(page.get_pixmap(matrix=fitz.Matrix(zoom, zoom)), item_id, kind, number)

    def add_blob(self, blob: bytes, key: str) -> str:
        """Рисунок из Word. Логотипы, значки и EMF/WMF (их не открыть) пропускаются."""
        if key in self._seen or len(blob) < 4096:
            return ""
        self._seen.add(key)
        try:
            import fitz

            pix = fitz.Pixmap(blob)
        except Exception:  # noqa: BLE001
            return ""
        if min(pix.width, pix.height) < MIN_IMAGE_SIDE:
            return ""
        return self.add_pixmap(pix, f"img{len(self.items) + 1:02d}", "figure", None)


def extract_document(path: Path, vision_dir: Path | None = None, prefix: str = "doc") -> Extracted:
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ExtractError(f"Формат {suffix or 'без расширения'} не поддерживается")
    sink = _VisionSink(vision_dir, prefix) if vision_dir is not None else None
    if suffix == ".docx":
        result = Extracted(_docx_text(path, sink))
    elif suffix in {".doc", ".rtf", ".odt"}:
        result = Extracted(_legacy_word_text(path, sink))
    elif suffix == ".pdf":
        result = _pdf_text(path, sink)
    elif suffix in {".xlsx", ".xlsm"}:
        result = Extracted(_xlsx_text(path))
    else:
        result = Extracted(_plain_text(path))
    if sink is not None:
        result.vision = sink.items
    result.text = _normalize(result.text)
    if len(result.text.strip()) < 20 and not result.vision:
        raise ExtractError("В документе нет ни текста, ни изображений")
    return result


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def _plain_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1251", "utf-16"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# ---------- DOCX ----------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def _docx_text(path: Path, sink: _VisionSink | None = None) -> str:
    try:
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise ExtractError("Не установлен python-docx") from exc

    document = docx.Document(str(path))
    numbering = _Numbering(document)
    lines: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag
        if tag == f"{_W}p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if text:
                prefix = numbering.label(paragraph)
                level = _heading_level(paragraph)
                if level:
                    lines.append("")
                    lines.append(f"{'#' * min(level + 1, 6)} {prefix}{text}")
                    lines.append("")
                else:
                    lines.append(f"{prefix}{text}")
        elif tag == f"{_W}tbl":
            lines.append("")
            lines.extend(_table_markdown(Table(child, document)))
            lines.append("")
        if sink is not None:
            lines.extend(_docx_images(document, child, sink))
    return "\n".join(lines)


def _docx_images(document, element, sink: _VisionSink) -> list[str]:
    out = []
    for blip in element.iter(_A_BLIP):
        rid = blip.get(_R_EMBED)
        part = document.part.related_parts.get(rid) if rid else None
        blob = getattr(part, "blob", b"") or b""
        placeholder = sink.add_blob(blob, str(getattr(part, "partname", rid)))
        if placeholder:
            out.append(placeholder)
    return out


def _heading_level(paragraph) -> int:
    name = (paragraph.style.name if paragraph.style is not None else "") or ""
    match = re.match(r"(?:Heading|Заголовок)\s*(\d)", name, re.IGNORECASE)
    if match:
        return int(match.group(1))
    if name.casefold() in {"title", "название"}:
        return 1
    return 0


def _table_markdown(table) -> list[str]:
    rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        previous = None
        for cell in row.cells:
            # Merged cells repeat the same object across the span.
            if previous is not None and cell._tc is previous:
                continue
            previous = cell._tc
            cells.append(" ".join(cell.text.split()).replace("|", "/"))
        if any(cells):
            rows.append(cells)
    if not rows:
        return []
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    out.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    return out


class _Numbering:
    """Восстанавливает автонумерацию пунктов (4.2.1.) — в paragraph.text её нет,
    а без неё агент не может сослаться на пункт регламента."""

    def __init__(self, document) -> None:
        self._levels: dict[str, dict[int, dict]] = {}
        self._num_to_abstract: dict[str, str] = {}
        self._counters: dict[str, list[int]] = {}
        try:
            root = document.part.numbering_part.element
        except Exception:  # noqa: BLE001
            return
        for abstract in root.findall(f"{_W}abstractNum"):
            abstract_id = abstract.get(f"{_W}abstractNumId") or ""
            levels: dict[int, dict] = {}
            for lvl in abstract.findall(f"{_W}lvl"):
                ilvl = int(lvl.get(f"{_W}ilvl") or 0)
                levels[ilvl] = {
                    "start": int(_val(lvl, "start") or 1),
                    "fmt": _val(lvl, "numFmt") or "decimal",
                    "text": _val(lvl, "lvlText") or "",
                }
            self._levels[abstract_id] = levels
        for num in root.findall(f"{_W}num"):
            num_id = num.get(f"{_W}numId") or ""
            abstract = num.find(f"{_W}abstractNumId")
            if abstract is not None:
                self._num_to_abstract[num_id] = abstract.get(f"{_W}val") or ""

    def label(self, paragraph) -> str:
        num_id, ilvl = self._num_props(paragraph)
        if not num_id or num_id == "0":
            return ""
        abstract_id = self._num_to_abstract.get(num_id)
        levels = self._levels.get(abstract_id or "")
        if not levels or ilvl not in levels:
            return ""
        spec = levels[ilvl]
        if spec["fmt"] == "bullet":
            return "- "
        if spec["fmt"] == "none":
            return ""
        counters = self._counters.setdefault(abstract_id, [0] * 9)
        for deeper in range(ilvl + 1, 9):
            counters[deeper] = 0
        for upper in range(ilvl):
            if counters[upper] == 0 and upper in levels:
                counters[upper] = levels[upper]["start"]
        counters[ilvl] = counters[ilvl] + 1 if counters[ilvl] else spec["start"]

        def repl(match: re.Match) -> str:
            index = int(match.group(1)) - 1
            fmt = levels.get(index, {}).get("fmt", "decimal")
            return _format_number(counters[index], fmt)

        text = re.sub(r"%(\d)", repl, spec["text"]).strip()
        return f"{text} " if text else ""

    @staticmethod
    def _num_props(paragraph) -> tuple[str, int]:
        sources = [paragraph._p.pPr]
        style = paragraph.style
        while style is not None:
            sources.append(style.element.pPr)
            style = style.base_style
        num_id = ""
        ilvl = None
        for ppr in sources:
            if ppr is None:
                continue
            num_pr = ppr.find(f"{_W}numPr")
            if num_pr is None:
                continue
            if not num_id:
                num_id = _val(num_pr, "numId") or ""
            if ilvl is None and _val(num_pr, "ilvl") is not None:
                ilvl = int(_val(num_pr, "ilvl"))
        return num_id, ilvl or 0


def _val(element, name: str) -> str | None:
    child = element.find(f"{_W}{name}")
    return child.get(f"{_W}val") if child is not None else None


_RU_LETTERS = "абвгдежзиклмнопрстуфхцчшщэюя"


def _format_number(value: int, fmt: str) -> str:
    if fmt in {"lowerLetter", "upperLetter"}:
        letter = chr(ord("a") + (value - 1) % 26)
        return letter.upper() if fmt == "upperLetter" else letter
    if fmt in {"russianLower", "russianUpper"}:
        letter = _RU_LETTERS[(value - 1) % len(_RU_LETTERS)]
        return letter.upper() if fmt == "russianUpper" else letter
    if fmt in {"lowerRoman", "upperRoman"}:
        roman = _roman(value)
        return roman.lower() if fmt == "lowerRoman" else roman
    return str(value)


def _roman(value: int) -> str:
    pairs = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
             (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out = ""
    for number, letters in pairs:
        while value >= number:
            out += letters
            value -= number
    return out


def _legacy_word_text(path: Path, sink: _VisionSink | None = None) -> str:
    """.doc/.rtf/.odt — через установленный Word: сохраняем копию в .docx."""
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise ExtractError("Для .doc/.rtf нужен Microsoft Word и pywin32") from exc
    tmp_dir = Path(tempfile.mkdtemp(prefix="bp-doc-"))
    source = tmp_dir / f"source{path.suffix.lower()}"
    target = tmp_dir / "converted.docx"
    shutil.copy2(path, source)
    pythoncom.CoInitialize()
    word = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(source), ReadOnly=True, AddToRecentFiles=False)
        doc.SaveAs2(str(target), FileFormat=16)
        doc.Close(False)
    except Exception as exc:  # noqa: BLE001
        raise ExtractError(f"Word не смог открыть файл: {exc}") from exc
    finally:
        if word is not None:
            try:
                word.Quit()
            except Exception:  # noqa: BLE001
                pass
        pythoncom.CoUninitialize()
    try:
        return _docx_text(target, sink)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------- PDF / XLSX ----------


def _pdf_text(path: Path, sink: _VisionSink | None = None) -> Extracted:
    try:
        import fitz
    except ImportError as exc:
        raise ExtractError("Не установлен PyMuPDF") from exc
    parts: list[str] = []
    with fitz.open(str(path)) as document:
        pages = len(document)
        for index, page in enumerate(document, start=1):
            text = page.get_text().strip()
            parts.append(f"\n[стр. {index}]\n{text}")
            kind = _pdf_vision_kind(page, text)
            if kind and sink is not None:
                parts.append(sink.add_page(page, f"p{index:03d}", kind, index))
    return Extracted("\n".join(parts), pages)


def _pdf_vision_kind(page, text: str) -> str:
    """scan — страницу надо переписать целиком; figure — распознать рисунки и схемы."""
    area = page.rect.width * page.rect.height or 1.0
    covered = 0.0
    for info in page.get_image_info():
        x0, y0, x1, y1 = info["bbox"]
        if min(x1 - x0, y1 - y0) >= 20:
            covered += max(0.0, (x1 - x0) * (y1 - y0))
    covered = min(1.0, covered / area)
    if len(text) < SCAN_TEXT_CHARS or covered >= FULL_PAGE_IMAGE:
        return "scan"
    if covered >= FIGURE_IMAGE or _SCHEME.search(text):
        return "figure"
    return ""


def _xlsx_text(path: Path) -> str:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ExtractError("Не установлен openpyxl") from exc
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    lines: list[str] = []
    try:
        for sheet in workbook.worksheets:
            lines.append(f"\n## Лист «{sheet.title}»\n")
            for row in sheet.iter_rows(values_only=True):
                cells = ["" if value is None else " ".join(str(value).split()) for value in row]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    lines.append("| " + " | ".join(cell.replace("|", "/") for cell in cells) + " |")
    finally:
        workbook.close()
    return "\n".join(lines)


def safe_stem(name: str, limit: int = 60) -> str:
    stem = os.path.splitext(name)[0]
    stem = re.sub(r"[^\w\-. ]+", "_", stem, flags=re.UNICODE).strip(" ._")
    return (stem or "document")[:limit]
