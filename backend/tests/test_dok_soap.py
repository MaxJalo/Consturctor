"""HTTP SOAP inbox документооборота: разбор XML и маппинг без живого /doc."""

from __future__ import annotations

from xml.etree import ElementTree as ET

from app.tools.onec.docflow_inbox_map import completion_from_history, map_inbox_row
import pytest

from datetime import date

from app.tools.onec.dok_soap import (
    CHANNEL_SOAP,
    DokConfig,
    ROLE_AUTHOR,
    ROLE_BOTH,
    ROLE_EXECUTOR,
    SOURCE_FROM_ME,
    SOURCE_INBOX,
    envelope,
    is_today_or_overdue,
    load_config,
    normalize_person,
    object_id_value,
    merge_target_tasks,
    parse_tasks,
    parse_users,
    tasks_for_target,
    performer_value,
    slice_dump_for_user,
    soap_configured,
    soap_timeout_message,
    person_names_match,
    task_role_for_user,
)


def _soap(inner: str) -> ET.Element:
    return ET.fromstring(envelope(inner))


def test_parse_users_from_dm_list() -> None:
    root = _soap(
        '<dm:return xmlns:dm="http://www.1c.ru/dm" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:type="dm:DMGetObjectListResponse">'
        "<dm:items><dm:object>"
        "<dm:name>Жалыбин Максим Дмитриевич</dm:name>"
        "<dm:objectID><dm:id>user-1</dm:id><dm:type>DMUser</dm:type></dm:objectID>"
        "</dm:object></dm:items>"
        "</dm:return>"
    )
    users = parse_users(root)
    assert users == [
        {"name": "Жалыбин Максим Дмитриевич", "id": "user-1", "type": "DMUser"}
    ]


def _task_card(*, accepted: str, executed: str) -> str:
    return (
        '<dm:objects xsi:type="dm:DMBusinessProcessTask">'
        "<dm:name>Исполнить задачу</dm:name>"
        "<dm:objectID><dm:id>task-9</dm:id><dm:type>DMBusinessProcessTask</dm:type></dm:objectID>"
        f"<dm:accepted>{accepted}</dm:accepted>"
        f"<dm:executed>{executed}</dm:executed>"
        "<dm:executionComment></dm:executionComment>"
        "<dm:businessProcessStep>Исполнить</dm:businessProcessStep>"
        "</dm:objects>"
    )


def _card_response(*, accepted: str, executed: str) -> ET.Element:
    return _soap(
        '<dm:return xmlns:dm="http://www.1c.ru/dm" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:type="dm:DMRetrieveResponse">'
        f"{_task_card(accepted=accepted, executed=executed)}"
        "</dm:return>"
    )


def test_mark_task_executed_accept_and_execute_in_one_update(monkeypatch) -> None:
    """Один DMUpdateRequest завершает задачу — без отдельного DMAcceptTasksRequest."""
    from app.tools.onec import dok_soap

    sent: list[str] = []

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        if "DMUpdateRequest" in request_xml:
            return _card_response(accepted="true", executed="true")
        return _card_response(accepted="false", executed="false")

    monkeypatch.setattr(dok_soap, "execute_dm", fake_execute)
    config = DokConfig(
        server="192.168.2.229", port=81, user="u", password="p", timeout=30.0, base_path="/doc"
    )

    dok_soap.mark_task_executed(config, "task-9", timeout=10.0, comment="Закрыто из Оркестратора")

    assert 'xsi:type="dm:DMRetrieveRequest"' in sent[0]
    update = sent[1]
    assert 'xsi:type="dm:DMUpdateRequest"' in update
    # Приём совмещён с исполнением: отдельного DMAcceptTasksRequest быть не должно.
    assert not any("DMAcceptTasksRequest" in item for item in sent)
    assert 'xsi:type="dm:DMBusinessProcessTask"' in update
    assert "<dm:accepted>true</dm:accepted>" in update
    assert "<dm:executed>true</dm:executed>" in update
    assert "<dm:executionMark>ExecutedPositive</dm:executionMark>" in update
    assert "Закрыто из Оркестратора" in update
    assert ET.fromstring(envelope(update)) is not None


def test_mark_task_executed_retries_when_object_locked(monkeypatch) -> None:
    """Блокировка объекта веб-сессией 1С — задача повторяет DMUpdateRequest, а не падает."""
    from app.tools.onec import dok_soap

    monkeypatch.setattr(dok_soap.time, "sleep", lambda _seconds: None)
    calls = {"update": 0}

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        if "DMUpdateRequest" in request_xml:
            calls["update"] += 1
            if calls["update"] == 1:
                raise RuntimeError(
                    "Ошибка блокировки объекта. Объект уже заблокирован: пользователь: X, "
                    "приложение: WS-соединение"
                )
            return _card_response(accepted="true", executed="true")
        return _card_response(accepted="true", executed="false")

    monkeypatch.setattr(dok_soap, "execute_dm", fake_execute)
    config = DokConfig(
        server="192.168.2.229", port=81, user="u", password="p", timeout=30.0, base_path="/doc"
    )

    row = dok_soap.mark_task_executed(config, "task-9", timeout=10.0)
    assert calls["update"] == 2
    assert row["executed"] is True


