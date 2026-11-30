"""Заявки поддержки конструктора: вкладки, очередь и назначение."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.user import AppUser
from app.modules.chat.handler import handle_command
from app.modules.chat.models import (
    ChatAttachment,
    ChatMessage,
    ChatSupportTicket,
    ChatThread,
    ChatThreadMember,
)
from app.modules.chat.queries import list_messages, list_my_support_tickets, list_support_tickets
from app.modules.chat.support.admins import is_default_assignee, is_named_support_admin, normalize_category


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
            ChatSupportTicket.__table__,
        ],
    )
    with Session(engine) as session:
        session.add_all(
            [
                AppUser(id="author", fio="Сотрудник Тест Тестович"),
                AppUser(id="david", fio="Мангсарян Давид Каренович", is_support=True),
                AppUser(id="nastya", fio="Карташова Анастасия Эдуардовна", is_support=True),
                AppUser(id="max", fio="Жалыбин Максим Дмитриевич", is_support=True),
                AppUser(id="stranger", fio="Петров Пётр Петрович"),
            ]
        )
        session.commit()
        yield session


def _send(db: Session, *, category: str, text: str, client_id: str, subject: str) -> str:
    events = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "author",
            "kind": "support",
            "category": category,
            "subject": subject,
            "client_id": client_id,
            "text": text,
            "file_ids": ["shot"],
        },
    )
    db.commit()
    return str(events[0]["thread_id"])


def test_admin_names_cover_both_spellings() -> None:
    assert is_named_support_admin("Мангсарян Давид Каренович")
    assert is_named_support_admin("Мангасарян Давид Каренович")
    assert is_named_support_admin("Карташова Анастасия Эдуардовна")
    assert is_named_support_admin("Жалыбин Максим Дмитриевич")
    assert not is_named_support_admin("Карташова Анна Сергеевна")
    assert is_default_assignee("Мангасарян Давид Каренович")
    assert normalize_category("Пожелания") == "wish"
    assert normalize_category("Ошибки") == "bug"


def test_each_request_is_its_own_ticket(db: Session) -> None:
    first = _send(db, category="wish", subject="Тёмная тема", text="Нужна тёмная тема", client_id="w1")
    second = _send(db, category="wish", subject="Крупный шрифт", text="И крупнее шрифт", client_id="w2")
    bug = _send(db, category="bug", subject="Кнопка", text="Кнопка не нажимается", client_id="b1")
    assert len({first, second, bug}) == 3

    with pytest.raises(ValueError):
        handle_command(
            db,
            {
                "type": "send_message",
                "user_id": "author",
                "kind": "support",
                "category": "bug",
                "client_id": "empty",
                "text": "без темы",
                "file_ids": ["shot"],
            },
        )

    mine = list_my_support_tickets(db, "author")
    wishes = [item for item in mine if item["category"] == "wish"]
    assert [item["subject"] for item in wishes] == ["Крупный шрифт", "Тёмная тема"]
    assert wishes[0]["status"] == "queued"
    assert "шрифт" in wishes[0]["preview"]

    tickets = list_support_tickets(db, "nastya", "all")
    wish = next(item for item in tickets if item["subject"] == "Тёмная тема")
    with pytest.raises(PermissionError):
        handle_command(db, {"type": "ticket_assign", "user_id": "author", "ticket_id": wish["id"]})

    handle_command(db, {"type": "ticket_assign", "user_id": "nastya", "ticket_id": wish["id"]})
    db.commit()
    claimed = db.get(ChatSupportTicket, wish["id"])
    assert claimed is not None
    assert claimed.status == "assigned"
    assert claimed.assigned_to == "nastya"

    with pytest.raises(PermissionError):
        handle_command(
            db,
            {"type": "ticket_assign", "user_id": "nastya", "ticket_id": wish["id"], "assigned_to": "default"},
        )
    with pytest.raises(PermissionError):
        handle_command(
            db,
            {"type": "ticket_assign", "user_id": "max", "ticket_id": wish["id"], "assigned_to": "david"},
        )

    handle_command(
        db,
        {"type": "ticket_assign", "user_id": "david", "ticket_id": wish["id"], "assigned_to": "kartashova"},
    )
    db.commit()
    db.refresh(claimed)
    assert claimed.assigned_to == "nastya"
    handle_command(
        db,
        {"type": "ticket_assign", "user_id": "david", "ticket_id": wish["id"], "assigned_to": "default"},
    )
    db.commit()
    db.refresh(claimed)
    assert claimed.assigned_to == "david"
    desk = list_support_tickets(db, "max", "all")
    row = next(item for item in desk if item["id"] == wish["id"])
    assert row["assignee_fio"] == "Мангсарян Давид Каренович"

    with pytest.raises(PermissionError):
        handle_command(db, {"type": "ticket_done", "user_id": "author", "ticket_id": wish["id"]})
    handle_command(db, {"type": "ticket_done", "user_id": "david", "ticket_id": wish["id"]})
    db.commit()
    db.refresh(claimed)
    assert claimed.status == "done"

    with pytest.raises(PermissionError):
        handle_command(db, {"type": "ticket_confirm", "user_id": "nastya", "ticket_id": wish["id"]})
    handle_command(db, {"type": "ticket_confirm", "user_id": "author", "ticket_id": wish["id"]})
    db.commit()
    db.refresh(claimed)
    assert claimed.status == "confirmed"
    assert list_messages(db, "max", first)[-1]["text"] == "Нужна тёмная тема"
    with pytest.raises(ValueError):
        handle_command(
            db,
            {
                "type": "send_message",
                "user_id": "author",
                "thread_id": first,
                "client_id": "after",
                "text": "ещё сообщение",
            },
        )
