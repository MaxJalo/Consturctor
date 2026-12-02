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
from app.modules.chat.queries import list_messages, list_my_support_tickets, list_support_tickets, list_threads
from app.modules.chat.support.admins import (
    is_default_assignee,
    is_named_support_admin,
    is_support_executor,
    is_support_lead,
    normalize_category,
)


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


def test_ticket_does_not_require_a_screenshot(db: Session) -> None:
    events = handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "author",
            "kind": "support",
            "category": "wish",
            "subject": "Без снимка",
            "client_id": "no-shot",
            "text": "Добавьте поле",
        },
    )
    db.commit()
    assert events[0]["thread_id"]


def test_admin_names_cover_both_spellings() -> None:
    assert is_named_support_admin("Мангсарян Давид Каренович")
    assert is_named_support_admin("Мангасарян Давид Каренович")
    assert is_named_support_admin("Карташова Анастасия Эдуардовна")
    assert is_named_support_admin("Жалыбин Максим Дмитриевич")
    assert not is_named_support_admin("Карташова Анна Сергеевна")
    assert is_default_assignee("Мангасарян Давид Каренович")
    assert is_support_lead(AppUser(id="x", fio="Мангасарян Давид Каренович", position=""))
    assert is_support_executor(AppUser(id="y", fio="Карташова Анастасия Эдуардовна", position=""))
    assert is_support_lead(AppUser(id="h", fio="Новый Руководитель", position="Руководитель сектора ИИ"))
    assert not is_support_lead(AppUser(id="p", fio="Новый Инженер", position="Промпт-инженер"))
    assert is_support_executor(AppUser(id="p2", fio="Новый Инженер", position="Промпт-инженер"))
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
    assert list_messages(db, "max", first)[-1]["text"] == "Нужна тёмная тема"
    with pytest.raises(ValueError):
        handle_command(db, {"type": "ticket_confirm", "user_id": "author", "ticket_id": wish["id"]})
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
    assert list_messages(db, "author", first)[-1]["text"] == "Нужна тёмная тема"


def test_description_stays_on_the_opening_message(db: Session) -> None:
    thread_id = _send(db, category="bug", subject="Кнопка", text="Кнопка не нажимается", client_id="desc")
    handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "david",
            "thread_id": thread_id,
            "client_id": "later",
            "text": "исправьте пжжпжж",
        },
    )
    db.commit()
    ticket = next(item for item in list_support_tickets(db, "david", "all") if item["subject"] == "Кнопка")
    assert ticket["preview"] == "Кнопка не нажимается"


def test_author_sees_an_unread_reply_on_the_ticket(db: Session) -> None:
    thread_id = _send(db, category="wish", subject="Поле", text="Добавьте поле", client_id="author-alert")
    own = next(item for item in list_my_support_tickets(db, "author") if item["thread_id"] == thread_id)
    assert own["unread"] == 0
    handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "nastya",
            "thread_id": thread_id,
            "client_id": "reply-author",
            "text": "Сделаем",
        },
    )
    db.commit()
    fresh = next(item for item in list_my_support_tickets(db, "author") if item["thread_id"] == thread_id)
    assert fresh["unread"] >= 1
    handle_command(db, {"type": "mark_read", "user_id": "author", "thread_id": thread_id})
    db.commit()
    seen = next(item for item in list_my_support_tickets(db, "author") if item["thread_id"] == thread_id)
    assert seen["unread"] == 0


def test_admins_get_an_unread_support_chat(db: Session) -> None:
    thread_id = _send(db, category="bug", subject="Сигнал", text="Не открывается окно", client_id="alert")
    item = next(row for row in list_threads(db, "nastya") if row["id"] == thread_id)
    assert item["unread"] >= 1
    assert item["title"] == "Сотрудник Тест Тестович"
    assert item["position"] == "Сигнал"
    handle_command(db, {"type": "mark_read", "user_id": "nastya", "thread_id": thread_id})
    db.commit()
    seen = next(row for row in list_threads(db, "nastya") if row["id"] == thread_id)
    assert seen["unread"] == 0
    david = db.execute(
        select(ChatThreadMember).where(
            ChatThreadMember.thread_id == thread_id,
            ChatThreadMember.user_id == "david",
        )
    ).scalar_one()
    db.delete(david)
    db.commit()
    again = next(row for row in list_threads(db, "david") if row["id"] == thread_id)
    assert again["unread"] >= 1
    handle_command(db, {"type": "mark_read", "user_id": "david", "thread_id": thread_id})
    db.commit()
    quiet = next(row for row in list_threads(db, "david") if row["id"] == thread_id)
    assert quiet["unread"] == 0


