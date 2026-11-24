from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.chat.crypto import decrypt_text, encrypt_text
from app.modules.chat.domain.files import take_staging
from app.modules.chat.models import ChatAttachment, ChatMessage, ChatThread, ChatThreadMember


def _reply_kind(value: str) -> str:
    kind = (value or "").strip().lower()
    return kind if kind in {"comment", "done", "return", "check", "accepted"} else ""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def existing_by_client(db: Session, client_id: str) -> ChatMessage | None:
    if not client_id:
        return None
    return db.execute(
        select(ChatMessage).where(ChatMessage.client_id == client_id)
    ).scalar_one_or_none()


def _adopt_blank_reply(
    found: ChatMessage, *, reply_label: str, reply_text: str, reply_kind: str
) -> None:
    """Повтор того же client_id дописывает карточку, если первый раз она сохранилась пустой."""
    kind = _reply_kind(reply_kind)
    if not kind or (found.reply_kind or "").strip():
        return
    found.reply_kind = kind
    found.reply_label = (reply_label or "").strip()[:160]
    found.reply_text = (reply_text or "").strip()[:300]


def _replace_open_check(found: ChatMessage, *, sender_id: str, text: str, reply_kind: str) -> None:
    """Повтор того же client_id дописывает итог в уже сохранённую проверку автора.

    Заготовка «Проверяю задачу…» не затирает вердикт, если ответ агента успел
    записаться раньше неё.
    """
    if _reply_kind(reply_kind) != "check" or found.reply_kind != "check":
        return
    if found.sender_id != sender_id or found.deleted_at is not None:
        return
    body = (text or "").strip()
    if not body:
        return
    current = decrypt_text(found.text or "").strip()
    if body.startswith("Проверяю задачу") and current and not current.startswith("Проверяю задачу"):
        return
    if current == body:
        return
    found.text = encrypt_text(body)
    found.edited_at = _now()


def add_message(
    db: Session,
    *,
    thread: ChatThread,
    sender_id: str,
    text: str,
    client_id: str,
    file_ids: list[str] | None = None,
    reply_label: str = "",
    reply_text: str = "",
    reply_kind: str = "",
    audience_id: str = "",
) -> ChatMessage:
    found = existing_by_client(db, client_id)
    if found is not None:
        _replace_open_check(found, sender_id=sender_id, text=text, reply_kind=reply_kind)
        _adopt_blank_reply(
            found, reply_label=reply_label, reply_text=reply_text, reply_kind=reply_kind
        )
        return found
    member = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == thread.id,
            ChatThreadMember.user_id == sender_id,
        )
    ).scalar_one_or_none()
    if member is None:
        raise PermissionError("Нет доступа к диалогу")
    kind = _reply_kind(reply_kind)
    audience = (audience_id or "").strip()
    if kind != "check" or audience != sender_id:
        audience = ""
    message = ChatMessage(
        id=f"msg-{uuid4().hex[:16]}",
        thread_id=thread.id,
        sender_id=sender_id,
        text=encrypt_text((text or "").strip()),
        client_id=client_id,
        created_at=_now(),
        reply_label=(reply_label or "").strip()[:160],
        reply_text=(reply_text or "").strip()[:300],
        reply_kind=kind,
        audience_id=audience,
    )
    db.add(message)
    if not audience:
        thread.last_message_at = message.created_at
    db.flush()
    for file_id in file_ids or []:
        stored = take_staging(sender_id, file_id, message.id)
        if stored is None:
            continue
        db.add(
            ChatAttachment(
                id=stored["id"],
                message_id=message.id,
                filename=stored["filename"],
                mime=stored["mime"],
                size=stored["size"],
                storage_path=stored["storage_path"],
            )
        )
    member.last_read_at = message.created_at
    return message


def _own_message(db: Session, message_id: str, user_id: str) -> ChatMessage:
    message = db.get(ChatMessage, message_id) if message_id else None
    if message is None or message.deleted_at is not None:
        raise ValueError("Сообщение не найдено")
    if message.sender_id != user_id:
        raise PermissionError("Изменять и удалять можно только свои сообщения")
    return message


def edit_message(db: Session, *, message_id: str, user_id: str, text: str) -> ChatMessage:
    message = _own_message(db, message_id, user_id)
    body = (text or "").strip()
    if not body:
        raise ValueError("Пустой текст: чтобы убрать сообщение, удалите его")
    message.text = encrypt_text(body)
    message.edited_at = _now()
    return message


def delete_message(db: Session, *, message_id: str, user_id: str) -> ChatMessage:
    message = _own_message(db, message_id, user_id)
    message.text = encrypt_text("")
    message.deleted_at = _now()
    return message


def mark_read(db: Session, thread_id: str, user_id: str) -> ChatThreadMember:
    member = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == thread_id,
            ChatThreadMember.user_id == user_id,
        )
    ).scalar_one_or_none()
    if member is None:
        raise PermissionError("Нет доступа к диалогу")
    member.last_read_at = _now()
    return member


def member_ids(db: Session, thread_id: str) -> list[str]:
    rows = db.execute(
        select(ChatThreadMember.user_id).where(ChatThreadMember.thread_id == thread_id)
    ).all()
    return [str(row[0]) for row in rows]


def receipt_for(db: Session, message: ChatMessage, viewer_id: str) -> str:
    if message.sender_id != viewer_id:
        return "received"
    others = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == message.thread_id,
            ChatThreadMember.user_id != message.sender_id,
        )
    ).scalars().all()
    if not others:
        return "delivered"
    created = message.created_at
    if any(m.last_read_at is not None and m.last_read_at >= created for m in others):
        return "read"
    return "delivered"
