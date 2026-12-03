from __future__ import annotations

from typing import Any

import pytest

from app.services import docflow_document_create as dc

ORG = "11111111-1111-1111-1111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"
CONTRACTOR = "33333333-3333-3333-3333-333333333333"
CREATED = "44444444-4444-4444-4444-444444444444"
PARTNER = "12121212-1212-1212-1212-121212121212"


class FakeClient:
    def __init__(self) -> None:
        self.catalogs: dict[str, list[dict[str, Any]]] = {
            dc.ORGS: [{"Ref_Key": ORG, "Description": "НПО Турбулентность-ДОН"}],
            dc.USERS: [
                {"Ref_Key": USER, "Description": "Жалыбин Максим Дмитриевич"},
                {"Ref_Key": "55555555-5555-5555-5555-555555555555", "Description": "Жалыбина Анна"},
            ],
            dc.CONTRACTORS: [{"Ref_Key": CONTRACTOR, "Description": "ООО Ромашка", "Партнер_Key": PARTNER}],
            dc.PARTNERS: [{"Ref_Key": PARTNER, "Description": "Ромашка"}],
        }
        self.sample: dict[str, Any] = {
            "ТемаСлужебнойЗаписки": "x",
            "ТемаСлужебнойЗаписки_Type": "Edm.String",
            "ДокументОснование": "",
            "ДокументОснование_Type": "StandardODATA.Undefined",
        }
        self.posted: list[dict[str, Any]] = []
        self.files: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.stored: dict[str, dict[str, Any]] = {}
        self.delete_fails = False

    def get(self, entity: str, *, filt: str = "", top: int = 20, ref_key: str = "") -> list[dict[str, Any]]:
        if ref_key:
            if ref_key in self.stored:
                return [self.stored[ref_key]]
            return [row for row in self.catalogs.get(entity, []) if row["Ref_Key"] == ref_key]
        if entity.startswith("Document_"):
            return [self.sample]
        rows = self.catalogs.get(entity, [])
        if "substringof('" in filt:
            needle = filt.split("substringof('", 1)[1].split("'", 1)[0].casefold()
            rows = [row for row in rows if needle in row["Description"].casefold()]
        return rows[:top]

    def post(self, entity: str, body: dict[str, Any]) -> dict[str, Any]:
        if entity.startswith("Catalog_") and entity.endswith("ПрисоединенныеФайлы"):
            self.files.append(body)
            key = f"f{len(self.files):07d}-0000-0000-0000-000000000000"
            self.stored[key] = {**body, "Ref_Key": key}
            return self.stored[key]
        self.posted.append(body)
        row = {**body, "Ref_Key": CREATED, "Number": "ИСХ-0001"}
        self.stored[CREATED] = row
        return row

    def patch(self, entity: str, ref_key: str, body: dict[str, Any]) -> None:
        self.stored.setdefault(ref_key, {}).update(body)

    def delete(self, entity: str, ref_key: str) -> None:
        if self.delete_fails:
            raise RuntimeError("delete forbidden")
        self.deleted.append(ref_key)
        self.stored.pop(ref_key, None)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path) -> FakeClient:
    client = FakeClient()
    monkeypatch.setattr(dc, "_client", lambda kind, args: client)
    monkeypatch.setattr(dc, "_PROBES_PATH", tmp_path / "probes.json")
    return client


def _outgoing_values() -> dict[str, Any]:
    return {
        "Организация_Key": "Турбулентность",
        "ТемаСлужебнойЗаписки": "Ответ на запрос",
        "Контрагент_Key": "Ромашка",
        "Направление": "Коммерческий директор",
    }


def test_build_body_resolves_refs_and_composites(fake: FakeClient) -> None:
    body = dc.build_body(
        "outgoing",
        _outgoing_values(),
        client=fake,
        actor_fio="Жалыбин Максим Дмитриевич",
        sample=fake.sample,
    )
    assert body["Posted"] is False
    assert body["Организация_Key"] == ORG
    assert body["Контрагент_Key"] == CONTRACTOR
    assert body["Партнер_Key"] == PARTNER
    assert body["Ответственный_Key"] == USER
    assert body["Направление"] == "КоммерческийДиректор"
    assert body["Статус"] == "Подготовлен"
    assert body["ТемаСлужебнойЗаписки_Type"] == "Edm.String"
    assert body["ДокументОснование_Type"] == "StandardODATA.Undefined"
    assert body["ДокументОснование"] == ""


