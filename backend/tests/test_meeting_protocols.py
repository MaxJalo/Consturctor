"""Unit tests for Document_ТД_Протокол OData list search (RK / SD)."""

from __future__ import annotations

import pytest

from app.services.meeting_protocols import (
    PROTOCOL_ENTITY,
    build_protocol_filter,
    list_meeting_protocols,
    normalize_protocol_row,
    stub_meeting_protocols,
)


def test_build_protocol_filter_rk_review() -> None:
    filt = build_protocol_filter({"meeting_kind": "rk"}, kind="rk")
    assert "DeletionMark eq false" in filt
    assert "startswith(Number,'РК')" in filt
    assert "Posted eq false" in filt
    assert "Статус eq 'Подготовлен'" in filt


def test_build_protocol_filter_psd_mark_only() -> None:
    filt = build_protocol_filter({"psd_mark": True}, kind="sd")
    assert "startswith(Number,'ПСД')" in filt
    assert "СПГ" not in filt
    assert "Posted eq false" not in filt
    assert "Статус ne 'Закрыт'" not in filt


def test_build_protocol_filter_sd_prefixes() -> None:
    filt = build_protocol_filter({"meeting_kind": "sd", "review_only": False}, kind="sd")
    assert "startswith(Number,'ПСД')" in filt
    assert "startswith(Number,'СПГ')" in filt
    assert "startswith(Number,'СД')" in filt
    assert "Статус ne 'Закрыт'" in filt


def test_build_protocol_filter_number_and_dates() -> None:
    filt = build_protocol_filter(
        {
            "meeting_kind": "rk",
            "number": "РК__001_О_037",
            "date_from": "2026-09-01",
            "date_to": "2026-09-10",
            "review_only": False,
            "include_closed": True,
        },
        kind="rk",
    )
    assert "Number eq 'РК__001_О_037'" in filt
    assert "Date ge datetime'2026-09-01T00:00:00'" in filt
    assert "Date le datetime'2026-09-10T23:59:59'" in filt
    assert "startswith" not in filt


def test_normalize_protocol_row_needs_review() -> None:
    row = {
        "Ref_Key": "8003225f-ab4c-11f1-987b-6cb31113810c",
        "Number": "СПГ_076_О_169",
        "Date": "2026-09-08T09:13:49",
        "ДатаСоздания": "2026-09-04T09:13:49",
        "Posted": False,
        "Статус": "Подготовлен",
        "ТемаСовещания": {"Description": "Совет директоров по ГК"},
        "ВидСовещания": "Отчетное",
    }
    item = normalize_protocol_row(row, kind="sd")
    assert item["number"] == "СПГ_076_О_169"
    assert item["created_at"] == "2026-09-04T09:13:49"
    assert item["needs_review"] is True
    assert item["meeting_topic"] == "Совет директоров по ГК"


def test_build_protocol_list_path_has_expand() -> None:
    from app.services.meeting_protocols import build_protocol_list_path

    path = build_protocol_list_path(
        odata_filter="DeletionMark eq false",
        limit=10,
    )
    assert path.startswith("Document_ТД_Протокол?")
    assert "$expand=ТемаСовещания" in path


def test_build_protocol_list_path_selects_header_and_access_keys_only() -> None:
    from app.services.meeting_protocols import build_protocol_list_path

    path = build_protocol_list_path(odata_filter="DeletionMark eq false", limit=10)
    select = path.split("$select=", 1)[1].split("&", 1)[0].split(",")
    assert {"Ref_Key", "Number", "Комментарий", "ТемаСовещания/Description"} <= set(select)
    assert "ПрисутствующиеНаСовещании/Участник_Key" in select
    assert "ТемаСовещания_Key" in select
    assert not any("Файл" in field for field in select)


def test_list_meeting_protocols_odata(monkeypatch) -> None:
    sample = {
        "Ref_Key": "e72f4680-aa87-11f1-987a-6cb31113810e",
        "Number": "РК__001_О_037",
        "Date": "2026-09-08T09:46:25",
        "Posted": True,
        "Статус": "НаИсполнении",
        "ТемаСовещания": "Заседание РК",
    }

    def fake_fetch(args: dict) -> dict:
        assert args["entity"] == PROTOCOL_ENTITY
        path = str(args.get("path") or "")
        assert args.get("resolve_navigation") is False
        assert "startswith" in path and "Number" in path
        return {"value": [sample], "path": path or PROTOCOL_ENTITY, "summary": "ok"}

    monkeypatch.setattr("app.services.onec_tools._fetch_odata_list", fake_fetch)
    result = list_meeting_protocols({"meeting_kind": "rk", "date": "2026-09-08"})
    assert result["source"] == "odata"
    assert result["count"] == 1
    assert result["protocols"][0]["number"] == "РК__001_О_037"
    assert result["protocols"][0]["meeting_kind"] == "rk"


