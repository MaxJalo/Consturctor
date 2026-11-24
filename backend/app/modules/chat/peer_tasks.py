"""Задачи в шапке личного чата.

Исполнитель видит то, что ему поставили. Автор в чате с этим исполнителем
видит ту же задачу: срок и проверку агентом, без кнопок выполнения.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.modules.chat.models import ChatPeerTask

logger = logging.getLogger(__name__)

_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def iso_day(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-" and not text.startswith("0001"):
        return text[:10]
    return ""


def _document_stem(source_key: str, kind: str) -> str:
    parts = str(source_key or "").split(":")
    if len(parts) < 3 or parts[0] != kind:
        return ""
    stem = parts[1].strip()
    return stem if _GUID_RE.match(stem) else ""


def assignment_ref(source_key: str) -> str:
    return _document_stem(source_key, "assignment")


def protocol_ref(source_key: str) -> str:
    return _document_stem(source_key, "protocol")


def protocol_marker(source_key: str) -> str:
    parts = str(source_key or "").split(":")
    if parts[0:1] != ["protocol"] or len(parts) < 4:
        return ""
    return parts[3].strip()


def _fold_task_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def task_id_for_line(text: str, matches: list[dict[str, str]]) -> str:
    """Своя задача строки. Одна задача на поручение подходит любой его строке."""
    folded = _fold_task_text(text)
    hits: list[str] = []
    for item in matches:
        blob = _fold_task_text(item.get("text"))
        if folded and blob and (folded in blob or blob in folded):
            hits.append(str(item.get("id") or ""))
    hits = [item for item in hits if item]
    if len(hits) == 1:
        return hits[0]
    if len(matches) == 1:
        return str(matches[0].get("id") or "")
    return ""


def _execution_matches(rows: list[ChatPeerTask], fio: str) -> dict[str, list[dict[str, str]]]:
    from app.services.assignment_docflow_tasks import open_execution_matches

    ready: dict[str, list[dict[str, str]]] = {}
    checked: set[str] = set()
    for row in rows:
        ref = assignment_ref(row.source_key)
        if not ref or ref in checked:
            continue
        checked.add(ref)
        ready[ref.casefold()] = open_execution_matches(ref, fio, number=str(row.number or ""))
    return ready


def promote_assignment_tasks(db: Session, recipient_user_id: str) -> None:
    """Показать поручение в чате, когда у исполнителя появилась задача «Исполнить»."""
    from app.models.user import AppUser

    recipient = (recipient_user_id or "").strip()
    if not recipient:
        return
    rows = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.recipient_user_id == recipient,
                ChatPeerTask.kind == "assignment",
                ChatPeerTask.issued.is_(False),
                ChatPeerTask.done.is_(False),
            )
        ).scalars().all()
    )
    if not rows:
        return
    user = db.get(AppUser, recipient)
    fio = str(getattr(user, "fio", "") or "").strip()
    if not fio:
        return
    ready = _execution_matches(rows, fio)
    if not any(ready.values()):
        return
    senders: set[str] = set()
    changed = False
    for row in rows:
        ref = assignment_ref(row.source_key)
        task_id = task_id_for_line(row.text, ready.get(ref.casefold(), []) if ref else [])
        if not task_id:
            continue
        row.issued = True
        row.docflow_task_id = task_id
        changed = True
        if row.sender_user_id:
            senders.add(row.sender_user_id)
    if not changed:
        return
    db.commit()
    for sender in senders:
        _ensure_dm(sender, recipient)
        _push(recipient, sender)


def remember_execution_ids(db: Session, recipient_user_id: str) -> None:
    """Для уже видимого поручения запомнить UID открытой задачи «Исполнить»."""
    from app.models.user import AppUser

    recipient = (recipient_user_id or "").strip()
    if not recipient:
        return
    rows = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.recipient_user_id == recipient,
                ChatPeerTask.kind == "assignment",
                ChatPeerTask.issued.is_(True),
                ChatPeerTask.done.is_(False),
                ChatPeerTask.docflow_task_id == "",
            )
        ).scalars().all()
    )
    if not rows:
        return
    user = db.get(AppUser, recipient)
    fio = str(getattr(user, "fio", "") or "").strip()
    if not fio:
        return
    ready = _execution_matches(rows, fio)
    changed = False
    for row in rows:
        ref = assignment_ref(row.source_key)
        task_id = task_id_for_line(row.text, ready.get(ref.casefold(), []) if ref else [])
        if task_id:
            row.docflow_task_id = task_id
            changed = True
    if changed:
        db.commit()


def mark_peer_task_done(db: Session, viewer_id: str, task_id: str) -> None:
    row = db.get(ChatPeerTask, (task_id or "").strip())
    if row is None or row.recipient_user_id != viewer_id:
        raise PermissionError("Задача чата не найдена")
    recipient = row.recipient_user_id
    sender = row.sender_user_id
    row.done = True
    db.commit()
    _push(recipient, sender)


def close_peer_task(db: Session, viewer_id: str, task_id: str) -> None:
    """Автор закрыл задачу: карточка уходит из чата у обеих сторон."""
    row = db.get(ChatPeerTask, (task_id or "").strip())
    if row is None or row.sender_user_id != (viewer_id or "").strip():
        raise PermissionError("Закрывает автор задачи")
    recipient = row.recipient_user_id
    sender = row.sender_user_id
    if row.closed and row.done:
        return
    row.done = True
    row.closed = True
    row.status_label = ""
    db.commit()
    _push(recipient, sender)


def _task_payload(row: ChatPeerTask, role: str, *, reported: bool = False) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "role": role,
        "reported": reported,
        "text": row.text,
        "due": row.due,
        "number": row.number,
        "ref_key": assignment_ref(row.source_key) or protocol_ref(row.source_key),
        "docflow_task_id": row.docflow_task_id,
        "status_label": row.status_label,
        "created_at": row.created_at.isoformat() if row.created_at else "",
    }


def _due_sort(row: ChatPeerTask) -> tuple:
    return (row.due == "", row.due or "9999-99-99", row.created_at.isoformat() if row.created_at else "")


def retire_deleted_assignments(db: Session, user_id: str) -> list[str]:
    """Убрать из чата поручения, которых в ERP уже нет. Возвращает авторов затронутых строк."""
    from app.services.assignment_docflow_tasks import assignment_has_number

    user = (user_id or "").strip()
    if not user:
        return []
    rows = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.recipient_user_id == user,
                ChatPeerTask.kind == "assignment",
                ChatPeerTask.closed.is_(False),
            )
        ).scalars().all()
    )
    senders: list[str] = []
    for row in rows:
        ref = assignment_ref(row.source_key)
        number = str(row.number or "").strip()
        if not ref or not number or assignment_has_number(ref, number):
            continue
        row.issued = False
        row.done = True
        row.closed = True
        if row.sender_user_id and row.sender_user_id not in senders:
            senders.append(row.sender_user_id)
    if senders:
        db.commit()
        for sender in senders:
            _push(user, sender)
    return senders


def list_peer_tasks(db: Session, viewer_id: str, peer_id: str) -> list[dict[str, Any]]:
    viewer = (viewer_id or "").strip()
    peer = (peer_id or "").strip()
    try:
        retire_deleted_assignments(db, viewer)
        if peer and peer != viewer:
            retire_deleted_assignments(db, peer)
        promote_assignment_tasks(db, viewer)
        remember_execution_ids(db, viewer)
        if peer and peer != viewer:
            promote_assignment_tasks(db, peer)
            remember_execution_ids(db, peer)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Поручения чата не сверены с Документооборотом")
    if not viewer or not peer:
        return []
    open_rows = (
        ChatPeerTask.issued.is_(True),
        ChatPeerTask.done.is_(False),
    )
    incoming = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.recipient_user_id == viewer,
                ChatPeerTask.sender_user_id == peer,
                *open_rows,
            )
        ).scalars().all()
    )
    outgoing = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.sender_user_id == viewer,
                ChatPeerTask.recipient_user_id == peer,
                *open_rows,
            )
        ).scalars().all()
    )
    reported = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.sender_user_id == viewer,
                ChatPeerTask.recipient_user_id == peer,
                ChatPeerTask.issued.is_(True),
                ChatPeerTask.done.is_(True),
                ChatPeerTask.closed.is_(False),
            )
        ).scalars().all()
    )
    paired = (
        [(row, "executor", False) for row in incoming]
        + [(row, "author", False) for row in outgoing]
        + [(row, "author", True) for row in reported]
    )
    paired.sort(key=lambda item: _due_sort(item[0]))
    return [_task_payload(row, role, reported=flag) for row, role, flag in paired]


def _assignment_line_no(source_key: str) -> str:
    parts = str(source_key or "").split(":")
    if len(parts) < 3 or parts[0] != "assignment":
        return ""
    return parts[2].strip()


def _shift_docflow(task_id: str, due: str, session: dict[str, Any]) -> None:
    from app.services.docflow_task_action import _session_credentials
    from app.services.docflow_tasks import DocflowError, docflow_soap_ready
    from app.tools.onec.dok_create import parse_due
    from app.tools.onec.dok_rework import ReworkError, shift_open_task_due
    from app.tools.onec.dok_soap import load_config

    if not docflow_soap_ready():
        raise DocflowError("Документооборот не настроен")
    user, password = _session_credentials(session)
    if not password:
        user = user or str(session.get("session_login") or "").strip()
    if not user or not password:
        raise DocflowError("Нужны учётные данные сеанса 1С, чтобы перенести срок")
    parsed = parse_due(due)
    if parsed is None:
        raise DocflowError("Укажите срок")
    config = load_config(username=user, password=password, require_user=True)
    try:
        shift_open_task_due(config, task_id, parsed, timeout=float(config.timeout or 60))
    except ReworkError as exc:
        raise DocflowError(str(exc)) from exc


def _shift_assignment(row: ChatPeerTask, due: str) -> None:
    from app.services.erp_assignments import AssignmentError, shift_assignment_line_due

    ref = assignment_ref(row.source_key)
    if not ref:
        raise AssignmentError("Нет карточки поручения")
    try:
        shift_assignment_line_due(ref_key=ref, line_no=_assignment_line_no(row.source_key), due=due)
    except AssignmentError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AssignmentError(str(exc) or "Поручение не приняло новый срок") from exc


def _shift_protocol(row: ChatPeerTask, due: str) -> None:
    from app.services.meeting_protocol_write import ProtocolWriteError, shift_protocol_task_due

    ref = protocol_ref(row.source_key)
    marker = protocol_marker(row.source_key)
    try:
        shift_protocol_task_due(ref_key=ref, marker=marker, due=due)
    except ProtocolWriteError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ProtocolWriteError(str(exc) or "Протокол не принял новый срок") from exc


def change_peer_task_due(
    db: Session,
    viewer_id: str,
    task_id: str,
    due: str,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Автор переносит срок. Открытая задача документооборота обязательна, если она уже есть."""
    from app.services.erp_assignments import AssignmentError, assignment_due_day

    row = db.get(ChatPeerTask, (task_id or "").strip())
    if row is None or row.sender_user_id != (viewer_id or "").strip():
        raise PermissionError("Срок меняет автор задачи")
    if row.closed:
        raise ValueError("Задача уже закрыта")
    try:
        day = assignment_due_day(due)
    except AssignmentError as exc:
        raise ValueError("Укажите срок") from exc
    creds = session or {}
    warning = ""
    wrote_document = False
    # После «Выполнено» задача документооборота уже закрыта: срок остаётся в карточке поручения.
    if (row.docflow_task_id or "").strip() and not row.done:
        try:
            _shift_docflow(row.docflow_task_id, day, creds)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(str(exc) or "Документооборот не принял новый срок") from exc
    if row.kind == "assignment":
        try:
            _shift_assignment(row, day)
            wrote_document = True
        except AssignmentError as exc:
            if row.done or not (row.docflow_task_id or "").strip():
                raise ValueError(str(exc) or "Поручение не приняло новый срок") from exc
            warning = str(exc)
    elif row.kind == "protocol":
        try:
            _shift_protocol(row, day)
            wrote_document = True
        except Exception as exc:  # noqa: BLE001
            if row.done or not (row.docflow_task_id or "").strip():
                raise ValueError(str(exc) or "Протокол не принял новый срок") from exc
            warning = str(exc)
    elif not (row.docflow_task_id or "").strip():
        raise ValueError("Срок в 1С некуда записать")
    if not wrote_document and not (row.docflow_task_id or "").strip():
        raise ValueError(warning or "Срок в 1С не изменён")
    row.due = day
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    _push(row.recipient_user_id, row.sender_user_id)
    return {"ok": True, "due": day, "warning": warning}


