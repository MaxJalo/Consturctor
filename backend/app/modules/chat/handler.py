from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.user import AppUser
from app.modules.chat.crypto import decrypt_text
from app.modules.chat.domain.messages import (
    add_message,
    delete_message,
    edit_message,
    mark_read,
    member_ids,
)
from app.modules.chat.domain.presence import set_activity
from app.modules.chat.domain.threads import find_dm, open_dm
from app.modules.chat.models import ChatSupportTicket, ChatThread
from app.modules.chat.support.admins import (
    is_support_lead,
    normalize_category,
    normalize_origin,
    resolve_support_assignee,
    support_admin_ids,
)
from app.modules.chat.support.assign import is_support_user
from app.modules.chat.support.tickets import (
    drain_queued,
    create_support_request,
    ensure_assigned,
    ensure_member,
    get_or_create_support_thread,
    parse_due_on,
    reopen_if_closed,
)

logger = logging.getLogger(__name__)


def handle_command(db: Session, command: dict[str, Any]) -> list[dict[str, Any]]:
    kind = str(command.get("type") or "")
    user_id = str(command.get("user_id") or "")
    client_id = str(command.get("client_id") or "")
    if kind == "send_message":
        return _send(db, user_id, client_id, command)
    if kind == "edit_message":
        return _edit(db, user_id, command)
    if kind == "delete_message":
        return _delete(db, user_id, command)
    if kind == "mark_read":
        return _read(db, user_id, command)
    if kind == "set_activity":
        return _activity(db, user_id, command)
    if kind == "open_dm":
        return _open_dm(db, user_id, command)
    if kind == "ticket_done":
        return _ticket_done(db, user_id, command)
    if kind == "ticket_close":
        return _ticket_status(db, user_id, command, "closed")
    if kind == "ticket_return":
        return _ticket_status(db, user_id, command, "queued")
    if kind == "ticket_assign":
        return _ticket_assign(db, user_id, command)
    if kind == "ticket_reject":
        return _ticket_reject(db, user_id, command)
    if kind == "drain_queue":
        return _drain(db)
    raise ValueError(f"Неизвестная команда: {kind}")


def handle_command_and_emit(command: dict[str, Any]) -> None:
    from app.modules.chat.realtime import dispatch_event

    with SessionLocal() as db:
        events = handle_command(db, command)
        db.commit()
        for event in events:
            dispatch_event(event)


def _recipients(db: Session, thread_id: str, audience_id: str) -> list[str]:
    audience = (audience_id or "").strip()
    if audience:
        return [audience]
    return member_ids(db, thread_id)


def _watchers(db: Session, thread_id: str) -> list[str]:
    seen: list[str] = []
    for item in [*member_ids(db, thread_id), *support_admin_ids(db)]:
        if item and item not in seen:
            seen.append(item)
    return seen


def _thread_for(db: Session, user_id: str, command: dict[str, Any]) -> ChatThread:
    thread_id = str(command.get("thread_id") or "")
    peer_id = str(command.get("peer_id") or "")
    category = normalize_category(str(command.get("category") or ""))
    if thread_id:
        thread = db.get(ChatThread, thread_id)
        if thread is not None:
            return thread
        # Desktop often sends the peer user id as thread_id before open_dm returns.
        found = find_dm(db, user_id, thread_id)
        if found is not None:
            return found
        if thread_id != user_id:
            try:
                return open_dm(db, user_id, thread_id)
            except ValueError:
                pass
    if category in {"wish", "bug"}:
        subject = str(command.get("subject") or "").strip()[:200]
        if not subject:
            raise ValueError("Укажите тему")
        if not str(command.get("text") or "").strip():
            raise ValueError("Напишите комментарий")
        thread, _ticket = create_support_request(
            db,
            user_id,
            category,
            subject,
            parse_due_on(str(command.get("due_on") or "")),
            normalize_origin(str(command.get("origin") or "")),
        )
        return thread
    if str(command.get("kind") or "") == "support":
        thread, ticket = get_or_create_support_thread(db, user_id)
        reopen_if_closed(ticket)
        ensure_assigned(db, ticket)
        return thread
    if not peer_id:
        raise ValueError("Не указан собеседник")
    return open_dm(db, user_id, peer_id)