def test_list_meeting_protocols_second_call_skips_odata(monkeypatch) -> None:
    from app.services import meeting_protocols

    calls = {"n": 0}
    sample = {
        "Ref_Key": "e72f4680-aa87-11f1-987a-6cb31113810e",
        "Number": "РК__001_О_099",
        "Date": "2026-01-15T09:00:00",
        "Posted": True,
        "Статус": "НаИсполнении",
    }

    def fake_fetch(_args: dict) -> dict:
        calls["n"] += 1
        return {"value": [sample], "path": PROTOCOL_ENTITY, "summary": "ok"}

    meeting_protocols._protocol_list_cache.clear()
    monkeypatch.setattr("app.services.onec_tools._fetch_odata_list", fake_fetch)
    args = {"meeting_kind": "rk", "date": "2026-01-15", "review_only": False, "include_closed": True}
    first = list_meeting_protocols(args)
    second = list_meeting_protocols(args)
    assert calls["n"] == 1
    assert first["count"] == 1
    assert second["count"] == 1
    assert second.get("cache") == "protocol_list"


def test_fill_missing_protocol_topics_uses_one_catalog_query(monkeypatch) -> None:
    from app.services.meeting_protocols import _fill_missing_protocol_topics

    calls: list[str] = []

    def fake_get(args: dict) -> dict:
        calls.append(str(args.get("path") or ""))
        return {
            "data": {
                "value": [
                    {"Ref_Key": "11111111-1111-1111-1111-111111111111", "Description": "Планёрка"},
                    {"Ref_Key": "22222222-2222-2222-2222-222222222222", "Description": "Совет"},
                ]
            }
        }

    monkeypatch.setattr("app.services.onec_tools._odata_get", fake_get)
    rows = [
        {"Ref_Key": "a", "ТемаСовещания": {"Description": "Уже есть"}},
        {"Ref_Key": "b", "ТемаСовещания_Key": "11111111-1111-1111-1111-111111111111"},
        {"Ref_Key": "c", "ТемаСовещания_Key": "22222222-2222-2222-2222-222222222222"},
    ]
    _fill_missing_protocol_topics(rows)
    assert len(calls) == 1
    assert "Catalog_ТД_ТемыСовещаний" in calls[0]
    assert rows[0]["ТемаСовещания"]["Description"] == "Уже есть"
    assert rows[1]["ТемаСовещания"]["Description"] == "Планёрка"
    assert rows[2]["ТемаСовещания"]["Description"] == "Совет"
    from app.services.onec_tools import OnecToolError

    def boom(_args: dict) -> dict:
        raise OnecToolError("HTTP 403")

    monkeypatch.setattr("app.services.onec_tools._fetch_odata_list", boom)
    result = list_meeting_protocols({"meeting_kind": "sd"})
    assert result["protocols"] == []
    assert "403" in result["error"]


def test_stub_meeting_protocols() -> None:
    result = stub_meeting_protocols({"meeting_kind": "rk", "date": "2026-09-08"})
    assert result["source"] == "stub"
    assert result["protocols"] == []


def test_normalize_kind_invalid() -> None:
    from app.services.meeting_protocols import _normalize_kind

    with pytest.raises(ValueError, match="meeting_kind"):
        _normalize_kind("unknown")


def test_build_protocol_filter_sd_includes_psd() -> None:
    filt = build_protocol_filter(
        {"meeting_kind": "sd", "date_from": "2026-09-01", "date_to": "2026-09-30"},
        kind="sd",
    )
    assert "startswith(Number,'ПСД')" in filt
    assert "Date ge datetime'2026-09-01T00:00:00'" in filt


def test_build_protocol_filter_any_is_the_whole_journal_for_period() -> None:
    filt = build_protocol_filter(
        {"meeting_kind": "any", "date_from": "2026-09-21", "date_to": "2026-09-21"},
        kind="any",
    )
    assert "DeletionMark eq false" in filt
    assert "startswith" not in filt
    assert "Posted eq false" not in filt
    assert "Закрыт" not in filt
    assert "Date ge datetime'2026-09-21T00:00:00'" in filt
    assert "Date le datetime'2026-09-21T23:59:59'" in filt


def test_list_meeting_protocols_any_requires_period() -> None:
    result = list_meeting_protocols({"meeting_kind": "any"})
    assert result["protocols"] == []
    assert "date" in result["error"]


def test_normalize_protocol_row_clock() -> None:
    row = normalize_protocol_row(
        {
            "Ref_Key": "96396617-b5b0-11f1-9889-6cb31113810c",
            "Number": "ДР__062_О_426",
            "Date": "2026-09-21T10:30:00",
            "Posted": False,
            "Статус": "Подготовлен",
            "ВидСовещания": "Отчетное",
            "ВремяНачалаСовещания": "0001-01-01T10:30:00",
            "ВремяОкончанияСовещания": "0001-01-01T11:00:00",
            "КраткийСоставДокумента": "Жалыбин Максим Дмитриевич",
            "Комментарий": "outlook:abc",
            "ТемаСовещания": {"Description": "Еженедельное совещание"},
        },
        kind="any",
    )
    assert row["time_start"] == "10:30"
    assert row["time_end"] == "11:00"
    assert row["meeting_topic"] == "Еженедельное совещание"
    assert row["brief"] == "Жалыбин Максим Дмитриевич"
    assert row["meeting_kind_label"] == "Все протоколы"