def assignment_lines_for(body: dict[str, Any], executor_key: str, *, ref_key: str, number: str) -> list[dict[str, str]]:
    """Строки поручения этого исполнителя. Если его нет в строках — тема карточки."""
    header_due = iso_day(body.get("СрокПолногоУстраненияНарушений"))
    topic = str(body.get("ОЧем") or "").strip()
    stem = ref_key or number or "new"
    lines = [
        line
        for line in body.get("Поручения") or []
        if isinstance(line, dict) and str(line.get("ОтветственноеЛицо_Key") or "").strip() == executor_key
    ]
    if not lines:
        if not topic:
            return []
        return [{"source_key": f"assignment:{stem}:header", "text": topic, "due": header_due}]
    out: list[dict[str, str]] = []
    for index, line in enumerate(lines, start=1):
        text = str(line.get("Мероприятие") or topic).strip()
        if not text:
            continue
        line_no = str(line.get("LineNumber") or index).strip() or str(index)
        out.append(
            {
                "source_key": f"assignment:{stem}:{line_no}",
                "text": text,
                "due": iso_day(line.get("СрокИсполнения")) or header_due,
            }
        )
    return out


def save_peer_tasks(
    *,
    sender_user_id: str,
    recipient_user_id: str,
    kind: str,
    number: str,
    tasks: list[dict[str, str]],
    replace_prefix: str = "",
    issued: bool = True,
) -> int:
    """Записать или обновить задачи. Повтор того же source_key не плодит строки."""
    sender = (sender_user_id or "").strip()
    recipient = (recipient_user_id or "").strip()
    if not sender or not recipient or sender == recipient or not tasks:
        return 0
    db = SessionLocal()
    saved = 0
    visible = False
    try:
        for task in tasks:
            source_key = str(task.get("source_key") or "").strip()
            text = str(task.get("text") or "").strip()
            if not source_key or not text:
                continue
            due = iso_day(task.get("due"))
            task_id = str(task.get("docflow_task_id") or "").strip()
            found = db.execute(
                select(ChatPeerTask).where(
                    ChatPeerTask.recipient_user_id == recipient,
                    ChatPeerTask.source_key == source_key,
                )
            ).scalar_one_or_none()
            if found is None:
                db.add(
                    ChatPeerTask(
                        id=f"cpt-{uuid4().hex[:16]}",
                        recipient_user_id=recipient,
                        sender_user_id=sender,
                        kind=kind,
                        source_key=source_key,
                        text=text,
                        due=due,
                        number=(number or "")[:64],
                        issued=bool(issued),
                        docflow_task_id=task_id if issued else "",
                    )
                )
                visible = visible or bool(issued)
            else:
                found.text = text
                found.due = due
                found.number = (number or "")[:64]
                found.kind = kind
                found.sender_user_id = sender
                if issued:
                    found.issued = True
                    if task_id:
                        found.docflow_task_id = task_id
                visible = visible or bool(found.issued)
            saved += 1
        if replace_prefix:
            fresh = {
                str(task.get("source_key") or "").strip()
                for task in tasks
                if str(task.get("source_key") or "").strip() and str(task.get("text") or "").strip()
            }
            stale = db.execute(
                select(ChatPeerTask).where(
                    ChatPeerTask.recipient_user_id == recipient,
                    ChatPeerTask.sender_user_id == sender,
                    ChatPeerTask.source_key.startswith(replace_prefix),
                )
            ).scalars().all()
            for row in stale:
                if row.source_key not in fresh:
                    db.delete(row)
                    saved += 1
        if saved:
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    if saved and visible:
        _ensure_dm(sender, recipient)
        _push(recipient, sender)
    return saved