def test_is_object_locked_error_detects_1c_lock() -> None:
    from app.tools.onec.dok_soap import is_object_locked_error

    assert is_object_locked_error("Объект уже заблокирован: пользователь: X")
    assert is_object_locked_error("ЗаблокироватьДанныеДляРедактирования()")
    assert not is_object_locked_error("Единственный исполнитель не может быть ответственным")


def test_parse_tasks_and_map_inbox_row() -> None:
    root = _soap(
        '<dm:return xmlns:dm="http://www.1c.ru/dm" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<dm:items><dm:object>"
        "<dm:name>Исполнить</dm:name>"
        "<dm:objectID><dm:id>task-9</dm:id><dm:type>DMBusinessProcessTask</dm:type></dm:objectID>"
        "<dm:performer><dm:user><dm:name>Комарькова Анастасия Эдуардовна</dm:name></dm:user></dm:performer>"
        "<dm:author><dm:name>Жалыбин Максим Дмитриевич</dm:name></dm:author>"
        "<dm:beginDate>2026-09-01T10:00:00</dm:beginDate>"
        "<dm:dueDate>2026-09-10T18:00:00</dm:dueDate>"
        "<dm:executed>false</dm:executed>"
        "<dm:businessProcessStep>Исполнение</dm:businessProcessStep>"
        "<dm:number>ДО-17</dm:number>"
        "<dm:description>Подготовить презентацию для клиента</dm:description>"
        "<dm:target><dm:name>Служебная записка</dm:name>"
        "<dm:objectID><dm:id>doc-1</dm:id></dm:objectID></dm:target>"
        "</dm:object></dm:items>"
        "</dm:return>"
    )
    rows = parse_tasks(root)
    assert len(rows) == 1
    assert rows[0]["id"] == "task-9"
    assert rows[0]["performer"] == "Комарькова Анастасия Эдуардовна"
    assert rows[0]["executed"] is False
    mapped = map_inbox_row(rows[0], fio="Комарькова Анастасия Эдуардовна")
    assert mapped["title"] == "Подготовить презентацию для клиента"
    assert mapped["number"] == "ДО-17"
    assert mapped["source"] == SOURCE_INBOX
    assert mapped["author"] == "Жалыбин Максим Дмитриевич"
    assert mapped["performer"] == "Комарькова Анастасия Эдуардовна"
    assert mapped["role"] == ROLE_EXECUTOR
    assert mapped["channel"] == CHANNEL_SOAP
    assert mapped["created_at"].startswith("2026-09-01")
    assert mapped["due_at"].startswith("2026-09-10")
    assert mapped["ref_key"] == "task-9"
    assert mapped["done"] is False


def test_tasks_for_target_keeps_open_check_beside_executed_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """withExecuted в этой базе не отдаёт открытый шаг. Маршрут должен показать и его."""
    root = _soap(
        '<dm:return xmlns:dm="http://www.1c.ru/dm">'
        "<dm:items><dm:object>"
        "<dm:name>Исполнить задачу №6</dm:name>"
        "<dm:objectID><dm:id>exec-6</dm:id><dm:type>DMBusinessProcessTask</dm:type></dm:objectID>"
        "<dm:executed>true</dm:executed>"
        "<dm:businessProcessStep>Исполнить</dm:businessProcessStep>"
        "<dm:target><dm:name>Протокол</dm:name>"
        "<dm:objectID><dm:id>doc-047</dm:id><dm:type>DMInternalDocument</dm:type></dm:objectID></dm:target>"
        "</dm:object></dm:items>"
        "</dm:return>"
    )
    monkeypatch.setattr("app.tools.onec.dok_soap.execute_dm", lambda *_args, **_kwargs: root)
    monkeypatch.setattr(
        "app.tools.onec.dok_soap.open_tasks_for_target",
        lambda *_args, **_kwargs: [
            {
                "id": "check-6",
                "name": "Проверить: Задача №6",
                "step": "Проверить исполнение",
                "executed": False,
                "target_id": "doc-047",
            }
        ],
    )
    config = DokConfig("host", 81, "user", "secret", 5, "/doc")
    rows = tasks_for_target(config, "doc-047", "DMInternalDocument", timeout=5)
    assert [row["id"] for row in rows] == ["exec-6", "check-6"]
    assert rows[1]["step"] == "Проверить исполнение"


def test_merge_target_tasks_does_not_clear_executed() -> None:
    merged = merge_target_tasks(
        [{"id": "exec-6", "executed": True, "step": "Исполнить", "end": "2026-12-04T16:31:13"}],
        [{"id": "exec-6", "executed": False, "step": "", "comment": "уточнение"}],
    )
    assert merged == [
        {
            "id": "exec-6",
            "executed": True,
            "step": "Исполнить",
            "end": "2026-12-04T16:31:13",
            "comment": "уточнение",
        }
    ]


