from __future__ import annotations

import logging

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.user import AppUser
from app.modules.chat.crypto import decrypt_text
from app.modules.chat.domain.messages import receipt_for
from app.modules.chat.domain.threads import find_dm
from app.services.app_users import avatar_url_for
from app.modules.chat.models import (
    ChatAttachment,
    ChatMessage,
    ChatSupportTicket,
    ChatThread,
    ChatThreadMember,
)
from app.modules.chat.support.assign import is_support_user
from app.modules.chat.support.priority import support_priority
from app.services.sessions import is_user_online

logger = logging.getLogger(__name__)


def _user_map(db: Session, ids: list[str]) -> dict[str, AppUser]:
    if not ids:
        return {}
    rows = db.execute(select(AppUser).where(AppUser.id.in_(ids))).scalars().all()
    return {row.id: row for row in rows}


def _visible(row: ChatMessage, user_id: str) -> bool:
    audience = (row.audience_id or "").strip()
    return not audience or audience == user_id


def _request_text(db: Session, thread_id: str, author_id: str) -> str:
    """Текст заявки — первое сообщение автора, а не поздние реплики в чате."""
    rows = db.execute(
        select(ChatMessage)
        .where(
            ChatMessage.thread_id == thread_id,
            ChatMessage.deleted_at.is_(None),
            ChatMessage.sender_id == author_id,
        )
        .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        .limit(8)
    ).scalars()
    first_id = ""
    for row in rows:
        if not first_id:
            first_id = row.id
        text = decrypt_text(row.text or "").strip()
        if text:
            return text
        break
    if not first_id:
        return ""
    file = db.execute(
        select(ChatAttachment).where(ChatAttachment.message_id == first_id)
    ).scalars().first()
    if file is None:
        return ""
    return file.filename or "Файл"


def _preview(db: Session, thread_id: str, user_id: str) -> str:
    rows = db.execute(
        select(ChatMessage)
        .where(ChatMessage.thread_id == thread_id, ChatMessage.deleted_at.is_(None))
        .order_by(ChatMessage.created_at.desc())
        .limit(20)
    ).scalars()
    for row in rows:
        if _visible(row, user_id):
            return decrypt_text(row.text or "").strip()
    return ""


def _unread(db: Session, thread_id: str, user_id: str) -> int:
    member = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == thread_id,
            ChatThreadMember.user_id == user_id,
        )
    ).scalar_one_or_none()
    stmt = select(ChatMessage).where(
        ChatMessage.thread_id == thread_id,
        ChatMessage.sender_id != user_id,
        ChatMessage.deleted_at.is_(None),
        or_(ChatMessage.audience_id == "", ChatMessage.audience_id == user_id),
    )
    if member and member.last_read_at is not None:
        stmt = stmt.where(ChatMessage.created_at > member.last_read_at)
    return len(db.execute(stmt).scalars().all())


