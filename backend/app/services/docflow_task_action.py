"""Действие по задаче 1С:Документооборот.

Сначала HTTP TaskAction. Если метод закрыл задачу или вернул отказ текстом,
этот ответ и есть результат. Пустая таблица и неопубликованный метод задачу
не меняют — тогда ту же кнопку закрывает отметка SOAP (DMUpdateRequest),
как до перевода кнопок на TaskAction. Чтение карточки и ссылка web_url остаются SOAP.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from app.services.docflow_tasks import DocflowError, docflow_soap_ready
from app.tools.onec.docflow_task_kinds import (
    ACTIONS,
    action_button,
    docflow_task_kind,
    resolve_action,
    web_client_task_url,
)
from app.tools.onec.dok_http import TaskActionNotPublished, post_task_action
from app.tools.onec.dok_soap import (
    drop_task_from_inbox_cache,
    is_object_locked_error,
    load_config,
    mark_task_executed,
    open_tasks_for_target,
    retrieve_tasks,
)

logger = logging.getLogger(__name__)

_ACTION_NAMES = ", ".join(["retrieve", "web_url", "close", "close_without_report", "shift_due", *ACTIONS])


def _session_credentials(args: dict[str, Any]) -> tuple[str, str]:
    user = str(args.get("fio") or args.get("erp_login") or args.get("username") or "").strip()
    password = str(args.get("password") or args.get("erp_password") or "").strip()
    return user, password


def _task_web_url(task_id: str) -> str:
    from app.config import settings

    return web_client_task_url(
        settings.dok_http_server,
        int(settings.dok_http_port or 81),
        settings.dok_http_base_path or "/doc",
        task_id,
    )


def _return_for_rework(
    args: dict[str, Any],
    *,
    user: str,
    password: str,
    comment: str,
    kind: str,
    author_user_id: str = "",
) -> dict[str, Any]:
    """Вернуть проверку в том же процессе с новым сроком и комментарием в истории."""
    from app.tools.onec.dok_create import parse_due
    from app.tools.onec.dok_rework import ReworkError, return_task_for_rework

    task_id = str(args.get("task_id") or args.get("uid") or args.get("ref_key") or args.get("id") or "").strip()
    due_raw = str(args.get("due") or args.get("new_due") or args.get("due_date") or "").strip()
    if not due_raw:
        raise DocflowError("Для возврата на доработку нужен новый срок")
    try:
        due = parse_due(due_raw)
    except ValueError as exc:
        raise DocflowError(str(exc)) from exc
    if due is None:
        raise DocflowError("Для возврата на доработку нужен новый срок")
    config = load_config(username=user, password=password, require_user=True)
    try:
        result = return_task_for_rework(
            config,
            task_id,
            due=due,
            comment=comment,
            timeout=float(config.timeout),
        )
    except ReworkError as exc:
        raise DocflowError(str(exc)) from exc
    except RuntimeError as exc:
        raise DocflowError(str(exc)) from exc
    drop_task_from_inbox_cache(task_id)
    payload = {
        "ok": True,
        "closed": True,
        "needs_form": False,
        "summary": str(result.get("summary") or ""),
        "action": "return",
        "kind": kind,
        "task_id": task_id,
        "new_task_id": result.get("new_task_id") or "",
        "business_process_id": result.get("business_process_id") or "",
        "due": result.get("due") or "",
        "web_url": "",
    }
    try:
        from app.modules.chat.task_status import announce_chat_return

        announce_chat_return(
            author_user_id=author_user_id,
            comment=comment,
            check_task_id=str(result.get("task_id") or task_id),
            statement=str(result.get("statement") or ""),
            performer_fio=str(result.get("performer") or ""),
            new_task_id=str(result.get("new_task_id") or ""),
            due=str(payload["due"]),
        )
    except Exception:
        logger.exception("Возврат %s в чат не записан", task_id)
    return payload


_TASK_NO_RE = re.compile(r"№\s*(\d+)")
_CHECK_WAIT_ATTEMPTS = 6
_CHECK_WAIT_SEC = 1.5


def _mark_executed(config: Any, task_id: str, *, comment: str) -> None:
    try:
        row = mark_task_executed(config, task_id, timeout=float(config.timeout), comment=comment)
    except RuntimeError as exc:
        raise DocflowError(str(exc)) from exc
    if not row.get("executed"):
        raise DocflowError("Документооборот не отметил задачу выполненной.")
    drop_task_from_inbox_cache(task_id)


def _open_checks(config: Any, execute: dict[str, Any]) -> list[dict[str, Any]]:
    rows = open_tasks_for_target(
        config,
        str(execute.get("target_id") or ""),
        str(execute.get("target_type") or ""),
        timeout=float(config.timeout),
    )
    return [
        row
        for row in rows
        if docflow_task_kind(str(row.get("step") or ""), str(row.get("name") or "")) == "check"
    ]


def _next_check_task(config: Any, execute: dict[str, Any], before: set[str]) -> dict[str, Any] | None:
    """«Проверка исполнения», которую ДО выпускает автору после закрытия задачи исполнителя.

    Сначала — проверка, появившаяся после закрытия; иначе — с тем же «№N».
    """
    number = _TASK_NO_RE.search(str(execute.get("name") or ""))
    for attempt in range(_CHECK_WAIT_ATTEMPTS):
        checks = _open_checks(config, execute)
        fresh = [row for row in checks if str(row.get("id") or "") not in before]
        if len(fresh) == 1:
            return fresh[0]
        if number:
            checks = [row for row in checks if (m := _TASK_NO_RE.search(str(row.get("name") or ""))) and m.group(1) == number.group(1)]
        if len(checks) == 1:
            return checks[0]
        if attempt + 1 < _CHECK_WAIT_ATTEMPTS:
            time.sleep(_CHECK_WAIT_SEC)
    return None


def _close_without_report(args: dict[str, Any], *, user: str, password: str) -> dict[str, Any]:
    """Автор закрывает мероприятие без отчёта: задача исполнителя, затем приём проверки.

    Оба шага — SOAP-отметка исполнения (как при возврате на доработку): в базе ДО
    нет HTTP TaskAction. Мероприятие становится «принято проверяющим» — так же,
    как после обычного отчёта и приёма исполнения.
    """
    task_id = str(args.get("task_id") or args.get("ref_key") or args.get("id") or "").strip()
    if not task_id:
        raise DocflowError("Нужен UID задачи исполнителя")
    reason = " ".join(str(args.get("comment") or "").split())
    comment = "Закрыто автором без отчёта исполнителя" + (f": {reason}" if reason else ".")
    config = load_config(username=user, password=password, require_user=True)
    rows = retrieve_tasks(config, [task_id], timeout=float(config.timeout))
    if not rows:
        raise DocflowError("Задача исполнителя не найдена в Документообороте")
    execute = rows[0]
    kind = docflow_task_kind(str(execute.get("step") or ""), str(execute.get("name") or ""))
    if kind != "execute":
        raise DocflowError("«Закрыть без отчёта» закрывает задачу исполнителя «Исполнить», а не проверку")
    before: set[str] = set()
    if not execute.get("executed"):
        before = {str(row.get("id") or "") for row in _open_checks(config, execute)}
        _mark_executed(config, task_id, comment=comment)
    check = _next_check_task(config, execute, before)
    if check is None:
        return {
            "ok": True,
            "closed": True,
            "line_closed": False,
            "task_id": task_id,
            "summary": "Задача исполнителя закрыта. «Проверка исполнения» ещё не пришла — примите её, когда появится.",
        }
    check_id = str(check.get("id") or "")
    _mark_executed(config, check_id, comment=comment)
    logger.info("Мероприятие закрыто автором без отчёта: исполнение %s, проверка %s", task_id, check_id)
    return {
        "ok": True,
        "closed": True,
        "line_closed": True,
        "task_id": task_id,
        "check_task_id": check_id,
        "summary": "Мероприятие закрыто: задача исполнителя выполнена автором, исполнение принято.",
    }


def _task_action_answered(outcome: dict[str, Any]) -> bool:
    """TaskAction реально закрыл задачу или вернул текст отказа, а не пустую таблицу."""
    if outcome.get("closed") or outcome.get("needs_form"):
        return True
    summary = str(outcome.get("summary") or "").strip()
    return bool(summary) and not summary.startswith('{"#')


def _close_by_mark(
    task_id: str,
    *,
    user: str,
    password: str,
    comment: str,
    mark: str,
    summary: str,
    resolved: str,
    kind: str,
    button: int,
) -> dict[str, Any]:
    """Отметка исполнения SOAP: executed и executionMark. Так кнопки закрывали задачу раньше."""
    config = load_config(username=user, password=password, require_user=True)
    try:
        row = mark_task_executed(
            config,
            task_id,
            timeout=float(config.timeout),
            comment=comment,
            mark=mark,
        )
    except RuntimeError as exc:
        text = str(exc)
        if is_object_locked_error(text):
            raise DocflowError(
                "Задача сейчас заблокирована в 1С. Подождите минуту и нажмите кнопку снова."
            ) from exc
        raise DocflowError(f"Документооборот не принял действие «{summary}». {text}") from exc
    if not row.get("executed"):
        raise DocflowError("Документооборот не отметил задачу выполненной.")
    drop_task_from_inbox_cache(task_id)
    return {
        "ok": True,
        "closed": True,
        "needs_form": False,
        "summary": summary,
        "action": resolved,
        "kind": kind,
        "button": button,
        "task_id": task_id,
        "execution_mark": mark,
        "web_url": "",
    }


def _complete_docflow_task(
    args: dict[str, Any], *, actor_fio: str, action: str, author_user_id: str = ""
) -> dict[str, Any]:
    task_id = str(args.get("task_id") or args.get("uid") or args.get("ref_key") or args.get("id") or "").strip()
    if not task_id:
        raise DocflowError("Для действия нужен UID задачи")
    user, password = _session_credentials(args)
    if not password:
        user = user or actor_fio.strip()
    if not user or not password:
        raise DocflowError("Нужны учётные данные сеанса 1С (ФИО и пароль)")

    step = str(args.get("step") or "")
    title = str(args.get("title") or args.get("name") or "")
    kind = docflow_task_kind(step, title)
    resolved = resolve_action(action, kind)
    if not resolved:
        raise DocflowError(f"Для задачи «{step or title or 'без шага'}» это действие недоступно.")
    spec = ACTIONS[resolved]
    comment = " ".join(str(args.get("comment") or "").split())
    if spec.needs_comment and not comment:
        raise DocflowError("Для этого действия 1С требует комментарий.")
    if resolved == "return":
        return _return_for_rework(
            args, user=user, password=password, comment=comment, kind=kind, author_user_id=author_user_id
        )
    if resolved == "transfer":
        from app.tools.onec.dok_create import parse_due

        try:
            due = parse_due(str(args.get("due") or args.get("new_due") or "").strip())
        except ValueError as exc:
            raise DocflowError(str(exc)) from exc
        if due is None:
            raise DocflowError("Укажите новый срок")
        _save_requested_postpone_due(user, password, task_id, due)
    button = action_button(kind, resolved)
    actual = str(args.get("actual_performer") or args.get("factual_performer") or "").strip()

    outcome: dict[str, Any] | None = None
    try:
        outcome = post_task_action(
            task_id,
            button,
            comment=comment,
            actual_performer=actual,
            auth=(user, password),
        )
    except TaskActionNotPublished:
        logger.info("TaskAction не опубликован, задача %s закрывается отметкой SOAP", task_id)
    except RuntimeError as exc:
        raise DocflowError(str(exc)) from exc

    if outcome is not None and _task_action_answered(outcome):
        summary = str(outcome.get("summary") or "").strip()
        closed = bool(outcome.get("closed"))
        if not summary:
            summary = spec.summary if closed else "Документооборот не закрыл задачу."
        if closed:
            drop_task_from_inbox_cache(task_id)
        return {
            "ok": bool(outcome.get("ok")),
            "closed": closed,
            "needs_form": bool(outcome.get("needs_form")),
            "summary": summary,
            "action": resolved,
            "kind": kind,
            "button": button,
            "task_id": task_id,
            "web_url": _task_web_url(task_id) if outcome.get("needs_form") else "",
        }

    logger.info(
        "TaskAction не закрыл задачу %s, ставлю отметку SOAP %s",
        task_id,
        spec.mark,
    )
    return _close_by_mark(
        task_id,
        user=user,
        password=password,
        comment=comment,
        mark=spec.mark,
        summary=spec.summary,
        resolved=resolved,
        kind=kind,
        button=button,
    )


def handle_docflow_task_action(
    args: dict[str, Any],
    *,
    actor_fio: str = "",
    actor_user_id: str = "",
) -> dict[str, Any]:
    action = str(args.get("action") or "").strip().lower()
    task_id = str(args.get("task_id") or args.get("ref_key") or args.get("id") or "").strip()
    if not action:
        raise DocflowError(f"Укажите action ({_ACTION_NAMES})")
    if action == "close_without_report":
        user, password = _session_credentials(args)
        if not user or not password:
            raise DocflowError("Нужны учётные данные сеанса 1С (ФИО и пароль)")
        return _close_without_report(args, user=user, password=password)
    if action == "shift_due":
        user, password = _session_credentials(args)
        if not user or not password:
            raise DocflowError("Нужны учётные данные сеанса 1С (ФИО и пароль)")
        return _shift_assignment_due(args, user=user, password=password)
    if action == "postpone_card":
        user, password = _session_credentials(args)
        if not password:
            user = user or actor_fio.strip()
        if not user or not password:
            raise DocflowError("Нужны учётные данные сеанса 1С (ФИО и пароль)")
        return _postpone_card(task_id, user=user, password=password)
    if action not in {"retrieve", "web_url"}:
        if action not in ACTIONS and action not in {"close", "reject"}:
            raise DocflowError(f"Неизвестное действие: {action}. Доступно: {_ACTION_NAMES}")
        return _complete_docflow_task(
            args, actor_fio=actor_fio, action=action, author_user_id=actor_user_id
        )
    if not docflow_soap_ready():
        raise DocflowError("SOAP документооборота не настроен (DOK_HTTP_*)")
    user, password = _session_credentials(args)
    if not password:
        user = user or actor_fio.strip()
    if not user:
        raise DocflowError("Нужны учётные данные сеанса 1С (ФИО и пароль)")
    config = load_config(username=user, password=password, require_user=True)
    if not task_id:
        raise DocflowError(f"Для {action} нужен task_id")
    web_url = web_client_task_url(config.server, config.port, config.base_path, task_id)
    if action == "web_url":
        if not web_url:
            raise DocflowError("Не удалось собрать ссылку на карточку задачи")
        return {"summary": "Ссылка на карточку задачи", "action": action, "task_id": task_id, "web_url": web_url}
    rows = retrieve_tasks(config, [task_id], timeout=float(config.timeout))
    return {
        "summary": "Карточка задачи документооборота",
        "action": action,
        "task_id": task_id,
        "tasks": rows,
        "count": len(rows),
        "web_url": web_url,
    }


def handle_docflow_rework(
    args: dict[str, Any],
    *,
    actor_fio: str = "",
    actor_user_id: str = "",
) -> dict[str, Any]:
    """Инструмент onec.docflow_rework: возврат проверки в том же процессе."""
    user, password = _session_credentials(args)
    if not password:
        user = user or actor_fio.strip()
    if not user or not password:
        raise DocflowError("Нужны учётные данные сеанса 1С (ФИО и пароль)")
    comment = " ".join(str(args.get("comment") or "").split())
    if not comment:
        raise DocflowError("Для возврата на доработку нужен комментарий.")
    step = str(args.get("step") or "")
    title = str(args.get("title") or args.get("name") or "")
    kind = docflow_task_kind(step, title) if step or title else "check"
    return _return_for_rework(
        args, user=user, password=password, comment=comment, kind=kind, author_user_id=actor_user_id
    )


_OLD_DUE_RE = re.compile(
    r"старый срок:\s*(\d{2}\.\d{2}\.\d{4}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?)",
    re.IGNORECASE,
)
_REASON_RE = re.compile(r"по причине\s+(.+)", re.IGNORECASE)


def _due_text(raw: str) -> str:
    text = " ".join(str(raw or "").split())
    if not text or text.startswith("0001-01-01"):
        return ""
    return text


def _child_names(node: Any) -> list[str]:
    return [str(child.tag).split("}")[-1] for child in list(node)]


def _postpone_dates(process: Any, description: str) -> tuple[str, str, str]:
    """Старый срок, запрошенный новый срок и причина.

    Согласование переноса в этой базе — процесс «Решение вопросов».
    Запрошенная дата лежит в newDueDate, а не в TD_NewDateExecution.
    """
    from app.tools.onec.dok_soap import xml_text

    requested = _due_text(xml_text(process, "m:newDueDate"))
    new_due = requested or _due_text(xml_text(process, "m:TD_NewDateExecution"))
    old_due = _due_text(xml_text(process, "m:TD_OldDateExecution"))
    if not old_due and requested:
        old_due = _due_text(xml_text(process, "m:dueDate"))
    reason = " ".join(xml_text(process, "m:TD_ReasonForPostponement").split())
    if not old_due:
        found = _OLD_DUE_RE.search(description)
        old_due = found.group(1) if found else ""
    if not reason:
        found = _REASON_RE.search(description)
        reason = found.group(1).strip() if found else ""
    return old_due, new_due, reason


def _postpone_write(process: Any, process_type: str) -> tuple[str, list[str]]:
    """Куда записать срок, который согласующий поправил на карточке."""
    names = _child_names(process)
    if "newDueDate" in names or process_type == "DMBusinessProcessIssuesSolution":
        if "newDueDate" not in names:
            names.append("newDueDate")
        return "newDueDate", names
    from app.tools.onec.dok_create import PROCESS_FIELD_ORDER

    order = PROCESS_FIELD_ORDER.get(process_type) or PROCESS_FIELD_ORDER["DMBusinessProcessConsideration"]
    return "TD_NewDateExecution", order


def _retrieve_process(config: Any, process_id: str, process_type: str) -> Any:
    from app.tools.onec.dok_soap import NS, execute_dm

    root = execute_dm(
        config,
        '<dm:request xsi:type="dm:DMRetrieveRequest">'
        "<dm:objectIds>"
        f"<dm:id>{process_id}</dm:id>"
        f"<dm:type>{process_type}</dm:type>"
        "</dm:objectIds>"
        "</dm:request>",
        timeout=float(config.timeout),
    )
    process = root.find(".//m:objects", NS)
    if process is None:
        raise DocflowError("Документооборот не вернул процесс переноса срока")
    return process


def _process_of_task(config: Any, task_id: str) -> tuple[Any, Any, str]:
    from app.tools.onec.dok_rework import business_process_ref
    from app.tools.onec.dok_soap import _retrieve_task_node

    if not task_id:
        raise DocflowError("Нужен UID задачи")
    task = _retrieve_task_node(config, task_id, timeout=float(config.timeout))
    process_id, process_type = business_process_ref(task)
    if not process_id:
        raise DocflowError("У запроса на перенос нет бизнес-процесса")
    return task, _retrieve_process(config, process_id, process_type), process_type


def _postpone_card(task_id: str, *, user: str, password: str) -> dict[str, Any]:
    """Старый и новый срок формы «Согласовать перенос срока»."""
    from app.tools.onec.dok_soap import load_config, xml_text

    config = load_config(username=user, password=password, require_user=True)
    task, process, _process_type = _process_of_task(config, task_id)
    description = xml_text(task, "m:description")
    old_due, new_due, reason = _postpone_dates(process, description)
    return {
        "ok": True,
        "task_id": task_id,
        "description": description.strip(),
        "reason": reason,
        "old_due": old_due,
        "new_due": new_due,
    }


def _shift_assignment_due(args: dict[str, Any], *, user: str, password: str) -> dict[str, Any]:
    """Автор переносит срок открытой задачи исполнителя и строки поручения."""
    from app.services.erp_assignments import (
        AssignmentError,
        line_no_for_process,
        shift_assignment_line_due,
    )
    from app.tools.onec.dok_create import parse_due
    from app.tools.onec.dok_rework import ReworkError, shift_open_task_due

    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        raise DocflowError("Нет задачи исполнителя")
    due = parse_due(str(args.get("due") or ""))
    if due is None:
        raise DocflowError("Укажите новый срок")
    if not docflow_soap_ready():
        raise DocflowError("SOAP документооборота не настроен (DOK_HTTP_*)")
    config = load_config(username=user, password=password, require_user=True)
    try:
        process_id = shift_open_task_due(config, task_id, due, timeout=float(config.timeout or 60)) or ""
    except ReworkError as exc:
        raise DocflowError(str(exc)) from exc
    warning = ""
    ref = str(args.get("assignment_id") or "").strip()
    line = str(args.get("line") or "").strip()
    if ref and process_id:
        bound = line_no_for_process(ref, process_id)
        if bound:
            line = bound
    if ref and line:
        try:
            shift_assignment_line_due(ref_key=ref, line_no=line, due=due.strftime("%Y-%m-%d"))
        except AssignmentError as exc:
            warning = str(exc)
        except Exception as exc:  # noqa: BLE001 — срок в задаче уже записан
            warning = str(exc) or "Строка поручения не приняла новый срок"
    shown = due.strftime("%d.%m.%Y")
    summary = f"Срок исполнителя перенесён на {shown}"
    if warning:
        summary = f"{summary}. В карточке поручения срок не изменился: {warning}"
    return {
        "ok": True,
        "closed": False,
        "summary": summary,
        "due": due.strftime("%Y-%m-%d"),
        "task_id": task_id,
        "warning": warning,
    }


def _write_postponed_task_due(config: Any, process: Any, due: Any) -> None:
    """Кнопка «Перенести срок» закрывает рассмотрение, но срок в «Исполнить» не копирует."""
    from app.tools.onec.dok_rework import ReworkError, shift_open_task_due
    from app.tools.onec.dok_soap import xml_text

    task_id = xml_text(process, "m:issueTask/m:objectID/m:id")
    if not task_id:
        raise DocflowError("У переноса срока нет задачи, которой меняют срок")
    try:
        shift_open_task_due(config, task_id, due, timeout=float(config.timeout))
    except ReworkError as exc:
        raise DocflowError(f"Документооборот не записал срок в задачу исполнителя. {exc}") from exc
    try:
        _sync_protocol_due(config, task_id, due)
    except Exception as exc:  # noqa: BLE001 — срок в задаче уже записан
        logger.warning("Срок пункта протокола не обновлён: %s", exc)


def _sync_protocol_due(config: Any, task_id: str, due: Any) -> None:
    """Строка «Поставленные задачи» читается из регистра, не из карточки ДО."""
    from urllib.parse import quote

    from app.services.meeting_protocol_write import (
        TASK_REGISTER,
        _odata_get,
        _rows,
        shift_protocol_task_due,
    )
    from app.tools.onec.dok_rework import business_process_ref
    from app.tools.onec.dok_soap import _retrieve_task_node

    task = _retrieve_task_node(config, task_id, timeout=float(config.timeout))
    process_id, _process_type = business_process_ref(task)
    if not process_id:
        return
    path = (
        f"{TASK_REGISTER}?$format=json&$top=5"
        f"&$filter={quote(f"ПроцессID eq guid'{process_id}'", safe="=,'")}"
    )
    rows = _rows(_odata_get({"entity": TASK_REGISTER, "path": path, "top": 5, "resolve_navigation": False}))
    stamp = due.strftime("%Y-%m-%dT%H:%M:%S") if hasattr(due, "strftime") else str(due)
    for row in rows:
        ref = str(row.get("Протокол") or "").strip()
        marker = str(row.get("ИдентификаторЗадачи") or "").strip()
        if ref and marker:
            shift_protocol_task_due(ref_key=ref, marker=marker, due=stamp)


def _save_requested_postpone_due(user: str, password: str, task_id: str, due: Any) -> None:
    """Записать новый срок в процесс до нажатия «Перенести срок», если его поправили."""
    from app.tools.onec.dok_create import set_child, soap_datetime
    from app.tools.onec.dok_soap import _object_xml, execute_dm, load_config

    config = load_config(username=user, password=password, require_user=True)
    _task, process, process_type = _process_of_task(config, task_id)
    field, order = _postpone_write(process, process_type)
    set_child(process, field, order, soap_datetime(due))
    try:
        execute_dm(
            config,
            '<dm:request xsi:type="dm:DMUpdateRequest">'
            f"{_object_xml(process)}"
            "</dm:request>",
            timeout=float(config.timeout),
        )
    except RuntimeError as exc:
        raise DocflowError(f"Документооборот не записал новый срок. {exc}") from exc
    _write_postponed_task_due(config, process, due)


def stub_docflow_rework(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    return {
        "summary": "stub: docflow_rework",
        "ok": False,
        "task_id": str(args.get("task_id") or ""),
        "message": "Настройте DOK_HTTP_* на backend для возврата задачи на доработку",
    }


def stub_docflow_task_action(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    return {
        "summary": "stub: docflow_task_action",
        "action": str(args.get("action") or ""),
        "ok": False,
        "message": "Настройте DOK_HTTP_* на backend для записи в документооборот",
    }
