"""Итог наблюдения: инструкция по каждому бизнес-процессу и общий регламент в Word.

Открывается, когда прошёл весь выбранный период (все дни записаны и последний закончился)
или сотрудник, остановив запись, попросил регламент сейчас, Gemini расшифровал очередь и агент процессов разобрал последние фрагменты. По кнопке «Далее»
заводится очередь документов: сначала инструкции по процессам, последним — регламент. Если сотрудник
остановил запись ответом «Да, создать регламент» или нажал «Разобрать сейчас» / «Разобрать заново»,
очередь заводится сама после разбора, без «Далее»; по кнопке — и посреди наблюдения, по тому, что уже записано.
Каждый документ пишет конфигурация 2 (Cursor SDK) по расшифровкам именно этого сотрудника.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.session import SessionLocal
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchDocument, ScreenWatchFragment
from app.services.bp_discovery.export import export_instruction_docx
from app.services.regulation_creation.sto_template import _ARCHIVE_BOILERPLATE, STO_SECTIONS
from app.services.screen_watch import analyst, campaigns
from app.services.server_agents import access_advisor

logger = logging.getLogger(__name__)

AGENT_TITLE = "Видео экрана: регламент и инструкции"
HISTORY_AGENT_ID = "server-screen-watch-docs"
INSTRUCTION, REGULATION = "instruction", "regulation"
MAX_FRAGMENTS = 240
# Инструкция и регламент пишутся одним ходом без планирования: средняя глубина рассуждения и быстрый режим.
MODEL_PARAMS = [{"id": "reasoning_effort", "value": "medium"}, {"id": "fast", "value": "true"}]
TURN_TIMEOUT_S = 30 * 60
# Аренда документа дольше хода: иначе тик вернёт в очередь документ, который ещё пишется.
RUN_LEASE = timedelta(minutes=40)
# Последний разбор после конца периода запускаем сами, но не чаще, чем раз в несколько минут.
SETTLE_RETRY = timedelta(minutes=5)
WORK_ROOT = analyst.WORK_ROOT / "documents"

_busy: set[str] = set()
_busy_lock = threading.Lock()
_booted = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def period_over(row: ScreenWatchCampaign) -> bool:
    # finished — срок прошёл или сотрудник сам попросил регламент, остановив запись.
    return row.status == campaigns.FINISHED or campaigns.period_ended(row, campaigns._today().isoformat())


def _queue(db: Session, row: ScreenWatchCampaign) -> tuple[int, int]:
    """Сколько фрагментов ещё ждут Gemini и сколько расшифрованных ждут агента процессов."""
    transcribing = db.scalar(
        select(func.count()).where(
            ScreenWatchFragment.campaign_id == row.id,
            ScreenWatchFragment.status.in_(("pending", "processing")),
        )
    )
    unanalyzed = db.scalar(
        select(func.count()).where(
            ScreenWatchFragment.campaign_id == row.id,
            ScreenWatchFragment.status == "done",
            ScreenWatchFragment.analyzed.is_(False),
        )
    )
    return int(transcribing or 0), int(unanalyzed or 0)


def _analysis_running(row: ScreenWatchCampaign) -> bool:
    started = analyst._utc(row.analysis_started_at)
    return row.analysis_status == "running" and bool(started) and started > _now() - analyst.RUN_LEASE


def settle(db: Session, row: ScreenWatchCampaign) -> None:
    """Закрыть наблюдение, чей срок прошёл, и сразу разобрать хвост, не дожидаясь получасового тика."""
    if row.status == campaigns.ACTIVE:
        campaigns._finish_if_over(row, campaigns._today().isoformat())
        if row.status != campaigns.ACTIVE:
            db.commit()
    if _analysis_running(row):
        return
    if period_over(row) and not analyst.stalled(row):
        transcribing, unanalyzed = _queue(db, row)
        last = analyst._utc(row.analysis_started_at)
        if not transcribing and unanalyzed and (last is None or last < _now() - SETTLE_RETRY):
            analyst.analyze_soon(row.id)
            return
    if row.documents_requested and not _rows(db, row.id):
        start_requested(row.id)


def readiness(db: Session, row: ScreenWatchCampaign) -> dict[str, Any]:
    """Можно ли нажать «Далее». stage: recording, incomplete, settling, empty, ready."""
    days = list(row.days or [])
    over = period_over(row)
    if not over and not row.documents_requested:
        if row.until_day and row.status == campaigns.ACTIVE:
            last = datetime.strptime(row.until_day, "%Y-%m-%d").strftime("%d.%m.%Y")
            return {
                "stage": "recording",
                "ready": False,
                "reason": f"Регламент и инструкции — когда закончится последний день наблюдения, {last}",
            }
        if row.until_day:
            return {
                "stage": "incomplete",
                "ready": False,
                "reason": "Наблюдение остановлено раньше срока без регламента. Начните новое наблюдение.",
            }
        if days and len(days) >= row.days_total:
            last = datetime.strptime(max(days), "%Y-%m-%d").strftime("%d.%m.%Y")
            return {
                "stage": "recording",
                "ready": False,
                "reason": f"Регламент и инструкции — когда закончится последний день наблюдения, {last}",
            }
        if row.status == campaigns.ACTIVE:
            return {"stage": "recording", "ready": False, "reason": "Регламент и инструкции — после окончания периода наблюдения"}
        return {
            "stage": "incomplete",
            "ready": False,
            "reason": (
                f"Наблюдение остановлено после {len(days)} из {row.days_total} дн. — регламент и инструкции "
                "формируются только по полному периоду. Начните новое наблюдение."
            ),
        }
    # Посреди наблюдения запись идёт дальше — регламент по кнопке собирается по тому, что уже разобрано.
    transcribing, unanalyzed = _queue(db, row) if over else (0, 0)
    if transcribing:
        return {"stage": "settling", "ready": False, "reason": f"Расшифровываются последние фрагменты записи: {transcribing}"}
    if unanalyzed and analyst.stalled(row) and not _analysis_running(row):
        return {
            "stage": "settling",
            "ready": False,
            "reason": "Разбор бизнес-процессов остановился после нескольких неудач — нажмите «Разобрать сейчас»",
        }
    if unanalyzed or _analysis_running(row):
        return {"stage": "settling", "ready": False, "reason": "ИИ заканчивает разбор бизнес-процессов"}
    if not [item for item in row.processes or [] if isinstance(item, dict)]:
        return {"stage": "empty", "ready": False, "reason": "В записи не нашлось бизнес-процессов — документы составлять не по чему"}
    problem = access_advisor.runner_problem()
    if problem:
        return {"stage": "ready", "ready": False, "reason": f"Агент документов недоступен: {problem}"}
    return {"stage": "ready", "ready": True, "reason": ""}


def _rows(db: Session, campaign_id: str) -> list[ScreenWatchDocument]:
    return list(
        db.scalars(
            select(ScreenWatchDocument)
            .where(ScreenWatchDocument.campaign_id == campaign_id)
            .order_by(ScreenWatchDocument.position.asc())
        ).all()
    )


def _iso(value: datetime | None) -> str:
    return analyst._utc(value).isoformat() if value else ""


def state_out(db: Session, row: ScreenWatchCampaign) -> dict[str, Any]:
    items = _rows(db, row.id)
    statuses = {item.status for item in items}
    if not items:
        status = ""
    elif statuses & {"pending", "running"}:
        status = "running"
    elif "error" in statuses:
        status = "error"
    else:
        status = "done"
    return {
        **readiness(db, row),
        "requested": bool(row.documents_requested),
        "status": status,
        "items": [
            {
                "id": item.id,
                "kind": item.kind,
                "processId": item.process_id,
                "title": item.title,
                "status": item.status,
                "error": item.error if item.status == "error" else "",
                "startedAt": _iso(item.started_at),
                "finishedAt": _iso(item.finished_at),
                "file": item.status == "done" and bool(item.path) and Path(item.path).is_file(),
            }
            for item in items
        ],
    }


def start(db: Session, row: ScreenWatchCampaign) -> None:
    """«Далее»: завести очередь документов. Повторное нажатие перезапускает только неудавшиеся."""
    items = _rows(db, row.id)
    if items:
        failed = [item for item in items if item.status == "error"]
        if failed:
            problem = access_advisor.runner_problem()
            if problem:
                raise campaigns.WatchError(f"Агент документов недоступен: {problem}")
            for item in failed:
                item.status, item.error = "pending", ""
            db.commit()
        kick(row.id)
        return
    info = readiness(db, row)
    if not info["ready"]:
        raise campaigns.WatchError(info["reason"])
    processes = [item for item in row.processes or [] if isinstance(item, dict) and item.get("id")]
    for index, process in enumerate(processes, start=1):
        db.add(
            ScreenWatchDocument(
                id=uuid.uuid4().hex,
                campaign_id=row.id,
                user_id=row.user_id,
                kind=INSTRUCTION,
                process_id=str(process["id"]),
                title=f"Инструкция — {str(process.get('name') or '').strip() or process['id']}"[:500],
                position=index,
            )
        )
    db.add(
        ScreenWatchDocument(
            id=uuid.uuid4().hex,
            campaign_id=row.id,
            user_id=row.user_id,
            kind=REGULATION,
            title="Регламент по всем бизнес-процессам",
            position=len(processes) + 1,
        )
    )
    db.commit()
    kick(row.id)


def discard(db: Session, row: ScreenWatchCampaign, *, strict: bool = True) -> None:
    """Перед новым разбором: прежние инструкции и регламент собраны по старым процессам.

    После разбора они соберутся заново сами. Пока документы пишутся, strict — отказ, иначе их не трогаем.
    Изменения коммитит вызывающий.
    """
    items = _rows(db, row.id)
    if any(item.status in {"pending", "running"} for item in items):
        if strict:
            raise campaigns.WatchError("Инструкции и регламент ещё формируются — разобрать можно после них")
        return
    for item in items:
        if item.path:
            Path(item.path).unlink(missing_ok=True)
        db.delete(item)
    row.documents_requested = True


def start_requested(campaign_id: str) -> bool:
    """«Да, создать регламент» или кнопка разбора: завести очередь документов, как только закончился разбор процессов."""
    db = SessionLocal()
    try:
        row = db.get(ScreenWatchCampaign, campaign_id, with_for_update=True)
        if row is None or not row.documents_requested or _rows(db, row.id) or not readiness(db, row)["ready"]:
            db.rollback()
            return False
        start(db, row)
        return True
    finally:
        db.close()


def start_all_requested() -> None:
    """Из тика: регламент, о котором попросили, пока страница была закрыта."""
    db = SessionLocal()
    try:
        has_documents = (
            select(ScreenWatchDocument.id).where(ScreenWatchDocument.campaign_id == ScreenWatchCampaign.id).exists()
        )
        waiting = db.scalars(
            select(ScreenWatchCampaign.id).where(
                ScreenWatchCampaign.documents_requested.is_(True),
                ScreenWatchCampaign.status == campaigns.FINISHED,
                ~has_documents,
            )
        ).all()
    finally:
        db.close()
    for campaign_id in waiting:
        start_requested(campaign_id)


def kick(campaign_id: str) -> None:
    with _busy_lock:
        if campaign_id in _busy:
            return
    threading.Thread(target=run, args=(campaign_id,), name="screen-watch-documents", daemon=True).start()


def resume() -> None:
    """Из тика: подхватить очередь после перезапуска сервера."""
    global _booted
    db = SessionLocal()
    try:
        running = db.scalars(select(ScreenWatchDocument).where(ScreenWatchDocument.status == "running")).all()
        for item in running:
            started = analyst._utc(item.started_at)
            # После старта процесса «running» в базе — остаток прошлого запуска: здесь он не идёт.
            if not _booted or started is None or started < _now() - RUN_LEASE:
                item.status = "pending"
        db.commit()
        _booted = True
        waiting = db.scalars(
            select(ScreenWatchDocument.campaign_id).where(ScreenWatchDocument.status == "pending").distinct()
        ).all()
    finally:
        db.close()
    if waiting and not access_advisor.runner_problem():
        for campaign_id in waiting:
            kick(campaign_id)


def run(campaign_id: str) -> None:
    with _busy_lock:
        if campaign_id in _busy:
            return
        _busy.add(campaign_id)
    try:
        while _build_next(campaign_id):
            pass
    finally:
        with _busy_lock:
            _busy.discard(campaign_id)


def _claim(campaign_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    db = SessionLocal()
    try:
        item = db.scalars(
            select(ScreenWatchDocument)
            .where(ScreenWatchDocument.campaign_id == campaign_id, ScreenWatchDocument.status == "pending")
            .order_by(ScreenWatchDocument.position.asc())
            .limit(1)
        ).first()
        row = db.get(ScreenWatchCampaign, campaign_id)
        if item is None or row is None:
            return None
        item.status = "running"
        item.error = ""
        item.run_id = str(uuid.uuid4())
        item.started_at = _now()
        item.finished_at = None
        db.commit()
        doc = {
            "id": item.id,
            "kind": item.kind,
            "process_id": item.process_id,
            "title": item.title,
            "position": item.position,
            "run_id": item.run_id,
        }
        campaign = {
            "id": row.id,
            "user_id": row.user_id,
            "fio": row.fio or "",
            "position": row.position or "",
            "days": list(row.days or []),
            "summary": row.summary or "",
            "processes": [part for part in row.processes or [] if isinstance(part, dict)],
            "instructions": [
                {"process_id": other.process_id, "title": other.title, "markdown": other.markdown}
                for other in _rows(db, campaign_id)
                if other.kind == INSTRUCTION and other.status == "done" and other.markdown
            ],
        }
        return doc, campaign
    finally:
        db.close()


def _build_next(campaign_id: str) -> bool:
    claimed = _claim(campaign_id)
    if claimed is None:
        return False
    doc, campaign = claimed
    workspace = WORK_ROOT / doc["run_id"]
    prompt, events = "", []
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        if doc["kind"] == REGULATION:
            prompt, events, markdown = _regulation(workspace, doc, campaign)
        else:
            prompt, events, markdown = _instruction(workspace, doc, campaign)
        path = _save_docx(campaign, doc, markdown)
    except Exception as exc:
        logger.exception("screen watch document %s failed", doc["id"])
        _finish(doc["id"], error=str(exc) or exc.__class__.__name__)
        _history(doc, prompt, events, error=str(exc))
        return True
    _finish(doc["id"], path=path, markdown=markdown)
    _history(doc, prompt, events)
    logger.info("screen watch document %s: %s → %s", doc["id"], doc["title"], path)
    return True


def _finish(doc_id: str, *, path: Path | None = None, markdown: str = "", error: str = "") -> None:
    db = SessionLocal()
    try:
        item = db.get(ScreenWatchDocument, doc_id)
        if item is None:
            return
        item.finished_at = _now()
        if error:
            item.status, item.error = "error", error[:2000]
        else:
            item.status, item.path, item.markdown, item.error = "done", str(path), markdown, ""
        db.commit()
    finally:
        db.close()


def _history(doc: dict[str, Any], prompt: str, events: list[dict[str, Any]], *, error: str = "") -> None:
    access_advisor._remember_history(
        run_id=doc["run_id"],
        prompt=prompt,
        plan="",
        status="error" if error else "finished",
        error=error[:2000],
        sdk_agent_id=access_advisor._agent_id(events) if events else "",
        events=access_advisor._history_events(prompt, [], events) if events else [],
        agent_id=HISTORY_AGENT_ID,
        agent_title=AGENT_TITLE,
    )


def _in_interval(fragment: ScreenWatchFragment, intervals: list[dict[str, Any]]) -> bool:
    at = (fragment.local_time or "")[:5]
    return any(
        part.get("day") == fragment.day and str(part.get("from") or "") <= at <= str(part.get("to") or part.get("from") or "")
        for part in intervals
    )


def _evenly(items: list[Any], limit: int) -> list[Any]:
    if len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(index * step)] for index in range(limit)]


def _process_fragments(campaign_id: str, process: dict[str, Any]) -> list[dict[str, Any]]:
    intervals = [part for part in process.get("intervals") or [] if isinstance(part, dict)]
    db = SessionLocal()
    try:
        rows = db.scalars(
            select(ScreenWatchFragment)
            .where(ScreenWatchFragment.campaign_id == campaign_id, ScreenWatchFragment.status == "done")
            .order_by(ScreenWatchFragment.started_at.asc())
        ).all()
        picked = [row for row in rows if _in_interval(row, intervals)]
        return [analyst._timeline_item(row) for row in _evenly(picked, MAX_FRAGMENTS)]
    finally:
        db.close()


def _employee(campaign: dict[str, Any]) -> str:
    who = campaign["fio"] or "сотрудник"
    return f"{who}, {campaign['position']}" if campaign["position"] else who


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


_STYLE = """Как писать:
- Документ задаёт порядок на каждый следующий раз, а не пересказывает записанные дни. Описывай действие с видом
  документа или задачи («задача вида «Исполнить задачу» по протоколу», «письмо клиента с заявкой»), а не с конкретным
  номером. Одинаковые действия с разными документами одного вида — один шаг («по каждой такой задаче…»).
