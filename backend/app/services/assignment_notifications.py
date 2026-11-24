"""Уведомление участникам поручения сразу после создания в Оркестраторе.

Карточка уже записана в 1С. Здесь только рассылка: руководитель, секретарь,
кто доложит и исполнители строк. Автор записи уведомление не получает.
Проба CONSTRUCTOR_PROBE молчит.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

NOTICE_TITLE = "Новое поручение"

_ROLE_FIELDS = (
    "Руководитель_Key",
    "СекретарьРК_Key",
    "КтоДоложитОЗавершенииМероприятий_Key",
)


def _keep(keys: list[str], value: Any) -> None:
    from app.services.erp_assignments import _empty_guid, _looks_like_guid

    text = str(value or "").strip()
    if _looks_like_guid(text) and not _empty_guid(text) and text not in keys:
        keys.append(text)


def participant_keys(body: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for field in _ROLE_FIELDS:
        _keep(keys, body.get(field))
    for line in body.get("Поручения") or []:
        if isinstance(line, dict):
            _keep(keys, line.get("ОтветственноеЛицо_Key"))
    return keys


def _measures(body: dict[str, Any], ref_key: str) -> list[str]:
    texts: list[str] = []
    for line in body.get("Поручения") or []:
        if not isinstance(line, dict):
            continue
        if str(line.get("ОтветственноеЛицо_Key") or "").strip() != ref_key:
            continue
        text = str(line.get("Мероприятие") or "").strip()
        if text and text not in texts:
            texts.append(text)
    return texts


def _notice_body(body: dict[str, Any], ref_key: str, *, number: str) -> str:
    topic = str(body.get("ОЧем") or "").strip()
    head = " — ".join(part for part in (number.strip(), topic) if part)
    lines = _measures(body, ref_key)
    if not lines:
        return head or "Создано поручение"
    return head + "\n" + "\n".join(lines) if head else "\n".join(lines)


def _same_person(left: str, right: str) -> bool:
    from app.modules.chat.agent_messages import _norm

    folded = _norm(left)
    return bool(folded) and folded == _norm(right)


def _fold(value: Any) -> str:
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def _sent_line(executions: list[dict[str, str]], fio: str, text: str) -> tuple[bool, str]:
    """Задача этому человеку уже запущена. Второй элемент — UID «Исполнить», если он известен."""
    from app.tools.onec.dok_soap import person_names_match

    folded = _fold(text)
    sent = False
    for item in executions:
        if not person_names_match(fio, str(item.get("fio") or "")):
            continue
        sent = True
        needle = _fold(item.get("text"))
        if folded and needle and (folded == needle or needle in folded or folded in needle):
            return True, str(item.get("task_id") or "").strip()
    return sent, ""


def _remember_assignment(
    *,
    sender_user_id: str,
    recipient_user_id: str,
    recipient_fio: str,
    body: dict[str, Any],
    executor_key: str,
    ref_key: str,
    number: str,
    executions: list[dict[str, str]] | None = None,
) -> None:
    try:
        from app.modules.chat.peer_tasks import assignment_lines_for, save_peer_tasks
        from app.services.assignment_docflow_tasks import executor_has_open_execution

        tasks = assignment_lines_for(body, executor_key, ref_key=ref_key, number=number)
        # Строка поручения сама по себе в чат не попадает: нужна задача «Исполнить».
        # Успешный запуск процесса — уже доказательство: повторное чтение ДО часто без пароля.
        if executions is None:
            issued = bool(ref_key) and executor_has_open_execution(
                ref_key, recipient_fio, number=number
            )
        else:
            issued = False
            for task in tasks:
                sent, task_id = _sent_line(executions, recipient_fio, task["text"])
                if task_id:
                    task["docflow_task_id"] = task_id
                issued = issued or sent
        save_peer_tasks(
            sender_user_id=sender_user_id,
            recipient_user_id=recipient_user_id,
            kind="assignment",
            number=number,
            tasks=tasks,
            issued=issued,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Задача поручения не попала в чат")


def notify_assignment_created(
    body: dict[str, Any],
    *,
    number: str = "",
    ref_key: str = "",
    actor_user_id: str = "",
    actor_fio: str = "",
    names: dict[str, str] | None = None,
    executions: list[dict[str, str]] | None = None,
) -> list[str]:
    """ФИО тех, кому ушло уведомление. Ошибка доставки не отменяет уже созданное поручение."""
    from app.services.erp_assignments import is_probe_topic

    topic = str(body.get("ОЧем") or "")
    basis = str(body.get("Основание") or "")
    if is_probe_topic(topic) or is_probe_topic(basis):
        return []
    sender = (actor_user_id or "").strip()
    if not sender:
        logger.info("Поручение создано без пользователя сессии, уведомление не отправлено")
        return []
    keys = participant_keys(body)
    if not keys:
        return []
    if names is None:
        try:
            from app.services.erp_assignments import _user_names_by_keys

            names = _user_names_by_keys(keys)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось прочитать ФИО участников поручения")
            return []
    from app.db.session import SessionLocal
    from app.modules.chat.agent_messages import resolve_recipient
    from app.schemas.notification import NotificationCreate
    from app.services.notifications.hub import hub
    from app.services.notifications.service import NotificationError, create_notification, payload_dict

    document_key = (ref_key or "").strip()
    sent: list[str] = []
    seen: set[str] = set()
    for person_key in keys:
        fio = str((names or {}).get(person_key) or "").strip()
        if not fio:
            logger.warning("Участник поручения %s без ФИО, уведомление пропущено", person_key)
            continue
        if _same_person(fio, actor_fio):
            continue
        user, candidates = resolve_recipient(fio)
        if user is None:
            note = ", ".join(candidates) if candidates else "нет в Constructor"
            logger.warning("Уведомление о поручении не отправлено %s: %s", fio, note)
            continue
        if user.id == sender or user.id in seen:
            continue
        seen.add(user.id)
        _remember_assignment(
            sender_user_id=sender,
            recipient_user_id=user.id,
            recipient_fio=user.fio or fio,
            body=body,
            executor_key=person_key,
            ref_key=document_key,
            number=number,
            executions=executions,
        )
        text = _notice_body(body, person_key, number=number)
        db = SessionLocal()
        try:
            item = create_notification(
                db,
                sender_user_id=sender,
                payload=NotificationCreate(
                    recipient_user_id=user.id,
                    title=NOTICE_TITLE,
                    body=text,
                ),
            )
        except NotificationError as exc:
            logger.warning("Уведомление %s не записано: %s", fio, exc.message)
            continue
        except Exception:  # noqa: BLE001
            logger.exception("Уведомление %s не записано", fio)
            continue
        finally:
            db.close()
        hub.schedule_push(item.recipient_user_id, payload_dict(item))
        sent.append(user.fio or fio)
    if sent:
        logger.info("Поручение %s: уведомлены %s", number or topic, ", ".join(sent))
    return sent
