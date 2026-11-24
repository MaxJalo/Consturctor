"""Tests for local onec.meeting_protocols (desktop OData proxy)."""

from __future__ import annotations

from urllib.parse import unquote
from unittest.mock import patch

from app.tools.host import invoke_tool
from app.tools.meeting_protocols_local import build_protocol_filter
from app.tools.server_tools import LOCAL_BACKEND_TOOL_NAMES, SERVER_TOOL_NAMES


def test_meeting_protocols_not_proxied_to_server() -> None:
    assert "onec.meeting_protocols" in LOCAL_BACKEND_TOOL_NAMES
    assert "onec.meeting_protocols" not in SERVER_TOOL_NAMES


def test_sd_filter_uses_psd_prefix() -> None:
    filt = build_protocol_filter(
        {"meeting_kind": "sd", "date_from": "2026-09-01", "date_to": "2026-09-30"},
        kind="sd",
    )
    assert "startswith(Number,'ПСД')" in filt
    assert "DeletionMark eq false" in filt


def test_invoke_meeting_protocols_via_odata_get() -> None:
    payload = {
        "ok": True,
        "result": {
            "value": [
                {
                    "Ref_Key": "00000000-0000-0000-0000-000000000001",
                    "Number": "ПСД_001_О_225",
                    "Date": "2026-09-10T12:00:00",
                    "Posted": False,
                    "Статус": "Подготовлен",
                }
            ],
            "summary": "1 row",
        },
    }

    with patch("app.tools.runtime_api.request", return_value=payload) as mock_request:
        result = invoke_tool(
            "onec.meeting_protocols",
            {"meeting_kind": "sd", "date_from": "2026-09-01", "date_to": "2026-09-30"},
        )

    mock_request.assert_called_once()
    call_args = mock_request.call_args
    assert call_args[0][1] == "/api/v1/tools/onec.odata_get/invoke"
    body = call_args[1]["json"]["arguments"]
    assert body["entity"] == "Document_ТД_Протокол"
    assert "path" in body
    assert "Document_ТД_Протокол" in body["path"]
    assert "startswith" in body["path"] and "Number" in body["path"]
    assert "$expand=ТемаСовещания" in body["path"]

    assert result["count"] == 1
    assert result["protocols"][0]["number"] == "ПСД_001_О_225"
    assert result["meeting_kind"] == "sd"


def test_tasks_due_reads_register_not_protocol_headers() -> None:
    proto = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    person = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    pages = [
        {
            "ok": True,
            "result": {
                "value": [
                    {
                        "Протокол": proto,
                        "Протокол_Type": "StandardODATA.Document_ТД_Протокол",
                        "НомерПунктаПротокола": "3",
                        "Задача": "Пункт ПСД",
                        "Ответственный_Key": person,
                        "СрокИсполнения": "2026-10-28T23:59:59",
                        "Комментарий": "",
                        "Выполнена": False,
                    },
                    {
                        "Протокол": other,
                        "НомерПунктаПротокола": "1",
                        "Задача": "Не ПСД",
                        "Ответственный_Key": person,
                        "СрокИсполнения": "2026-10-28T23:59:59",
                        "Комментарий": "есть",
                    },
                ]
            },
        },
        {
            "ok": True,
            "result": {
                "value": [
                    {"Ref_Key": proto, "Number": "ПСД_001_О_010"},
                    {"Ref_Key": other, "Number": "ДР__062_О_143"},
                ]
            },
        },
        {
            "ok": True,
            "result": {
                "value": [{"Ref_Key": person, "Description": "Петров Пётр Петрович"}]
            },
        },
    ]
    with patch("app.tools.runtime_api.request", side_effect=pages) as mock_request:
        result = invoke_tool(
            "onec.meeting_protocols",
            {"meeting_kind": "sd", "psd_mark": True, "tasks_due": "2026-10-28"},
        )

    assert mock_request.call_count == 3
    first = mock_request.call_args_list[0][1]["json"]["arguments"]
    assert first["entity"] == "InformationRegister_ТД_ЗадачиПротоколов"
    decoded = unquote(first["path"])
    assert "СрокИсполнения ge datetime'2026-10-28T00:00:00'" in decoded
    assert "Протокол,Протокол_Type," in decoded
    assert "Протокол_Key" not in decoded
    assert "/api/v1/tools/onec.odata_get/invoke" == mock_request.call_args_list[0][0][1]
    assert result["count"] == 1
    assert result["tasks"][0]["protocol"] == "ПСД_001_О_010"
    assert result["tasks"][0]["executor"] == "Петров Пётр Петрович"
    assert result["tasks"][0]["text"] == "Пункт ПСД"
    assert result["tasks"][0]["reported"] is False
    assert "protocols" not in result


