"""Уведомление участникам сразу после создания поручения в Оркестраторе."""

from __future__ import annotations

from types import SimpleNamespace

from app.services import erp_assignments as ea
from app.services.assignment_notifications import NOTICE_TITLE, notify_assignment_created
from app.services.notifications.hub import hub
from app.services.notifications.service import partition_pending

ACTOR = "Ильченко Екатерина Александровна"
EXECUTOR = "Карташова Анастасия Эдуардовна"
ACTOR_KEY = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
EXECUTOR_KEY = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def _body() -> dict:
    return {
        "ОЧем": "Подготовить справку",
        "Руководитель_Key": ACTOR_KEY,
        "Поручения": [
            {
                "Мероприятие": "Собрать цифры",
                "ОтветственноеЛицо_Key": EXECUTOR_KEY,
                "СрокИсполнения": "2026-11-20T00:00:00",
            }
        ],
    }


def test_create_notifies_executor_and_skips_author(monkeypatch) -> None:
    sent: list[dict] = []

    def resolve(fio: str):
        if fio == EXECUTOR:
            return SimpleNamespace(id="karta", fio=EXECUTOR), []
        if fio == ACTOR:
            return SimpleNamespace(id="ilch", fio=ACTOR), []
        return None, []

    def create(db, *, sender_user_id: str, payload):
        sent.append(
            {
                "sender": sender_user_id,
                "recipient": payload.recipient_user_id,
                "title": payload.title,
                "body": payload.body,
            }
        )
        return SimpleNamespace(id="n1", recipient_user_id=payload.recipient_user_id)

    recorded: list[dict] = []
    monkeypatch.setattr("app.modules.chat.agent_messages.resolve_recipient", resolve)
    monkeypatch.setattr("app.services.notifications.service.create_notification", create)
    monkeypatch.setattr(
        "app.modules.chat.peer_tasks.save_peer_tasks",
        lambda **kwargs: recorded.append(kwargs) or 1,
    )
    monkeypatch.setattr(
        "app.services.notifications.service.payload_dict",
        lambda item: {"type": "notification", "id": item.id, "recipient_user_id": item.recipient_user_id},
    )
    monkeypatch.setattr(hub, "schedule_push", lambda *_a, **_k: True)
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: SimpleNamespace(close=lambda: None))

    notified = notify_assignment_created(
        _body(),
        number="АСТ00-00012",
        actor_user_id="ilch",
        actor_fio=ACTOR,
        names={ACTOR_KEY: ACTOR, EXECUTOR_KEY: EXECUTOR},
    )

    assert notified == [EXECUTOR]
    assert recorded == [
        {
            "sender_user_id": "ilch",
            "recipient_user_id": "karta",
            "kind": "assignment",
            "number": "АСТ00-00012",
            "tasks": [{"source_key": "assignment:АСТ00-00012:1", "text": "Собрать цифры", "due": "2026-11-20"}],
            "issued": False,
        }
    ]
    assert sent == [
        {
            "sender": "ilch",
            "recipient": "karta",
            "title": NOTICE_TITLE,
            "body": "АСТ00-00012 — Подготовить справку\nСобрать цифры",
        }
    ]


def test_chat_card_is_issued_only_when_execution_exists(monkeypatch) -> None:
    recorded: list[bool] = []
    monkeypatch.setattr(
        "app.modules.chat.agent_messages.resolve_recipient",
        lambda fio: (SimpleNamespace(id="karta", fio=fio), []),
    )
    monkeypatch.setattr(
        "app.services.notifications.service.create_notification",
        lambda db, *, sender_user_id, payload: SimpleNamespace(id="n1", recipient_user_id=payload.recipient_user_id),
    )
    monkeypatch.setattr(
        "app.modules.chat.peer_tasks.save_peer_tasks",
        lambda **kwargs: recorded.append(kwargs["issued"]) or 1,
    )
    monkeypatch.setattr("app.services.notifications.service.payload_dict", lambda item: {"id": item.id})
    monkeypatch.setattr(hub, "schedule_push", lambda *_a, **_k: True)
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(
        "app.services.assignment_docflow_tasks.executor_has_open_execution",
        lambda ref, fio, *, number="": number == "АСТ00-00124",
    )

    notify_assignment_created(
        _body(),
        number="АСТ00-00124",
        ref_key="65d190fa-dc30-11f1-98c0-6cb31113810c",
        actor_user_id="ilch",
        actor_fio=ACTOR,
        names={ACTOR_KEY: ACTOR, EXECUTOR_KEY: EXECUTOR},
    )
    assert recorded == [True]