- Номера и даты документов, тексты комментариев, фамилии коллег из материалов не переписывай. Пример допустим —
  не больше одного на шаг, в скобках: «(например, протокол совещания ПСД)».
- Случайные действия, не нужные для результата (переключился в другое окно, выделил текст, свернул окно), не входят.
- Язык нормативного документа: безлично или от должности («Исполнитель открывает…», «Письмо регистрируется…»).
  Настоящее время. Без «вы», без разговорных оборотов.
- Место действия называй полным путём с точными надписями: программа → база или раздел → пункт → форма → вкладка →
  кнопка или колонка. Названия программ, баз, форм, статусов, кнопок и файлов бери из расшифровок дословно.
- Не пиши, откуда взялась норма: без слов «запись экрана», «видео», «фрагмент», «наблюдение», «на экране»,
  «расшифровка», «не установлено», «требует уточнения».
- Ничего не выдумывай: отчётов, полей, сроков, должностей и развилок, которых нет в материалах. Если частность
  неизвестна — изложи только ту норму, которая есть, и не сообщай о пробеле.
- Личные дела, простой и сама программа «Конструктор» в документ не входят.
- Формат файла — Markdown: заголовки `#`, `##`, `###`, нумерованные и маркированные списки, таблицы `| … |`,
  выделение `**…**`. Без HTML и без блоков кода."""


def _instruction(workspace: Path, doc: dict[str, Any], campaign: dict[str, Any]) -> tuple[str, list, str]:
    process = next((item for item in campaign["processes"] if str(item.get("id")) == doc["process_id"]), None)
    if process is None:
        raise RuntimeError("Бизнес-процесс больше не найден в разборе наблюдения")
    fragments = _process_fragments(campaign["id"], process)
    _write_json(workspace / "process.json", process)
    _write_json(workspace / "fragments.json", fragments)
    name = str(process.get("name") or "").strip()
    prompt = f"""Ты методолог. Человека нет, ничего не спрашивай.
