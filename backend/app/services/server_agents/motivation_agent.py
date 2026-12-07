"""Серверный агент разбора положения о премировании.

Запускается, когда на вкладке «Зарплата» Оркестратора загружают положение. Конфигурация 2 (тот же
runner и запись в turbotest.runs) читает документ и командой motivation-save пишет должности и их KPI
в базу. Встроенные инструменты Cursor SDK у агента остаются. Пока runner работает, агент раз в
несколько секунд отмечается в загрузке; когда runner завершился, загрузка становится действующим
списком компании или закрывается с ошибкой.
"""

from __future__ import annotations

import io
import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any

from app.db.session import SessionLocal
from app.services import salary_motivation as motivation
from app.services.server_agents import access_advisor, headless, motivation_tools

logger = logging.getLogger(__name__)

HISTORY_AGENT_ID = "server-salary-motivation"
AGENT_TITLE = "Разбор положения о премировании"
TURN_TIMEOUT_S = 40 * 60
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
WORK_ROOT = headless.WORK_ROOT / "salary-motivation"

_COMMANDS = {"motivation-save": "Записывает должности в базу"}
_LABELS = {
    "read": "Читает документ",
    "grep": "Ищет в документе",
    "write": "Готовит порцию должностей",
    "edit": "Правит порцию должностей",
}


def start(*, upload_id: int, run_id: str, company: str, file_name: str, data: bytes) -> None:
    """Разобрать положение в фоне: ответ на загрузку не ждёт агента."""
    threading.Thread(
        target=_run,
        args=(upload_id, run_id, company, file_name, data),
        name=f"salary-motivation-{upload_id}",
        daemon=True,
    ).start()


def _beat(upload_id: int):
    def beat(activity_text: str) -> bool:
        db = SessionLocal()
        try:
            return motivation.beat(db, upload_id, activity_text)
        finally:
            db.close()

    return beat


def _run(upload_id: int, run_id: str, company: str, file_name: str, data: bytes) -> None:
    workspace = WORK_ROOT / run_id
    prompt = ""
    try:
        headless.sweep(WORK_ROOT)
        problem = access_advisor.runner_problem()
        if problem:
            raise RuntimeError(f"Агент не запускается на сервере: {problem}")
        prompt, attachments = _prepare(workspace, upload_id, run_id, company, file_name, data)
        turn = headless.run_turn(
            workspace,
            headless.request(
                run_id=run_id, prompt=prompt, title=AGENT_TITLE, workspace=workspace, attachments=attachments
            ),
            beat=_beat(upload_id),
            activity=activity,
            timeout_s=TURN_TIMEOUT_S,
            cancelled_text="Разбор остановлен",
        )
    except Exception as exc:
        logger.exception("salary motivation run %s failed", run_id)
        turn = headless.Turn("error", (str(exc) or exc.__class__.__name__)[:2000])
    db = SessionLocal()
    try:
        status = motivation.finish_upload(db, upload_id, turn.outcome, turn.error)
    except Exception:
        logger.exception("salary motivation upload %s was not closed", upload_id)
        status = None
    finally:
        db.close()
    headless.remember(run_id=run_id, prompt=prompt, turn=turn, agent_id=HISTORY_AGENT_ID, title=AGENT_TITLE)
    logger.info("salary motivation run %s: upload=%s outcome=%s status=%s", run_id, upload_id, turn.outcome, status)


def _prepare(
    workspace: Path, upload_id: int, run_id: str, company: str, file_name: str, data: bytes
) -> tuple[str, list[dict[str, Any]]]:
    (workspace / "document").mkdir(parents=True, exist_ok=True)
    (workspace / "batches").mkdir(exist_ok=True)
    original = workspace / "document" / file_name
    original.write_bytes(data)
    text_file = ""
    text = document_text(file_name, data)
    if text.strip():
        text_file = "document.txt"
        (workspace / text_file).write_text(text, encoding="utf-8")
    (workspace / motivation_tools.RUN_FILE).write_text(
        json.dumps({"upload_id": upload_id, "run_id": run_id}), encoding="utf-8"
    )
    tool = headless.write_launcher(workspace, motivation_tools.WORKSPACE_ENV)
    attachments = []
    mime = IMAGE_TYPES.get(original.suffix.lower())
    if mime:
        attachments.append({"path": str(original), "name": file_name, "image": True, "mime": mime})
    return _prompt(company, workspace, original, text_file, tool), attachments


def activity(item: dict[str, Any]) -> str:
    """Что показать на странице по событию runner. Пусто — событие ничего нового не говорит."""
    return headless.tool_activity(item, _COMMANDS, _LABELS)


