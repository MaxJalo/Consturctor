"""Отправка задач «Исполнить» по мероприятиям нового поручения."""

from __future__ import annotations

from datetime import datetime
from xml.etree import ElementTree as ET

import pytest

from app.services import assignment_task_dispatch as dispatch
from app.services.assignment_docflow_tasks import forget_execution_tasks, remember_execution_task

REF = "cccccccc-cccc-cccc-cccc-cccccccccccc"
CUSTOMER = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
EXECUTOR = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
OTHER = "dddddddd-dddd-dddd-dddd-dddddddddddd"
CUSTOMER_FIO = "Ильченко Екатерина Александровна"
EXECUTOR_FIO = "Карташова Анастасия Эдуардовна"
OTHER_FIO = "Петров Петр Петрович"


def _body() -> dict:
    return {
        "ОЧем": "Подготовить справку",
        "Руководитель_Key": CUSTOMER,
        "СрокПолногоУстраненияНарушений": "2026-11-30T00:00:00",
        "Поручения": [
            {
                "Мероприятие": "Собрать цифры",
                "ОтветственноеЛицо_Key": EXECUTOR,
                "СрокИсполнения": "2026-11-20T00:00:00",
                "Приоритет": "Высокий",
            },
            {"Мероприятие": "Сверить акты", "ОтветственноеЛицо_Key": OTHER},
            {"Мероприятие": "Без человека"},
        ],
    }


def _install(monkeypatch: pytest.MonkeyPatch, launches: list[dict]) -> None:
    monkeypatch.setattr(dispatch, "_open_config", lambda args, actor: object())
    monkeypatch.setattr(
        dispatch,
        "_names",
        lambda keys: {CUSTOMER: CUSTOMER_FIO, EXECUTOR: EXECUTOR_FIO, OTHER: OTHER_FIO},
    )
    monkeypatch.setattr(dispatch, "_do_user", lambda config, fio: {"name": fio, "id": fio, "type": "DMUser"})
    monkeypatch.setattr(dispatch, "_participant_template", lambda config: None)
    monkeypatch.setattr(dispatch, "_subject_id", lambda config, ref_key, number, topic: ref_key)

    def launch(config, **kwargs):
        launches.append(kwargs)
        return {"id": "bp-1"}

    monkeypatch.setattr(dispatch, "launch_measure", launch)


def test_without_session_password_does_not_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    result = dispatch.dispatch_assignment_tasks(_body(), ref_key=REF, number="АСТ00-1", actor_fio=CUSTOMER_FIO, args={})
    assert launches == []
    assert result["sent"] == []
    assert "нет пароля" in result["summary"]


def test_probe_stays_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    body = _body()
    body["ОЧем"] = "CONSTRUCTOR_PROBE 1"
    result = dispatch.dispatch_assignment_tasks(
        body, ref_key=REF, actor_fio=CUSTOMER_FIO, args={"password": "secret"}
    )
    assert result == {"sent": [], "failed": [], "summary": "", "execution": []}
    assert launches == []


def test_launched_process_is_saved_on_the_assignment_line(monkeypatch: pytest.MonkeyPatch) -> None:
    process_id = "c76198d9-eee2-11f1-98d9-6cb31113810e"
    launches: list[dict] = []
    _install(monkeypatch, launches)

    def launch(config, **kwargs):
        launches.append(kwargs)
        return {"id": process_id}

    monkeypatch.setattr(dispatch, "launch_measure", launch)
    saved: list[tuple] = []
    monkeypatch.setattr(
        "app.services.erp_assignments.bind_measure_processes",
        lambda ref_key, bindings: saved.append((ref_key, bindings)) or 1,
    )
    body = _body()
    body["Поручения"] = [body["Поручения"][0] | {"LineNumber": "1"}]
    dispatch.dispatch_assignment_tasks(
        body,
        ref_key=REF,
        number="АСТ00-00137",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret", "fio": CUSTOMER_FIO},
    )
    assert saved[0][0] == REF
    assert saved[0][1][0]["process_id"] == process_id
    assert saved[0][1][0]["line"] == "1"
    assert saved[0][1][0]["text"] == "Собрать цифры"


