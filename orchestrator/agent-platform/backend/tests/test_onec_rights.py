"""Инструмент check_access отвечает, можно ли текущему пользователю сделать задуманное."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.platform.onec_chat import first_prompt
from app.platform.onec_rights import Rights, RightsError, check_access, entity_candidates, participant_fields

ORG = "11111111-1111-1111-1111-111111111111"
USER = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
SECRET = "cccccccc-cccc-cccc-cccc-cccccccccccc"
OPEN = "dddddddd-dddd-dddd-dddd-dddddddddddd"
ORDER = "Document_ТД_ПриказНаПремирование"


def _rights(**overrides: object) -> Rights:
    data: dict[str, object] = {
        "fio": "Карташова Анастасия Эдуардовна",
        "privileged": False,
        "viewable": frozenset({"Документ.ТД_Поручения", "Справочник.Номенклатура", "РегистрНакопления.ТоварыНаСкладах"}),
        "writable": frozenset({"Справочник.Номенклатура"}),
        "rls_restricted": True,
        "allowed_values": frozenset({ORG}),
    }
    data.update(overrides)
    return Rights(**data)  # type: ignore[arg-type]


def test_entity_candidates_include_the_owner_of_a_tabular_section() -> None:
    assert entity_candidates("Document_ТД_Поручения_Поручения") == [
        "Документ.ТД_Поручения_Поручения",
        "Документ.ТД_Поручения",
    ]
    assert entity_candidates("AccumulationRegister_ТоварыНаСкладах/Balance()") == [
        "РегистрНакопления.ТоварыНаСкладах"
    ]


def test_rules_tell_the_agent_to_ask_before_reading() -> None:
    text = first_prompt("что я вижу в базе", Path("."))
    assert "check_access" in text
    assert "dok_http" in text
    assert "любому объекту" in text
    assert "dok_tasks" not in text
    assert "dok_file" not in text
    assert "Перед COM не вызывай" in text
    assert "групп доступа" in text
    assert "исполнитель строки" not in text


def test_missing_object_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.platform.onec_rights.load_rights", lambda: pytest.fail("профиль не нужен"))
    verdict = check_access()
    assert verdict["allowed"] is False
    assert "объект" in verdict["reason"]


def test_unknown_name_does_not_load_rights(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.platform.onec_rights.load_rights", lambda: pytest.fail("профиль не нужен"))
    verdict = check_access(object_name="просто текст")
    assert verdict["allowed"] is False
    assert "Не удалось понять" in verdict["reason"]


def test_role_and_rls_values_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.platform.onec_rights.load_rights", lambda: _rights())
    denied = check_access(object_name="Document_ЗаказКлиента")
    assert denied["allowed"] is False
    assert denied["user"] == "Карташова Анастасия Эдуардовна"
    assert "Нет права чтения" in denied["reason"]

    tabular = check_access(object_name="Document_ТД_Поручения_Поручения")
    assert tabular["allowed"] is True
    assert tabular["rls"] is True
    assert tabular["allowed_values"] == [ORG]

    query = check_access(query_text="ВЫБРАТЬ Ссылка ИЗ Документ.ТД_Поручения КАК Док")
    assert query["allowed"] is True
    assert query["objects"] == ["Документ.ТД_Поручения"]


def test_empty_access_values_close_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(allowed_values=frozenset()),
    )
    verdict = check_access(object_name="Документ.ТД_Поручения")
    assert verdict["allowed"] is False
    assert "значен" in verdict["reason"]


def test_write_uses_writable_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(rls_restricted=False),
    )
    assert check_access(object_name="Справочник.Номенклатура", action="write")["allowed"] is True
    denied = check_access(object_name="Документ.ТД_Поручения", action="write")
    assert denied["allowed"] is False
    assert "изменения" in denied["reason"]


def test_privileged_user_has_no_rls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(privileged=True, rls_restricted=False),
    )
    verdict = check_access(object_name="Document_ЗаказКлиента")
    assert verdict["allowed"] is True
    assert verdict["privileged"] is True
    assert verdict["rls"] is False
    assert verdict["allowed_values"] == []


def test_participant_fields_are_people_not_product_options() -> None:
    assert participant_fields(
        ["ОтветственноеЛицо_Key", "Исполнитель_Key", "Проверяющий_Key", "ИсполнениеПоДавлению_Key", "Number"]
    ) == ["ОтветственноеЛицо_Key", "Исполнитель_Key", "Проверяющий_Key"]


def test_list_says_a_card_opens_only_for_its_participant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(user_ref=USER, rls_restricted=False),
    )
    monkeypatch.setattr(
        "app.platform.onec_rights._card_context",
        lambda _object_name, _ref: (["Исполнитель_Key", "Ответственный_Key"], set(), True),
    )
    verdict = check_access(object_name="Document_ТД_Поручения")
    assert verdict["allowed"] is True
    assert verdict["card_restricted"] is True
    assert verdict["card_fields"] == ["Исполнитель_Key", "Ответственный_Key"]
    assert USER in verdict["actor_refs"]


def test_foreign_card_is_closed_and_own_card_is_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(user_ref=USER, rls_restricted=False),
    )
    monkeypatch.setattr(
        "app.platform.onec_rights._card_context",
        lambda _object_name, _ref: (["ОтветственноеЛицо_Key"], {OTHER}, True),
    )
    closed = check_access(object_name="Document_ТД_Поручения", ref=OTHER)
    assert closed["allowed"] is False
    assert "открыть нельзя" in closed["reason"]

    monkeypatch.setattr(
        "app.platform.onec_rights._card_context",
        lambda _object_name, _ref: (["ОтветственноеЛицо_Key"], {USER}, True),
    )
    opened = check_access(object_name="Document_ТД_Поручения", ref=USER)
    assert opened["allowed"] is True
    assert "открыть можно" in opened["reason"]


def test_full_rights_skip_the_card_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(privileged=True, rls_restricted=False),
    )
    monkeypatch.setattr(
        "app.platform.onec_rights._card_context",
        lambda _object_name, _ref: pytest.fail("полные права карточку не проверяют"),
    )
    verdict = check_access(object_name="Document_ТД_Поручения", ref=OTHER)
    assert verdict["allowed"] is True
    assert "card_restricted" not in verdict


def test_confidential_list_keeps_only_open_stamps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(rls_restricted=False, viewable=frozenset({"Документ.ТД_ПриказНаПремирование"})),
    )
    monkeypatch.setattr("app.platform.onec_rights._card_context", lambda _name, _ref: ([], set(), True))
    monkeypatch.setattr("app.platform.onec_rights._stamp_entity", lambda _name: ORDER)
    monkeypatch.setattr(
        "app.platform.onec_rights._access_stamps",
        lambda: ([{"ref": SECRET, "name": "Конфиденциальный"}], [{"ref": OPEN, "name": "Общий"}]),
    )
    verdict = check_access(object_name=ORDER)
    assert verdict["allowed"] is True
    assert verdict["confidential"] is True
    assert verdict["hidden_stamps"][0]["name"] == "Конфиденциальный"
    assert f"guid'{OPEN}'" in verdict["reason"]
    assert "закрыт" in verdict["reason"]


def test_confidential_card_is_closed_and_open_stamp_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(rls_restricted=False, viewable=frozenset({"Документ.ТД_ПриказНаПремирование"})),
    )
    monkeypatch.setattr("app.platform.onec_rights._card_context", lambda _name, _ref: ([], set(), True))
    monkeypatch.setattr("app.platform.onec_rights._stamp_entity", lambda _name: ORDER)
    monkeypatch.setattr(
        "app.platform.onec_rights._access_stamps",
        lambda: ([{"ref": SECRET, "name": "Конфиденциальный"}], [{"ref": OPEN, "name": "Общий"}]),
    )
    monkeypatch.setattr("app.platform.onec_rights._stamp_of_card", lambda _entity, _ref: SECRET)
    closed = check_access(object_name=ORDER, ref=OTHER)
    assert closed["allowed"] is False
    assert "конфиденциальн" in closed["reason"].lower()

    monkeypatch.setattr("app.platform.onec_rights._stamp_of_card", lambda _entity, _ref: OPEN)
    opened = check_access(object_name=ORDER, ref=USER)
    assert opened["allowed"] is True
    assert opened["confidential"] is True


def test_full_rights_skip_confidential_stamps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.platform.onec_rights.load_rights",
        lambda: _rights(privileged=True, rls_restricted=False),
    )
    monkeypatch.setattr(
        "app.platform.onec_rights._stamp_entity",
        lambda _name: pytest.fail("полные права гриф не проверяют"),
    )
    verdict = check_access(object_name=ORDER)
    assert verdict["allowed"] is True
    assert "confidential" not in verdict


def test_rights_service_failure_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Rights:
        raise RightsError("Нет сессии Оркестратора, поэтому права 1С проверить нельзя.")

    monkeypatch.setattr("app.platform.onec_rights.load_rights", broken)
    verdict = check_access(object_name="Справочник.Номенклатура")
    assert verdict["allowed"] is False
    assert "сессии" in verdict["reason"]