Напиши инструкцию по бизнес-процессу «{name}» лично для сотрудника: {_employee(campaign)}.
Инструкция описывает, как именно этот сотрудник выполняет процесс: в его программах и базах, с его документами,
в его порядке действий. Это нормативный документ, по которому он (или его сменщик) выполняет процесс, а не отчёт.

В рабочем каталоге `{workspace}`:
- process.json — процесс: name, description, apps, steps (типовые шаги), intervals (day, from, to, what — что он делал);
- fragments.json — подробные расшифровки его работы в этом процессе по порядку: day, from, to, apps, summary,
  steps (действия), objects (документы, контрагенты, файлы), process_hint.

Структура:
# Инструкция по выполнению процесса «{name}»
Под заголовком строка: **Исполнитель:** {_employee(campaign)}.
## 1. Общие положения — что устанавливает инструкция, в каких программах и базах ведётся работа, с чего процесс
   начинается (событие, входящий документ) и чем заканчивается (результат).
## 2. Порядок выполнения — нумерованные шаги в том порядке, в каком их выполняет сотрудник, начиная с запуска
   программы и входа в базу, если это есть в материалах. Шаг: при каком условии, где (полный путь), что делает,
   какой результат. Не пропускай переходы между формами и программами.
## 3. Принятие решений — условие → действие → результат (таблицей, если развилок несколько). Раздел — только если
   в материалах есть развилки.