def test_sent_execution_shows_in_chat_without_rereading_docflow(monkeypatch) -> None:
    recorded: list[dict] = []
    monkeypatch.setattr(
        "app.modules.chat.agent_messages.resolve_recipient",
        lambda fio: (SimpleNamespace(id="karta", fio=fio), []),
    )
    monkeypatch.setattr(
        "app.services.notifications.service.create_notification",
        lambda db, *, sender_user_id, payload: SimpleNamespace(id="n1", recipient_user_id=payload.recipient_user_id),
    )
    monkeypatch.setattr(
        "app.modules.chat.peer_tasks.save_peer_tasks",
        lambda **kwargs: recorded.append(kwargs) or 1,
    )
    monkeypatch.setattr("app.services.notifications.service.payload_dict", lambda item: {"id": item.id})
    monkeypatch.setattr(hub, "schedule_push", lambda *_a, **_k: True)
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: SimpleNamespace(close=lambda: None))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("повторное чтение документооборота не нужно")

    monkeypatch.setattr("app.services.assignment_docflow_tasks.executor_has_open_execution", forbidden)
    notify_assignment_created(
        _body(),
        number="АСТ00-00127",
        ref_key="c345014e-e32c-11f1-98ca-6cb31113810e",
        actor_user_id="ilch",
        actor_fio=ACTOR,
        names={ACTOR_KEY: ACTOR, EXECUTOR_KEY: EXECUTOR},
        executions=[{"fio": EXECUTOR, "text": "Собрать цифры", "task_id": "task-9"}],
    )
    assert recorded[0]["issued"] is True
    assert recorded[0]["tasks"][0]["docflow_task_id"] == "task-9"


def test_probe_assignment_does_not_notify() -> None:
    notified = notify_assignment_created(
        {"ОЧем": "CONSTRUCTOR_PROBE 2026", "Руководитель_Key": EXECUTOR_KEY},
        actor_user_id="ilch",
        actor_fio=ACTOR,
        names={EXECUTOR_KEY: EXECUTOR},
    )
    assert notified == []


def test_assignments_write_create_notifies(monkeypatch) -> None:
    monkeypatch.setattr(
        ea,
        "_odata_post",
        lambda args: {"data": {"Number": "АСТ00-00007", "Ref_Key": EXECUTOR_KEY}, "erp_document_id": EXECUTOR_KEY},
    )
    monkeypatch.setattr(ea, "resolve_user", lambda name: {"ref_key": ACTOR_KEY, "fio": name})
    seen: dict = {}

    def notify(body, *, number, actor_user_id, actor_fio, names=None, ref_key="", executions=None):
        seen["number"] = number
        seen["actor_user_id"] = actor_user_id
        seen["ref_key"] = ref_key
        seen["topic"] = body.get("ОЧем")
        return [EXECUTOR]

    monkeypatch.setattr("app.services.assignment_notifications.notify_assignment_created", notify)
    result = ea.handle_assignments_write(
        {
            "action": "create",
            "topic": "Справка",
            "customer": ACTOR,
            "lines": [{"text": "Собрать", "executor": EXECUTOR}],
        },
        actor_user_id="ilch",
        actor_fio=ACTOR,
    )
    assert result["notified"] == [EXECUTOR]
    assert seen == {
        "number": "АСТ00-00007",
        "actor_user_id": "ilch",
        "ref_key": EXECUTOR_KEY,
        "topic": "Справка",
    }


def test_assignments_write_create_uses_shared_document(monkeypatch) -> None:
    shared = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
    posted: dict = {}

    def post(args):
        posted["body"] = args["body"]
        return {
            "data": {"Number": "АСТ00-00008", "Ref_Key": shared, "Date": "2026-12-02T11:40:00"},
            "erp_document_id": shared,
        }

    monkeypatch.setattr(ea, "_odata_post", post)
    monkeypatch.setattr(ea, "resolve_user", lambda name: {"ref_key": ACTOR_KEY, "fio": name})
    monkeypatch.setattr(
        "app.services.assignment_task_dispatch.share_assignment_document",
        lambda body, *, actor_fio, args: shared,
    )
    settled: dict = {}

    def settle(document_id, **kwargs):
        settled["id"] = document_id
        settled.update(kwargs)

    monkeypatch.setattr("app.services.assignment_task_dispatch.settle_shared_assignment_document", settle)
    monkeypatch.setattr("app.services.assignment_notifications.notify_assignment_created", lambda *args, **kwargs: [])
    ea.handle_assignments_write(
        {
            "action": "create",
            "topic": "Справка",
            "customer": ACTOR,
            "lines": [{"text": "Собрать", "executor": EXECUTOR}],
        },
        actor_user_id="ilch",
        actor_fio=ACTOR,
    )
    assert posted["body"]["Ref_Key"] == shared
    assert settled["actual_ref"] == shared
    assert settled["number"] == "АСТ00-00008"
    assert settled["when"] == "2026-12-02T11:40:00"


def test_pending_keeps_every_assignment_notice() -> None:
    first = SimpleNamespace(id="1", title=NOTICE_TITLE)
    second = SimpleNamespace(id="2", title=NOTICE_TITLE)
    other = SimpleNamespace(id="3", title="Прочее")
    older, deliver = partition_pending([first, other, second])
    assert [item.id for item in older] == []
    assert [item.id for item in deliver] == ["1", "2", "3"]
