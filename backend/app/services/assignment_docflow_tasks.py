"""Задачи 1С:Документооборот по поручениям АСТ00.

Поручение ERP отражено в ДО внутренним документом с тем же GUID. Задачи ДО ссылаются
только на поручение целиком: ни номера, ни ссылки на строку-мероприятие в них нет,
поэтому задачи показываются по поручению, без раскладки по пунктам.

Задача поручения — цепочка одного бизнес-процесса «Исполнение»: задачи исполнителя,
проверки автора, возвраты на доработку и переносы срока. Номер задачи ДО — номер
процесса плюс пять цифр шага, по нему задачи собираются в цепочку. task_id нужен,
чтобы закрыть задачу или вернуть её на доработку (onec.docflow_task_action /
onec.docflow_rework).
"""

from __future__ import annotations

import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

_TASK_DATE_RE = re.compile(r"от (\d{2})\.(\d{2})\.(\d{4}) (\d{1,2}):(\d{2}):(\d{2})")
_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HISTORY_SPLIT = re.compile(r"история выполнения\s*:?", re.IGNORECASE)
_COMMENT_STAMP = re.compile(r"^\d{2}\.\d{2}\.\d{4}\s+\d{1,2}:\d{2}\s*,")
_HANDOFF = re.compile(r"во вложени|перенос срок", re.IGNORECASE)
_REPORT_CHARS = 600
_TEXT_CHARS = 300
_STEP_DIGITS = 5
ACCEPTED = "принято проверяющим"
_MAX_WORKERS = 6


def _fold(value: Any) -> str:
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def task_kind(row: dict[str, Any]) -> str:
    text = _fold(f"{row.get('step') or ''} {row.get('name') or ''}")
    if any(tip in text for tip in ("ознаком", "перенос срока", "согласова", "рассмотреть вопрос")):
        return "other"
    if any(tip in text for tip in ("провер", "контрол", "утверд", "подтверд", "принят")):
        return "check"
    if "исполн" in text or "отправ" in text:
        return "execute"
    return "other"


def _clip(value: Any, size: int = _REPORT_CHARS) -> str:
    text = str(value or "").strip()
    return text[:size].rstrip() + "…" if len(text) > size else text


def task_statement(description: Any) -> str:
    """Постановка задачи. Комментарий исполнения и перенос срока в описание 1С кладёт следом, это не текст задачи."""
    text = _HISTORY_SPLIT.split(str(description or "").strip(), maxsplit=1)[0].strip()
    if not text or _COMMENT_STAMP.match(text):
        return ""
    if len(text) <= 120 and _HANDOFF.search(text):
        return ""
    return _clip(text, _TEXT_CHARS)


def chain_key(row: dict[str, Any]) -> str:
    """Номер процесса ДО: номер задачи без пяти цифр шага. Без номера задача — сама себе цепочка."""
    number = str(row.get("number") or "").strip()
    if len(number) > _STEP_DIGITS and number[-_STEP_DIGITS:].isdigit():
        return number[:-_STEP_DIGITS]
    return f"task:{row.get('id') or id(row)}"


def _task_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "task_id": str(row.get("id") or ""),
        "kind": task_kind(row),
        "step": str(row.get("step") or ""),
        "name": str(row.get("name") or "")[:160],
        "performer": str(row.get("performer") or ""),
        "author": str(row.get("author") or ""),
        "begin": str(row.get("begin") or "")[:19],
        "end": str(row.get("end") or "")[:19],
        "due": str(row.get("due") or "")[:10],
        "executed": bool(row.get("executed")),
        "mark": str(row.get("execution_mark") or ""),
        "text": task_statement(row.get("description")),
        "report": _clip(row.get("comment")),
        "comment": str(row.get("comment") or "").strip(),
        "check_comment": str(row.get("check_comment") or "").strip(),
    }