def test_each_measure_becomes_its_own_task(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    result = dispatch.dispatch_assignment_tasks(
        _body(),
        ref_key=REF,
        number="АСТ00-00007",
        actor_fio="Секретарь Секретарь Секретаревич",
        args={"password": "secret", "fio": CUSTOMER_FIO},
    )
    assert result["sent"] == [EXECUTOR_FIO, OTHER_FIO]
    assert "Без исполнителя: 1" in result["summary"]
    assert [item["title"] for item in launches] == ["Собрать цифры", "Сверить акты"]
    assert [item["due"] for item in launches] == ["2026-11-20", "2026-11-30"]
    assert [item["priority"] for item in launches] == ["high", "normal"]
    assert launches[0]["performer"]["name"] == EXECUTOR_FIO
    assert launches[1]["performer"]["name"] == OTHER_FIO
    assert launches[0]["verifier"]["name"] == CUSTOMER_FIO
    assert launches[0]["author"] is None
    assert "АСТ00-00007" in launches[0]["description"]


def test_each_measure_uses_its_own_checker(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    first = "11111111-1111-1111-1111-111111111111"
    second = "22222222-2222-2222-2222-222222222222"
    first_fio = "Амураль Игорь Борисович"
    second_fio = "Соломичева Мария Ивановна"
    monkeypatch.setattr(
        dispatch,
        "_names",
        lambda keys: {
            CUSTOMER: CUSTOMER_FIO,
            EXECUTOR: EXECUTOR_FIO,
            OTHER: OTHER_FIO,
            first: first_fio,
            second: second_fio,
        },
    )
    body = _body()
    body["Поручения"][0]["Проверяющий_Key"] = first
    body["Поручения"][1]["Проверяющий_Key"] = second
    result = dispatch.dispatch_assignment_tasks(
        body,
        ref_key=REF,
        number="АСТ00-00008",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert result["sent"] == [EXECUTOR_FIO, OTHER_FIO]
    assert launches[0]["verifier"]["name"] == first_fio
    assert launches[0]["author"]["name"] == first_fio
    assert launches[1]["verifier"]["name"] == second_fio
    assert launches[1]["author"]["name"] == second_fio


def test_missing_checker_does_not_stop_the_other_measure(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    first = "11111111-1111-1111-1111-111111111111"
    second = "22222222-2222-2222-2222-222222222222"
    first_fio = "Амураль Игорь Борисович"
    second_fio = "Соломичева Мария Ивановна"
    monkeypatch.setattr(
        dispatch,
        "_names",
        lambda keys: {
            CUSTOMER: CUSTOMER_FIO,
            EXECUTOR: EXECUTOR_FIO,
            OTHER: OTHER_FIO,
            first: first_fio,
            second: second_fio,
        },
    )

    def do_user(config, fio: str) -> dict[str, str]:
        if fio == first_fio:
            raise RuntimeError("нет в документообороте")
        return {"name": fio, "id": fio, "type": "DMUser"}

    monkeypatch.setattr(dispatch, "_do_user", do_user)
    body = _body()
    body["Поручения"][0]["Проверяющий_Key"] = first
    body["Поручения"][1]["Проверяющий_Key"] = second
    result = dispatch.dispatch_assignment_tasks(
        body,
        ref_key=REF,
        number="АСТ00-00009",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert result["sent"] == [OTHER_FIO]
    assert result["failed"][0]["who"] == first_fio
    assert "проверяющий не найден" in result["failed"][0]["error"]
    assert launches[0]["verifier"]["name"] == second_fio
    assert all(item["ref_key"] == REF for item in launches)


def test_checker_who_is_the_session_user_keeps_the_document_author(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    body = _body()
    body["Поручения"][0]["Проверяющий_Key"] = CUSTOMER
    result = dispatch.dispatch_assignment_tasks(
        body,
        ref_key=REF,
        number="АСТ00-00010",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert EXECUTOR_FIO in result["sent"]
    own = next(item for item in launches if item["performer"]["name"] == EXECUTOR_FIO)
    assert own["verifier"]["name"] == CUSTOMER_FIO
    assert own["author"] is None


def test_one_failure_does_not_stop_the_next_measure(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []

    def launch(config, **kwargs):
        if kwargs["performer"]["name"] == EXECUTOR_FIO:
            raise RuntimeError("Документооборот не принял процесс")
        launches.append(kwargs)
        return {"id": "bp-2"}

    _install(monkeypatch, launches)
    monkeypatch.setattr(dispatch, "launch_measure", launch)
    result = dispatch.dispatch_assignment_tasks(
        _body(), ref_key=REF, number="АСТ00-2", actor_fio=CUSTOMER_FIO, args={"password": "secret"}
    )
    assert result["sent"] == [OTHER_FIO]
    assert result["failed"][0]["who"] == EXECUTOR_FIO
    assert "Не отправлены" in result["summary"]
    assert len(launches) == 1


def test_repeat_save_skips_measure_that_already_has_a_task(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    monkeypatch.setattr(
        dispatch,
        "_existing_tasks",
        lambda args, ref, number="": [{"performer": EXECUTOR_FIO, "text": "Собрать цифры к пятнице"}],
    )
    result = dispatch.dispatch_assignment_tasks(
        _body(),
        ref_key=REF,
        number="АСТ00-3",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
        avoid_duplicates=True,
    )
    assert [item["title"] for item in launches] == ["Сверить акты"]
    assert result["sent"] == [OTHER_FIO]


def test_missing_docflow_card_is_replaced_before_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[dict] = []
    _install(monkeypatch, launches)
    monkeypatch.setattr(dispatch, "_subject_id", lambda config, ref_key, number, topic: "doc-created")
    dispatch.dispatch_assignment_tasks(
        _body(),
        ref_key=REF,
        number="АСТ00-00124",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert launches
    assert {item["ref_key"] for item in launches} == {"doc-created"}


def test_stale_docflow_card_is_replaced_by_a_new_one(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    created: dict = {}
    linked: list[tuple[str, str]] = []

    def new_process(_config, _process_type, target, *, timeout):
        asked.append(target["id"])
        name = "Карточка" if target["id"] == "doc-new" else "&lt;Объект не найден&gt; (1100:abc)"
        return ET.fromstring(
            f'<m:object xmlns:m="http://www.1c.ru/dm"><m:target><m:name>{name}</m:name></m:target></m:object>'
        )

    def create(_config, **kwargs):
        created.update(kwargs)
        return {"id": "doc-new"}

    def link(_config, assignment_id, document_id, *, title, timeout):
        linked.append((assignment_id, document_id))

    monkeypatch.setattr("app.tools.onec.dok_create.new_business_process", new_process)
    monkeypatch.setattr(
        "app.tools.onec.dok_create.find_internal_document",
        lambda *_args, **_kwargs: {"id": "stale-doc"},
    )
    monkeypatch.setattr("app.tools.onec.dok_create.create_internal_document", create)
    monkeypatch.setattr("app.tools.onec.dok_create.link_assignment_document", link)
    assert dispatch._subject_id(object(), REF, "АСТ00-00124", "Тестовое поручение 2") == "doc-new"
    assert asked == [REF, "stale-doc", "doc-new"]
    assert created["reg_number"] == "АСТ00-00124"
    assert created["title"].startswith("Поручения (ТД) АСТ00-00124 от ")
    assert linked == [(REF, "doc-new")]


def test_assignment_with_its_own_card_is_not_relinked(monkeypatch: pytest.MonkeyPatch) -> None:
    def new_process(_config, _process_type, target, *, timeout):
        return ET.fromstring(
            '<m:object xmlns:m="http://www.1c.ru/dm"><m:target><m:name>Карточка</m:name></m:target></m:object>'
        )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("отдельную карточку создавать не нужно")

    monkeypatch.setattr("app.tools.onec.dok_create.new_business_process", new_process)
    monkeypatch.setattr("app.tools.onec.dok_create.create_internal_document", forbidden)
    monkeypatch.setattr("app.tools.onec.dok_create.link_assignment_document", forbidden)
    assert dispatch._subject_id(object(), REF, "АСТ00-00123", "тема") == REF


def test_launch_measure_does_not_start_a_missing_subject(monkeypatch: pytest.MonkeyPatch) -> None:
    node = ET.fromstring(
        '<m:object xmlns:m="http://www.1c.ru/dm"><m:target>'
        "<m:name>&lt;Объект не найден&gt; (1100:abc)</m:name></m:target></m:object>"
    )
    started: list[object] = []
    monkeypatch.setattr(
        "app.tools.onec.dok_create.new_business_process",
        lambda *_args, **_kwargs: node,
    )
    monkeypatch.setattr(
        "app.tools.onec.dok_create.launch_business_process",
        lambda *_args, **_kwargs: started.append(True),
    )
    with pytest.raises(RuntimeError, match="нет карточки поручения"):
        dispatch.launch_measure(
            object(),
            ref_key=REF,
            title="Собрать цифры",
            description="Собрать цифры",
            due="2026-11-20",
            performer={"name": EXECUTOR_FIO, "id": "u1", "type": "DMUser"},
            verifier={"name": CUSTOMER_FIO, "id": "u2", "type": "DMUser"},
            template=None,
            priority="high",
        )
    assert started == []


def test_launch_measure_targets_the_assignment_document(monkeypatch: pytest.MonkeyPatch) -> None:
    node = ET.Element("object")
    seen: dict = {}

    def new_process(config, process_type, target, *, timeout):
        seen["process"] = process_type
        seen["target"] = target
        return node

    def fill(filled, process_type, **kwargs):
        seen["fill"] = kwargs
        return filled

    def launched(config, filled, *, timeout):
        seen["node"] = filled
        return {"id": "bp-9", "type": dispatch._PROCESS, "started": "true"}

    monkeypatch.setattr("app.tools.onec.dok_create.new_business_process", new_process)
    monkeypatch.setattr("app.tools.onec.dok_create.fill_process", fill)
    monkeypatch.setattr("app.tools.onec.dok_create.launch_business_process", launched)
    performer = {"name": EXECUTOR_FIO, "id": "u1", "type": "DMUser"}
    verifier = {"name": CUSTOMER_FIO, "id": "u2", "type": "DMUser"}
    result = dispatch.launch_measure(
        object(),
        ref_key=REF,
        title="Собрать цифры",
        description="Собрать цифры",
        due="2026-11-20",
        performer=performer,
        verifier=verifier,
        template=None,
        priority="high",
    )
    assert result["id"] == "bp-9"
    assert seen["process"] == "DMBusinessProcessPerformance"
    assert seen["target"] == {"id": REF, "type": "DMInternalDocument"}
    assert seen["fill"]["due"] == datetime(2026, 11, 20, 23, 59, 59)
    assert seen["fill"]["performers"] == [
        {"user": performer, "due": datetime(2026, 11, 20, 23, 59, 59), "note": "Собрать цифры"}
    ]
    assert seen["fill"]["verifier"] == verifier
    assert seen["node"] is node


SHARED = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"


def test_share_creates_the_document_before_the_assignment(monkeypatch: pytest.MonkeyPatch) -> None:
    created: dict = {}

    def create(_config, **kwargs):
        created.update(kwargs)
        return {"id": kwargs["document_id"]}

    monkeypatch.setattr(dispatch, "_open_config", lambda args, actor: object())
    monkeypatch.setattr("app.tools.onec.dok_create.create_internal_document", create)
    document_id = dispatch.share_assignment_document(
        _body(),
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert document_id
    assert created["title"] == "Подготовить справку"
    assert created["document_id"] == document_id
    assert created["assignment_id"] == document_id
    assert "reg_number" not in created


def test_share_skips_probe_and_session_without_password() -> None:
    body = _body()
    body["ОЧем"] = "CONSTRUCTOR_PROBE 1"
    assert dispatch.share_assignment_document(body, actor_fio=CUSTOMER_FIO, args={"password": "secret"}) == ""
    assert dispatch.share_assignment_document(_body(), actor_fio=CUSTOMER_FIO, args={}) == ""


def test_settle_signs_the_card_with_the_assignment_number(monkeypatch: pytest.MonkeyPatch) -> None:
    renamed: dict = {}
    linked: list[tuple[str, str]] = []

    def rename(_config, document_id, *, title, reg_number, timeout, assignment_id="", registered_at=""):
        renamed.update(
            document_id=document_id,
            title=title,
            reg_number=reg_number,
            assignment_id=assignment_id,
            registered_at=registered_at,
        )

    def link(_config, assignment_id, document_id, *, title, timeout):
        linked.append((assignment_id, document_id))

    monkeypatch.setattr(dispatch, "_open_config", lambda args, actor: object())
    monkeypatch.setattr("app.tools.onec.dok_create.rename_internal_document", rename)
    monkeypatch.setattr("app.tools.onec.dok_create.link_assignment_document", link)
    dispatch.settle_shared_assignment_document(
        SHARED,
        actual_ref=SHARED,
        number="АСТ00-00140",
        topic="Подготовить справку",
        when="2026-12-02T11:40:00",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert renamed["document_id"] == SHARED
    assert renamed["reg_number"] == "АСТ00-00140"
    assert renamed["title"] == "Поручения (ТД) АСТ00-00140 от 02.12.2026 11:40:00"
    assert renamed["assignment_id"] == SHARED
    assert renamed["registered_at"] == "2026-12-02T11:40:00"
    assert linked == [(SHARED, SHARED)]


def test_settle_discards_a_card_the_assignment_did_not_keep(monkeypatch: pytest.MonkeyPatch) -> None:
    discarded: list[str] = []
    monkeypatch.setattr(dispatch, "_open_config", lambda args, actor: object())
    monkeypatch.setattr(
        "app.tools.onec.dok_create.discard_internal_document",
        lambda _config, document_id, *, timeout: discarded.append(document_id),
    )
    dispatch.settle_shared_assignment_document(
        SHARED,
        actual_ref=REF,
        number="АСТ00-00140",
        topic="Подготовить справку",
        actor_fio=CUSTOMER_FIO,
        args={"password": "secret"},
    )
    assert discarded == [SHARED]


def test_release_drops_cached_absence() -> None:
    remember_execution_task(REF, EXECUTOR_FIO, "")
    dispatch.release_assignment_task_cache(REF)
    forget_execution_tasks(REF)
    from app.services import assignment_docflow_tasks as tasks

    assert (REF.casefold(), tasks._fold(EXECUTOR_FIO)) not in tasks._execution_ready
