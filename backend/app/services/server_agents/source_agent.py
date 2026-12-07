"""Серверный агент описания документа-источника мотивации.

Запускается, когда на вкладке «Зарплата» прикрепляют документ без описания. Конфигурация 2 читает документ
и командой source-save пишет, что это за документ и какие данные в нём хранятся, — по этому описанию агенты
KPI решают, брать ли из него план и факт. Не понял документ — оставляет вопрос, и описание пишет человек.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any

from app.db.session import SessionLocal
from app.models.salary_motivation import SalarySource
from app.services import salary_sources
from app.services.server_agents import access_advisor, headless, motivation_agent, source_tools

logger = logging.getLogger(__name__)

HISTORY_AGENT_ID = "server-salary-source"
AGENT_TITLE = "Описание документа-источника"
TURN_TIMEOUT_S = 15 * 60
WORK_ROOT = headless.WORK_ROOT / "salary-sources"
TEXT_PREVIEW_CHARS = 400_000
# Описать один документ — задача короче разбора положения: средние рассуждения, fast обязателен.
MODEL_PARAMS = [{"id": "reasoning_effort", "value": "medium"}, {"id": "fast", "value": "true"}]

_COMMANDS = {"source-save": "Записывает описание документа"}
_LABELS = {"read": "Читает документ", "grep": "Ищет в документе", "write": "Пишет описание"}


def start(source_id: int, run_id: str) -> None:
    """Описать документ в фоне: ответ на загрузку не ждёт агента."""
    threading.Thread(target=_run, args=(source_id, run_id), name=f"salary-source-{source_id}", daemon=True).start()


def activity(item: dict[str, Any]) -> str:
    return headless.tool_activity(item, _COMMANDS, _LABELS)


def _beat(source_id: int):
    def beat(activity_text: str) -> bool:
        db = SessionLocal()
        try:
            return salary_sources.beat(db, source_id, activity_text)
        finally:
            db.close()

    return beat


def _run(source_id: int, run_id: str) -> None:
    workspace = WORK_ROOT / run_id
    prompt = ""
    try:
        headless.sweep(WORK_ROOT)
        problem = access_advisor.runner_problem()
        if problem:
            raise RuntimeError(f"Агент не запускается на сервере: {problem}")
        prompt, attachments = _prepare(workspace, source_id, run_id)
        turn = headless.run_turn(
            workspace,
            headless.request(
                run_id=run_id,
                prompt=prompt,
                title=AGENT_TITLE,
                workspace=workspace,
                attachments=attachments,
                model_params=MODEL_PARAMS,
            ),
            beat=_beat(source_id),
            activity=activity,
            timeout_s=TURN_TIMEOUT_S,
            cancelled_text="Разбор остановлен",
        )
    except Exception as exc:
        logger.exception("salary source run %s failed", run_id)
        turn = headless.Turn("error", (str(exc) or exc.__class__.__name__)[:2000])
    db = SessionLocal()
    try:
        status = salary_sources.finish(db, source_id, turn.outcome, turn.error, turn.summary)
    except Exception:
        logger.exception("salary source %s was not closed", source_id)
        status = None
    finally:
        db.close()
    headless.remember(run_id=run_id, prompt=prompt, turn=turn, agent_id=HISTORY_AGENT_ID, title=AGENT_TITLE)
    logger.info("salary source run %s: source=%s outcome=%s status=%s", run_id, source_id, turn.outcome, status)


def _prepare(workspace: Path, source_id: int, run_id: str) -> tuple[str, list[dict[str, Any]]]:
    db = SessionLocal()
    try:
        row = db.get(SalarySource, source_id)
        if row is None:
            raise RuntimeError("Документ откреплён до начала разбора")
        company, file_name, stored = row.company, row.file_name, salary_sources.file_path(row)
    finally:
        db.close()
    data = stored.read_bytes()
    (workspace / "document").mkdir(parents=True, exist_ok=True)
    original = workspace / "document" / file_name
    original.write_bytes(data)
    text_file = ""
    text = motivation_agent.document_text(file_name, data)
    if text.strip():
        text_file = "document.txt"
        (workspace / text_file).write_text(text[:TEXT_PREVIEW_CHARS], encoding="utf-8")
    (workspace / source_tools.RUN_FILE).write_text(
        json.dumps({"source_id": source_id, "run_id": run_id}), encoding="utf-8"
    )
    tool = headless.write_launcher(workspace, source_tools.WORKSPACE_ENV)
    attachments = []
    mime = motivation_agent.IMAGE_TYPES.get(original.suffix.lower())
    if mime:
        attachments.append({"path": str(original), "name": file_name, "image": True, "mime": mime})
    truncated = len(text) > TEXT_PREVIEW_CHARS
    return _prompt(company, workspace, original, text_file, truncated, tool), attachments


def _prompt(company: str, workspace: Path, original: Path, text_file: str, truncated: bool, tool: str) -> str:
    if text_file:
        text_line = f"Его текст, таблицы построчно с ячейками через « | », — `{workspace / text_file}`."
        if truncated:
            text_line += " Текст обрезан: остальное смотри в оригинале."
    else:
        text_line = "Текст из него извлечь не удалось — открой оригинал сам."
    return f"""Ты серверный агент описания документа-источника. Человек на вкладке «Зарплата» прикрепил документ \
как источник данных для расчёта KPI сотрудников и ждёт; ответить тебе он не может. Ничего не спрашивай в чате.
Компания «{company}». Документ — `{original}`. {text_line}

Основной источник данных — 1С ИТЦ. Этот документ — дополнительный: другие агенты будут считать по нему план и
факт KPI, если в 1С нужных данных нет. Сами они документ сначала не читают, а смотрят твоё описание — по нему
решают, полезен ли документ для их KPI. Поэтому описание должно точно говорить, что в документе есть.

Порядок:
1. Изучи документ. Если таблицы в тексте разъехались или текста нет, открой оригинал: у Python
   `{sys.executable}` есть python-docx, openpyxl и pymupdf.
2. Составь описание по-русски, обычным текстом, 5–15 строк:
   - что это за документ: вид, название, чей, за какой период или на какую дату;
   - какие данные в нём хранятся: листы или разделы, таблицы и их колонки, единицы измерения;
   - к кому или чему относятся строки: сотрудники (ФИО, табельный номер), должности, подразделения,
     заказы, изделия, — и сколько примерно строк;
   - какие показатели из него можно взять для KPI: план, факт, нормы, сроки, нарушения и т.п.
3. Сохрани в `{workspace / "description.json"}` {{"description":"…"}} и вызови
   `{tool} source-save description.json`.
4. Если документ не удаётся прочитать или непонятно, что в нём (пустой, бессвязный, без подписей колонок),
   сохрани {{"question":"…"}} — коротко, что именно непонятно и что человеку написать о документе, — и вызови
   ту же команду. Тогда описание даст человек.
5. Ответ refused — прочитай причину и исправь JSON.

Правила:
- Пиши только то, что видно в документе, ничего не придумывай.
- Документ не меняй, пиши только в `{workspace}`. Не читай .env и исходный код системы, не ходи в 1С и почту.
- В конце одной строкой: что это за документ.
"""