def test_completion_date_comes_from_execution_history() -> None:
    text = (
        'Исполнить задачу №3 ("Протокол ДР от 05.10.2026 9:46:42 (Протокол)")\n'
        "В документообороте во всех вкладках должна быть возможность создавать!\n\n"
        "История выполнения:\n"
        "------------------------------------\n"
        "06.10.2026 17:20, Соломичева Светлана Викторовна. Задача завершена.\n"
        "06.10.2026 17:01, Жалыбин Максим Дмитриевич. Задача выполнена.\n"
    )
    stamp = completion_from_history(text)
    assert stamp is not None
    assert stamp.strftime("%Y-%m-%d %H:%M") == "2026-10-06 17:01"
    mapped = map_inbox_row(
        {
            "id": "task-done",
            "description": text,
            "executed": True,
            "performer": "Жалыбин Максим Дмитриевич",
            "author": "Соломичева Светлана Викторовна",
            "begin": "2026-10-05T09:46:42",
            "due": "2026-10-08T23:59:00",
        },
        fio="Жалыбин Максим Дмитриевич",
    )
    assert mapped["done"] is True
    assert mapped["completed_at"].startswith("2026-10-06 17:01")
    still_open = map_inbox_row(
        {**{"id": "task-open", "description": text, "executed": False}},
        fio="Жалыбин Максим Дмитриевич",
    )
    assert still_open["completed_at"] == ""


def test_map_inbox_row_author_and_both_roles() -> None:
    author_row = {
        "id": "from-me",
        "number": "ДО-2",
        "description": "Проверить отчёт",
        "author": "Иванов И.И.",
        "performer": "Петров П.П.",
        "executed": False,
        "due": "2026-09-10T18:00:00",
        "begin": "2026-09-01T10:00:00",
    }
    mapped_author = map_inbox_row(author_row, fio="Иванов И.И.")
    assert mapped_author["role"] == ROLE_AUTHOR
    assert mapped_author["source"] == SOURCE_FROM_ME
    assert mapped_author["channel"] == CHANNEL_SOAP
    assert mapped_author["author"] == "Иванов И.И."
    assert mapped_author["performer"] == "Петров П.П."

    both_row = {
        **author_row,
        "id": "both",
        "performer": "Иванов И.И.",
        "role": ROLE_BOTH,
    }
    mapped_both = map_inbox_row(both_row, fio="Иванов И.И.")
    assert mapped_both["role"] == ROLE_BOTH
    assert mapped_both["source"] == SOURCE_FROM_ME
    assert mapped_both["performer"] == "Иванов И.И."


def test_slice_dump_for_user_performer_and_author() -> None:
    dump = {
        "endpoint": "http://host/doc/ws/dm.1cws",
        "rows": [
            {
                "id": "to-me",
                "performer": "Иванов И.И.",
                "author": "Петров П.П.",
                "executed": False,
                "due": "2026-09-10T18:00:00",
            },
            {
                "id": "from-me",
                "performer": "Сидоров С.С.",
                "author": "Иванов И.И.",
                "executed": False,
                "due": "2026-09-10T18:00:00",
            },
            {
                "id": "both",
                "performer": "Иванов И.И.",
                "author": "иванов и.и.",
                "executed": False,
                "due": "2026-09-10T18:00:00",
            },
            {
                "id": "other",
                "performer": "Петров П.П.",
                "author": "Сидоров С.С.",
                "executed": False,
                "due": "2026-09-10T18:00:00",
            },
        ],
    }
    sliced = slice_dump_for_user(dump, "Иванов И.И.")
    by_id = {row["id"]: row["role"] for row in sliced["rows"]}
    assert by_id == {"to-me": ROLE_EXECUTOR, "from-me": ROLE_AUTHOR, "both": ROLE_BOTH}
    assert sliced["count"] == 3
    assert task_role_for_user(dump["rows"][3], "Иванов И.И.") is None


def test_slice_dump_dedupes_repeated_task_id() -> None:
    dump = {
        "rows": [
            {
                "id": "dup-1",
                "number": "00001",
                "performer": "Иванов И.И.",
                "author": "Петров П.П.",
                "executed": False,
                "due": "2026-09-10T18:00:00",
            },
            {
                "id": "dup-1",
                "number": "00001",
                "performer": "Иванов И.И.",
                "author": "Петров П.П.",
                "executed": False,
                "due": "2026-09-10T18:00:00",
            },
        ],
    }
    sliced = slice_dump_for_user(dump, "Иванов И.И.")
    assert sliced["count"] == 1


def test_normalize_person_yo_and_spaces() -> None:
    assert normalize_person("Комарькова  Анастасия") == normalize_person("комарькова анастасия")
    assert normalize_person("Ёлкин") == normalize_person("елкин")