def list_threads(db: Session, user_id: str, search: str = "") -> list[dict]:
    from app.modules.chat.peer_tasks import promote_assignment_tasks

    try:
        promote_assignment_tasks(db, user_id)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Поручения чата не сверены с Документооборотом")
    member_threads = select(ChatThreadMember.thread_id).where(ChatThreadMember.user_id == user_id)
    threads = db.execute(
        select(ChatThread)
        .where(ChatThread.id.in_(member_threads))
        .order_by(ChatThread.last_message_at.desc().nullslast(), ChatThread.created_at.desc())
    ).scalars().all()
    items: list[dict] = []
    needle = (search or "").strip().casefold()
    for thread in threads:
        members = db.execute(
            select(ChatThreadMember).where(ChatThreadMember.thread_id == thread.id)
        ).scalars().all()
        peer_ids = [m.user_id for m in members if m.user_id != user_id]
        users = _user_map(db, peer_ids)
        title = "Поддержка" if thread.kind == "support" else ""
        position = ""
        peer_id = peer_ids[0] if peer_ids else ""
        peer = users.get(peer_id)
        if thread.kind == "dm" and peer is not None:
            title = peer.fio or peer_id
            position = peer.position or ""
        ticket = None
        if thread.kind == "support":
            ticket = db.execute(
                select(ChatSupportTicket).where(ChatSupportTicket.thread_id == thread.id)
            ).scalar_one_or_none()
            if ticket is not None and ticket.author_id and ticket.author_id != user_id:
                author = users.get(ticket.author_id) or db.get(AppUser, ticket.author_id)
                title = (author.fio if author else "") or "Поддержка"
                position = ticket.subject or ""
                peer_id = ticket.author_id
                peer = author
        preview = _preview(db, thread.id, user_id)
        hay = " ".join([title, position, preview]).casefold()
        if needle and needle not in hay:
            continue
        items.append(
            {
                "id": thread.id,
                "kind": thread.kind,
                "title": title or "Диалог",
                "position": position,
                "preview": preview,
                "last_message_at": thread.last_message_at.isoformat() if thread.last_message_at else None,
                "unread": _unread(db, thread.id, user_id),
                "pinned": thread.kind == "support",
                "peer_id": peer_id,
                "activity_status": getattr(peer, "activity_status", "online") if peer else "",
                "online": is_user_online(peer_id) if peer_id else False,
                "ticket_status": ticket.status if ticket else "",
                "assigned_to": ticket.assigned_to if ticket else None,
                "avatar_url": avatar_url_for(peer) if peer else None,
            }
        )
    actor = db.get(AppUser, user_id)
    if is_support_user(actor, user_id):
        known = {row["id"] for row in items}
        open_tickets = db.execute(
            select(ChatSupportTicket).where(
                ChatSupportTicket.category.in_(("wish", "bug")),
                ChatSupportTicket.status.in_(("queued", "assigned")),
            )
        ).scalars()
        for ticket in open_tickets:
            if ticket.thread_id in known or ticket.author_id == user_id:
                continue
            author = db.get(AppUser, ticket.author_id)
            unread = _unread(db, ticket.thread_id, user_id)
            if unread <= 0:
                continue
            items.append(
                {
                    "id": ticket.thread_id,
                    "kind": "support",
                    "title": (author.fio if author else "") or "Поддержка",
                    "position": ticket.subject or "",
                    "preview": _request_text(db, ticket.thread_id, ticket.author_id),
                    "last_message_at": ticket.queued_at.isoformat() if ticket.queued_at else None,
                    "unread": unread,
                    "pinned": True,
                    "peer_id": ticket.author_id,
                    "activity_status": getattr(author, "activity_status", "online") if author else "",
                    "online": is_user_online(ticket.author_id),
                    "ticket_status": ticket.status,
                    "assigned_to": ticket.assigned_to,
                    "avatar_url": avatar_url_for(author) if author else None,
                }
            )
    items.sort(key=lambda row: (0 if row["pinned"] else 1, row["last_message_at"] or ""), reverse=False)
    dms = [row for row in items if not row["pinned"]]
    pins = [row for row in items if row["pinned"]]
    dms.sort(key=lambda row: row["last_message_at"] or "", reverse=True)
    if actor is None:
        actor = db.get(AppUser, user_id)
    if not pins and not is_support_user(actor, user_id):
        pins.append(
            {
                "id": "support",
                "kind": "support",
                "title": "Поддержка",
                "position": "",
                "preview": "",
                "last_message_at": None,
                "unread": 0,
                "pinned": True,
                "peer_id": "",
                "activity_status": "",
                "online": False,
                "ticket_status": "",
                "assigned_to": None,
            }
        )
    return pins + dms


def list_messages(db: Session, user_id: str, thread_id: str) -> list[dict]:
    member = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == thread_id,
            ChatThreadMember.user_id == user_id,
        )
    ).scalar_one_or_none()
    if member is None:
        found = find_dm(db, user_id, thread_id)
        if found is not None:
            thread_id = found.id
            member = db.execute(
                select(ChatThreadMember).where(
                    ChatThreadMember.thread_id == thread_id,
                    ChatThreadMember.user_id == user_id,
                )
            ).scalar_one_or_none()
    if member is None:
        thread = db.get(ChatThread, thread_id)
        actor = db.get(AppUser, user_id)
        if thread is None or thread.kind != "support" or not is_support_user(actor, user_id):
            raise PermissionError("Нет доступа к диалогу")
    rows = db.execute(
        select(ChatMessage)
        .where(ChatMessage.thread_id == thread_id)
        .order_by(ChatMessage.created_at.asc())
    ).scalars().all()
    result = []
    for row in rows:
        if not _visible(row, user_id):
            continue
        deleted = row.deleted_at is not None
        files = (
            []
            if deleted
            else db.execute(
                select(ChatAttachment).where(ChatAttachment.message_id == row.id)
            ).scalars().all()
        )
        result.append(
            {
                "id": row.id,
                "thread_id": row.thread_id,
                "sender_id": row.sender_id,
                "mine": row.sender_id == user_id,
                "text": "" if deleted else decrypt_text(row.text or ""),
                "client_id": row.client_id,
                "created_at": row.created_at.isoformat(),
                "edited_at": row.edited_at.isoformat() if row.edited_at else None,
                "deleted": deleted,
                "receipt": receipt_for(db, row, user_id),
                "reply_label": "" if deleted else row.reply_label,
                "reply_text": "" if deleted else row.reply_text,
                "reply_kind": "" if deleted else row.reply_kind,
                "attachments": [
                    {
                        "id": item.id,
                        "filename": item.filename,
                        "mime": item.mime,
                        "size": item.size,
                    }
                    for item in files
                ],
            }
        )
    return result