def _send(db: Session, user_id: str, client_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    thread = _thread_for(db, user_id, command)
    if thread.kind == "support":
        from sqlalchemy import select

        row = db.execute(
            select(ChatSupportTicket).where(ChatSupportTicket.thread_id == thread.id)
        ).scalar_one_or_none()
        actor = db.get(AppUser, user_id)
        author_id = row.author_id if row is not None else ""
        if user_id != author_id and not is_support_user(actor, user_id):
            raise PermissionError("Нет доступа к диалогу")
        if row is not None and row.status in {"done", "closed", "confirmed", "rejected"}:
            if row.status == "rejected":
                raise ValueError("Заявка отклонена, писать в неё уже нельзя")
            raise ValueError("Заявка выполнена, писать в неё уже нельзя")
        ensure_member(db, thread.id, user_id, "user" if user_id == author_id else "agent")
        if row is not None and (row.category or "") in {"wish", "bug"}:
            pass
        elif row is not None:
            reopen_if_closed(row)
            ensure_assigned(db, row)
    message = add_message(
        db,
        thread=thread,
        sender_id=user_id,
        text=str(command.get("text") or ""),
        client_id=client_id,
        file_ids=list(command.get("file_ids") or []),
        reply_label=str(command.get("reply_label") or ""),
        reply_text=str(command.get("reply_text") or ""),
        reply_kind=str(command.get("reply_kind") or ""),
        audience_id=user_id if command.get("private") else "",
    )
    if thread.kind == "support" and not (message.audience_id or "").strip():
        for admin_id in support_admin_ids(db):
            ensure_member(db, thread.id, admin_id, "agent")
    members = member_ids(db, thread.id)
    events = [
        {
            "type": "chat_message",
            "user_ids": (
                _watchers(db, thread.id)
                if thread.kind == "support" and not (message.audience_id or "").strip()
                else _recipients(db, thread.id, message.audience_id)
            ),
            "thread_id": thread.id,
            "members": members,
            "message": {
                "id": message.id,
                "thread_id": thread.id,
                "sender_id": message.sender_id,
                "text": decrypt_text(message.text or ""),
                "client_id": message.client_id,
                "created_at": message.created_at.isoformat(),
                "reply_label": message.reply_label,
                "reply_text": message.reply_text,
                "reply_kind": message.reply_kind,
            },
        }
    ]
    return events


def _edit(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    message = edit_message(
        db,
        message_id=str(command.get("message_id") or ""),
        user_id=user_id,
        text=str(command.get("text") or ""),
    )
    return [
        {
            "type": "chat_message_updated",
            "user_ids": _recipients(db, message.thread_id, message.audience_id),
            "thread_id": message.thread_id,
            "message_id": message.id,
            "text": decrypt_text(message.text or ""),
            "edited_at": message.edited_at.isoformat() if message.edited_at else None,
        }
    ]


def _delete(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    message = delete_message(db, message_id=str(command.get("message_id") or ""), user_id=user_id)
    return [
        {
            "type": "chat_message_deleted",
            "user_ids": _recipients(db, message.thread_id, message.audience_id),
            "thread_id": message.thread_id,
            "message_id": message.id,
        }
    ]


def _read(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    thread_id = str(command.get("thread_id") or "")
    thread = db.get(ChatThread, thread_id)
    actor = db.get(AppUser, user_id)
    if thread is not None and thread.kind == "support" and is_support_user(actor, user_id):
        ensure_member(db, thread_id, user_id, "agent")
    mark_read(db, thread_id, user_id)
    return [
        {
            "type": "chat_receipt",
            "user_ids": member_ids(db, thread_id),
            "thread_id": thread_id,
            "reader_id": user_id,
            "status": "read",
        }
    ]


def _presence_audience(db: Session, user_id: str) -> list[str]:
    from sqlalchemy import select

    from app.modules.chat.models import ChatThreadMember

    thread_ids = select(ChatThreadMember.thread_id).where(ChatThreadMember.user_id == user_id)
    rows = db.execute(
        select(ChatThreadMember.user_id).where(ChatThreadMember.thread_id.in_(thread_ids))
    ).all()
    return list({str(row[0]) for row in rows} | {user_id})


def _activity(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    user = set_activity(db, user_id, str(command.get("status") or ""))
    events = [
        {
            "type": "presence",
            "user_ids": _presence_audience(db, user_id),
            "user_id": user.id,
            "activity_status": user.activity_status,
        }
    ]
    if user.activity_status != "away":
        events.extend(_drain(db))
    return events


def _open_dm(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    peer_id = str(command.get("peer_id") or "")
    thread = open_dm(db, user_id, peer_id)
    return [
        {
            "type": "thread_opened",
            "user_ids": [user_id],
            "thread_id": thread.id,
            "kind": "dm",
            "peer_id": peer_id,
        }
    ]


def _ticket_status(db: Session, user_id: str, command: dict[str, Any], status: str) -> list[dict[str, Any]]:
    ticket = db.get(ChatSupportTicket, str(command.get("ticket_id") or ""))
    if ticket is None:
        raise ValueError("Тикет не найден")
    actor = db.get(AppUser, user_id)
    if not is_support_user(actor, user_id):
        raise PermissionError("Нет прав поддержки")
    if status == "closed":
        ticket.status = "closed"
        ticket.closed_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    else:
        ticket.status = "queued"
        ticket.assigned_to = None
        ticket.assigned_at = None
        ticket.closed_at = None
    return [
        {
            "type": "ticket_updated",
            "user_ids": _watchers(db, ticket.thread_id),
            "ticket_id": ticket.id,
            "status": ticket.status,
            "assigned_to": ticket.assigned_to,
        }
    ]


def _ticket_event(db: Session, ticket: ChatSupportTicket) -> dict[str, Any]:
    return {
        "type": "ticket_updated",
        "user_ids": _watchers(db, ticket.thread_id),
        "ticket_id": ticket.id,
        "status": ticket.status,
        "assigned_to": ticket.assigned_to,
    }


def _ticket_done(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    ticket = db.get(ChatSupportTicket, str(command.get("ticket_id") or ""))
    if ticket is None:
        raise ValueError("Тикет не найден")
    actor = db.get(AppUser, user_id)
    if not is_support_user(actor, user_id):
        raise PermissionError("Нет прав поддержки")
    if ticket.status == "confirmed":
        raise ValueError("Заявка уже выполнена")
    if ticket.status == "queued" or not ticket.assigned_to:
        raise ValueError("Сначала назначьте исполнителя")
    ticket.status = "done"
    ticket.closed_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    return [_ticket_event(db, ticket)]


def _ticket_reject(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    ticket = db.get(ChatSupportTicket, str(command.get("ticket_id") or ""))
    if ticket is None:
        raise ValueError("Тикет не найден")
    actor = db.get(AppUser, user_id)
    if not is_support_user(actor, user_id):
        raise PermissionError("Нет прав поддержки")
    if ticket.status not in {"", "queued"}:
        raise ValueError("Отклонить можно только новую заявку")
    from datetime import datetime, timezone

    ticket.status = "rejected"
    ticket.closed_at = datetime.now(timezone.utc)
    return [_ticket_event(db, ticket)]


def _ticket_assign(db: Session, user_id: str, command: dict[str, Any]) -> list[dict[str, Any]]:
    ticket = db.get(ChatSupportTicket, str(command.get("ticket_id") or ""))
    if ticket is None:
        raise ValueError("Тикет не найден")
    from datetime import datetime, timezone

    actor = db.get(AppUser, user_id)
    if not is_support_user(actor, user_id):
        raise PermissionError("Нет прав поддержки")
    raw = str(command.get("assigned_to") or "").strip()
    if not raw or raw == user_id:
        target = user_id
    else:
        if not is_support_lead(actor):
            raise PermissionError("Переназначать заявки может только руководитель сектора ИИ")
        resolved = resolve_support_assignee(db, raw)
        if resolved:
            target = resolved
        elif raw.casefold() in {"default", "mangasaryan", "мангсарян", "мангасарян", "kartashova", "карташова", "zhalybin", "жалыбин"}:
            raise ValueError("Администратор не найден в справочнике")
        else:
            target = raw
    target_user = db.get(AppUser, target)
    if not is_support_user(target_user, target):
        raise PermissionError("Назначить можно только администратора поддержки")
    changed = ticket.assigned_to != target or ticket.status != "assigned"
    ticket.status = "assigned"
    ticket.assigned_to = target
    if changed or ticket.assigned_at is None:
        ticket.assigned_at = datetime.now(timezone.utc)
    ensure_member(db, ticket.thread_id, target, "agent")
    return [
        {
            "type": "ticket_updated",
            "user_ids": _watchers(db, ticket.thread_id),
            "ticket_id": ticket.id,
            "status": ticket.status,
            "assigned_to": ticket.assigned_to,
        }
    ]


def _drain(db: Session) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for ticket in drain_queued(db):
        events.append(
            {
                "type": "ticket_updated",
                "user_ids": member_ids(db, ticket.thread_id),
                "ticket_id": ticket.id,
                "status": ticket.status,
                "assigned_to": ticket.assigned_to,
            }
        )
    return events