def test_person_names_match_full_fio_and_initials() -> None:
    full = "Ильченко Екатерина Александровна"
    short = "Ильченко Е.А."
    assert person_names_match(full, short)
    assert person_names_match(short, full)
    assert task_role_for_user(
        {"performer": short, "author": "Петров П.П."},
        full,
    ) == ROLE_EXECUTOR
    assert task_role_for_user(
        {"performer": "Сидоров С.С.", "author": full},
        short,
    ) == ROLE_AUTHOR


def test_slice_dump_ilchenko_style_roles() -> None:
    dump = {
        "rows": [
            {
                "id": "for-me",
                "performer": "Ильченко Е.А.",
                "author": "Жалыбин М. Д.",
                "executed": False,
            },
            {
                "id": "from-me",
                "performer": "Комарькова А. Э.",
                "author": "Ильченко Екатерина Александровна",
                "executed": False,
            },
        ],
    }
    sliced = slice_dump_for_user(dump, "Ильченко Екатерина Александровна")
    by_id = {row["id"]: row["role"] for row in sliced["rows"]}
    assert by_id == {"for-me": ROLE_EXECUTOR, "from-me": ROLE_AUTHOR}


def test_is_today_or_overdue() -> None:
    today = date(2026, 9, 16)
    assert is_today_or_overdue(
        {"executed": False, "due": "2026-09-16T18:00:00"}, today=today
    )
    assert is_today_or_overdue(
        {"executed": False, "due": "2026-09-10T10:00:00"}, today=today
    )
    assert not is_today_or_overdue(
        {"executed": False, "due": "2026-09-17T10:00:00"}, today=today
    )
    assert not is_today_or_overdue(
        {"executed": True, "due": "2026-09-10T10:00:00"}, today=today
    )
    assert is_today_or_overdue(
        {"executed": False, "due": "", "begin": "2026-09-16T09:00:00"}, today=today
    )
    assert not is_today_or_overdue(
        {"executed": False, "due": "0001-01-01T00:00:00", "begin": "2026-08-01T09:00:00"},
        today=today,
    )


def test_object_id_value_and_timeout_message() -> None:
    xml = object_id_value("user-1", "DMUser")
    assert 'xsi:type="dm:DMObjectID"' in xml
    assert "<dm:id>user-1</dm:id>" in xml
    assert "<dm:type>DMUser</dm:type>" in xml
    assert soap_timeout_message(45) == "Документооборот SOAP: нет ответа за 45 с"
    executor = performer_value({"id": "user-1", "name": "Иванов И.И.", "type": "DMUser"})
    assert 'xsi:type="dm:DMBusinessProcessTaskExecutor"' in executor
    assert "<dm:id>user-1</dm:id>" in executor
    assert "Иванов И.И." in executor


