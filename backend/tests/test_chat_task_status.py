"""Чат узнаёт из 1С, что поручение вернули или приняли."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.user import AppUser
from app.modules.chat.crypto import decrypt_text
from app.modules.chat.models import ChatMessage, ChatPeerTask, ChatThread, ChatThreadMember
from app.modules.chat.task_status import sync_open_assignment_tasks

REF = "0c8be0d6-d9bc-11f1-98bd-6cb31113810e"
FIO = "Карташова Анастасия Эдуардовна"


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
            ChatPeerTask.__table__,
        ],
    )
    with Session(engine) as session:
        session.add(AppUser(id="exec", fio=FIO))
        session.commit()
        yield session


def _row(*, done: bool = True, closed: bool = False, task_id: str = "old-step") -> ChatPeerTask:
    return ChatPeerTask(
        id="cpt-1",
        recipient_user_id="exec",
        sender_user_id="author",
        kind="assignment",
        source_key=f"assignment:{REF}:1",
        text="Провести анализ рынка конкурентов",
        due="2026-11-13",
        number="АСТ00-00123",
        issued=True,
        done=done,
        closed=closed,
        docflow_task_id=task_id,
    )


def _chain(*, label: str, open_id: str = "", returns: int = 0) -> dict:
    history = []
    if open_id:
        history.append({"task_id": open_id, "kind": "execute", "performer": FIO})
    return {
        "performer": FIO,
        "label": label,
        "returns": returns,
        "open_execute_task_id": open_id,
        "history": history,
    }


def _sync(
    db: Session,
    monkeypatch,
    chains: list[dict],
    *,
    closed_only: bool = False,
    ref: str = REF,
    registers: list[dict] | None = None,
) -> list[list[str]]:
    from app.modules.chat import task_status as status

    calls: list[list[str]] = []
    flags: list[tuple[str, list[dict]]] = []

    def fake(refs: list[str]) -> tuple[dict, str]:
        calls.append(list(refs))
        if closed_only:
            return {}, ""
        return {ref: chains}, ""

    def fake_registers(refs: list[str]) -> dict:
        if registers is None:
            return {}
        return {item: registers for item in refs}

    def fake_flags(ref_key: str, changes: list[dict]) -> int:
        flags.append((ref_key, changes))
        return len(changes)

    status._reflected_measures.clear()
    monkeypatch.setattr("app.modules.chat.task_status.load_chains", fake)
    monkeypatch.setattr("app.modules.chat.task_status.load_protocol_registers", fake_registers)
    monkeypatch.setattr("app.modules.chat.task_status._push", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("app.services.erp_assignments.apply_measure_flags", fake_flags)
    sync_open_assignment_tasks(db)
    _sync.flags = flags
    return calls


def test_rework_with_a_new_execute_task_brings_the_card_back(db: Session, monkeypatch) -> None:
    db.add(_row())
    db.commit()

    _sync(db, monkeypatch, [_chain(label="у исполнителя, не выполнено", open_id="new-step", returns=1)])

    row = db.get(ChatPeerTask, "cpt-1")
    assert row is not None
    assert row.done is False and row.closed is False
    assert row.docflow_task_id == "new-step"
    assert row.status_label == "Возвращено на доработку"


def test_rework_without_a_new_step_still_shows_the_card(db: Session, monkeypatch) -> None:
    db.add(_row())
    db.commit()

    _sync(db, monkeypatch, [_chain(label="возвращено на доработку", returns=1)])

    row = db.get(ChatPeerTask, "cpt-1")
    assert row is not None
    assert row.done is False and row.docflow_task_id == ""
    assert row.status_label == "Возвращено на доработку"


def test_acceptance_is_a_chat_card_for_both_sides(db: Session, monkeypatch) -> None:
    db.add(_row(done=True, task_id="step-1"))
    db.commit()
    chain = _chain(label="принято проверяющим")
    chain["history"] = [
        {"task_id": "step-1", "kind": "execute", "executed": True, "performer": FIO},
        {"task_id": "check-1", "kind": "check", "executed": True, "mark": "ExecutedPositive"},
    ]

    _sync(db, monkeypatch, [chain])

    messages = db.query(ChatMessage).all()
    assert len(messages) == 1
    message = messages[0]
    assert message.sender_id == "author"
    assert message.client_id == "accepted-check-1"
    assert message.reply_kind == "accepted"
    assert message.reply_text == "Провести анализ рынка конкурентов"
    assert message.reply_label == "Поручение АСТ00-00123 · до 13.11.2026"
    assert decrypt_text(message.text) == "Исполнение принято"
    row = db.get(ChatPeerTask, "cpt-1")
    assert row is not None and row.closed is True
    assert _sync.flags
    change = _sync.flags[0][1][0]
    assert _sync.flags[0][0] == REF
    assert change["line"] == "1"
    assert change["sent"] is True and change["completed"] is True and change["confirmed"] is True

    _sync(db, monkeypatch, [chain])
    assert db.query(ChatMessage).count() == 1


def test_already_closed_task_gets_an_acceptance_card(db: Session, monkeypatch) -> None:
    from app.modules.chat.domain.messages import add_message
    from app.modules.chat.domain.threads import open_dm

    db.add(_row(done=True, closed=True, task_id="step-1"))
    thread = open_dm(db, "author", "exec")
    add_message(
        db,
        thread=thread,
        sender_id="exec",
        text="файл во вложении",
        client_id="done-step-1",
        reply_label="Поручение АСТ00-00123 · до 13.11.2026",
        reply_text="Провести анализ рынка конкурентов",
        reply_kind="done",
    )
    db.commit()

    _sync(db, monkeypatch, [], closed_only=True)

    messages = [item for item in db.query(ChatMessage).all() if item.reply_kind == "accepted"]
    assert len(messages) == 1
    assert messages[0].sender_id == "author"
    assert decrypt_text(messages[0].text) == "Исполнение принято"
    assert _sync.flags and _sync.flags[0][1][0]["confirmed"] is True

    _sync(db, monkeypatch, [], closed_only=True)
    assert len([item for item in db.query(ChatMessage).all() if item.reply_kind == "accepted"]) == 1


def test_accepted_task_is_closed_and_not_polled_again(db: Session, monkeypatch) -> None:
    db.add(_row())
    db.commit()

    _sync(db, monkeypatch, [_chain(label="принято проверяющим")])
    row = db.get(ChatPeerTask, "cpt-1")
    assert row is not None and row.closed is True and row.done is True

    calls = _sync(db, monkeypatch, [_chain(label="принято проверяющим")])
    assert calls == []


def test_execution_in_1c_posts_a_done_card_and_does_not_repeat_it(db: Session, monkeypatch) -> None:
    db.add(_row(done=False, task_id="step-1"))
    db.commit()
    comment = "Анализ рынка.\n\n«Лента» забирает крупные закупки."
    chain = _chain(label="исполнитель отчитался, ждёт проверки")
    chain["history"] = [
        {
            "task_id": "step-1",
            "kind": "execute",
            "executed": True,
            "performer": FIO,
            "comment": comment,
            "report": "Анализ рынка.…",
        }
    ]

    _sync(db, monkeypatch, [chain])

    messages = db.query(ChatMessage).all()
    assert len(messages) == 1
    message = messages[0]
    assert message.sender_id == "exec"
    assert message.client_id == "done-step-1"
    assert message.reply_kind == "done"
    assert message.reply_text == "Провести анализ рынка конкурентов"
    assert message.reply_label == "Поручение АСТ00-00123 · до 13.11.2026"
    assert decrypt_text(message.text) == comment
    row = db.get(ChatPeerTask, "cpt-1")
    assert row is not None and row.done is True and row.closed is False

    _sync(db, monkeypatch, [chain])
    assert db.query(ChatMessage).count() == 1


def test_chat_completion_is_not_duplicated_when_1c_is_read_later(db: Session, monkeypatch) -> None:
    from app.modules.chat.domain.messages import add_message
    from app.modules.chat.domain.threads import open_dm

    db.add(_row(done=True, task_id="step-1"))
    thread = open_dm(db, "author", "exec")
    add_message(
        db,
        thread=thread,
        sender_id="exec",
        text="задача исполнена",
        client_id="from-chat",
        reply_label="Поручение АСТ00-00123 · до 13.11.2026",
        reply_text="Провести анализ рынка конкурентов",
        reply_kind="done",
    )
    db.commit()
    chain = _chain(label="исполнитель отчитался, ждёт проверки")
    chain["history"] = [
        {"task_id": "step-1", "kind": "execute", "executed": True, "performer": FIO, "comment": "задача исполнена"}
    ]

    _sync(db, monkeypatch, [chain])

    assert db.query(ChatMessage).count() == 1


def test_reported_task_stays_hidden_and_keeps_being_polled(db: Session, monkeypatch) -> None:
    db.add(_row(done=False, task_id="step-1"))
    db.commit()

    calls = _sync(db, monkeypatch, [_chain(label="исполнитель отчитался, ждёт проверки")])
    row = db.get(ChatPeerTask, "cpt-1")
    assert calls == [[REF]]
    assert row is not None and row.done is True and row.closed is False

    calls = _sync(db, monkeypatch, [_chain(label="исполнитель отчитался, ждёт проверки")])
    assert calls == [[REF]]


PROTO = "11111111-2222-3333-4444-555555555555"
TASK = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _protocol(* , row_id: str = "cpt-p", text: str = "Подготовить справку", done: bool = True, marker: str = TASK) -> ChatPeerTask:
    return ChatPeerTask(
        id=row_id,
        recipient_user_id="exec",
        sender_user_id="author",
        kind="protocol",
        source_key=f"protocol:{PROTO}:reg:{marker}",
        text=text,
        due="2026-11-20",
        number="ПСД-001",
        issued=True,
        done=done,
        docflow_task_id="old-protocol-step",
    )


def test_report_stays_on_its_measure_and_a_deleted_row_is_not_accepted(db: Session, monkeypatch) -> None:
    from app.modules.chat.domain.messages import add_message
    from app.modules.chat.domain.threads import open_dm

    report = "Создать отчет о проведении работ сектора ИИ"
    analysis = "Провести анализ проблем при тестировании ПО"
    db.add_all([
        ChatPeerTask(
            id="cpt-report",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:1",
            text=report,
            due="2026-11-11",
            number="АСТ00-00124",
            issued=True,
            done=False,
            docflow_task_id="open-analysis",
        ),
        ChatPeerTask(
            id="cpt-analysis",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:2",
            text=analysis,
            due="2026-11-11",
            number="АСТ00-00124",
            issued=True,
            done=False,
            docflow_task_id="open-analysis",
        ),
        ChatPeerTask(
            id="cpt-old",
            recipient_user_id="exec",
            sender_user_id="author",
            kind="assignment",
            source_key=f"assignment:{REF}:old",
            text=report,
            due="2026-11-11",
            number="АСТ00-00124",
            issued=False,
            done=True,
            closed=True,
        ),
    ])
    thread = open_dm(db, "author", "exec")
    add_message(
        db,
        thread=thread,
        sender_id="exec",
        text="отчет по работе за неделю в файле",
        client_id="done-report-step",
        reply_label="Поручение АСТ00-00124 · до 11.11.2026",
        reply_text=report,
        reply_kind="done",
    )
    db.commit()
    reported = _chain(label="исполнитель отчитался, ждёт проверки")
    reported["text"] = report
    reported["history"] = [
        {
            "task_id": "report-step",
            "kind": "execute",
            "executed": True,
            "performer": FIO,
            "comment": "отчет по работе за неделю в файле",
        }
    ]
    waiting = _chain(label="у исполнителя, не выполнено", open_id="open-analysis")
    waiting["text"] = analysis

    _sync(db, monkeypatch, [reported, waiting])

    done = [item for item in db.query(ChatMessage).all() if item.reply_kind == "done"]
    accepted = [item for item in db.query(ChatMessage).all() if item.reply_kind == "accepted"]
    assert len(done) == 1
    assert done[0].reply_text == report
    assert accepted == []
    report_row = db.get(ChatPeerTask, "cpt-report")
    analysis_row = db.get(ChatPeerTask, "cpt-analysis")
    assert report_row is not None and report_row.done is True and report_row.closed is False
    assert analysis_row is not None and analysis_row.done is False and analysis_row.closed is False
    assert analysis_row.docflow_task_id == "open-analysis"


def test_protocol_rework_reopens_only_the_matching_point(db: Session, monkeypatch) -> None:
    db.add_all([
        _protocol(),
        _protocol(row_id="cpt-other", text="Собрать приложения", marker="bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee"),
    ])
    db.commit()

    _sync(
        db,
        monkeypatch,
        [_chain(label="у исполнителя, не выполнено", open_id="protocol-step", returns=1) | {"text": "Подготовить справку"}],
        ref=PROTO,
    )

    back = db.get(ChatPeerTask, "cpt-p")
    other = db.get(ChatPeerTask, "cpt-other")
    assert back is not None and back.done is False and back.docflow_task_id == "protocol-step"
    assert back.status_label == "Возвращено на доработку"
    assert other is not None and other.done is True and other.docflow_task_id == "old-protocol-step"


def test_confirmed_protocol_task_is_closed_and_not_polled_again(db: Session, monkeypatch) -> None:
    db.add(_protocol())
    db.commit()

    _sync(db, monkeypatch, [], ref=PROTO, registers=[{"id": TASK, "text": "Подготовить справку", "item": "2", "confirmed": True}])
    row = db.get(ChatPeerTask, "cpt-p")
    assert row is not None and row.closed is True and row.done is True

    calls = _sync(db, monkeypatch, [], ref=PROTO, registers=[{"id": TASK, "text": "Подготовить справку", "item": "2", "confirmed": True}])
    assert calls == []


def test_return_is_a_chat_message_and_is_not_repeated(db: Session, monkeypatch) -> None:
    db.add(_row(done=True, task_id="old-step"))
    db.commit()
    chain = _chain(label="у исполнителя, не выполнено", open_id="new-step", returns=1)
    chain["due"] = "2026-11-09T23:59:59"
    chain["history"] = [
        {"task_id": "done-step", "kind": "execute", "executed": True, "performer": FIO},
        {"task_id": "check-step", "kind": "check", "executed": True, "mark": "ExecutedNegative"},
        {"task_id": "new-step", "kind": "execute", "executed": False, "performer": FIO},
    ]
    calls: list[list[str]] = []

    def comments(task_ids: list[str]) -> dict[str, str]:
        calls.append(list(task_ids))
        return {"check-step": "приложите артефакт подтверждающий невозможность выполнения задачи"}

    monkeypatch.setattr("app.modules.chat.task_status.load_check_comments", comments)
    _sync(db, monkeypatch, [chain])

    messages = db.query(ChatMessage).all()
    assert len(messages) == 1
    message = messages[0]
    assert message.sender_id == "author"
    assert message.reply_kind == "return"
    assert message.reply_text == "Провести анализ рынка конкурентов"
    assert message.reply_label == "Поручение АСТ00-00123 · до 09.11.2026"
    assert decrypt_text(message.text) == "приложите артефакт подтверждающий невозможность выполнения задачи"
    row = db.get(ChatPeerTask, "cpt-1")
    assert row is not None and row.done is False and row.due == "2026-11-09"

    _sync(db, monkeypatch, [chain])
    assert db.query(ChatMessage).count() == 1
    assert calls == [["check-step"]]


def test_closed_task_is_not_sent_to_1c(db: Session, monkeypatch) -> None:
    db.add(_row(closed=True))
    db.commit()

    calls = _sync(db, monkeypatch, [], closed_only=True)
    assert calls == []
    assert db.scalar(select(ChatPeerTask).where(ChatPeerTask.closed.is_(False))) is None


def test_return_button_writes_the_chat_card_immediately(db: Session) -> None:
    from app.modules.chat.task_status import record_chat_return

    other = _row()
    other.id = "cpt-2"
    other.text = "Предоставить АВР по ПО Оркестратор"
    other.source_key = f"assignment:{REF}:2"
    db.add(_row(done=True, task_id="old-step"))
    db.add(other)
    db.commit()

    events, users = record_chat_return(
        db,
        author_user_id="author",
        comment="приложите подписанный файл",
        check_task_id="check-step",
        statement="Провести анализ рынка конкурентов и приложить выводы",
        performer_fio=FIO,
        new_task_id="new-step",
        due="2026-11-20T23:59:59",
    )
    db.commit()

    assert users == ("exec", "author")
    assert len(events) == 1
    assert events[0]["message"]["reply_kind"] == "return"
    assert events[0]["message"]["text"] == "приложите подписанный файл"
    row = db.get(ChatPeerTask, "cpt-1")
    skipped = db.get(ChatPeerTask, "cpt-2")
    assert row is not None and row.done is False and row.docflow_task_id == "new-step"
    assert row.status_label == "Возвращено на доработку" and row.due == "2026-11-20"
    assert skipped is not None and skipped.done is True
    message = db.query(ChatMessage).one()
    assert message.client_id == "rework-check-step"
    assert message.reply_label == "Поручение АСТ00-00123 · до 20.11.2026"

    again, _users = record_chat_return(
        db,
        author_user_id="author",
        comment="приложите подписанный файл",
        check_task_id="check-step",
        statement="Провести анализ рынка конкурентов",
        performer_fio=FIO,
        new_task_id="new-step",
        due="2026-11-20",
    )
    db.commit()
    assert again == []
    assert db.query(ChatMessage).count() == 1