## 4. Результат и контроль — что получается на выходе, куда передаётся, как сотрудник проверяет, что сделано.

{_STYLE}

Сохрани инструкцию в файл instruction.md в рабочем каталоге (UTF-8) один раз целиком, повторно не переписывай.
Работай только с файлами этого каталога:
исходный код системы, другие каталоги и .env не читай. В конце одной фразой: сколько шагов в инструкции."""
    events = _run_agent(doc, workspace, prompt, f"{AGENT_TITLE}: {name}"[:100])
    return prompt, events, _read_markdown(workspace / "instruction.md", "instruction.md")


def _regulation(workspace: Path, doc: dict[str, Any], campaign: dict[str, Any]) -> tuple[str, list, str]:
    processes = [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "description": item.get("description") or "",
            "apps": item.get("apps") or [],
            "steps": item.get("steps") or [],
            "minutes": sum(campaigns._minutes(part) for part in item.get("intervals") or [] if isinstance(part, dict)),
            "days": sorted({part.get("day") for part in item.get("intervals") or [] if isinstance(part, dict) and part.get("day")}),
            "intervals": len(item.get("intervals") or []),
        }
        for item in campaign["processes"]
    ]
    _write_json(workspace / "processes.json", {"summary": campaign["summary"], "processes": processes})
    folder = workspace / "instructions"
    folder.mkdir(exist_ok=True)
    for index, item in enumerate(campaign["instructions"], start=1):
        (folder / f"{index:02d}-{_slug(item['process_id'])}.md").write_text(item["markdown"], encoding="utf-8")
    sections = "\n".join(f"## {index}. {title}" for index, title in enumerate(STO_SECTIONS, start=1))
    prompt = f"""Ты методолог. Человека нет, ничего не спрашивай.