def _isolate_dok_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.tools.onec import dok_soap

    monkeypatch.setattr(dok_soap, "discover_env_files", lambda _explicit: [])
    monkeypatch.setattr(dok_soap, "_settings_mapping", lambda: {})
    for key in (
        "DOK_HTTP_SERVER",
        "DOK_HTTP_PORT",
        "DOK_HTTP_USER",
        "DOK_HTTP_PASSWORD",
        "DOK_HTTP_TIMEOUT",
        "DOK_HTTP_BASE_PATH",
        "DOCFLOW_ODATA_USERNAME",
        "DOCFLOW_ODATA_PASSWORD",
        "ODATA_USERNAME",
        "ODATA_PASSWORD",
        "ERP_LOGIN",
        "ERP_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)


def test_load_config_session_fio_password_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    config = load_config(username="Иванов И.И.", password="secret")
    assert config.user == "Иванов И.И."
    assert config.password == "secret"


def test_load_config_session_wins_over_dok_http(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("DOK_HTTP_USER", "env-user")
    monkeypatch.setenv("DOK_HTTP_PASSWORD", "env-pass")
    config = load_config()
    assert config.user == "env-user"
    assert config.password == "env-pass"
    session = load_config(username="Иванов И.И.", password="secret")
    assert session.user == "Иванов И.И."
    assert session.password == "secret"


def test_load_config_fallback_docflow_odata(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("DOCFLOW_ODATA_USERNAME", "doc-user")
    monkeypatch.setenv("DOCFLOW_ODATA_PASSWORD", "doc-pass")
    config = load_config()
    assert config.user == "doc-user"
    assert config.password == "doc-pass"


def test_load_config_fallback_odata(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("ODATA_USERNAME", "odata-user")
    monkeypatch.setenv("ODATA_PASSWORD", "odata-pass")
    config = load_config()
    assert config.server == "192.168.2.229"
    assert config.port == 81
    assert config.user == "odata-user"
    assert config.password == "odata-pass"


def test_load_config_fallback_erp(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("ERP_LOGIN", "erp-user")
    monkeypatch.setenv("ERP_PASSWORD", "erp-pass")
    config = load_config()
    assert config.user == "erp-user"
    assert config.password == "erp-pass"


def test_load_config_fallback_order(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("DOK_HTTP_USER", "dok-user")
    monkeypatch.setenv("DOK_HTTP_PASSWORD", "dok-pass")
    monkeypatch.setenv("DOCFLOW_ODATA_USERNAME", "doc-user")
    monkeypatch.setenv("DOCFLOW_ODATA_PASSWORD", "doc-pass")
    monkeypatch.setenv("ODATA_USERNAME", "odata-user")
    monkeypatch.setenv("ODATA_PASSWORD", "odata-pass")
    monkeypatch.setenv("ERP_LOGIN", "erp-user")
    monkeypatch.setenv("ERP_PASSWORD", "erp-pass")
    assert load_config().user == "dok-user"
    monkeypatch.delenv("DOK_HTTP_USER")
    monkeypatch.delenv("DOK_HTTP_PASSWORD")
    assert load_config().user == "doc-user"
    monkeypatch.delenv("DOCFLOW_ODATA_USERNAME")
    monkeypatch.delenv("DOCFLOW_ODATA_PASSWORD")
    assert load_config().user == "odata-user"
    monkeypatch.delenv("ODATA_USERNAME")
    monkeypatch.delenv("ODATA_PASSWORD")
    assert load_config().user == "erp-user"


def test_load_config_incomplete_pair_falls_through(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("DOK_HTTP_USER", "dok-only")
    monkeypatch.setenv("ODATA_USERNAME", "odata-user")
    monkeypatch.setenv("ODATA_PASSWORD", "odata-pass")
    config = load_config()
    assert config.user == "odata-user"
    assert config.password == "odata-pass"


def test_load_config_uses_settings_odata(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.tools.onec import dok_soap

    monkeypatch.setattr(dok_soap, "discover_env_files", lambda _explicit: [])
    monkeypatch.setattr(
        dok_soap,
        "_settings_mapping",
        lambda: {"ODATA_USERNAME": "settings-odata", "ODATA_PASSWORD": "settings-pass"},
    )
    for key in (
        "DOK_HTTP_USER",
        "DOK_HTTP_PASSWORD",
        "DOCFLOW_ODATA_USERNAME",
        "DOCFLOW_ODATA_PASSWORD",
        "ODATA_USERNAME",
        "ODATA_PASSWORD",
        "ERP_LOGIN",
        "ERP_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)
    config = load_config()
    assert config.user == "settings-odata"
    assert config.password == "settings-pass"


def test_load_config_missing_user_does_not_blame_server(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    with pytest.raises(RuntimeError, match="нет пользователя") as exc:
        load_config()
    assert "DOK_HTTP_SERVER" not in str(exc.value)
    assert "DOK_HTTP_USER" not in str(exc.value)
    assert "Войдите с паролем 1С" in str(exc.value)


def test_load_config_session_fio_without_password(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("ODATA_USERNAME", "odata-user")
    monkeypatch.setenv("ODATA_PASSWORD", "odata-pass")
    with pytest.raises(RuntimeError, match="нет пароля") as exc:
        load_config(username="Иванов И.И.")
    assert "DOK_HTTP_SERVER" not in str(exc.value)
    assert "DOK_HTTP_USER" not in str(exc.value)
    assert "Войдите с паролем 1С" in str(exc.value)
    assert "odata-user" not in str(exc.value)


def test_soap_configured_false_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    assert soap_configured() is False


def test_soap_configured_true_with_odata(monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_dok_env(monkeypatch)
    monkeypatch.setenv("ODATA_USERNAME", "odata-user")
    monkeypatch.setenv("ODATA_PASSWORD", "odata-pass")
    assert soap_configured() is True


def test_soap_configured_false_when_server_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.tools.onec import dok_soap

    def _no_server(**_kwargs):
        raise RuntimeError("Задайте DOK_HTTP_SERVER в окружении или .env")

    monkeypatch.setattr(dok_soap, "load_config", _no_server)
    assert soap_configured() is False


def test_dok_config_soap_url() -> None:
    config = DokConfig(
        server="192.168.2.229",
        port=81,
        user="svc",
        password="x",
        timeout=30,
        base_path="/doc",
    )
    assert config.soap_url() == "http://192.168.2.229:81/doc/ws/dm.1cws"
    assert config.auth_header().startswith("Basic ")


def test_dok_config_auth_header_encodings() -> None:
    import base64

    utf = DokConfig(
        server="192.168.2.229",
        port=81,
        user="Иванов",
        password="пароль",
        timeout=30,
        base_path="/doc",
        encoding="utf-8",
    )
    cp = utf.with_encoding("cp1251")
    assert utf.auth_header() != cp.auth_header()
    assert base64.b64decode(utf.auth_header().split(" ", 1)[1]) == "Иванов:пароль".encode("utf-8")
    assert base64.b64decode(cp.auth_header().split(" ", 1)[1]) == "Иванов:пароль".encode("cp1251")


def test_filter_ignored_needs_several_other_performers() -> None:
    from app.tools.onec.dok_soap import _filter_ignored

    assert _filter_ignored([], "Иванов И.И.") is False
    assert _filter_ignored([{"performer": "Иванов И.И."}], "Иванов И.И.") is False
    assert (
        _filter_ignored(
            [
                {"performer": "А"},
                {"performer": "Б"},
                {"performer": "В"},
                {"performer": "Иванов И.И."},
            ],
            "Иванов И.И.",
        )
        is True
    )


def test_fetch_inbox_does_not_dump_all_tasks(monkeypatch) -> None:
    from app.tools.onec import dok_soap

    modes: list[str | None] = []
    monkeypatch.setattr(
        dok_soap,
        "find_user",
        lambda *_args, **_kwargs: {"id": "1", "name": "Иванов И.И.", "type": "DMUser"},
    )

    def fake_list(*_args, **kwargs):
        modes.append(kwargs.get("filter_mode"))
        raise RuntimeError("Неизвестное поле в условии отбора: byUser")

    monkeypatch.setattr(dok_soap, "list_open_tasks", fake_list)
    config = DokConfig(
        server="192.168.2.229",
        port=81,
        user="svc",
        password="x",
        timeout=30,
        base_path="/doc",
    )
    with pytest.raises(RuntimeError, match="Неизвестное поле"):
        dok_soap.fetch_inbox(config, "Иванов И.И.", since_days=30, retrieve=False)
    assert modes == ["byUser", "performer"]


def test_fetch_inbox_keeps_dump_when_server_ignores_filter(monkeypatch) -> None:
    from app.tools.onec import dok_soap

    calls = {"n": 0}
    monkeypatch.setattr(
        dok_soap,
        "find_user",
        lambda *_args, **_kwargs: {"id": "1", "name": "Иванов И.И.", "type": "DMUser"},
    )

    def fake_list(*_args, **kwargs):
        calls["n"] += 1
        assert kwargs.get("filter_mode") == "byUser"
        return [
            {"id": "a", "performer": "А", "executed": False, "due": "2026-09-16T18:00:00"},
            {"id": "b", "performer": "Б", "executed": False, "due": "2026-09-16T18:00:00"},
            {"id": "c", "performer": "В", "executed": False, "due": "2026-09-16T18:00:00"},
            {
                "id": "mine",
                "performer": "Иванов И.И.",
                "executed": False,
                "due": "2026-09-16T18:00:00",
            },
        ]

    monkeypatch.setattr(dok_soap, "list_open_tasks", fake_list)
    config = DokConfig(
        server="192.168.2.229",
        port=81,
        user="svc",
        password="x",
        timeout=30,
        base_path="/doc",
    )
    payload = dok_soap.fetch_inbox(
        config,
        "Иванов И.И.",
        since_days=30,
        retrieve=False,
        today_and_overdue=True,
    )
    assert calls["n"] == 1
    assert payload["count"] == 1
    assert payload["rows"][0]["id"] == "mine"


def test_inbox_cache_shares_dump_across_users(tmp_path, monkeypatch) -> None:
    from app.tools.onec import dok_soap

    dok_soap._inbox_cache.clear()
    dok_soap._refreshing.clear()
    monkeypatch.setattr(dok_soap, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(
        dok_soap,
        "load_config",
        lambda **_kwargs: DokConfig(
            server="192.168.2.229",
            port=81,
            user="svc",
            password="x",
            timeout=210,
            base_path="/doc",
        ),
    )
    calls = {"n": 0}

    def fake_dump(*_args, **_kwargs):
        calls["n"] += 1
        return {
            "endpoint": "http://192.168.2.229:81/doc/ws/dm.1cws",
            "only_open": True,
            "count": 3,
            "rows": [
                {
                    "id": "1",
                    "performer": "Иванов И.И.",
                    "executed": False,
                    "due": "2026-09-16T18:00:00",
                },
                {
                    "id": "2",
                    "performer": "Петров П.П.",
                    "executed": False,
                    "due": "2026-09-10T18:00:00",
                },
                {
                    "id": "3",
                    "performer": "Сидоров С.С.",
                    "executed": False,
                    "due": "2026-09-20T18:00:00",
                },
            ],
        }

    monkeypatch.setattr(dok_soap, "fetch_open_dump", fake_dump)
    monkeypatch.setattr(dok_soap, "fetch_scoped_open_tasks", lambda *_args, **_kwargs: None)
    first = dok_soap.fetch_user_inbox_tasks("Иванов И.И.", today_and_overdue=True)
    second = dok_soap.fetch_user_inbox_tasks("Петров П.П.", today_and_overdue=True)
    assert calls["n"] == 1
    assert first["cached"] is False
    assert first["count"] == 1
    assert first["rows"][0]["id"] == "1"
    assert first["dump_count"] == 3
    assert second["cached"] is True
    assert second["count"] == 1
    assert second["rows"][0]["id"] == "2"

    third = dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", today_and_overdue=True, force_refresh=True
    )
    assert third["cached"] is True
    assert third["rows"][0]["id"] == "1"
    assert calls["n"] == 1

    for key, (fetched_at, payload) in list(dok_soap._inbox_cache.items()):
        dok_soap._inbox_cache[key] = (fetched_at - dok_soap._FORCE_REUSE_SEC - 5, payload)
    fourth = dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", today_and_overdue=True, force_refresh=True
    )
    assert fourth["cached"] is False
    assert fourth["rows"][0]["id"] == "1"
    assert calls["n"] == 2


def _session_dump_env(tmp_path, monkeypatch):
    from app.tools.onec import dok_soap

    dok_soap._inbox_cache.clear()
    dok_soap._refreshing.clear()
    dok_soap._verified_logins.clear()
    monkeypatch.setattr(dok_soap, "_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(
        dok_soap,
        "load_config",
        lambda username=None, password=None, **_kwargs: DokConfig(
            server="192.168.2.229",
            port=81,
            user=username or "svc",
            password=password or "x",
            timeout=210,
            base_path="/doc",
        ),
    )
    monkeypatch.setattr(dok_soap, "retrieve_tasks", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(dok_soap, "probe_by_user_delegates", lambda *_args, **_kwargs: {})
    dumps: list[str] = []

    def fake_dump(config, **_kwargs):
        dumps.append(config.user)
        return {
            "kind": "open_dump",
            "endpoint": config.soap_url(),
            "only_open": True,
            "count": 2,
            "rows": [
                {"id": "1", "performer": "Иванов И.И.", "executed": False, "due": "2026-09-16T18:00:00"},
                {"id": "2", "performer": "Петров П.П.", "executed": False, "due": "2026-09-10T18:00:00"},
            ],
        }

    monkeypatch.setattr(dok_soap, "fetch_open_dump", fake_dump)
    monkeypatch.setattr(dok_soap, "fetch_scoped_open_tasks", lambda *_args, **_kwargs: None)
    return dok_soap, dumps


def test_scoped_user_list_skips_full_dump(tmp_path, monkeypatch) -> None:
    dok_soap, dumps = _session_dump_env(tmp_path, monkeypatch)
    retrieves: list[list[str]] = []

    def scoped(_config, user_fio, **_kwargs):
        return (
            "user",
            [{"id": "mine", "performer": user_fio, "executed": False, "due": "2026-09-16T18:00:00"}],
        )

    def retrieve(_config, ids, **_kwargs):
        retrieves.append(list(ids))
        return []

    monkeypatch.setattr(dok_soap, "fetch_scoped_open_tasks", scoped)
    monkeypatch.setattr(dok_soap, "retrieve_tasks", retrieve)
    first = dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", username="ivanov", password="a"
    )
    assert retrieves == []
    second = dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", username="ivanov", password="a"
    )
    assert dumps == []
    assert first["cached"] is False
    assert first["count"] == 1
    assert first["rows"][0]["id"] == "mine"
    assert second["cached"] is True
    assert retrieves == [["mine"]]
    other = dok_soap.fetch_user_inbox_tasks(
        "Петров П.П.", username="petrov", password="b"
    )
    assert other["count"] == 1
    assert other["rows"][0]["performer"] == "Петров П.П."
    assert dumps == []


def test_scoped_full_list_is_shared_without_second_dump(tmp_path, monkeypatch) -> None:
    dok_soap, dumps = _session_dump_env(tmp_path, monkeypatch)
    calls = {"n": 0}

    def scoped(_config, _user_fio, **_kwargs):
        calls["n"] += 1
        return (
            "all",
            [
                {"id": "1", "performer": "Иванов И.И.", "executed": False, "due": "2026-09-16T18:00:00"},
                {"id": "2", "performer": "Петров П.П.", "executed": False, "due": "2026-09-10T18:00:00"},
            ],
        )

    monkeypatch.setattr(dok_soap, "fetch_scoped_open_tasks", scoped)
    monkeypatch.setattr(
        dok_soap,
        "find_user",
        lambda config, name, **_kwargs: {"id": "u", "name": name, "type": "DMUser"},
    )
    first = dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", today_and_overdue=True, username="ivanov", password="a"
    )
    second = dok_soap.fetch_user_inbox_tasks(
        "Петров П.П.", today_and_overdue=True, username="petrov", password="b"
    )
    assert calls["n"] == 1
    assert dumps == []
    assert first["rows"][0]["id"] == "1"
    assert second["cached"] is True
    assert second["rows"][0]["id"] == "2"


def test_scoped_timeout_does_not_start_full_dump(tmp_path, monkeypatch) -> None:
    dok_soap, dumps = _session_dump_env(tmp_path, monkeypatch)

    def scoped(*_args, **_kwargs):
        raise RuntimeError("Документооборот SOAP: нет ответа за 420 с")

    monkeypatch.setattr(dok_soap, "fetch_scoped_open_tasks", scoped)
    with pytest.raises(RuntimeError, match="420"):
        dok_soap.fetch_user_inbox_tasks("Иванов И.И.", username="ivanov", password="a")
    assert dumps == []


def test_session_dump_shared_after_login_check(tmp_path, monkeypatch) -> None:
    dok_soap, dumps = _session_dump_env(tmp_path, monkeypatch)
    checked: list[str] = []
    monkeypatch.setattr(
        dok_soap,
        "find_user",
        lambda config, name, **_kwargs: checked.append(config.user) or {"id": "u", "name": name},
    )
    first = dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", today_and_overdue=True, username="ivanov", password="a"
    )
    second = dok_soap.fetch_user_inbox_tasks(
        "Петров П.П.", today_and_overdue=True, username="petrov", password="b"
    )
    assert dumps == ["ivanov"]
    assert checked == ["petrov"]
    assert first["cached"] is False
    assert second["cached"] is True
    assert [row["id"] for row in second["rows"]] == ["2"]


def test_session_dump_not_shared_when_login_rejected(tmp_path, monkeypatch) -> None:
    dok_soap, dumps = _session_dump_env(tmp_path, monkeypatch)
    dok_soap.fetch_user_inbox_tasks(
        "Иванов И.И.", today_and_overdue=True, username="ivanov", password="a"
    )

    def reject(*_args, **_kwargs):
        raise RuntimeError("HTTP 401: Документооборот отклонил Basic-учётку")

    monkeypatch.setattr(dok_soap, "find_user", reject)
    with pytest.raises(RuntimeError, match="401"):
        dok_soap.fetch_user_inbox_tasks(
            "Петров П.П.", today_and_overdue=True, username="petrov", password="wrong"
        )
    assert dumps == ["ivanov"]


def test_background_refresh_skips_while_other_dump_runs(tmp_path, monkeypatch) -> None:
    import threading

    dok_soap, dumps = _session_dump_env(tmp_path, monkeypatch)
    finished = threading.Event()
    original_run = threading.Thread.run

    def run_and_signal(self):
        try:
            original_run(self)
        finally:
            if self.name == "dok-soap-refresh":
                finished.set()

    monkeypatch.setattr(threading.Thread, "run", run_and_signal)
    assert dok_soap._dump_gate.acquire(blocking=False)
    try:
        dok_soap._schedule_refresh(
            "dump|http://192.168.2.229:81/doc/ws/dm.1cws|1|ivanov|fp",
            endpoint="http://192.168.2.229:81/doc/ws/dm.1cws",
            only_open=True,
            user_fio="Иванов И.И.",
            stale_at=0.0,
            env_file=None,
            username="ivanov",
            password="a",
        )
        assert finished.wait(5)
    finally:
        dok_soap._dump_gate.release()
    assert dumps == []
    assert not dok_soap._refreshing


def test_read_cached_dump_rows_keeps_only_newest_open_inbox(tmp_path, monkeypatch) -> None:
    """Перенос срока оставляет старую задачу в прошлом снимке. В расчёт берём свежий ящик."""
    import json

    from app.tools.onec import dok_soap

    folder = tmp_path / "docflow_inbox"
    folder.mkdir()
    monkeypatch.setattr(dok_soap, "_cache_dir", lambda: folder)

    def _write(name: str, fetched_at: float, rows: list[dict], *, only_open: bool = True) -> None:
        payload = {"kind": "open_dump", "only_open": only_open, "rows": rows}
        (folder / name).write_text(
            json.dumps({"fetched_at": fetched_at, "payload": payload}, ensure_ascii=False),
            encoding="utf-8",
        )

    _write(
        "old.json",
        1.0,
        [
            {
                "id": "old-overdue",
                "name": "Исполнить задачу №6",
                "performer": "Жалыбин Максим Дмитриевич",
                "due": "2026-10-01T23:59:59",
                "executed": False,
            },
            {
                "id": "moved",
                "name": "Исполнить заявку",
                "performer": "Жалыбин Максим Дмитриевич",
                "due": "2026-10-02T23:59:59",
                "executed": False,
            },
        ],
    )
    _write(
        "new.json",
        2.0,
        [
            {
                "id": "moved",
                "name": "Исполнить заявку",
                "performer": "Жалыбин Максим Дмитриевич",
                "due": "2026-10-09T23:59:59",
                "executed": False,
            }
        ],
    )
    _write(
        "period.json",
        3.0,
        [{"id": "closed", "executed": True, "name": "Уже сдано"}],
        only_open=False,
    )

    rows, includes_completed = dok_soap.read_cached_dump_rows()
    assert includes_completed is False
    assert [row["id"] for row in rows] == ["moved"]
    assert rows[0]["due"] == "2026-10-09T23:59:59"
    left = dok_soap.read_cached_left_inbox_rows()
    assert [row["id"] for row in left] == ["old-overdue"]
    assert left[0]["executed"] is True
