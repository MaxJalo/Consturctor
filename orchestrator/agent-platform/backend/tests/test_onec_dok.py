"""HTTP документооборота режется проверкой прав объекта, а не списком видов документов."""

from __future__ import annotations

import pytest

from app.platform.onec_dok import card_object, derived_files_catalog, file_refusal, files_catalog, http_read, same_person

FIO = "Карташова Анастасия Эдуардовна"
USER = "dddddddd-dddd-dddd-dddd-dddddddddddd"
CARD = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
FILE = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
OTHER = "cccccccc-cccc-cccc-cccc-cccccccccccc"
ORG = "11111111-1111-1111-1111-111111111111"
SECRET = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"


def test_person_match_accepts_initials() -> None:
    assert same_person(FIO, "Карташова А.Э.")
    assert same_person(FIO, "Карташова Анастасия")
    assert not same_person(FIO, "Иванов Иван Иванович")


def test_files_catalog_follows_any_object() -> None:
    assert derived_files_catalog("Document_ТД_СлужебнаяЗаписка") == "Catalog_ТД_СлужебнаяЗапискаПрисоединенныеФайлы"
    assert derived_files_catalog("Документ.ТД_ЗаявкаНаОплату") == "Catalog_ТД_ЗаявкаНаОплатуПрисоединенныеФайлы"
    assert derived_files_catalog("Task_ЗадачаИсполнителя") == "Catalog_ЗадачаИсполнителяПрисоединенныеФайлы"
    assert card_object("Catalog_ТД_СлужебнаяЗапискаПрисоединенныеФайлы") == "Document_ТД_СлужебнаяЗаписка"
    assert derived_files_catalog("Catalog_ТД_СлужебнаяЗапискаПрисоединенныеФайлы") == (
        "Catalog_ТД_СлужебнаяЗапискаПрисоединенныеФайлы"
    )


def test_files_catalog_prefers_the_object_relation(monkeypatch: pytest.MonkeyPatch) -> None:
    def describe(name: str) -> dict:
        assert name == "Document_ТД_НовыйДокумент"
        return {
            "name": name,
            "related_sets": [
                "Catalog_СовсемДругоеИмяПрисоединенныеФайлы",
                "Document_ТД_НовыйДокумент_Строки",
            ],
        }

    monkeypatch.setattr("app.platform.onec_odata.describe", describe)
    assert files_catalog("Document_ТД_НовыйДокумент") == "Catalog_СовсемДругоеИмяПрисоединенныеФайлы"


def test_files_catalog_falls_back_to_the_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def describe(_name: str) -> dict:
        raise RuntimeError("описание не опубликовано")

    monkeypatch.setattr("app.platform.onec_odata.describe", describe)
    assert files_catalog("Документ.ТД_ЕщёОдин") == "Catalog_ТД_ЕщёОдинПрисоединенныеФайлы"


def test_file_of_another_card_is_refused() -> None:
    assert file_refusal(allowed=True, reason="", owner=OTHER, ref=CARD)
    assert file_refusal(allowed=True, reason="", owner="", ref=CARD)
    assert file_refusal(allowed=False, reason="Нет права.", owner=CARD, ref=CARD) == "Нет права."
    assert file_refusal(allowed=True, reason="", owner=CARD, ref=CARD) == ""