def _named_task_at(name: str) -> str:
    """Начало задачи, о которой задача переноса срока: последняя дата «от ДД.ММ.ГГГГ Ч:ММ:СС» в имени."""
    found = _TASK_DATE_RE.findall(name)
    if not found:
        return ""
    day, month, year, hour, minute, second = found[-1]
    return f"{year}-{month}-{day}T{int(hour):02d}:{minute}:{second}"


def _unique_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Одна задача из двух выборок ДО (все и открытые): поля дополняют друг друга."""
    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        merged = unique.setdefault(str(row.get("id") or id(row)), {})
        for field, value in row.items():
            if value not in (None, "") and merged.get(field) in (None, ""):
                merged[field] = value
    return sorted(unique.values(), key=lambda r: (str(r.get("begin") or ""), str(r.get("number") or "")))


def task_state(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Где сейчас задача по маршруту ДО. Отметка проверки ExecutedNegative — возврат, не приёмка."""
    executes = [task for task in tasks if task["kind"] == "execute"]
    checks = [task for task in tasks if task["kind"] == "check"]
    last_exec = executes[-1] if executes else None
    last_check = checks[-1] if checks else None
    open_check = next((task for task in reversed(checks) if not task["executed"]), None)
    open_exec = next((task for task in reversed(executes) if not task["executed"]), None)
    checked_last = bool(
        last_check and last_check["executed"] and (not last_exec or last_check["begin"] >= last_exec["begin"])
    )
    if not tasks:
        label = "задачи в Документообороте нет"
    elif open_check:
        label = "исполнитель отчитался, ждёт проверки"
    elif open_exec:
        label = "у исполнителя, не выполнено"
    elif checked_last and last_check["mark"] == "ExecutedNegative":
        label = "возвращено на доработку"
    elif checked_last:
        label = ACCEPTED
    elif last_exec and last_exec["executed"] and last_exec["mark"] == "ExecutedNegative":
        label = "исполнитель отметил: не выполнено"
    elif last_exec and last_exec["executed"]:
        label = "исполнитель отметил выполнение"
    else:
        label = "статус не определён"
    accepted = label == ACCEPTED
    return {
        "label": label,
        "returns": max(0, len(executes) - 1, sum(1 for task in checks if task["mark"] == "ExecutedNegative")),
        "executor_report": next(
            (task["report"] for task in reversed(executes) if task["executed"] and task["report"]), ""
        ),
        "accepted_at": last_check["begin"][:10] if accepted else "",
        "accepted_by": last_check["performer"] if accepted else "",
        "open_check_task_id": open_check["task_id"] if open_check else "",
        "open_check_step": open_check["step"] if open_check else "",
        "open_check_name": open_check["name"] if open_check else "",
        "open_check_performer": open_check["performer"] if open_check else "",
        "open_execute_task_id": open_exec["task_id"] if open_exec else "",
    }


def _history_view(task: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "task_id",
        "kind",
        "step",
        "name",
        "performer",
        "begin",
        "end",
        "due",
        "executed",
        "mark",
        "report",
        "comment",
        "check_comment",
    )
    return {field: task[field] for field in keep}


