"""tasks_due у агента ПСД читает регистр задач, а не журнал шапок протоколов."""

from urllib.parse import unquote

from app.vendors.constructor.tools.meeting_protocols_local import invoke_meeting_protocols

PROTO = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OTHER = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
PERSON = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def test_tasks_due_returns_psd_tasks_not_protocol_headers(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_request(method: str, path: str, **kwargs):
        args = kwargs["json"]["arguments"]
        calls.append(args)
        entity = args.get("entity")
        if entity == "InformationRegister_ТД_ЗадачиПротоколов":
            return {
                "result": {
                    "value": [
                        {
                            "Протокол": PROTO,
                            "НомерПунктаПротокола": "1",
                            "Задача": "Подготовить справку",
                            "Ответственный_Key": PERSON,
                            "СрокИсполнения": "2026-11-10T23:59:59",
                            "Комментарий": "",
                            "Выполнена": False,
                        },
                        {
                            "Протокол": OTHER,
                            "НомерПунктаПротокола": "2",
                            "Задача": "Не протокол ПСД",
                            "Ответственный_Key": PERSON,
                            "СрокИсполнения": "2026-11-10T23:59:59",
                        },
                    ]
                }
            }
        if entity == "Document_ТД_Протокол":
            return {
                "result": {
                    "value": [
                        {"Ref_Key": PROTO, "Number": "ПСД_001_О_226"},
                        {"Ref_Key": OTHER, "Number": "РК__001_О_010"},
                    ]
                }
            }
        if entity == "Catalog_Пользователи":
            return {"result": {"value": []}}
        if entity == "Catalog_ФизическиеЛица":
            return {"result": {"value": [{"Ref_Key": PERSON, "Description": "Иванова Ирина Ивановна"}]}}
        raise AssertionError(entity)

    monkeypatch.setattr(
        "app.vendors.constructor.tools.runtime_api.request",
        fake_request,
    )
    result = invoke_meeting_protocols(
        {"meeting_kind": "sd", "psd_mark": True, "tasks_due": "2026-11-10"}
    )

    assert calls[0]["entity"] == "InformationRegister_ТД_ЗадачиПротоколов"
    decoded = unquote(calls[0]["path"])
    assert "СрокИсполнения ge datetime'2026-11-10T00:00:00'" in decoded
    assert "Протокол_Key" not in decoded
    assert [item["entity"] for item in calls] == [
        "InformationRegister_ТД_ЗадачиПротоколов",
        "Document_ТД_Протокол",
        "Catalog_Пользователи",
        "Catalog_ФизическиеЛица",
    ]
    assert result["count"] == 1
    assert result["tasks"][0]["protocol"] == "ПСД_001_О_226"
    assert result["tasks"][0]["executor"] == "Иванова Ирина Ивановна"
    assert result["tasks"][0]["reported"] is False
    assert result["tasks"][0]["point"] == "1"
    assert "protocols" not in result