def test_build_body_posts_when_asked(fake: FakeClient) -> None:
    body = dc.build_body(
        "outgoing",
        _outgoing_values(),
        client=fake,
        actor_fio="Жалыбин Максим Дмитриевич",
        sample=fake.sample,
        post=True,
    )
    assert body["Posted"] is True


def test_create_document_posts_erp(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "ensure_probe", lambda *args, **kwargs: None)
    result = dc.create_document(
        "outgoing",
        {"values": _outgoing_values(), "post": True},
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    assert result["posted"] is True
    assert fake.posted[-1]["Posted"] is True
    assert "проведён" in result["summary"]


def test_catalog_document_cannot_be_posted() -> None:
    with pytest.raises(dc.DocumentCreateError, match="не проводится"):
        dc.create_document("incentive", {"post": True, "values": {}}, actor_fio="Жалыбин")


def test_build_body_requires_fields(fake: FakeClient) -> None:
    with pytest.raises(dc.DocumentCreateError, match="Тема"):
        dc.build_body("outgoing", {"Организация_Key": ORG}, client=fake, actor_fio="Жалыбин", sample={})


def test_build_body_unknown_ref_is_error(fake: FakeClient) -> None:
    values = {**_outgoing_values(), "Контрагент_Key": "Несуществующий"}
    with pytest.raises(dc.DocumentCreateError, match="не найдено"):
        dc.build_body("outgoing", values, client=fake, actor_fio="Жалыбин Максим Дмитриевич", sample={})


def test_partner_required_when_contractor_has_none(fake: FakeClient) -> None:
    fake.catalogs[dc.CONTRACTORS][0]["Партнер_Key"] = dc.EMPTY_GUID
    with pytest.raises(dc.DocumentCreateError, match="Партнёр"):
        dc.build_body("outgoing", _outgoing_values(), client=fake, actor_fio="Жалыбин Максим Дмитриевич", sample={})


def test_enum_rejects_foreign_value(fake: FakeClient) -> None:
    values = {**_outgoing_values(), "Направление": "Директор мира"}
    with pytest.raises(dc.DocumentCreateError, match="не из списка"):
        dc.build_body("outgoing", values, client=fake, actor_fio="Жалыбин Максим Дмитриевич", sample={})


def test_payment_gets_default_breakdown_row(fake: FakeClient) -> None:
    fake.catalogs.update(
        {
            "Catalog_Валюты": [{"Ref_Key": "66666666-6666-6666-6666-666666666666", "Description": "руб."}],
            "Catalog_СтатьиДвиженияДенежныхСредств": [
                {"Ref_Key": "77777777-7777-7777-7777-777777777777", "Description": "Оплата поставщикам"}
            ],
            "Catalog_ТД_ЦФО": [{"Ref_Key": "88888888-8888-8888-8888-888888888888", "Description": "ЦФО 1"}],
            dc.DEPARTMENTS: [{"Ref_Key": "99999999-9999-9999-9999-999999999999", "Description": "ОГК"}],
        }
    )
    body = dc.build_body(
        "payment",
        {
            "Организация_Key": ORG,
            "ХозяйственнаяОперация": "ОплатаПоставщику",
            "СуммаДокумента": "12 500,50",
            "ЖелательнаяДатаПлатежа": "2026-03-01",
            "СтатьяДвиженияДенежныхСредств_Key": "Оплата",
            "ТД_ЦФО_Key": "ЦФО 1",
            "Подразделение_Key": "ОГК",
            "НазначениеПлатежа": "Оплата по счёту 1",
        },
        client=fake,
        actor_fio="Жалыбин Максим Дмитриевич",
        sample={},
    )
    assert body["СуммаДокумента"] == 12500.5
    assert body["ЖелательнаяДатаПлатежа"] == "2026-03-01T00:00:00"
    assert body["ДатаПлатежа"] == "2026-03-01T00:00:00"
    assert body["ФормаОплатыБезналичная"] is True
    assert body["КтоЗаявил_Key"] == USER
    row = body["РасшифровкаПлатежа"][0]
    assert row["Сумма"] == 12500.5
    assert row["СтатьяДвиженияДенежныхСредств_Key"] == "77777777-7777-7777-7777-777777777777"


def test_probe_creates_reads_and_deletes(fake: FakeClient) -> None:
    result = dc.run_probe("outgoing", {}, actor_fio="Жалыбин Максим Дмитриевич")
    assert result["ok"] is True
    assert result["files"] is True
    assert dc.PROBE_MARK in fake.posted[0]["ТемаСлужебнойЗаписки"]
    assert fake.files[0]["ВладелецФайла_Key"] == CREATED
    file_key = "f0000001-0000-0000-0000-000000000000"
    assert fake.deleted == [file_key, CREATED]
    assert dc.probe_passed("outgoing", files=True)


def test_old_probe_without_files_is_rerun_for_files(fake: FakeClient) -> None:
    dc._remember_probe("outgoing", {"ok": True, "entity": "x"})
    assert dc.probe_passed("outgoing")
    assert not dc.probe_passed("outgoing", files=True)


def test_create_attaches_files(fake: FakeClient) -> None:
    import base64

    files = [{"name": "счёт.pdf", "base64": base64.b64encode(b"%PDF-1").decode()}]
    result = dc.create_document(
        "outgoing", {"values": _outgoing_values(), "files": files}, actor_fio="Жалыбин Максим Дмитриевич"
    )
    assert result["attached"] == ["счёт.pdf"]
    assert result["failed"] == []
    real_file = fake.files[-1]
    assert real_file["ВладелецФайла_Key"] == CREATED
    assert real_file["Description"] == "счёт"
    assert real_file["Расширение"] == "pdf"
    assert real_file["ТипХраненияФайла"] == "ВИнформационнойБазе"
    assert real_file["Редактирует_Key"] == dc.EMPTY_GUID
    assert real_file["СтатусИзвлеченияТекста"] == "НеИзвлечен"
    stored = next(row for row in fake.stored.values() if row.get("Description") == "счёт")
    assert stored["ФайлХранилище_Base64Data"] == real_file["ФайлХранилище_Base64Data"]
    assert "Файлов прикреплено: 1" in result["summary"]


def test_outgoing_letterhead_carries_email_and_text(fake: FakeClient, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import base64
    import io

    from docx import Document

    from app.services import outgoing_letterhead as letterhead

    monkeypatch.setattr(letterhead, "_RECIPIENTS_PATH", tmp_path / "recipients.json")
    message = "ТЕСТИРОВАНИЕ ИИ АГЕНТОВ И РАБОТЫ ДО В ОРКСТР"
    values = {
        **_outgoing_values(),
        "Содержание": message,
        "EmailПолучателяПисьма": "zhalibin.max@gmail.com",
    }
    result = dc.create_document(
        "outgoing",
        {"values": values, "letterhead": True},
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    assert result["attached"][0] == letterhead.LETTERHEAD_NAME
    stored = fake.files[-1]
    assert stored["Description"] == "Фирменный бланк"
    assert stored["Расширение"] == "docx"
    raw = base64.b64decode(stored["ФайлХранилище_Base64Data"])
    document = Document(io.BytesIO(raw))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "zhalibin.max@gmail.com" in text
    assert message in text
    assert "С уважением," in text
    assert "Жалыбин Максим Дмитриевич" in text
    assert "1-ый километр Новошахтинского шоссе, база «Спектр», стр. 6/8" in text
    assert document.inline_shapes
    assert "zhalibin.max@gmail.com" in letterhead.recipient_emails()


def test_files_rejected_for_docflow_base(fake: FakeClient) -> None:
    import base64

    files = [{"name": "a.txt", "base64": base64.b64encode(b"x").decode()}]
    with pytest.raises(dc.DocumentCreateError, match="в самой 1С"):
        dc.create_document("incentive", {"values": {}, "files": files}, actor_fio="Жалыбин")


def test_broken_file_rejected(fake: FakeClient) -> None:
    with pytest.raises(dc.DocumentCreateError, match="повреждён"):
        dc._decode_files([{"name": "a.txt", "base64": "@@@"}])


def test_probe_reports_left_test_when_delete_fails(fake: FakeClient) -> None:
    fake.delete_fails = True
    result = dc.run_probe("outgoing", {}, actor_fio="Жалыбин Максим Дмитриевич")
    assert result["ok"] is False
    assert result["test_left"] == CREATED
    assert not dc.probe_passed("outgoing")


def test_create_runs_probe_first_and_refuses_on_failure(fake: FakeClient) -> None:
    fake.delete_fails = True
    with pytest.raises(dc.DocumentCreateError, match="Проба записи"):
        dc.create_document("outgoing", {"values": _outgoing_values()}, actor_fio="Жалыбин Максим Дмитриевич")
    assert len(fake.posted) == 1


def test_create_after_probe(fake: FakeClient) -> None:
    result = dc.create_document("outgoing", {"values": _outgoing_values()}, actor_fio="Жалыбин Максим Дмитриевич")
    assert result["ok"] is True
    assert result["ref_key"] == CREATED
    assert result["number"] == "ИСХ-0001"
    assert "e1cib/data/" in result["web_url"] or result["web_url"] == ""
    assert len(fake.posted) == 2
    assert dc.PROBE_MARK not in fake.posted[1]["ТемаСлужебнойЗаписки"]


def test_lookup_only_form_catalogs(fake: FakeClient) -> None:
    found = dc.handle_docflow_document_create(
        {"action": "lookup", "kind": "outgoing", "catalog": dc.CONTRACTORS, "query": "ром"}
    )
    assert found["items"] == [{"key": CONTRACTOR, "name": "ООО Ромашка"}]
    with pytest.raises(dc.DocumentCreateError, match="не используется"):
        dc.handle_docflow_document_create({"action": "lookup", "kind": "outgoing", "catalog": "Catalog_Склады"})


def test_incentive_properties_go_to_additional_props(fake: FakeClient) -> None:
    fake.catalogs[dc._PROPERTY_CATALOG] = [
        {"Ref_Key": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "Description": "Депремируемый сотрудник"},
        {"Ref_Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "Description": "Процент депремирования"},
        {"Ref_Key": "cccccccc-cccc-cccc-cccc-cccccccccccc", "Description": "Период зарплаты"},
        {"Ref_Key": "dddddddd-dddd-dddd-dddd-dddddddddddd", "Description": "Не выполненная задача"},
        {"Ref_Key": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee", "Description": "Утверждающий руководитель"},
    ]
    body = dc.build_body(
        "incentive",
        {
            "Заголовок": "О депремировании",
            "employee": "Жалыбин Максим",
            "percent": "10",
            "salary_period": "Март 2026",
            "task": "Не сдан отчёт",
            "approver": "Жалыбин Максим",
            "Организация_Key": ORG,
        },
        client=fake,
        actor_fio="Жалыбин Максим Дмитриевич",
        sample={},
    )
    assert body["ВидДокумента_Key"] == "0c0b6059-d4e6-11e7-8267-ac1f6b05524d"
    assert "Posted" not in body
    props = {row["Свойство_Key"][:2]: row for row in body["ДополнительныеРеквизиты"]}
    assert props["aa"]["Значение"] == USER
    assert props["aa"]["Значение_Type"] == "StandardODATA.Catalog_Пользователи"
    assert props["bb"]["Значение"] == 10


def test_schema_lists_all_kinds(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "_incoming_options", lambda: {"departments": [{"value": "1", "label": "УД"}]})
    monkeypatch.setattr(
        "app.services.docflow_service_requests.kind_options",
        lambda service: [{"value": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "label": service}],
    )
    result = dc.schema()
    ids = {kind["id"] for kind in result["kinds"]}
    assert ids == set(dc.KINDS)
    incoming = next(kind for kind in result["kinds"] if kind["id"] == "incoming")
    department = next(f for f in incoming["fields"] if f["key"] == "department_id")
    assert department["options"] == [{"value": "1", "label": "УД"}]
    assert department["side"] == "left"
    partner = next(f for f in incoming["fields"] if f["key"] == "partner")
    assert partner["side"] == "right"
    assert incoming["files"] is True
    incentive = next(kind for kind in result["kinds"] if kind["id"] == "incentive")
    assert incentive["files"] is False
    assert result["existing_forms"] == {"protocols": "protocol"}
    outgoing = next(kind for kind in result["kinds"] if kind["id"] == "outgoing")
    assert outgoing["copy"] is True
    assert {"id": "assignment", "title": dc.KINDS["assignment"]["title"]} in outgoing["basis_targets"]
    assert incoming["copy"] is False


DOC = "abababab-abab-abab-abab-abababababab"


def _stored_outgoing(fake: FakeClient, **extra: Any) -> None:
    fake.stored[DOC] = {
        "Ref_Key": DOC,
        "Number": "ИСХ-0042",
        "Date": "2026-02-10T12:00:00",
        "Posted": False,
        "DeletionMark": False,
        "Организация_Key": ORG,
        "Ответственный_Key": USER,
        "Контрагент_Key": CONTRACTOR,
        "Партнер_Key": PARTNER,
        "ТемаСлужебнойЗаписки": "Старая тема",
        "ТемаСлужебнойЗаписки_Type": "Edm.String",
        "Направление": "КоммерческийДиректор",
        **extra,
    }


def test_read_document_resolves_names_and_keys(fake: FakeClient) -> None:
    _stored_outgoing(fake)
    result = dc.handle_docflow_document_create({"action": "read", "kind": "outgoing", "ref_key": DOC})
    assert result["number"] == "ИСХ-0042"
    assert result["editable"] is True
    assert result["values"]["Организация_Key"] == "НПО Турбулентность-ДОН"
    assert result["keys"]["Организация_Key"] == ORG
    assert result["values"]["ТемаСлужебнойЗаписки"] == "Старая тема"
    assert result["values"]["Направление"] == "КоммерческийДиректор"


def test_read_incentive_comes_from_docflow_not_odata(monkeypatch: pytest.MonkeyPatch) -> None:
    def card(args: dict[str, Any]) -> dict[str, Any]:
        assert args["ref_key"] == CREATED
        return {
            "order": {
                "number": "00-1",
                "date": "2026-11-30T00:00:00",
                "title": "За неисполнение поставленной задачи №2",
                "employee": "Уставицкий Андрей Алексеевич",
                "percent": 10,
                "salary_period": "ноябрь 2026",
                "task": "Задача №2",
                "status": "На согласовании",
            }
        }

    monkeypatch.setattr("app.services.docflow_incentive_orders.incentive_order_card", card)
    result = dc.handle_docflow_document_create({"action": "read", "kind": "incentive", "ref_key": CREATED})
    assert result["values"]["employee"] == "Уставицкий Андрей Алексеевич"
    assert result["values"]["percent"] == "10"
    assert result["editable"] is False


def test_update_patches_only_changed_fields(fake: FakeClient) -> None:
    _stored_outgoing(fake)
    fake.stored[DOC]["Контрагент_Key"] = "deadbeef-dead-beef-dead-beefdeadbeef"
    result = dc.handle_docflow_document_create(
        {
            "action": "update",
            "kind": "outgoing",
            "ref_key": DOC,
            "values": {"ТемаСлужебнойЗаписки": "Новая тема", "Контрагент_Key": "ООО Ромашка"},
            "changed": ["ТемаСлужебнойЗаписки"],
        },
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    assert result["ok"] is True
    assert fake.stored[DOC]["ТемаСлужебнойЗаписки"] == "Новая тема"
    assert fake.stored[DOC]["Контрагент_Key"] == "deadbeef-dead-beef-dead-beefdeadbeef"


def test_update_clears_optional_and_keeps_required(fake: FakeClient) -> None:
    _stored_outgoing(fake)
    with pytest.raises(dc.DocumentCreateError, match="Тема"):
        dc.handle_docflow_document_create(
            {"action": "update", "kind": "outgoing", "ref_key": DOC, "values": {}, "changed": ["ТемаСлужебнойЗаписки"]},
            actor_fio="Жалыбин Максим Дмитриевич",
        )


def test_methodical_material_text_is_stored_as_note(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import docflow_service_requests as sr

    method = "970c0c51-9646-11ed-931d-6cb31113810c"
    other = "970c0c4e-9646-11ed-931d-6cb31113810c"
    monkeypatch.setattr(
        "app.services.docflow_service_requests.kind_options",
        lambda service: [
            {"value": method, "label": "Подготовка методических материалов"},
            {"value": other, "label": "Прочее"},
        ],
    )
    fake.catalogs[sr.KIND_CATALOG] = [
        {
            "Ref_Key": method,
            "Description": "Подготовка методических материалов",
            "Подразделение_Key": sr.DEVELOPMENT_DEPARTMENT,
        }
    ]
    body = dc.build_body(
        "service_development",
        {
            "ВидЗаявки_Key": method,
            "Организация_Key": ORG,
            "Подразделение_Key": "77777777-7777-7777-7777-777777777777",
            "Примечание": "Макет урока",
            "ТелефонОбратнойСвязи": "101",
        },
        client=fake,
        actor_fio="Жалыбин Максим Дмитриевич",
        sample={},
    )
    assert body["Примечание"] == "Макет урока"
    assert "Содержание" not in body
    with pytest.raises(dc.DocumentCreateError, match="Содержание"):
        dc.build_body(
            "service_development",
            {
                "ВидЗаявки_Key": other,
                "Организация_Key": ORG,
                "Подразделение_Key": "77777777-7777-7777-7777-777777777777",
                "ТелефонОбратнойСвязи": "101",
            },
            client=fake,
            actor_fio="Жалыбин Максим Дмитриевич",
            sample={},
        )


def test_posted_request_is_unposted_rewritten_and_posted(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import docflow_document_edit as edit

    monkeypatch.setattr(edit, "ensure_probe", lambda *args, **kwargs: None)
    method = "970c0c51-9646-11ed-931d-6cb31113810c"
    monkeypatch.setattr(
        "app.services.docflow_service_requests.kind_options",
        lambda service: [{"value": method, "label": "Подготовка методических материалов"}],
    )
    calls: list[dict[str, Any]] = []
    original = fake.patch

    def patch(entity: str, ref_key: str, body: dict[str, Any]) -> None:
        calls.append(dict(body))
        original(entity, ref_key, body)

    fake.patch = patch
    fake.stored[DOC] = {
        "Ref_Key": DOC,
        "Number": "000001074",
        "Date": "2026-10-01T00:00:00",
        "Posted": True,
        "ВидЗаявки_Key": method,
        "Примечание": "старое",
    }
    result = edit.update_document(
        "service_development",
        DOC,
        {"values": {"Примечание": "Макет урока"}, "changed": ["Примечание"]},
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    assert "перепроведён" in result["summary"]
    assert calls[0] == {"Posted": False}
    assert calls[1]["Примечание"] == "Макет урока"
    assert calls[2] == {"Posted": True}
    read = edit.read_document("service_development", DOC, {})
    assert read["editable"] is True
    assert read["edit_warning"]


def test_posted_assignment_status_changes_without_unposting(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import docflow_document_edit as edit

    monkeypatch.setattr(edit, "ensure_probe", lambda *args, **kwargs: None)
    ref = "0c8be0d6-d9bc-11f1-98bd-6cb31113810e"
    fake.stored[ref] = {
        "Ref_Key": ref,
        "Number": "АСТ00-00123",
        "Date": "2026-11-06T14:19:00",
        "Posted": True,
        "ОЧем": "Тестовое поручение",
        "Статус": "Создано",
        "Поручения": [],
    }
    read = edit.read_document("assignment", ref, {})
    assert read["editable"] is False
    assert read["values"]["Статус"] == "Создано"
    assert "Статус можно сменить" in read["readonly_reason"]
    labels = {item["value"]: item["label"] for item in dc.KINDS["assignment"]["fields"][0]["options"]}
    assert labels["Создано"] == "Создано, владелец назначен"
    assert labels["Принято"] == "Принято и закрыто"
    result = edit.update_document(
        "assignment",
        ref,
        {"values": {"Статус": "ВРаботе"}, "changed": ["Статус"]},
        actor_fio="Ильченко Екатерина Александровна",
    )
    assert fake.stored[ref]["Статус"] == "ВРаботе"
    assert fake.stored[ref]["Posted"] is True
    assert "перепроведён" not in result["summary"]
    with pytest.raises(dc.DocumentCreateError, match="проведён"):
        edit.update_document(
            "assignment",
            ref,
            {"values": {"ОЧем": "Другое"}, "changed": ["ОЧем"]},
            actor_fio="Ильченко Екатерина Александровна",
        )


def test_posted_document_is_read_only_but_takes_files(fake: FakeClient) -> None:
    import base64

    _stored_outgoing(fake, Posted=True)
    read = dc.handle_docflow_document_create({"action": "read", "kind": "outgoing", "ref_key": DOC})
    assert read["editable"] is False
    assert "проведён" in read["readonly_reason"]
    with pytest.raises(dc.DocumentCreateError, match="проведён"):
        dc.handle_docflow_document_create(
            {"action": "update", "kind": "outgoing", "ref_key": DOC, "values": {}, "changed": []},
            actor_fio="Жалыбин Максим Дмитриевич",
        )
    files = [{"name": "письмо.pdf", "base64": base64.b64encode(b"%PDF").decode()}]
    attached = dc.handle_docflow_document_create(
        {"action": "attach", "kind": "outgoing", "ref_key": DOC, "files": files},
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    assert attached["attached"] == ["письмо.pdf"]
    assert fake.files[-1]["ВладелецФайла_Key"] == DOC


def test_basis_outgoing_to_assignment_and_copy(fake: FakeClient) -> None:
    _stored_outgoing(fake)
    basis = dc.handle_docflow_document_create(
        {"action": "basis", "kind": "outgoing", "ref_key": DOC, "target": "assignment"}
    )
    assert basis["values"]["ОЧем"] == "Старая тема"
    assert "ИСХ-0042" in basis["values"]["Основание"]
    assert basis["keys"]["Организация_Key"] == ORG
    assert "Ответственный_Key" not in basis["values"]
    copy = dc.handle_docflow_document_create({"action": "basis", "kind": "outgoing", "ref_key": DOC, "target": "outgoing"})
    assert copy["values"]["Контрагент_Key"] == "ООО Ромашка"
    assert copy["basis"] is None
    memo = dc.handle_docflow_document_create({"action": "basis", "kind": "incoming", "ref_key": DOC, "target": "outgoing"})
    assert memo["basis"] == {"kind": "incoming", "ref_key": DOC}
    with pytest.raises(dc.DocumentCreateError, match="нельзя создать"):
        dc.handle_docflow_document_create({"action": "basis", "kind": "outgoing", "ref_key": DOC, "target": "payment"})


def test_basis_link_written_on_create(fake: FakeClient) -> None:
    _stored_outgoing(fake)
    dc.create_document(
        "outgoing",
        {"values": _outgoing_values(), "basis": {"kind": "outgoing", "ref_key": DOC}},
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    body = fake.posted[-1]
    assert body["ДокументОснование"] == DOC
    assert body["ДокументОснование_Type"] == "StandardODATA.Document_ТД_ИсходящаяКорреспонденция"


def test_assignment_create_notifies_participants(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dc, "ensure_probe", lambda *args, **kwargs: None)
    seen: dict = {}

    def notify(body, *, number, actor_user_id, actor_fio, names=None, ref_key="", executions=None):
        seen["body"] = body
        seen["number"] = number
        seen["actor_user_id"] = actor_user_id
        seen["actor_fio"] = actor_fio
        seen["ref_key"] = ref_key
        return ["Карташова Анастасия Эдуардовна"]

    monkeypatch.setattr("app.services.assignment_notifications.notify_assignment_created", notify)
    executor = "55555555-5555-5555-5555-555555555555"
    result = dc.create_document(
        "assignment",
        {
            "values": {
                "Организация_Key": ORG,
                "ОЧем": "Подготовить справку",
                "СрокПолногоУстраненияНарушений": "2026-04-01",
            },
            "tables": {
                "Поручения": [
                    {
                        "Мероприятие": "Собрать цифры",
                        "ОтветственноеЛицо_Key": executor,
                        "Проверяющий_Key": "66666666-6666-6666-6666-666666666666",
                        "СрокИсполнения": "2026-04-01",
                    }
                ]
            },
        },
        actor_fio="Жалыбин Максим Дмитриевич",
        actor_user_id="actor-1",
    )
    assert result["notified"] == ["Карташова Анастасия Эдуардовна"]
    assert seen["actor_user_id"] == "actor-1"
    assert seen["actor_fio"] == "Жалыбин Максим Дмитриевич"
    assert seen["body"]["Руководитель_Key"] == USER
    assert seen["body"]["Поручения"][0]["ОтветственноеЛицо_Key"] == executor
    assert seen["body"]["Поручения"][0]["Проверяющий_Key"] == "66666666-6666-6666-6666-666666666666"
    assert seen["body"]["Поручения"][0]["Мероприятие"] == "Собрать цифры"
    assert seen["number"]


def test_assignment_create_writes_the_document_id(fake: FakeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
    monkeypatch.setattr(dc, "ensure_probe", lambda *args, **kwargs: None)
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
    monkeypatch.setattr(
        "app.services.assignment_task_dispatch.dispatch_assignment_tasks",
        lambda *args, **kwargs: {"sent": [], "failed": [], "summary": "", "execution": []},
    )

    def post(entity: str, body: dict[str, Any]) -> dict[str, Any]:
        fake.posted.append(body)
        key = str(body.get("Ref_Key") or CREATED)
        row = {**body, "Ref_Key": key, "Number": body.get("Number") or "АСТ00-00001"}
        return row

    monkeypatch.setattr(fake, "post", post)
    result = dc.create_document(
        "assignment",
        {
            "password": "secret",
            "values": {
                "Организация_Key": ORG,
                "ОЧем": "Подготовить справку",
                "СрокПолногоУстраненияНарушений": "2026-04-01",
            },
        },
        actor_fio="Жалыбин Максим Дмитриевич",
    )
    assert fake.posted[-1]["Ref_Key"] == shared
    assert result["ref_key"] == shared
    assert settled["id"] == shared
    assert settled["actual_ref"] == shared
    assert settled["number"].startswith("АСТ00-")


def test_assignment_create_drops_the_document_when_erp_rejects(
    fake: FakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
    monkeypatch.setattr(dc, "ensure_probe", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "app.services.assignment_task_dispatch.share_assignment_document",
        lambda body, *, actor_fio, args: shared,
    )
    released: list[str] = []
    monkeypatch.setattr(
        "app.services.assignment_task_dispatch.release_shared_assignment_document",
        lambda document_id, **kwargs: released.append(document_id),
    )
    def reject(client, kind, body):
        raise dc.DocumentCreateError("занят")

    monkeypatch.setattr(dc, "_post_document", reject)
    with pytest.raises(dc.DocumentCreateError):
        dc.create_document(
            "assignment",
            {
                "values": {
                    "Организация_Key": ORG,
                    "ОЧем": "Подготовить справку",
                    "СрокПолногоУстраненияНарушений": "2026-04-01",
                }
            },
            actor_fio="Жалыбин Максим Дмитриевич",
        )
    assert released == [shared]


def test_assignment_gets_default_event_row(fake: FakeClient) -> None:
    body = dc.build_body(
        "assignment",
        {"Организация_Key": ORG, "ОЧем": "Подготовить отчёт", "СрокПолногоУстраненияНарушений": "2026-04-01"},
        client=fake,
        actor_fio="Жалыбин Максим Дмитриевич",
        sample={},
    )
    assert body["Руководитель_Key"] == USER
    assert body["Поручения"][0]["Мероприятие"] == "Подготовить отчёт"
    assert body["Основание_Type"] == "Edm.String"