Составь регламент, который описывает все бизнес-процессы сотрудника: {_employee(campaign)}.
Рабочих дней в материалах: {len(campaign['days'])}.

В рабочем каталоге `{workspace}`:
- processes.json — summary (чем он занимается) и processes: name, description, apps, steps, minutes (сколько минут
  ушло за период), days, intervals (сколько раз выполнялся);
- instructions/ — готовые инструкции по процессам (Markdown), если есть. Регламент на них ссылается, но не
  копирует их шаги целиком.

Структура (разделы регламента организации, СТО-34-003, номера и названия не меняй):
# Регламент … (назови по должности и содержанию работы)
{sections}

Что в разделах:
- 1 — что устанавливает регламент, на кого распространяется (должность), какие процессы охватывает.
- 2, 3, 4 — только то, что следует из материалов: документы и системы, термины, сокращения (1С, ERP и т. п.).
  Если ссылок нет — одна строка «Нормативные ссылки не применяются».
- 5 — кто за что отвечает: исполнитель — {campaign['position'] or 'сотрудник'}; другие роли — только если они есть
  в материалах.
- 6 — по подразделу на каждый процесс (### 6.N Название), 5–10 строк: цель и результат в общем виде, с чего
  начинается, основные этапы (кратко, без пошаговых кликов и без перечня конкретных документов), программы, как часто
  и сколько времени занимает по данным minutes и days,
  ссылка «Порядок выполнения — Инструкция по выполнению процесса «…»». В конце раздела — таблица всех процессов:
  | № | Процесс | Результат | Программы | Время за период |.
- 7 — программы, базы, оборудование из apps.
- 8 — дословно: «{_ARCHIVE_BOILERPLATE}»
- 9 — перечень инструкций по процессам (Приложение А, Б, …).

{_STYLE}

Сохрани регламент в файл regulation.md в рабочем каталоге (UTF-8) один раз целиком, повторно не переписывай.
Работай только с файлами этого каталога:
исходный код системы, другие каталоги и .env не читай. В конце одной фразой: сколько процессов в регламенте."""
    events = _run_agent(doc, workspace, prompt, AGENT_TITLE)
    return prompt, events, _read_markdown(workspace / "regulation.md", "regulation.md")


def _run_agent(doc: dict[str, Any], workspace: Path, prompt: str, title: str) -> list[dict[str, Any]]:
    return analyst.run_agent(
        doc["run_id"], workspace, prompt, title, model_params=MODEL_PARAMS, timeout_s=TURN_TIMEOUT_S
    )


def _read_markdown(path: Path, name: str) -> str:
    if not path.is_file():
        raise RuntimeError(f"агент не оставил {name}")
    text = path.read_text(encoding="utf-8", errors="replace").replace("\ufeff", "").strip()
    if not re.search(r"^#\s+\S", text, re.M) or len(text) < 200:
        raise RuntimeError(f"агент оставил пустой или неполный {name}")
    return text


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", value or "").strip("-") or "process"


def safe_name(value: str) -> str:
    safe = re.sub(r"[^A-Za-zА-Яа-яЁё0-9._ «»()-]+", " ", value or "")
    return re.sub(r"\s+", " ", safe).strip(" .")[:120] or "Документ"


def documents_dir(user_id: str, campaign_id: str) -> Path:
    return settings.screen_watch_storage_dir / user_id / campaign_id / "documents"


def _save_docx(campaign: dict[str, Any], doc: dict[str, Any], markdown: str) -> Path:
    first = next((line for line in markdown.splitlines() if line.startswith("# ")), "")
    title = first[2:].strip() or doc["title"]
    dest = documents_dir(campaign["user_id"], campaign["id"]) / f"{doc['position']:02d} {safe_name(title)}.docx"
    return export_instruction_docx(title, markdown, dest)


def document_file(db: Session, row: ScreenWatchCampaign, doc_id: str) -> Path:
    item = db.get(ScreenWatchDocument, doc_id)
    if item is None or item.campaign_id != row.id or item.status != "done" or not Path(item.path).is_file():
        raise KeyError("Документ ещё не готов")
    return Path(item.path)
