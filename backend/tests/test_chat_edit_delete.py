"""Chat: editing and deleting own messages; agent direct messages."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.user import AppUser
from app.modules.chat import agent_messages
from app.modules.chat.handler import handle_command
from app.modules.chat.models import ChatAttachment, ChatMessage, ChatThread, ChatThreadMember
from app.modules.chat.queries import list_messages, list_threads


@pytest.fixture()
def db() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(
        engine,
        tables=[
            AppUser.__table__,
            ChatThread.__table__,
            ChatThreadMember.__table__,
            ChatMessage.__table__,
            ChatAttachment.__table__,
        ],
    )
    with Session(engine) as session:
        session.add_all([AppUser(id="u1", fio="Иванов Иван Иванович"), AppUser(id="u2", fio="Петров Пётр")])
        session.commit()
        yield session


def _send(db: Session, text: str = "Привет") -> str:
    events = handle_command(
        db, {"type": "send_message", "user_id": "u1", "peer_id": "u2", "client_id": f"c-{text}", "text": text}
    )
    db.commit()
    return events[0]["message"]["id"]


def test_author_edits_message_and_members_get_event(db: Session) -> None:
    message_id = _send(db)

    events = handle_command(db, {"type": "edit_message", "user_id": "u1", "message_id": message_id, "text": "Исправлено"})
    db.commit()

    assert events[0]["type"] == "chat_message_updated"
    assert set(events[0]["user_ids"]) == {"u1", "u2"}
    assert events[0]["text"] == "Исправлено"
    row = list_messages(db, "u2", events[0]["thread_id"])[0]
    assert row["text"] == "Исправлено"
    assert row["edited_at"] is not None
    assert row["deleted"] is False


def test_author_deletes_message_it_disappears_from_preview_and_unread(db: Session) -> None:
    message_id = _send(db, "Секрет")

    events = handle_command(db, {"type": "delete_message", "user_id": "u1", "message_id": message_id})
    db.commit()

    assert events[0]["type"] == "chat_message_deleted"
    row = list_messages(db, "u2", events[0]["thread_id"])[0]
    assert row["deleted"] is True
    assert row["text"] == ""
    assert row["attachments"] == []
    thread = next(item for item in list_threads(db, "u2") if item["id"] == events[0]["thread_id"])
    assert thread["preview"] == ""
    assert thread["unread"] == 0


def test_only_author_can_edit_or_delete(db: Session) -> None:
    message_id = _send(db)

    with pytest.raises(PermissionError):
        handle_command(db, {"type": "edit_message", "user_id": "u2", "message_id": message_id, "text": "Чужое"})
    with pytest.raises(PermissionError):
        handle_command(db, {"type": "delete_message", "user_id": "u2", "message_id": message_id})


def test_deleted_message_cannot_be_edited_and_empty_edit_is_rejected(db: Session) -> None:
    message_id = _send(db)

    with pytest.raises(ValueError):
        handle_command(db, {"type": "edit_message", "user_id": "u1", "message_id": message_id, "text": "  "})
    handle_command(db, {"type": "delete_message", "user_id": "u1", "message_id": message_id})
    with pytest.raises(ValueError):
        handle_command(db, {"type": "edit_message", "user_id": "u1", "message_id": message_id, "text": "Снова"})


def test_check_result_is_visible_only_to_the_author(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.chat.peer_tasks.promote_assignment_tasks", lambda *_args, **_kwargs: None)
    public = handle_command(
        db,
        {"type": "send_message", "user_id": "u1", "peer_id": "u2", "client_id": "public-1", "text": "Привет"},
    )
    db.commit()
    thread_id = public[0]["thread_id"]
    stamp = db.get(ChatThread, thread_id).last_message_at

    events = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u1",
            "peer_id": "u2",
            "client_id": "check-1",
            "text": "АСТ00-00123 — Можно закрывать",
            "reply_label": "Поручение АСТ00-00123",
            "reply_text": "Провести анализ",
            "reply_kind": "check",
            "private": True,
        },
    )
    db.commit()

    assert events[0]["user_ids"] == ["u1"]
    assert events[0]["message"]["reply_kind"] == "check"
    thread = db.get(ChatThread, thread_id)
    db.refresh(thread)
    assert thread.last_message_at == stamp

    author = list_messages(db, "u1", thread_id)
    peer = list_messages(db, "u2", thread_id)
    assert any(row["reply_kind"] == "check" and "Можно закрывать" in row["text"] for row in author)
    assert all(row["reply_kind"] != "check" for row in peer)
    assert all("Можно закрывать" not in row["text"] for row in peer)

    author_thread = next(item for item in list_threads(db, "u1") if item["id"] == thread_id)
    peer_thread = next(item for item in list_threads(db, "u2") if item["id"] == thread_id)
    assert "Можно закрывать" in author_thread["preview"]
    assert peer_thread["preview"] == "Привет"
    assert peer_thread["unread"] == 1
    assert author_thread["unread"] == 0

    edited = handle_command(
        db,
        {
            "type": "edit_message",
            "user_id": "u1",
            "message_id": events[0]["message"]["id"],
            "text": "Уточнение для автора",
        },
    )
    assert edited[0]["user_ids"] == ["u1"]

    done = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u1",
            "peer_id": "u2",
            "client_id": "done-public",
            "text": "задача исполнена",
            "reply_kind": "done",
            "private": True,
        },
    )
    db.commit()
    assert set(done[0]["user_ids"]) == {"u1", "u2"}
    assert any(row["text"] == "задача исполнена" for row in list_messages(db, "u2", thread_id))


def test_repeat_send_fills_a_blank_task_card(db: Session) -> None:
    handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u2",
            "peer_id": "u1",
            "client_id": "done-task",
            "text": "отчет во вложении\nФайл: Отчет.docx",
        },
    )
    db.commit()
    events = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u2",
            "peer_id": "u1",
            "client_id": "done-task",
            "text": "отчет во вложении\nФайл: Отчет.docx",
            "reply_label": "Поручение АСТ00-00127 · до 20.11.2026",
            "reply_text": "Предоставить отчет",
            "reply_kind": "done",
        },
    )
    db.commit()
    message = events[0]["message"]
    assert message["reply_kind"] == "done"
    assert message["reply_label"] == "Поручение АСТ00-00127 · до 20.11.2026"
    assert message["reply_text"] == "Предоставить отчет"
    stored = db.query(ChatMessage).filter(ChatMessage.client_id == "done-task").one()
    assert stored.reply_kind == "done"


def test_returning_to_chat_keeps_the_check_and_then_its_verdict(db: Session) -> None:
    started = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u1",
            "peer_id": "u2",
            "client_id": "check-run",
            "text": "Проверяю задачу…",
            "reply_label": "Поручение АСТ00-00124",
            "reply_text": "Создать отчет",
            "reply_kind": "check",
            "private": True,
        },
    )
    db.commit()
    thread_id = started[0]["thread_id"]
    again = list_messages(db, "u1", thread_id)
    assert any(row["text"] == "Проверяю задачу…" and row["reply_kind"] == "check" for row in again)
    assert all(row["reply_kind"] != "check" for row in list_messages(db, "u2", thread_id))

    finished = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u1",
            "peer_id": "u2",
            "client_id": "check-run",
            "text": "Отчёт за неделю есть, можно принимать.",
            "reply_label": "Поручение АСТ00-00124",
            "reply_text": "Создать отчет",
            "reply_kind": "check",
            "private": True,
        },
    )
    db.commit()
    assert finished[0]["message"]["id"] == started[0]["message"]["id"]
    assert finished[0]["user_ids"] == ["u1"]
    author = list_messages(db, "u1", thread_id)
    checks = [row for row in author if row["reply_kind"] == "check"]
    assert len(checks) == 1
    assert checks[0]["text"] == "Отчёт за неделю есть, можно принимать."
    assert all(row["reply_kind"] != "check" for row in list_messages(db, "u2", thread_id))

    late = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "u1",
            "peer_id": "u2",
            "client_id": "check-run",
            "text": "Проверяю задачу…",
            "reply_kind": "check",
            "private": True,
        },
    )
    db.commit()
    assert late[0]["message"]["text"] == "Отчёт за неделю есть, можно принимать."


def test_short_name_form() -> None:
    assert agent_messages._short("Иванов Иван Иванович") == "иванов и.и."
    assert agent_messages._short("Иванов И.И.") == "иванов и.и."


def test_send_direct_message_resolves_fio_and_marks_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict] = []
    recipient = AppUser(id="u2", fio="Петров Пётр")
    monkeypatch.setattr(agent_messages, "resolve_recipient", lambda query: (recipient, []))
    monkeypatch.setattr("app.modules.chat.bus.producer.enqueue_command", lambda cmd: sent.append(cmd) or "id")

    result = agent_messages.send_direct_message("u1", {"fio": "Петров П.", "text": "Не хватает ДДС"})

    assert result["sent"] is True
    assert result["recipient_user_id"] == "u2"
    assert sent[0]["type"] == "send_message"
    assert sent[0]["user_id"] == "u1" and sent[0]["peer_id"] == "u2"
    assert sent[0]["text"] == "[ИИ-агент] Не хватает ДДС"


def test_send_direct_message_reports_unknown_or_self(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_messages, "resolve_recipient", lambda query: (None, ["А Б", "А В"]))
    result = agent_messages.send_direct_message("u1", {"fio": "А", "text": "x"})
    assert result["sent"] is False and "несколькими" in result["note"]

    me = AppUser(id="u1", fio="Иванов Иван Иванович")
    monkeypatch.setattr(agent_messages, "resolve_recipient", lambda query: (me, []))
    result = agent_messages.send_direct_message("u1", {"fio": "Иванов", "text": "x"})
    assert result["sent"] is False and "самому себе" in result["note"]