@pytest.mark.parametrize("tool", ["onec.sql_query", "onec.docflow_create", "onec.erp_assignments_write", "custom.http"])
def test_write_and_foreign_tools_are_refused(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    monkeypatch.setattr("app.platform.onec_rights.check_access", lambda **_kwargs: pytest.fail("проверка не нужна"))
    monkeypatch.setattr("app.platform.onec_dok._invoke", lambda *_args, **_kwargs: pytest.fail("HTTP не должен вызываться"))
    result = http_read(object_name="Document_ТД_НовыйДокумент", tool=tool)
    assert result["allowed"] is False
    assert result["rows"] == []


def test_denied_right_does_not_call_http(monkeypatch: pytest.MonkeyPatch) -> None:
    def check_access(**kwargs: object) -> dict:
        assert kwargs["object_name"] == "Document_ТД_СлужебнаяЗаписка"
        return {"allowed": False, "user": FIO, "reason": "Нет права чтения Документ.ТД_СлужебнаяЗаписка."}

    monkeypatch.setattr("app.platform.onec_rights.check_access", check_access)
    monkeypatch.setattr("app.platform.onec_dok._invoke", lambda *_args, **_kwargs: pytest.fail("HTTP не должен вызываться"))
    result = http_read(object_name="Document_ТД_СлужебнаяЗаписка", tool="onec.docflow_memos")
    assert result["allowed"] is False
    assert result["rows"] == []


@pytest.mark.parametrize(
    ("object_name", "tool"),
    [
        ("Document_ТД_СлужебнаяЗаписка", "onec.docflow_memos"),
        ("Document_ТД_ЗаявкаНаОплату", "onec.docflow_future"),
    ],
)
def test_new_http_read_keeps_only_the_user(monkeypatch: pytest.MonkeyPatch, object_name: str, tool: str) -> None:
    def check_access(**kwargs: object) -> dict:
        assert kwargs["object_name"] == object_name
        return {
            "allowed": True,
            "user": FIO,
            "card_restricted": True,
            "card_fields": ["Ответственный_Key"],
            "actor_refs": [USER],
            "reason": "Карточка открывается только участнику.",
        }

    def invoke(called: str, arguments: dict) -> dict:
        assert called == tool
        assert "fio" not in arguments
        assert "access_token" not in arguments
        assert arguments["limit"] == 20
        return {
            "items": [
                {"number": "1", "title": "Моя", "Ответственный_Key": USER},
                {"number": "2", "title": "Чужая", "Ответственный_Key": OTHER},
                {"number": "3", "title": "По фамилии", "Подготовил": "Карташова А.Э."},
                {"number": "4", "title": "Замещаю", "performer": "Петров Пётр Петрович", "role": "delegate"},
                {"number": "5", "title": FIO, "performer": "Иванов Иван Иванович"},
                {"number": "6", "title": "Без владельца"},
            ],
            "titles": ["Чужая карточка", "Ещё одна"],
            "count": 6,
        }

    monkeypatch.setattr("app.platform.onec_rights.check_access", check_access)
    monkeypatch.setattr("app.platform.onec_dok._invoke", invoke)
    result = http_read(
        object_name=object_name,
        tool=tool,
        arguments={"limit": 20, "fio": "Иванов Иван Иванович", "access_token": "чужой"},
    )
    assert result["allowed"] is True
    assert result["object"] == object_name
    titles = [row["title"] for row in result["result"]["items"]]
    assert titles == ["Моя", "По фамилии", "Замещаю"]
    assert result["result"]["titles"] == []
    assert result["result"]["count"] == 3
    assert "Чужая" not in str(result["rows"])


def test_unmarked_payload_is_withheld(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {"allowed": True, "user": FIO, "card_restricted": True, "reason": "только участник"},
    )
    monkeypatch.setattr(
        "app.platform.onec_dok._invoke",
        lambda *_args, **_kwargs: {"items": [{"title": "Ничья", "number": "1"}, {"title": "Тоже", "number": "2"}]},
    )
    result = http_read(object_name="Document_ТД_Будущий", tool="onec.docflow_future")
    assert result["rows"] == []
    assert result["count"] == 0
    assert "не пометил" in result["note"]


def test_catalog_without_a_card_rule_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {"allowed": True, "user": FIO, "reason": "Право есть."},
    )
    monkeypatch.setattr(
        "app.platform.onec_dok._invoke",
        lambda *_args, **_kwargs: {"items": [{"Code": "1", "Description": "Гвоздь"}, {"Code": "2", "Description": "Шуруп"}]},
    )
    result = http_read(object_name="Catalog_Номенклатура", tool="onec.docflow_future")
    assert [row["Description"] for row in result["result"]["items"]] == ["Гвоздь", "Шуруп"]
    assert "целиком" in result["note"]


def test_rls_keeps_the_user_and_the_allowed_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {
            "allowed": True,
            "user": FIO,
            "rls": True,
            "allowed_values": [ORG],
            "reason": "только свои организации",
        },
    )
    monkeypatch.setattr(
        "app.platform.onec_dok._invoke",
        lambda *_args, **_kwargs: {
            "items": [
                {"title": "Моя", "performer": FIO},
                {"title": "Наша", "Организация_Key": ORG},
                {"title": "Чужая организация", "Организация_Key": OTHER},
                {"title": "Пустая"},
            ]
        },
    )
    result = http_read(object_name="Document_ТД_ЗаявкаНаОплату", tool="onec.docflow_payment_requests")
    assert [row["title"] for row in result["result"]["items"]] == ["Моя", "Наша"]