def document_text(name: str, data: bytes) -> str:
    """Текст документа с таблицами построчно: KPI в положениях обычно в таблицах."""
    ext = Path(name).suffix.lower()
    try:
        if ext == ".docx":
            return _docx_text(data)
        if ext == ".xlsx":
            return _xlsx_text(data)
        if ext == ".pdf":
            return _pdf_text(data)
        if ext in {".txt", ".md", ".csv"}:
            return data.decode("utf-8-sig", errors="replace")
    except Exception:
        logger.info("salary motivation: no text from %s", name, exc_info=True)
    return ""


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _docx_text(data: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(data))
    lines: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, document).text.strip()
            if text:
                lines.append(text)
        elif tag == "tbl":
            for row in Table(child, document).rows:
                cells: list[str] = []
                seen: set[int] = set()
                # Объединённая ячейка повторяется в каждой колонке, которую занимает.
                for cell in row.cells:
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    cells.append(" ".join(cell.text.split()))
                if any(cells):
                    lines.append(_row(cells))
            lines.append("")
    return "\n".join(lines)


def _xlsx_text(data: bytes) -> str:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines: list[str] = []
    try:
        for sheet in book.worksheets:
            lines.append(f"## Лист «{sheet.title}»")
            for values in sheet.iter_rows(values_only=True):
                cells = ["" if value is None else " ".join(str(value).split()) for value in values]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    lines.append(_row(cells))
            lines.append("")
    finally:
        book.close()
    return "\n".join(lines)


def _pdf_text(data: bytes) -> str:
    import pymupdf

    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        return "\n\n".join(f"## Страница {number}\n{page.get_text()}" for number, page in enumerate(pdf, start=1))


def _prompt(company: str, workspace: Path, original: Path, text_file: str, tool: str) -> str:
    text_line = (
        f"Его текст, таблицы построчно с ячейками через « | », — `{workspace / text_file}`."
        if text_file
        else "Текст из него извлечь не удалось — открой оригинал сам."
    )
    return f"""Ты серверный агент разбора положения о премировании. Человек загрузил положение на вкладке \
«Зарплата» и ждёт результата, ответить тебе он не может. Ничего не спрашивай.
Компания «{company}». Документ — `{original}`. {text_line}

Найди в документе все должности, для которых он задаёт KPI, и запиши их в базу. По этому списку на вкладке
«Мотивация» потом считают премии.

Порядок работы:
1. Прочитай документ целиком. Структура может быть любой: карты KPI по должностям, общие таблицы, приложения,
   списки. Если таблицы в тексте разъехались или текста нет, открой оригинал: у Python `{sys.executable}`
   есть python-docx, openpyxl и pymupdf.
2. Для каждой должности возьми из документа:
   - card_no — порядковый номер должности в документе, с 1; code — номер или код её карты, как в документе;
   - position — название должности, как в документе;
   - department — подразделение полностью, от верхнего уровня к нижнему через « / »: служба / группа / отдел
     или участок;
   - kpis — все её KPI: no — номер в карте, name — название, weight_pct — вес в процентах, formula — как
     считать (формула или методика), source — откуда брать данные.
   Если одна таблица KPI относится к нескольким должностям, запиши её у каждой.
3. Записывай порциями по 10–20 должностей. Сохрани порцию в `{workspace / "batches"}` (batch-1.json,
   batch-2.json …) и вызови `{tool} motivation-save batches/batch-1.json`:
{{"document_title":"название документа, как в шапке",
"calculation_rule":"общее правило расчёта: как из достижения KPI получаются коэффициент и премия, ограничения",
"positions":[{{"card_no":1,"code":"5.1","position":"…","department":"Служба … / Группа … / Отдел …",
"kpis":[{{"no":1,"name":"…","weight_pct":20,"formula":"…","source":"…"}}]}}]}}
   document_title и calculation_rule достаточно передать в первой порции. Запись с тем же card_no заменяет
   должность — так исправляют ошибку; "replace":true стирает всё, что этот разбор уже записал.
4. В ответе команды positions_total и kpis_total — сколько записано всего, warnings — должности, у которых веса
   KPI не дают 100%. Каждое предупреждение сверь с документом. Ответ refused — прочитай причину и исправь JSON.
5. В конце positions_total должно совпасть с числом должностей в документе.

Правила:
- Формулировки бери из документа, ничего не придумывай. Документ не называет источник данных — оставь source
  пустым, не задаёт вес — 0.
- Документ не меняй, пиши только в `{workspace / "batches"}`. Не читай .env и исходный код системы, не ходи
  в 1С и почту.
- Список станет действующим, когда ты закончишь, прежний уйдёт в архив. В конце коротко напиши, сколько
  должностей и KPI записано и что в документе осталось неясным.
"""