def list_directory(db: Session, search: str = "") -> list[dict]:
    from app.services.notifications.service import list_directory_users

    items = []
    for user in list_directory_users(db, search=search):
        row = db.get(AppUser, user.id)
        items.append(
            {
                "id": user.id,
                "fio": user.fio,
                "position": user.position,
                "department": user.department,
                "activity_status": getattr(row, "activity_status", "online") if row else "online",
                "online": is_user_online(user.id),
                "is_support": is_support_user(row, user.id),
            }
        )
    return items


def _ticket_payload(
    db: Session,
    row: ChatSupportTicket,
    viewer_id: str,
    authors: dict[str, AppUser],
    assignees: dict[str, AppUser],
) -> dict:
    author = authors.get(row.author_id)
    assignee = assignees.get(row.assigned_to) if row.assigned_to else None
    preview = _request_text(db, row.thread_id, row.author_id)
    return {
        "id": row.id,
        "thread_id": row.thread_id,
        "status": row.status,
        "category": row.category or "",
        "origin": row.origin or "",
        "subject": row.subject or "",
        "priority": support_priority(
            position=author.position if author else "",
            category=row.category or "",
            status=row.status or "",
            queued_at=row.queued_at,
            closed_at=row.closed_at,
        ),
        "assigned_to": row.assigned_to,
        "assignee_fio": assignee.fio if assignee else "",
        "assigned_at": row.assigned_at.isoformat() if row.assigned_at else None,
        "author_id": row.author_id,
        "author_fio": author.fio if author else row.author_id,
        "author_position": author.position if author else "",
        "preview": preview,
        "unread": _unread(db, row.thread_id, viewer_id),
        "queued_at": row.queued_at.isoformat() if row.queued_at else None,
        "due_on": row.due_on.isoformat()[:10] if hasattr(row.due_on, "isoformat") else (str(row.due_on)[:10] if row.due_on else None),
    }


def list_my_support_tickets(db: Session, user_id: str) -> list[dict]:
    rows = db.execute(
        select(ChatSupportTicket)
        .where(
            ChatSupportTicket.author_id == user_id,
            ChatSupportTicket.category.in_(("wish", "bug")),
        )
        .order_by(ChatSupportTicket.queued_at.desc())
    ).scalars().all()
    authors = _user_map(db, [row.author_id for row in rows])
    assignees = _user_map(db, [row.assigned_to for row in rows if row.assigned_to])
    return [_ticket_payload(db, row, user_id, authors, assignees) for row in rows]


def list_support_tickets(db: Session, user_id: str, shelf: str) -> list[dict]:
    actor = db.get(AppUser, user_id)
    if not is_support_user(actor, user_id):
        raise PermissionError("Нет прав поддержки")
    stmt = select(ChatSupportTicket)
    if shelf == "queue":
        stmt = stmt.where(ChatSupportTicket.status == "queued")
    elif shelf == "mine":
        stmt = stmt.where(ChatSupportTicket.assigned_to == user_id, ChatSupportTicket.status == "assigned")
    else:
        stmt = stmt.where(ChatSupportTicket.status != "closed")
    rows = db.execute(stmt.order_by(ChatSupportTicket.queued_at.desc())).scalars().all()
    authors = _user_map(db, [row.author_id for row in rows])
    assignees = _user_map(db, [row.assigned_to for row in rows if row.assigned_to])
    return [_ticket_payload(db, row, user_id, authors, assignees) for row in rows]