def test_hidden_stamp_drops_the_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {
            "allowed": True,
            "user": FIO,
            "confidential": True,
            "hidden_stamps": [{"ref": SECRET, "name": "Конфиденциально"}],
            "reason": "гриф закрыт",
        },
    )
    monkeypatch.setattr(
        "app.platform.onec_dok._invoke",
        lambda *_args, **_kwargs: {
            "items": [
                {"title": "Моя открытая", "performer": FIO},
                {"title": "Моя закрытая", "performer": FIO, "ГрифДоступа_Key": SECRET},
            ]
        },
    )
    result = http_read(object_name="Document_ТД_ПриказНаПремирование", tool="onec.docflow_incentive_orders")
    assert [row["title"] for row in result["result"]["items"]] == ["Моя открытая"]


def test_privileged_user_sees_the_http_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {"allowed": True, "privileged": True, "user": FIO, "reason": "полные права"},
    )
    monkeypatch.setattr(
        "app.platform.onec_dok._invoke",
        lambda *_args, **_kwargs: {
            "items": [
                {"title": "Моя", "performer": FIO},
                {"title": "Чужая", "performer": "Иванов Иван Иванович"},
            ]
        },
    )
    result = http_read(object_name="Задача.ЗадачаИсполнителя", tool="onec.docflow_tasks")
    assert [row["title"] for row in result["result"]["items"]] == ["Моя", "Чужая"]


def test_file_is_not_downloaded_when_the_card_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {"allowed": False, "user": FIO, "reason": "Карточку открыть нельзя."},
    )
    monkeypatch.setattr("app.platform.onec_dok._file_owner", lambda *_args, **_kwargs: pytest.fail("файл не читаем"))
    monkeypatch.setattr("app.platform.onec_dok._invoke", lambda *_args, **_kwargs: pytest.fail("файл не скачиваем"))
    result = http_read(object_name="Document_ТД_НовыйДокумент", ref=CARD, file_id=FILE)
    assert result["allowed"] is False
    assert "нельзя" in result["reason"]


@pytest.mark.parametrize(
    ("object_name", "catalog", "checked"),
    [
        ("Document_ТД_НовыйДокумент", "Catalog_ТД_НовыйДокументПрисоединенныеФайлы", "Document_ТД_НовыйДокумент"),
        ("Документ.ТД_ДругойДокумент", "Catalog_ТД_ДругойДокументПрисоединенныеФайлы", "Документ.ТД_ДругойДокумент"),
        (
            "Catalog_ТД_НовыйДокументПрисоединенныеФайлы",
            "Catalog_ТД_НовыйДокументПрисоединенныеФайлы",
            "Document_ТД_НовыйДокумент",
        ),
    ],
)
def test_file_of_a_new_document_uses_its_catalog(
    monkeypatch: pytest.MonkeyPatch,
    object_name: str,
    catalog: str,
    checked: str,
) -> None:
    def check_access(**kwargs: object) -> dict:
        assert kwargs["object_name"] == checked
        assert kwargs["ref"] == CARD
        return {"allowed": True, "user": FIO, "reason": "Карточку открыть можно."}

    def describe(_name: str) -> dict:
        raise RuntimeError("описание не опубликовано")

    def invoke(tool: str, arguments: dict) -> dict:
        assert tool == "onec.download_artifact"
        assert arguments["file_id"] == FILE
        assert arguments["entity"] == catalog
        return {"filename": "карточка.pdf", "content_base64": "YQ=="}

    monkeypatch.setattr("app.platform.onec_rights.check_access", check_access)
    monkeypatch.setattr("app.platform.onec_odata.describe", describe)
    monkeypatch.setattr("app.platform.onec_dok._file_owner", lambda _catalog, file_id: CARD if file_id == FILE else OTHER)
    monkeypatch.setattr("app.platform.onec_dok._invoke", invoke)
    result = http_read(object_name=object_name, ref=CARD, file_id=FILE)
    assert result["allowed"] is True
    assert result["catalog"] == catalog
    assert result["filename"] == "карточка.pdf"
    assert result["content_base64"] == "YQ=="


def test_file_of_another_owner_is_not_downloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.check_access",
        lambda **_kwargs: {"allowed": True, "user": FIO, "reason": "Карточку открыть можно."},
    )
    monkeypatch.setattr("app.platform.onec_odata.describe", lambda _name: (_ for _ in ()).throw(RuntimeError("нет")))
    monkeypatch.setattr("app.platform.onec_dok._file_owner", lambda *_args, **_kwargs: OTHER)
    monkeypatch.setattr("app.platform.onec_dok._invoke", lambda *_args, **_kwargs: pytest.fail("файл не скачиваем"))
    result = http_read(object_name="Document_ТД_НовыйДокумент", ref=CARD, file_id=FILE)
    assert result["allowed"] is False
    assert "не принадлежит" in result["reason"]