def test_tasks_due_executor_falls_back_to_physical_person() -> None:
    proto = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    person = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    pages = [
        {
            "ok": True,
            "result": {
                "value": [
                    {
                        "Протокол": proto,
                        "НомерПунктаПротокола": "1",
                        "Задача": "Пункт ПСД",
                        "Ответственный_Key": person,
                        "СрокИсполнения": "2026-10-28T23:59:59",
                        "Комментарий": "",
                    }
                ]
            },
        },
        {"ok": True, "result": {"value": [{"Ref_Key": proto, "Number": "ПСД_001_О_010"}]}},
        {"ok": True, "result": {"value": []}},
        {
            "ok": True,
            "result": {"value": [{"Ref_Key": person, "Description": "Иванова Ирина Ивановна"}]},
        },
    ]
    with patch("app.tools.runtime_api.request", side_effect=pages) as mock_request:
        result = invoke_tool(
            "onec.meeting_protocols",
            {"meeting_kind": "sd", "psd_mark": True, "tasks_due": "2026-10-28"},
        )

    entities = [call[1]["json"]["arguments"]["entity"] for call in mock_request.call_args_list]
    assert entities[2:] == ["Catalog_Пользователи", "Catalog_ФизическиеЛица"]
    assert result["tasks"][0]["executor"] == "Иванова Ирина Ивановна"


def test_board_pair_goes_to_backend() -> None:
    payload = {"ok": True, "result": {"pair": True, "current": None, "previous": None, "gaps": []}}
    with patch("app.tools.runtime_api.request", return_value=payload) as mock_request:
        result = invoke_tool(
            "onec.meeting_protocols",
            {"meeting_kind": "sd", "pair": True, "date": "2026-09-30"},
        )

    mock_request.assert_called_once()
    assert mock_request.call_args[0][1] == "/api/v1/tools/invoke"
    body = mock_request.call_args[1]["json"]
    assert body["arguments"]["pair"] is True
    assert "meeting_protocols" in str(body)
    assert result["pair"] is True


def test_psd_mark_filter_keeps_closed_protocols() -> None:
    filt = build_protocol_filter({"meeting_kind": "sd", "psd_mark": True}, kind="sd")
    assert filt.startswith("DeletionMark eq false and startswith(Number,'ПСД')")
    assert "СПГ" not in filt
    assert "Posted eq false" not in filt
    assert "Закрыт" not in filt


def test_psd_mark_reads_every_page() -> None:
    def row(index: int, status: str = "Закрыт") -> dict:
        return {
            "Ref_Key": f"{index:08d}-0000-0000-0000-000000000001",
            "Number": f"ПСД_001_О_{index}",
            "Date": "2024-01-01T00:00:00",
            "Posted": True,
            "Статус": status,
        }

    pages = [
        {"ok": True, "result": {"value": [row(i) for i in range(100)], "summary": "page"}},
        {"ok": True, "result": {"value": [row(200 + i) for i in range(5)], "summary": "tail"}},
    ]
    with patch("app.tools.runtime_api.request", side_effect=pages) as mock_request:
        result = invoke_tool(
            "onec.meeting_protocols",
            {"meeting_kind": "sd", "psd_mark": True, "max_results": 100},
        )

    assert mock_request.call_count == 2
    first_args = mock_request.call_args_list[0][1]["json"]["arguments"]
    second_args = mock_request.call_args_list[1][1]["json"]["arguments"]
    second_path = second_args["path"]
    assert "$expand" not in first_args["path"]
    assert first_args["resolve_navigation"] is False
    assert "$skip=100" in second_path
    assert "Ref_Key" in second_path
    assert "$expand" not in second_path
    assert "startswith(Number,'ПСД')" in result["filter"]
    assert result["count"] == 105
    assert result["psd_mark"] is True
    assert result["truncated"] is False


def test_psd_mark_retries_a_short_first_page() -> None:
    def row(index: int) -> dict:
        return {
            "Ref_Key": f"{index:08d}-0000-0000-0000-000000000001",
            "Number": f"ПСД_001_О_{index}",
            "Date": "2024-01-01T00:00:00",
            "Posted": True,
            "Статус": "Закрыт",
        }

    pages = [
        {"ok": True, "result": {"value": [row(1), row(2)], "summary": "short"}},
        {"ok": True, "result": {"value": [row(i) for i in range(100)], "summary": "full"}},
        {"ok": True, "result": {"value": [row(200)], "summary": "tail"}},
    ]
    with patch("app.tools.runtime_api.request", side_effect=pages) as mock_request:
        result = invoke_tool(
            "onec.meeting_protocols",
            {"meeting_kind": "sd", "psd_mark": True},
        )

    assert mock_request.call_count == 3
    assert result["count"] == 101
    assert result["truncated"] is False