def test_sector_head_reassigns_and_prompt_engineer_only_claims(db: Session) -> None:
    db.add_all(
        [
            AppUser(id="head", fio="Новый Руководитель Сектора", position="Руководитель сектора ИИ", is_support=True),
            AppUser(id="prompt", fio="Новый Промпт Инженер", position="Промпт-инженер", is_support=True),
        ]
    )
    db.commit()
    _send(db, category="bug", text="кнопка не нажимается", client_id="role", subject="Кнопка")
    ticket = next(item for item in list_support_tickets(db, "prompt", "all") if item["subject"] == "Кнопка")
    with pytest.raises(PermissionError):
        handle_command(
            db,
            {"type": "ticket_assign", "user_id": "prompt", "ticket_id": ticket["id"], "assigned_to": "kartashova"},
        )
    handle_command(db, {"type": "ticket_assign", "user_id": "prompt", "ticket_id": ticket["id"]})
    db.commit()
    row = db.get(ChatSupportTicket, ticket["id"])
    assert row is not None and row.assigned_to == "prompt"
    handle_command(
        db,
        {"type": "ticket_assign", "user_id": "head", "ticket_id": ticket["id"], "assigned_to": "zhalybin"},
    )
    db.commit()
    db.refresh(row)
    assert row.assigned_to == "max"


def test_ticket_keeps_product_origin(db: Session) -> None:
    handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "author",
            "kind": "support",
            "category": "bug",
            "origin": "orchestrator",
            "subject": "Из оркестратора",
            "client_id": "orch-origin",
            "text": "кнопка не та",
        },
    )
    handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "author",
            "kind": "support",
            "category": "wish",
            "origin": "constructor",
            "subject": "Из конструктора",
            "client_id": "con-origin",
            "text": "нужен фильтр",
        },
    )
    db.commit()
    tickets = list_support_tickets(db, "nastya", "all")
    by_subject = {item["subject"]: item["origin"] for item in tickets}
    assert by_subject["Из оркестратора"] == "orchestrator"
    assert by_subject["Из конструктора"] == "constructor"


def test_author_sets_desired_due_date(db: Session) -> None:
    from datetime import date, timedelta

    due = (date.today() + timedelta(days=4)).isoformat()
    handle_command(
        db,
        {
            "type": "send_message",
            "user_id": "author",
            "kind": "support",
            "category": "wish",
            "subject": "К сроку",
            "client_id": "due",
            "text": "нужно к пятнице",
            "file_ids": ["shot"],
            "due_on": due,
        },
    )
    db.commit()
    mine = list_my_support_tickets(db, "author")
    saved = next(item for item in mine if item["subject"] == "К сроку")
    assert saved["due_on"] == due
    with pytest.raises(ValueError):
        handle_command(
            db,
            {
                "type": "send_message",
                "user_id": "author",
                "kind": "support",
                "category": "bug",
                "subject": "Вчера",
                "client_id": "past",
                "text": "уже прошло",
                "file_ids": ["shot"],
                "due_on": (date.today() - timedelta(days=1)).isoformat(),
            },
        )


def test_lead_rejects_new_ticket(db: Session) -> None:
    _send(db, category="bug", text="падает при сохранении", client_id="reject", subject="Сохранение")
    ticket = next(item for item in list_support_tickets(db, "david", "all") if item["subject"] == "Сохранение")
    assert ticket["priority"] == "low"
    with pytest.raises(PermissionError):
        handle_command(db, {"type": "ticket_reject", "user_id": "stranger", "ticket_id": ticket["id"]})
    handle_command(db, {"type": "ticket_reject", "user_id": "nastya", "ticket_id": ticket["id"]})
    db.commit()
    row = db.get(ChatSupportTicket, ticket["id"])
    assert row is not None and row.status == "rejected"


def test_priority_by_position_and_bug_age() -> None:
    from datetime import datetime, timedelta, timezone

    from app.modules.chat.support.priority import support_priority

    now = datetime(2026, 11, 30, 9, tzinfo=timezone.utc)
    today = now
    two_days = now - timedelta(days=2)
    five_days = now - timedelta(days=5)

    def level(position: str, category: str, queued: datetime, status: str = "queued", closed: datetime | None = None) -> str:
        return support_priority(
            position=position,
            category=category,
            status=status,
            queued_at=queued,
            closed_at=closed,
            now=now,
        )

    assert level("Генеральный директор", "bug", today) == "high"
    assert level("Руководитель сектора ИИ", "bug", today) == "medium"
    assert level("Начальник отдела", "wish", five_days) == "medium"
    assert level("Промпт-инженер", "bug", today) == "low"
    assert level("Промпт-инженер", "bug", two_days) == "medium"
    assert level("Руководитель отдела", "bug", two_days) == "high"
    assert level("Промпт-инженер", "bug", five_days) == "high"
    assert level("Промпт-инженер", "wish", five_days) == "low"
    assert level("Промпт-инженер", "bug", five_days, status="done", closed=five_days) == "low"