def _ensure_dm(sender_user_id: str, recipient_user_id: str) -> None:
    """Поручение видно в списке чатов, даже если переписки ещё не было."""
    from datetime import datetime, timezone

    from app.modules.chat.domain.threads import find_dm, open_dm

    db = SessionLocal()
    thread_id = ""
    opened = False
    try:
        opened = find_dm(db, recipient_user_id, sender_user_id) is None
        thread = open_dm(db, recipient_user_id, sender_user_id)
        if thread.last_message_at is None:
            thread.last_message_at = datetime.now(timezone.utc)
        thread_id = thread.id
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Чат для задачи не открыт")
        return
    finally:
        db.close()
    if opened and thread_id:
        _push_thread(recipient_user_id, sender_user_id, thread_id)
        _push_thread(sender_user_id, recipient_user_id, thread_id)


def ensure_threads_for_saved_tasks() -> list[tuple[str, str, str]]:
    """Открыть диалоги для уже записанных задач. Возвращает (кому, от кого, чат)."""
    from datetime import datetime, timezone

    from app.modules.chat.domain.threads import find_dm, open_dm

    db = SessionLocal()
    opened: list[tuple[str, str, str]] = []
    try:
        pairs = {
            (row.sender_user_id, row.recipient_user_id)
            for row in db.execute(select(ChatPeerTask).where(ChatPeerTask.issued.is_(True))).scalars().all()
            if row.sender_user_id and row.recipient_user_id and row.sender_user_id != row.recipient_user_id
        }
        now = datetime.now(timezone.utc)
        for sender, recipient in pairs:
            created = find_dm(db, recipient, sender) is None
            thread = open_dm(db, recipient, sender)
            if thread.last_message_at is None:
                thread.last_message_at = now
            if created:
                opened.append((recipient, sender, thread.id))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Чаты для сохранённых задач не открыты")
        return []
    finally:
        db.close()
    return opened


