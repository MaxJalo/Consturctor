"""Что проверять и кто исполнил: берётся из исполненной задачи той же цепочки.

Открытая задача «Проверить» сама не хранит ни постановку, ни комментарий
исполнителя. Они лежат на предшествующей задаче «Исполнить» того же процесса.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from app.services.assignment_docflow_tasks import task_kind, task_statement

logger = logging.getLogger(__name__)

_TASK_NO = re.compile(r"задач[ауи]\s*№\s*(\d+)", re.IGNORECASE)
_CACHE_DIR = Path(__file__).resolve().parents[3] / "storage" / "docflow_check_cache"
_CACHE_TTL_SEC = 1800
_WORKERS = 6
_SOAP_TIMEOUT = 25.0

SiblingLoader = Callable[[str, str], list[dict[str, Any]]]


def _task_no(row: dict[str, Any]) -> str:
    return next(
        (
            match.group(1)
            for match in _TASK_NO.finditer(f"{row.get('name') or ''} {row.get('task_name') or ''}")
        ),
        "",
    )


def _chain(row: dict[str, Any]) -> str:
    number = str(row.get("number") or "").strip()
    if len(number) > 5 and number[-5:].isdigit():
        return number[:-5]
    return ""


def _check_view(task: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": task.get("task_name") or task.get("name") or "",
        "step": task.get("step") or "",
        "number": task.get("number") or "",
        "description": task.get("description") or "",
    }


def execution_for_check(check: dict[str, Any], siblings: list[dict[str, Any]]) -> dict[str, str]:
    """Исполнитель, его комментарий и постановка задачи, которую нужно проверить."""
    view = _check_view(check)
    executes = [
        row
        for row in siblings
        if isinstance(row, dict) and row.get("executed") and task_kind(row) == "execute"
    ]
    number = _task_no(view)
    if number:
        numbered = [row for row in executes if _task_no(row) == number]
        if numbered:
            executes = numbered
    chain = _chain(view)
    if chain:
        same = [row for row in executes if _chain(row) == chain]
        if same:
            executes = same
    subject = task_statement(view.get("description"))
    if not executes:
        return {"executor": "", "comment": "", "subject": subject}
    executes.sort(key=lambda row: str(row.get("end") or row.get("begin") or ""))
    # Последний непустой ответ. Более ранний «Выполнено» не затирает свежий текст,
    # а пустой повторный заход не прячет уже написанный.
    comment = ""
    executor = ""
    for row in reversed(executes):
        text = str(row.get("comment") or "").strip()
        if not text:
            continue
        comment = text
        executor = str(row.get("performer") or "").strip()
        break
    if not executor:
        executor = str(executes[-1].get("performer") or "").strip()
    statement = task_statement(executes[-1].get("description")) or subject
    return {"executor": executor, "comment": comment, "subject": statement}


def _cache_path(target_id: str) -> Path:
    digest = hashlib.sha1(target_id.encode("utf-8")).hexdigest()
    return _CACHE_DIR / f"{digest}.json"


def _read_cache(target_id: str) -> list[dict[str, Any]] | None:
    path = _cache_path(target_id)
    if not path.is_file():
        return None
    if time.time() - path.stat().st_mtime > _CACHE_TTL_SEC:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    return [row for row in rows if isinstance(row, dict)]


def _write_cache(target_id: str, rows: list[dict[str, Any]]) -> None:
    path = _cache_path(target_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.debug("check context cache write failed: %s", exc)


def _soap_loader(auth_args: dict[str, Any] | None) -> SiblingLoader | None:
    from app.tools.onec.docflow_inbox_fetch import _soap_login_attempts
    from app.tools.onec.dok_soap import load_config, tasks_for_target

    attempts = _soap_login_attempts(auth_args)
    if not attempts:
        return None
    username, password = attempts[0]
    try:
        config = load_config(username=username, password=password)
    except (RuntimeError, ValueError, OSError) as exc:
        logger.warning("check context: нет доступа к документообороту: %s", exc)
        return None

    def load(target_id: str, target_type: str) -> list[dict[str, Any]]:
        cached = _read_cache(target_id)
        if cached is not None:
            return cached
        try:
            rows = tasks_for_target(config, target_id, target_type, timeout=_SOAP_TIMEOUT)
        except (RuntimeError, ValueError, OSError) as exc:
            logger.warning("check context %s: %s", target_id, exc)
            return []
        _write_cache(target_id, rows)
        return rows

    return load


def _is_open_check(task: dict[str, Any]) -> bool:
    if task.get("done"):
        return False
    if not str(task.get("target_id") or "").strip():
        return False
    from app.tools.onec.docflow_task_kinds import docflow_task_kind

    kind = str(task.get("kind") or "").strip() or docflow_task_kind(
        str(task.get("step") or ""),
        str(task.get("task_name") or ""),
    )
    return kind == "check"


def enrich_check_tasks(
    tasks: list[dict[str, Any]],
    *,
    auth_args: dict[str, Any] | None = None,
    load_siblings: SiblingLoader | None = None,
) -> list[dict[str, Any]]:
    """Для открытых задач проверки подставляет постановку, исполнителя и его комментарий."""
    pending = [
        task
        for task in tasks
        if isinstance(task, dict) and _is_open_check(task) and not task.get("check_context")
    ]
    if not pending:
        return tasks
    loader = load_siblings or _soap_loader(auth_args)
    if loader is None:
        return tasks
    keys = list(
        {
            (str(task.get("target_id") or "").strip(), str(task.get("target_type") or "").strip())
            for task in pending
        }
    )
    started = time.time()
    siblings: dict[tuple[str, str], list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        loaded = pool.map(lambda key: (key, loader(key[0], key[1])), keys)
        for key, rows in loaded:
            siblings[key] = rows if isinstance(rows, list) else []
    for task in pending:
        key = (str(task.get("target_id") or "").strip(), str(task.get("target_type") or "").strip())
        found = execution_for_check(task, siblings.get(key) or [])
        # Ответ исполнителя не пишем в название: в списке его не должно быть, только в карточке.
        if found["executor"]:
            task["executor_name"] = found["executor"]
        if found["comment"]:
            task["executor_comment"] = found["comment"]
        # Постановка проверяемой задачи: в списке она идёт после документа и номера.
        subject = str(found.get("subject") or "").strip()
        if subject:
            task["statement"] = subject
        task["check_context"] = "ready"
    logger.info(
        "check context: %s задач, %s документов, %.1f с",
        len(pending),
        len(keys),
        time.time() - started,
    )
    return tasks
