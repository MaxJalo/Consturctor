from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.chat.models import ChatSupportTicket, ChatThread, ChatThreadMember
from app.modules.chat.support.assign import pick_round_robin


def _now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_member(db: Session, thread_id: str, user_id: str, role: str) -> None:
    exists = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == thread_id,
            ChatThreadMember.user_id == user_id,
        )
    ).scalar_one_or_none()
    if exists is not None:
        return
    db.add(ChatThreadMember(thread_id=thread_id, user_id=user_id, role=role))
    db.flush()


def get_or_create_support_thread(
    db: Session, author_id: str, category: str = ""
) -> tuple[ChatThread, ChatSupportTicket]:
    kind = (category or "").strip().lower()
    if kind in {"wish", "bug"}:
        return _categorized_thread(db, author_id, kind)
    ticket = db.execute(
        select(ChatSupportTicket).where(
            ChatSupportTicket.author_id == author_id,
            ChatSupportTicket.category == "",
        )
    ).scalar_one_or_none()
    if ticket is not None:
        thread = db.get(ChatThread, ticket.thread_id)
        if thread is None:
            thread = ChatThread(id=ticket.thread_id, kind="support")
            db.add(thread)
            db.flush()
        ensure_member(db, thread.id, author_id, "user")
        return thread, ticket
    thread = ChatThread(id=f"thr-{uuid4().hex[:16]}", kind="support")
    db.add(thread)
    db.flush()
    ensure_member(db, thread.id, author_id, "user")
    ticket = ChatSupportTicket(
        id=f"tkt-{uuid4().hex[:16]}",
        thread_id=thread.id,
        author_id=author_id,
        category="",
        status="queued",
        queued_at=_now(),
    )
    db.add(ticket)
    db.flush()
    return thread, ticket


def parse_due_on(value: str) -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        due = date.fromisoformat(text[:10])
    except ValueError as exc:
        raise ValueError("Укажите срок исполнения датой") from exc
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    if due < today:
        raise ValueError("Срок не может быть раньше сегодня")
    return due


def create_support_request(
    db: Session,
    author_id: str,
    category: str,
    subject: str,
    due_on: date | None = None,
    origin: str = "",
) -> tuple[ChatThread, ChatSupportTicket]:
    """Каждое обращение — отдельная заявка, а не продолжение прошлого диалога."""
    thread = ChatThread(id=f"thr-{uuid4().hex[:16]}", kind="support")
    db.add(thread)
    db.flush()
    ensure_member(db, thread.id, author_id, "user")
    ticket = ChatSupportTicket(
        id=f"tkt-{uuid4().hex[:16]}",
        thread_id=thread.id,
        author_id=author_id,
        category=category,
        origin=(origin or "")[:16],
        subject=(subject or "").strip()[:200],
        due_on=due_on,
        status="queued",
        queued_at=_now(),
    )
    db.add(ticket)
    db.flush()
    return thread, ticket


def _categorized_thread(
    db: Session, author_id: str, category: str
) -> tuple[ChatThread, ChatSupportTicket]:
    """Один диалог на автора и вкладку. Закрытая заявка снова встаёт в очередь."""
    rows = db.execute(
        select(ChatSupportTicket)
        .where(
            ChatSupportTicket.author_id == author_id,
            ChatSupportTicket.category == category,
        )
        .order_by(ChatSupportTicket.queued_at.desc())
    ).scalars().all()
    open_rows = [row for row in rows if row.status != "closed"]
    ticket = open_rows[0] if open_rows else (rows[0] if rows else None)
    if ticket is not None:
        thread = db.get(ChatThread, ticket.thread_id)
        if thread is None:
            thread = ChatThread(id=ticket.thread_id, kind="support")
            db.add(thread)
            db.flush()
        ensure_member(db, thread.id, author_id, "user")
        return thread, ticket
    thread = ChatThread(id=f"thr-{uuid4().hex[:16]}", kind="support")
    db.add(thread)
    db.flush()
    ensure_member(db, thread.id, author_id, "user")
    ticket = ChatSupportTicket(
        id=f"tkt-{uuid4().hex[:16]}",
        thread_id=thread.id,
        author_id=author_id,
        category=category,
        status="queued",
        queued_at=_now(),
    )
    db.add(ticket)
    db.flush()
    return thread, ticket


def reopen_if_closed(ticket: ChatSupportTicket) -> None:
    if ticket.status != "closed":
        return
    ticket.status = "queued"
    ticket.assigned_to = None
    ticket.assigned_at = None
    ticket.closed_at = None
    ticket.queued_at = _now()


def ensure_assigned(db: Session, ticket: ChatSupportTicket) -> None:
    if ticket.status == "closed":
        return
    if ticket.status == "assigned" and ticket.assigned_to:
        return
    agent_id = pick_round_robin(db)
    if agent_id is None:
        ticket.status = "queued"
        return
    ticket.status = "assigned"
    ticket.assigned_to = agent_id
    ticket.assigned_at = _now()
    exists = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == ticket.thread_id,
            ChatThreadMember.user_id == agent_id,
        )
    ).scalar_one_or_none()
    if exists is None:
        db.add(ChatThreadMember(thread_id=ticket.thread_id, user_id=agent_id, role="agent"))


def drain_queued(db: Session) -> list[ChatSupportTicket]:
    rows = db.execute(
        select(ChatSupportTicket).where(
            ChatSupportTicket.status == "queued",
            ChatSupportTicket.category == "",
        )
    ).scalars().all()
    changed: list[ChatSupportTicket] = []
    for ticket in rows:
        before = ticket.assigned_to
        ensure_assigned(db, ticket)
        if ticket.assigned_to and ticket.assigned_to != before:
            changed.append(ticket)
    return changed