def test_protocol_tasks_due_keeps_psd_only(monkeypatch) -> None:
    proto = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    person = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    calls: list[str] = []

    def fake_fetch(args: dict) -> dict:
        entity = str(args.get("entity") or "")
        calls.append(entity)
        if entity == "InformationRegister_ТД_ЗадачиПротоколов":
            assert "СрокИсполнения ge datetime'2026-10-28T00:00:00'" in args["filter"]
            assert args.get("resolve_navigation") is False
            select = str(args.get("select") or "")
            assert select.startswith("Протокол,Протокол_Type,")
            assert "Протокол_Key" not in select
            return {
                "value": [
                    {
                        "Протокол": proto,
                        "Протокол_Type": "StandardODATA.Document_ТД_Протокол",
                        "НомерПунктаПротокола": "2",
                        "Задача": "Сдать отчёт",
                        "Ответственный_Key": person,
                        "СрокИсполнения": "2026-10-28T23:59:59",
                        "Комментарий": "",
                        "Выполнена": False,
                    },
                    {
                        "Протокол": other,
                        "Протокол_Type": "StandardODATA.Document_ТД_Протокол",
                        "НомерПунктаПротокола": "1",
                        "Задача": "Чужая серия",
                        "Ответственный_Key": person,
                        "СрокИсполнения": "2026-10-28T23:59:59",
                        "Комментарий": "готово",
                    },
                ]
            }
        if entity == "Document_ТД_Протокол":
            return {
                "value": [
                    {"Ref_Key": proto, "Number": "ПСД_001_О_010"},
                    {"Ref_Key": other, "Number": "ДР__062_О_143"},
                ]
            }
        raise AssertionError(entity)

    monkeypatch.setattr("app.services.onec_tools._fetch_odata_list", fake_fetch)
    monkeypatch.setattr(
        "app.services.erp_assignments._user_names_by_keys",
        lambda keys: {person: "Иванов Иван Иванович"},
    )
    result = list_meeting_protocols(
        {"meeting_kind": "sd", "tasks_due": "2026-10-28", "psd_mark": True}
    )
    assert result["count"] == 1
    assert result["tasks"][0]["protocol"] == "ПСД_001_О_010"
    assert result["tasks"][0]["executor"] == "Иванов Иван Иванович"
    assert result["tasks"][0]["report"] == ""
    assert result["tasks"][0]["reported"] is False
    assert result["tasks"][0]["point"] == "2"
    assert "InformationRegister_ТД_ЗадачиПротоколов" in calls
    assert calls.count("Document_ТД_Протокол") == 1


def test_protocol_tasks_due_executor_from_physical_person(monkeypatch) -> None:
    proto = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    person = "cccccccc-cccc-cccc-cccc-cccccccccccc"

    def fake_fetch(args: dict) -> dict:
        entity = str(args.get("entity") or "")
        if entity == "InformationRegister_ТД_ЗадачиПротоколов":
            return {
                "value": [
                    {
                        "Протокол": proto,
                        "НомерПунктаПротокола": "1",
                        "Задача": "Сдать отчёт",
                        "Ответственный_Key": person,
                        "СрокИсполнения": "2026-10-28T23:59:59",
                        "Комментарий": "готово",
                        "Выполнена": True,
                    }
                ]
            }
        if entity == "Document_ТД_Протокол":
            return {"value": [{"Ref_Key": proto, "Number": "ПСД_001_О_226"}]}
        raise AssertionError(entity)

    def names_by_catalog(entity: str, keys: list[str]) -> dict[str, str]:
        assert entity == "Catalog_ФизическиеЛица"
        assert person in keys
        return {person: "Иванова Ирина Ивановна"}

    monkeypatch.setattr("app.services.onec_tools._fetch_odata_list", fake_fetch)
    monkeypatch.setattr("app.services.erp_assignments._user_names_by_keys", lambda keys: {})
    monkeypatch.setattr("app.services.erp_assignments._catalog_names_by_keys", names_by_catalog)
    result = list_meeting_protocols({"meeting_kind": "sd", "tasks_due": "2026-10-28"})
    task = result["tasks"][0]
    assert task["protocol"] == "ПСД_001_О_226"
    assert task["executor"] == "Иванова Ирина Ивановна"
    assert task["text"] == "Сдать отчёт"
    assert task["report"] == "готово"
    assert task["reported"] is True


def test_list_meeting_protocols_sd_september_live() -> None:
    from app.services.onec_tools import odata_configured

    if not odata_configured():
        pytest.skip("OData not configured")
    result = list_meeting_protocols(
        {"meeting_kind": "sd", "date_from": "2026-09-01", "date_to": "2026-09-30"}
    )
    assert result.get("error") is None, result
    assert result["count"] >= 1
    numbers = [str(item.get("number") or "") for item in result.get("protocols") or []]
    assert any(num.startswith("ПСД") for num in numbers), numbers
