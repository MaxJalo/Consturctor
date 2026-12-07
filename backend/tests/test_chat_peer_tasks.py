"""Задачи в шапке личного чата."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.modules.chat.models import ChatPeerTask
from app.modules.chat.peer_tasks import (
    assignment_lines_for,
    change_peer_task_due,
    close_peer_task,
    iso_day,
    list_peer_tasks,
    remember_executor_tasks,
)
from app.services.assignment_docflow_tasks import open_execution_id, performer_has_open_execution
from app.services.erp_assignments import build_line_due_args
from app.services.meeting_protocol_write import _protocol_chat_tasks


def test_assignment_line_keeps_measure_and_due() -> None:
    rows = assignment_lines_for(
        {
            "ОЧем": "Справка",
            "СрокПолногоУстраненияНарушений": "0001-01-01T00:00:00",
            "Поручения": [
                {
                    "LineNumber": "2",
                    "Мероприятие": "Собрать цифры",
                    "ОтветственноеЛицо_Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                    "СрокИсполнения": "2026-11-20T23:59:59",
                }
            ],
        },
        "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        ref_key="doc-1",
        number="АСТ00-00012",
    )
    assert rows == [
        {
            "source_key": "assignment:doc-1:2",
            "text": "Собрать цифры",
            "due": "2026-11-20",
        }
    ]
    assert iso_day("0001-01-01T00:00:00") == ""


def test_assignment_without_lines_uses_topic() -> None:
    rows = assignment_lines_for(
        {"ОЧем": "Подготовить справку", "СрокПолногоУстраненияНарушений": "2026-12-01"},
        "customer",
        ref_key="",
        number="АСТ00-00003",
    )
    assert rows == [
        {"source_key": "assignment:АСТ00-00003:header", "text": "Подготовить справку", "due": "2026-12-01"}
    ]


def test_protocol_chat_row_uses_executor_name() -> None:
    rows = _protocol_chat_tasks(
        [{"text": "Прислать отчёт", "executor": "Карташова Анастасия Эдуардовна", "due": "2026-11-06", "line": "3"}],
        ref_key="proto-1",
        bucket="task",
    )
    assert rows == [
        {
            "source_key": "protocol:proto-1:task:3",
            "text": "Прислать отчёт",
            "due": "2026-11-06",
            "executor": "Карташова Анастасия Эдуардовна",
        }
    ]


def test_chat_waits_for_open_execution_task() -> None:
    standing = {
        "open_execute_task_id": "task-1",
        "history": [{"task_id": "task-1", "kind": "execute", "performer": "Карташова Анастасия Эдуардовна"}],
    }
    closed = {
        "open_execute_task_id": "",
        "history": [{"task_id": "task-1", "kind": "execute", "performer": "Карташова Анастасия Эдуардовна"}],
    }
    other = {
        "open_execute_task_id": "task-2",
        "history": [{"task_id": "task-2", "kind": "execute", "performer": "Жалыбин Максим Дмитриевич"}],
    }
    assert open_execution_id([standing], "Карташова Анастасия Эдуардовна") == "task-1"
    assert performer_has_open_execution([standing], "Карташова Анастасия Эдуардовна")
    assert not performer_has_open_execution([closed], "Карташова Анастасия Эдуардовна")
    assert not performer_has_open_execution([other], "Карташова Анастасия Эдуардовна")


def test_remember_skips_author_and_saves_executor(monkeypatch) -> None:
    saved: list[dict] = []

    def resolve(fio: str):
        if fio == "Карташова Анастасия Эдуардовна":
            return SimpleNamespace(id="karta", fio=fio), []
        return None, []

    monkeypatch.setattr("app.modules.chat.agent_messages.resolve_recipient", resolve)
    monkeypatch.setattr("app.modules.chat.peer_tasks._drop_other_recipients", lambda **kwargs: None)
    monkeypatch.setattr(
        "app.modules.chat.peer_tasks.save_peer_tasks",
        lambda **kwargs: saved.append(kwargs) or 1,
    )

    names = remember_executor_tasks(
        sender_user_id="ilch",
        sender_fio="Ильченко Екатерина Александровна",
        kind="protocol",
        number="ПСД-1",
        tasks=[
            {
                "source_key": "protocol:1:task:1",
                "text": "Своя задача",
                "due": "2026-11-01",
                "executor": "Ильченко Екатерина Александровна",
            },
            {
                "source_key": "protocol:1:task:2",
                "text": "Прислать отчёт",
                "due": "2026-11-06T23:59:59",
                "executor": "Карташова Анастасия Эдуардовна",
            },
        ],
        replace_prefix="protocol:1:task:",
    )

    assert names == ["Карташова Анастасия Эдуардовна"]
    assert saved == [
        {
            "sender_user_id": "ilch",
            "recipient_user_id": "karta",
            "kind": "protocol",
            "number": "ПСД-1",
            "tasks": [{"source_key": "protocol:1:task:2", "text": "Прислать отчёт", "due": "2026-11-06"}],
            "replace_prefix": "protocol:1:task:",
        }
    ]


REF = "0c8be0d6-d9bc-11f1-98bd-6cb31113810e"


@pytest.fixture()
def db() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine, tables=[ChatPeerTask.__table__])
    with Session(engine) as session:
        yield session


def _mute_onec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.modules.chat.peer_tasks.promote_assignment_tasks", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.modules.chat.peer_tasks.remember_execution_ids", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.modules.chat.peer_tasks.retire_deleted_assignments", lambda *args, **kwargs: [])


def test_author_and_executor_see_the_same_open_task(monkeypatch: pytest.MonkeyPatch, db: Session) -> None:
    _mute_onec(monkeypatch)
    db.add(
        ChatPeerTask(
            id="cpt-1",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:1",
            text="Провести анализ",
            due="2026-11-13",
            number="АСТ00-00123",
            issued=True,
            done=False,
            docflow_task_id="task-1",
        )
    )
    db.commit()

    author = list_peer_tasks(db, "author", "exec")
    executor = list_peer_tasks(db, "exec", "author")

    assert [row["role"] for row in author] == ["author"]
    assert [row["role"] for row in executor] == ["executor"]
    assert author[0]["text"] == executor[0]["text"] == "Провести анализ"
    assert author[0]["reported"] is False
    assert list_peer_tasks(db, "author", "other") == []


def test_author_review_list_keeps_reported_task(monkeypatch: pytest.MonkeyPatch, db: Session) -> None:
    _mute_onec(monkeypatch)
    db.add(
        ChatPeerTask(
            id="cpt-done",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:1",
            text="Провести анализ",
            due="2026-11-13",
            number="АСТ00-00123",
            issued=True,
            done=True,
            closed=False,
        )
    )
    db.commit()

    author = list_peer_tasks(db, "author", "exec")
    executor = list_peer_tasks(db, "exec", "author")
    assert [(row["id"], row["reported"]) for row in author] == [("cpt-done", True)]
    assert executor == []


def test_reported_due_skips_closed_docflow_task(monkeypatch: pytest.MonkeyPatch, db: Session) -> None:
    calls: list[str] = []
    monkeypatch.setattr("app.modules.chat.peer_tasks._shift_docflow", lambda *args, **kwargs: calls.append("docflow"))
    monkeypatch.setattr("app.modules.chat.peer_tasks._shift_assignment", lambda *args, **kwargs: calls.append("assignment"))
    monkeypatch.setattr("app.modules.chat.peer_tasks._push", lambda *args, **kwargs: None)
    db.add(
        ChatPeerTask(
            id="cpt-done",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:1",
            text="Провести анализ",
            due="2026-11-13",
            number="АСТ00-00123",
            issued=True,
            done=True,
            closed=False,
            docflow_task_id="task-1",
        )
    )
    db.commit()

    result = change_peer_task_due(db, "author", "cpt-done", "2026-12-01", session={})
    assert result["due"] == "2026-12-01"
    assert calls == ["assignment"]


def test_author_close_hides_the_task_for_both(monkeypatch: pytest.MonkeyPatch, db: Session) -> None:
    _mute_onec(monkeypatch)
    monkeypatch.setattr("app.modules.chat.peer_tasks._push", lambda *args, **kwargs: None)
    db.add(
        ChatPeerTask(
            id="cpt-1",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:1",
            text="Провести анализ",
            due="2026-11-13",
            number="АСТ00-00123",
            issued=True,
            done=False,
            docflow_task_id="task-1",
        )
    )
    db.commit()

    with pytest.raises(PermissionError):
        close_peer_task(db, "exec", "cpt-1")
    close_peer_task(db, "author", "cpt-1")

    assert list_peer_tasks(db, "author", "exec") == []
    assert list_peer_tasks(db, "exec", "author") == []


def test_only_author_can_move_due(monkeypatch: pytest.MonkeyPatch, db: Session) -> None:
    calls: list[str] = []
    monkeypatch.setattr("app.modules.chat.peer_tasks._shift_docflow", lambda *args, **kwargs: calls.append("docflow"))
    monkeypatch.setattr("app.modules.chat.peer_tasks._shift_assignment", lambda *args, **kwargs: calls.append("assignment"))
    monkeypatch.setattr("app.modules.chat.peer_tasks._push", lambda *args, **kwargs: None)
    db.add(
        ChatPeerTask(
            id="cpt-1",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:1",
            text="Провести анализ",
            due="2026-11-13",
            number="АСТ00-00123",
            issued=True,
            done=False,
            docflow_task_id="task-1",
        )
    )
    db.commit()

    with pytest.raises(PermissionError):
        change_peer_task_due(db, "exec", "cpt-1", "2026-12-01")

    result = change_peer_task_due(db, "author", "cpt-1", "2026-12-01", session={"fio": "Автор"})
    assert result["due"] == "2026-12-01"
    assert calls == ["docflow", "assignment"]
    assert db.get(ChatPeerTask, "cpt-1").due == "2026-12-01"


def test_line_due_keeps_the_other_measure() -> None:
    args = build_line_due_args(
        {
            "Ref_Key": REF,
            "Поручения": [
                {
                    "LineNumber": "1",
                    "Мероприятие": "Первая",
                    "ОтветственноеЛицо_Key": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    "СрокИсполнения": "2026-11-01T23:59:59",
                },
                {
                    "LineNumber": "2",
                    "Мероприятие": "Вторая",
                    "ОтветственноеЛицо_Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                    "СрокИсполнения": "2026-11-20T23:59:59",
                },
            ],
        },
        line_no="2",
        due="2026-12-01",
    )
    assert args["action"] == "update_due"
    assert args["due"] == "2026-12-01"
    assert args["final_report_date"] == "2026-12-01"
    assert args["lines"][0]["due"] == "2026-11-01"
    assert args["lines"][1]["due"] == "2026-12-01"
    assert args["lines"][1]["text"] == "Вторая"


def _two_measures(header: str) -> dict:
    return {
        "Ref_Key": REF,
        "СрокПолногоУстраненияНарушений": header,
        "Поручения": [
            {
                "LineNumber": "1",
                "Мероприятие": "Первая",
                "ОтветственноеЛицо_Key": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "СрокИсполнения": "2026-12-03T23:59:59",
            },
            {
                "LineNumber": "2",
                "Мероприятие": "Вторая",
                "ОтветственноеЛицо_Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                "СрокИсполнения": "2026-12-10T23:59:59",
            },
        ],
    }


def test_transfer_before_latest_keeps_assignment_due() -> None:
    args = build_line_due_args(_two_measures("2026-12-10T00:00:00"), line_no="1", due="2026-12-05")

    assert "due" not in args
    assert "final_report_date" not in args
    assert args["lines"][0]["due"] == "2026-12-05"
    assert args["lines"][1]["due"] == "2026-12-10"


def test_transfer_past_latest_raises_assignment_due() -> None:
    args = build_line_due_args(_two_measures("2026-12-10T00:00:00"), line_no="1", due="2026-12-12")

    assert args["due"] == "2026-12-12"
    assert args["final_report_date"] == "2026-12-12"
    assert args["lines"][0]["due"] == "2026-12-12"
    assert args["lines"][1]["due"] == "2026-12-10"


def test_transfer_does_not_shorten_a_later_assignment_due() -> None:
    args = build_line_due_args(_two_measures("2026-12-20T00:00:00"), line_no="1", due="2026-12-15")

    assert "due" not in args
    assert "final_report_date" not in args
    assert args["lines"][0]["due"] == "2026-12-15"