def build_tasks(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Задачи поручения (цепочки исполнения по порядку отправки) и прочие задачи вне цепочек."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in _unique_rows(rows):
        view = _task_view(row)
        groups.setdefault(chain_key(row), []).append(view)
    chains = {key: tasks for key, tasks in groups.items() if any(task["kind"] == "execute" for task in tasks)}
    by_start = {task["begin"]: key for key, tasks in chains.items() for task in tasks if task["kind"] == "execute"}
    other: list[dict[str, Any]] = []
    for key, tasks in groups.items():
        if key in chains:
            continue
        for task in tasks:
            owner = by_start.get(_named_task_at(task["name"])) if task["kind"] == "other" else None
            if owner:
                chains[owner].append(task)
            else:
                other.append(task)
    result: list[dict[str, Any]] = []
    for key, tasks in chains.items():
        tasks.sort(key=lambda task: task["begin"])
        executes = [task for task in tasks if task["kind"] == "execute"]
        result.append(
            {
                "chain": key,
                "performer": executes[0]["performer"],
                "author": executes[0]["author"],
                "text": next((task["text"] for task in executes if task["text"]), ""),
                "begin": tasks[0]["begin"][:10],
                "due": executes[-1]["due"],
                **task_state(tasks),
                "history": [_history_view(task) for task in tasks],
                "files": [],
            }
        )
    result.sort(key=lambda chain: chain["begin"])
    return result, [_history_view(task) | {"name": task["name"]} for task in other]


def _measure_statement(lines: list[dict[str, Any]], performer: str) -> str:
    """Единственный текст мероприятий исполнителя, если в задаче ДО постановки нет."""
    from app.tools.onec.dok_soap import person_names_match

    texts: list[str] = []
    for line in lines:
        if not isinstance(line, dict) or not person_names_match(performer, str(line.get("executor") or "")):
            continue
        text = str(line.get("text") or "").strip()
        if text and text not in texts:
            texts.append(text)
    if len(texts) != 1:
        return ""
    return _clip(texts[0], _TEXT_CHARS)


def _executors_without_tasks(lines: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> list[str]:
    from app.tools.onec.dok_soap import person_names_match

    missing: list[str] = []
    for line in lines:
        executor = str(line.get("executor") or "").strip()
        if not executor or executor in missing:
            continue
        if not any(person_names_match(executor, task["performer"]) for task in tasks):
            missing.append(executor)
    return missing


_FILE_AFTER_EXECUTE_S = 15 * 60


def _stamp(value: Any) -> datetime | None:
    text = str(value or "")[:19]
    if len(text) < 19:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _late_result(step: dict[str, Any], created: str) -> bool:
    """Файл пришёл вскоре после закрытия «Исполнить»: это результат этой задачи.

    Соседняя задача того же исполнителя в этот момент часто ещё открыта, и по одному
    только открытому окну файл уезжает не на ту постановку.
    """
    end = _stamp(step.get("end"))
    moment = _stamp(created)
    if end is None or moment is None or moment < end:
        return False
    return (moment - end).total_seconds() <= _FILE_AFTER_EXECUTE_S


def _sending_for(task: dict[str, Any], created: str) -> tuple[int, str, dict[str, Any]] | None:
    """Отправка исполнителю для файла: 2 — загружен во время неё, 1 — после неё, 0 — до первой."""
    executes = [step for step in task["history"] if step["kind"] == "execute"]
    started = [step for step in executes if step["begin"] and step["begin"] <= created]
    within = [step for step in started if not step["end"] or created <= step["end"]]
    for rank, steps in ((2, within), (1, started), (0, executes)):
        if steps:
            return rank, steps[-1]["begin"], steps[-1]
    return None


def _step_for_mark(tasks: list[dict[str, Any]], task_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    wanted = task_id.casefold()
    for task in tasks:
        for step in task.get("history") or []:
            if str(step.get("task_id") or "").casefold() == wanted:
                return task, step
    return None


def attach_files(tasks: list[dict[str, Any]], files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Раскладывает файлы вкладки «Файлы» поручения ERP по задачам ДО.

    Если в имени файла есть метка задачи, файл принадлежит ей. Иначе ссылки на
    задачу в 1С нет: загрузивший (Изменил) — исполнитель, дата выбирает отправку.
    Остальные файлы — файлы самого поручения.
    """
    from app.services.task_file_mark import split_task_mark
    from app.tools.onec.dok_soap import person_names_match

    unmatched: list[dict[str, Any]] = []
    for file in files:
        task_id = str(file.get("task_id") or "").strip()
        if not task_id:
            clean, task_id = split_task_mark(str(file.get("name") or ""))
            if task_id:
                file["name"] = clean
                file["task_id"] = task_id
        if task_id:
            marked = _step_for_mark(tasks, task_id)
            if marked:
                task, step = marked
                task["files"].append(file | {"task_id": step["task_id"]})
            else:
                unmatched.append(file)
            continue
        who = str(file.get("uploaded_by") or "").strip()
        created = str(file.get("created") or "")[:19]
        mine = [task for task in tasks if who and person_names_match(who, task["performer"])]
        picks = [(task, _sending_for(task, created)) for task in mine]
        picks = [(task, pick) for task, pick in picks if pick]
        if not picks:
            unmatched.append(file)
            continue
        late = [(task, pick) for task, pick in picks if _late_result(pick[2], created)]
        still_open = [
            (task, pick)
            for task, pick in picks
            if pick[0] == 2 and not str(pick[2].get("end") or "").strip()
        ]
        if late and still_open:
            picks = late
        task, (_, _, step) = max(picks, key=lambda pick: pick[1][:2])
        task["files"].append(file | {"task_id": step["task_id"]})
    return unmatched


def link_tasks(item: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Задачи ДО поручения без привязки к пунктам: в ДО у задачи нет ссылки на строку поручения."""
    lines = item.get("lines") if isinstance(item.get("lines"), list) else []
    tasks, other = build_tasks(rows)
    for task in tasks:
        if not task["text"]:
            task["text"] = _measure_statement(lines, task["performer"])
    files = item.get("files") if isinstance(item.get("files"), list) else []
    item["docflow_assignment_files"] = attach_files(tasks, files)
    open_tasks = sum(1 for task in tasks for step in task["history"] if not step["executed"])
    open_tasks += sum(1 for task in other if not task["executed"])
    accepted = sum(1 for task in tasks if task["label"] == ACCEPTED)
    item["docflow_tasks"] = tasks
    item["docflow_other_tasks"] = other
    item["docflow_summary"] = {
        "total": len(tasks),
        "accepted": accepted,
        "open_tasks": open_tasks,
        "all_accepted": bool(tasks) and accepted == len(tasks) and not open_tasks,
        "executors_without_tasks": _executors_without_tasks(lines, tasks),
    }


def _target_rows(config: Any, ref: str) -> list[dict[str, Any]]:
    """withExecuted=true в этой базе отдаёт только исполненные задачи: открытые читаем отдельно."""
    from app.services.docflow_protocols import _DO_TARGET_TYPE, _DO_TIMEOUT_SEC, _do_request
    from app.tools.onec.dok_soap import open_tasks_for_target

    rows = _do_request(config, ref)
    try:
        rows += open_tasks_for_target(config, ref, _DO_TARGET_TYPE, timeout=_DO_TIMEOUT_SEC)
    except (RuntimeError, ValueError, OSError, ET.ParseError) as exc:
        logger.warning("open docflow tasks for %s failed: %s", ref, str(exc)[:200])
    return rows


def _rows_for(config: Any, refs: list[str]) -> dict[str, list[dict[str, Any]]]:
    with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(refs))) as pool:
        futures = {ref: pool.submit(_target_rows, config, ref) for ref in refs}
        return {ref: future.result() for ref, future in futures.items()}


def _service_login() -> tuple[str, str]:
    """Служебная учётка ДО (DOK_HTTP_*): серверный запуск идёт без пароля пользователя."""
    from app.config import settings

    user = (os.environ.get("DOK_HTTP_USER") or settings.dok_http_user or "").strip()
    password = (os.environ.get("DOK_HTTP_PASSWORD") or settings.dok_http_password or "").strip()
    return (user, password) if user and password else ("", "")


def _session_rows(args: dict[str, Any], refs: list[str]) -> tuple[dict[str, list[dict[str, Any]]], str]:
    from app.tools.onec.docflow_inbox_fetch import _is_soap_http_auth_error, _soap_login_attempts
    from app.tools.onec.dok_soap import load_config

    error = "нет пароля 1С сеанса"
    attempts = list(_soap_login_attempts(args)) if str(args.get("password") or "").strip() else []
    service = _service_login()
    if service[0] and service not in attempts:
        attempts.append(service)
    # Пустой ответ сеанса — не «задач нет»: у исполнителя выборка по предмету часто пустая,
    # а полная цепочка исполнения и проверки читается служебной учёткой.
    last_empty: dict[str, list[dict[str, Any]]] = {}
    for username, password in attempts:
        try:
            found = _rows_for(load_config(username=username, password=password), refs)
        except (RuntimeError, ValueError, OSError, ET.ParseError) as exc:
            error = str(exc)
            if _is_soap_http_auth_error(error):
                continue
            logger.warning("assignment docflow tasks failed: %s", error[:300])
            break
        if any(found.get(ref) for ref in refs):
            return found, ""
        last_empty = found
        logger.info("Задачи поручения не видны под %s", username)
    if last_empty:
        return last_empty, ""
    return {}, error


def attach_docflow_tasks(items: list[dict[str, Any]], args: dict[str, Any]) -> str:
    """Добавляет задачи ДО к мероприятиям. Возвращает пометку, если видны только открытые задачи."""
    refs = [
        str(item.get("ref_key") or "")
        for item in items
        if _GUID_RE.match(str(item.get("ref_key") or ""))
    ]
    refs = list(dict.fromkeys(refs))
    if not refs:
        return ""
    card_of: dict[str, str] = {}
    query = list(refs)
    for item in items:
        ref = str(item.get("ref_key") or "")
        for subject in task_subject_refs(ref, str(item.get("number") or "")):
            if subject.casefold() == ref.casefold():
                continue
            card_of[subject] = ref
            if subject not in query:
                query.append(subject)
    session = {
        "fio": str(args.get("docflow_login") or "").strip(),
        "password": str(args.get("docflow_password") or ""),
    }
    by_ref, error = _session_rows(session, query)
    note = ""
    if error or not any(by_ref.get(ref) for ref in query):
        from app.services.docflow_protocols import _dump_open_rows

        dumped = _dump_open_rows(query)
        for item in items:
            number = str(item.get("number") or "").strip()
            ref = str(item.get("ref_key") or "")
            if not number or not ref:
                continue
            for row in _dump_rows_for_number(number, query):
                dumped.setdefault(ref, [])
                if row not in dumped[ref]:
                    dumped[ref].append(row)
        if error:
            by_ref = dumped
            note = (
                f"Документооборот под пользователем недоступен ({error[:160]}): "
                "показаны только открытые задачи из последней выгрузки, выполненных задач здесь нет. "
                "Учётка уже выбрана сервером. Не читай .env и не подбирай другой логин. "
                "Повтори этот же вызов один раз; если ошибка та же — остановись и напиши её человеку."
            )
        elif any(dumped.get(ref) for ref in query) or any(dumped.values()):
            by_ref = dumped
    for item in items:
        ref = str(item.get("ref_key") or "")
        rows = list(by_ref.get(ref) or [])
        for subject, owner in card_of.items():
            if owner == ref:
                rows.extend(by_ref.get(subject) or [])
        link_tasks(item, rows)
    return note


def open_execution_id(tasks: list[dict[str, Any]], fio: str) -> str:
    """UID незакрытой задачи «Исполнить» этого человека. Пусто, если такой нет."""
    from app.tools.onec.dok_soap import person_names_match

    name = str(fio or "").strip()
    if not name:
        return ""
    for task in tasks:
        open_id = str(task.get("open_execute_task_id") or "")
        if not open_id:
            continue
        for step in task.get("history") or []:
            if (
                str(step.get("task_id") or "") == open_id
                and step.get("kind") == "execute"
                and person_names_match(name, str(step.get("performer") or ""))
            ):
                return open_id
    return ""


def performer_has_open_execution(tasks: list[dict[str, Any]], fio: str) -> bool:
    """Есть незакрытая задача «Исполнить» именно у этого человека."""
    return bool(open_execution_id(tasks, fio))


# Пока задачи нет, чат не должен дёргать Документооборот на каждом обновлении списка.
_execution_ready: dict[tuple[str, str], tuple[float, str]] = {}
_READY_FOR = 600.0
_ABSENT_FOR = 90.0


def remember_execution_task(ref_key: str, fio: str, task_id: str) -> None:
    """Запомнить свежий ответ опроса, чтобы список чата не жил старым кэшем."""
    ref = str(ref_key or "").strip()
    name = str(fio or "").strip()
    if not _GUID_RE.match(ref) or not name:
        return
    _execution_ready[(ref.casefold(), _fold(name))] = (time.monotonic(), str(task_id or ""))


def forget_execution_tasks(ref_key: str) -> None:
    """Сбросить кэш по поручению: после отправки задач чат перечитывает Документооборот."""
    ref = str(ref_key or "").strip().casefold()
    if not _GUID_RE.match(ref):
        return
    for key in [item for item in _execution_ready if item[0] == ref]:
        _execution_ready.pop(key, None)


_document_by_number: dict[str, tuple[float, str]] = {}
_DOCUMENT_FOR = 600.0


def document_ref_for_number(number: str) -> str:
    """Карточка ДО, на которой реально запущены задачи. У поручения ERP свой GUID."""
    text = str(number or "").strip()
    if not text:
        return ""
    key = text.casefold()
    now = time.monotonic()
    cached = _document_by_number.get(key)
    if cached and now - cached[0] < _DOCUMENT_FOR:
        return cached[1]
    found_id = ""
    try:
        from app.tools.onec.dok_create import find_internal_document
        from app.tools.onec.dok_soap import load_config

        user, password = _service_login()
        if user and password:
            found = find_internal_document(
                load_config(username=user, password=password, require_user=True),
                text,
                timeout=40,
            )
            found_id = str((found or {}).get("id") or "").strip()
    except Exception:  # noqa: BLE001
        logger.info("Карточка ДО для поручения %s не найдена", text)
        found_id = ""
    if not _GUID_RE.match(found_id):
        found_id = _document_ref_from_dump(text)
    if _GUID_RE.match(found_id):
        _document_by_number[key] = (now, found_id)
        return found_id
    return ""


def _document_ref_from_dump(number: str) -> str:
    """Предмет задач из выгрузки, в названии которых есть номер поручения."""
    label = str(number or "").strip().casefold()
    if not label:
        return ""
    counts: dict[str, int] = {}
    for row in _dump_rows_for_number(label, []):
        target = str(row.get("target_id") or "").strip()
        if _GUID_RE.match(target):
            counts[target] = counts.get(target, 0) + 1
    if not counts:
        return ""
    return max(counts, key=counts.get)


_number_ok: dict[tuple[str, str], tuple[float, bool]] = {}
_NUMBER_FOR = 60.0


def assignment_has_number(ref_key: str, number: str) -> bool:
    """Поручение ERP ещё есть и носит этот номер. Удалённый документ чужие задачи не подхватывает."""
    ref = str(ref_key or "").strip()
    label = str(number or "").strip()
    if not _GUID_RE.match(ref) or not label:
        return False
    key = (ref.casefold(), label.casefold())
    now = time.monotonic()
    cached = _number_ok.get(key)
    if cached and now - cached[0] < _NUMBER_FOR:
        return cached[1]
    ok = True
    try:
        from app.services.onec_tools import OnecToolError, _odata_get

        result = _odata_get(
            {"path": f"Document_ТД_Поручения(guid'{ref}')?$format=json&$select=Number,DeletionMark"}
        )
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        ok = data.get("DeletionMark") is not True and str(data.get("Number") or "").strip() == label
    except OnecToolError as exc:
        ok = "404" not in str(exc)
    except Exception:  # noqa: BLE001
        logger.info("Номер поручения %s не проверен", ref)
        ok = True
    _number_ok[key] = (now, ok)
    return ok


def task_subject_refs(ref_key: str, number: str = "") -> list[str]:
    """Где искать задачи: само поручение ERP и отдельная карточка ДО с тем же номером."""
    refs: list[str] = []
    ref = str(ref_key or "").strip()
    if _GUID_RE.match(ref):
        refs.append(ref)
    label = str(number or "").strip()
    if label and assignment_has_number(ref, label):
        document = document_ref_for_number(label)
        if _GUID_RE.match(document) and document.casefold() not in {item.casefold() for item in refs}:
            refs.append(document)
    return refs


def _dump_rows_for_number(number: str, subjects: list[str]) -> list[dict[str, Any]]:
    """Задачи из выгрузки: по предмету и по номеру поручения в названии.

    Процесс «Исполнение» часто висит на отдельной карточке ДО, а не на GUID поручения ERP.
    """
    from app.services.docflow_protocols import all_open_dump_rows

    label = str(number or "").strip().casefold()
    wanted = {item.casefold() for item in subjects if item}
    found: list[dict[str, Any]] = []
    for row in all_open_dump_rows():
        target = str(row.get("target_id") or "").casefold()
        blob = " ".join(
            str(row.get(key) or "") for key in ("name", "description", "target", "number")
        ).casefold()
        if target in wanted or (label and label in blob):
            found.append(row)
    return found


def _execution_rows(ref_key: str, number: str) -> tuple[list[dict[str, Any]], str]:
    subjects = task_subject_refs(ref_key, number)
    by_ref, error = _session_rows({}, subjects)
    if error:
        logger.info("Задача исполнения %s не проверена: %s", ref_key, error[:200])
        return _dump_rows_for_number(number, subjects), error
    rows: list[dict[str, Any]] = []
    for subject in subjects:
        rows.extend(by_ref.get(subject) or [])
    return rows, ""


def _match_blob(chain: dict[str, Any]) -> str:
    parts = [str(chain.get("text") or "")]
    for step in chain.get("history") or []:
        if isinstance(step, dict):
            parts.append(str(step.get("name") or ""))
            parts.append(str(step.get("text") or ""))
    return " ".join(part for part in parts if part)


def open_execution_matches(ref_key: str, fio: str, *, number: str = "") -> list[dict[str, str]]:
    """Открытые задачи «Исполнить» этого человека: id и текст, по которому строка чата узнаёт свою."""
    ref = str(ref_key or "").strip()
    name = str(fio or "").strip()
    if not _GUID_RE.match(ref) or not name:
        return []
    try:
        rows, _error = _execution_rows(ref, str(number or "").strip())
        tasks, _other = build_tasks(rows)
    except Exception:  # noqa: BLE001
        logger.exception("Задача исполнения %s не проверена", ref)
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for chain in tasks:
        task_id = open_execution_id([chain], name)
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        found.append({"id": task_id, "text": _match_blob(chain)})
    return found


def open_execution_task_id(ref_key: str, fio: str, *, number: str = "") -> str:
    """UID задачи «Исполнить», которая уже стоит на этом человеке."""
    ref = str(ref_key or "").strip()
    name = str(fio or "").strip()
    if not _GUID_RE.match(ref) or not name:
        return ""
    label = str(number or "").strip()
    key = (ref.casefold(), _fold(name), label.casefold())
    now = time.monotonic()
    cached = _execution_ready.get(key)
    if cached and now - cached[0] < (_READY_FOR if cached[1] else _ABSENT_FOR):
        return cached[1]
    task_id = ""
    error = ""
    try:
        rows, error = _execution_rows(ref, label)
        tasks, _other = build_tasks(rows)
        task_id = open_execution_id(tasks, name)
    except Exception:  # noqa: BLE001
        logger.exception("Задача исполнения %s не проверена", ref)
        error = "не проверена"
        task_id = ""
    if error and not task_id:
        return ""
    _execution_ready[key] = (now, task_id)
    return task_id


def executor_has_open_execution(ref_key: str, fio: str, *, number: str = "") -> bool:
    """Задача на исполнение по поручению уже стоит на этом человеке."""
    return bool(open_execution_task_id(ref_key, fio, number=number))