def remember_executor_tasks(
    *,
    sender_user_id: str,
    sender_fio: str,
    kind: str,
    number: str,
    tasks: list[dict[str, str]],
    replace_prefix: str = "",
) -> list[str]:
    """tasks: source_key, text, due, executor (ФИО). Автор записи в список не попадает."""
    from app.modules.chat.agent_messages import _norm, resolve_recipient

    sender = (sender_user_id or "").strip()
    if not sender:
        return []
    grouped: dict[str, list[dict[str, str]]] = {}
    names: dict[str, str] = {}
    actor = _norm(sender_fio)
    for task in tasks:
        fio = str(task.get("executor") or "").strip()
        text = str(task.get("text") or "").strip()
        source_key = str(task.get("source_key") or "").strip()
        if not fio or not text or not source_key:
            continue
        if actor and _norm(fio) == actor:
            continue
        user, candidates = resolve_recipient(fio)
        if user is None or user.id == sender:
            if candidates:
                logger.warning("Задача чата не записана %s: %s", fio, ", ".join(candidates))
            continue
        grouped.setdefault(user.id, []).append(
            {"source_key": source_key, "text": text, "due": iso_day(task.get("due"))}
        )
        names[user.id] = user.fio or fio
    saved: list[str] = []
    for recipient, items in grouped.items():
        try:
            count = save_peer_tasks(
                sender_user_id=sender,
                recipient_user_id=recipient,
                kind=kind,
                number=number,
                tasks=items,
                replace_prefix=replace_prefix,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Задача чата не записана для %s", names.get(recipient, recipient))
            continue
        if count:
            saved.append(names.get(recipient, recipient))
    if replace_prefix:
        _drop_other_recipients(
            sender_user_id=sender,
            prefix=replace_prefix,
            keep=set(grouped),
        )
    return saved


def _drop_other_recipients(*, sender_user_id: str, prefix: str, keep: set[str]) -> None:
    """Убрать задачи этого документа у тех, кого в новом списке уже нет."""
    if not prefix:
        return
    db = SessionLocal()
    touched: set[str] = set()
    try:
        rows = db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.sender_user_id == sender_user_id,
                ChatPeerTask.source_key.startswith(prefix),
            )
        ).scalars().all()
        for row in rows:
            if row.recipient_user_id in keep:
                continue
            touched.add(row.recipient_user_id)
            db.delete(row)
        if touched:
            db.commit()
    except Exception:
        db.rollback()
        logger.exception("Старые задачи чата не сняты, префикс %s", prefix)
        return
    finally:
        db.close()
    for recipient in touched:
        _push(recipient, sender_user_id)


def _push_thread(user_id: str, peer_id: str, thread_id: str) -> bool:
    try:
        from app.services.notifications.hub import hub

        return bool(
            hub.schedule_push(
                user_id,
                {"type": "thread_opened", "thread_id": thread_id, "peer_id": peer_id, "kind": "dm"},
            )
        )
    except Exception:  # noqa: BLE001
        logger.exception("Открытие чата не доставлено %s", user_id)
        return False


def _push_one(user_id: str, peer_id: str) -> None:
    if not user_id or not peer_id:
        return
    try:
        from app.services.notifications.hub import hub

        hub.schedule_push(
            user_id,
            {"type": "chat_peer_tasks", "peer_id": peer_id},
        )
    except Exception:  # noqa: BLE001
        logger.exception("Список задач чата не доставлен %s", user_id)


def _push(recipient_user_id: str, sender_user_id: str) -> None:
    """Обе стороны диалога перечитывают шапку: исполнитель и автор."""
    _push_one(recipient_user_id, sender_user_id)
    _push_one(sender_user_id, recipient_user_id)
