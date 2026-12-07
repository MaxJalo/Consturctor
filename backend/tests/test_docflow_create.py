"""Создание задачи в ДО: заготовка процесса по документу → заполнение → запуск."""

from __future__ import annotations

from datetime import datetime
from xml.etree import ElementTree as ET

import pytest

from app.services.docflow_create import _pick_document, handle_docflow_create
from app.services.docflow_tasks import DocflowError
from app.tools.onec import dok_create
from app.tools.onec.dok_soap import DokConfig, envelope

DM = "http://www.1c.ru/dm"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
ME = {"name": "Мангасарян Давид Карленович", "id": "user-me", "type": "DMUser"}
COLLEAGUE = {"name": "Жалыбин Максим Дмитриевич", "id": "user-2", "type": "DMUser"}


def _new_process(process_type: str) -> ET.Element:
    return ET.fromstring(
        f'<m:object xmlns:m="{DM}" xmlns:xsi="{XSI}" xsi:type="m:{process_type}">'
        "<m:name>Исполнить Протокол ДР__062_О_427</m:name>"
        "<m:objectID><m:id></m:id><m:type>{0}</m:type></m:objectID>".format(process_type)
        + "<m:author><m:name>Мангасарян Давид Карленович</m:name>"
        "<m:objectID><m:id>user-me</m:id><m:type>DMUser</m:type></m:objectID></m:author>"
        "<m:importance><m:name>Обычная</m:name><m:objectID><m:id>imp</m:id>"
        "<m:type>DMBusinessProcessImportance</m:type></m:objectID></m:importance>"
        '<m:target xsi:type="m:DMInternalDocument"><m:name>Протокол ДР__062_О_427</m:name>'
        "<m:objectID><m:id>doc-1</m:id><m:type>DMInternalDocument</m:type></m:objectID></m:target>"
        "<m:description>из шаблона</m:description>"
        "<m:state><m:name>Активен</m:name><m:objectID><m:id>st</m:id>"
        "<m:type>DMBusinessProcessState</m:type></m:objectID></m:state>"
        "</m:object>"
    )


def _names(node: ET.Element) -> list[str]:
    return [child.tag.split("}")[-1] for child in node]


def test_performance_fields_follow_schema_order() -> None:
    node = _new_process("DMBusinessProcessPerformance")
    dok_create.fill_process(
        node,
        "DMBusinessProcessPerformance",
        title="Подготовить сводку по дашбордам",
        description="Сводка к пятнице",
        due=datetime(2026, 9, 25, 23, 59, 59),
        priority="high",
        performers=[{"user": COLLEAGUE, "due": None, "note": "черновик в понедельник"}, {"user": ME}],
        verifier=ME,
    )
    names = _names(node)
    assert names.index("description") < names.index("dueDate") < names.index("state")
    assert names.index("state") < names.index("verifier") < names.index("performers")
    assert node.findtext(f"{{{DM}}}dueDate") == "2026-09-25T23:59:59"
    assert node.findtext(f"{{{DM}}}name") == "Подготовить сводку по дашбордам"
    performers = node.findall(f"{{{DM}}}performers")
    assert [p.findtext(f"{{{DM}}}user/{{{DM}}}name") for p in performers] == [COLLEAGUE["name"], ME["name"]]
    assert [p.findtext(f"{{{DM}}}responsible") for p in performers] == ["true", "false"]
    first = _names(performers[0])
    # Порядок как в живом процессе ДО: personal* → responsible → user → срок.
    assert first[0] == "personalDueDate"
    assert first.index("personalTaskName") < first.index("responsible") < first.index("user")
    assert first.index("user") < first.index("dueDate")
    assert performers[0].findtext(f"{{{DM}}}personalDueDate") == "2026-09-25T23:59:59"
    assert performers[0].findtext(f"{{{DM}}}dueDate") == "2026-09-25T23:59:59"
    assert node.findtext(f"{{{DM}}}importance/{{{DM}}}objectID/{{{DM}}}id") == "Высокая"
    assert node.findtext(f"{{{DM}}}importance/{{{DM}}}name") == "Высокая важность"
    assert node.findtext(f"{{{DM}}}author/{{{DM}}}name") == ME["name"]


def test_checker_replaces_the_process_author() -> None:
    node = _new_process("DMBusinessProcessPerformance")
    dok_create.fill_process(
        node,
        "DMBusinessProcessPerformance",
        title="Собрать цифры",
        description="",
        due=None,
        performers=[{"user": ME}],
        verifier=COLLEAGUE,
        author=COLLEAGUE,
    )
    names = _names(node)
    assert names.index("author") < names.index("importance")
    assert node.findtext(f"{{{DM}}}author/{{{DM}}}name") == COLLEAGUE["name"]
    assert node.findtext(f"{{{DM}}}author/{{{DM}}}objectID/{{{DM}}}id") == COLLEAGUE["id"]
    assert node.findtext(f"{{{DM}}}author/{{{DM}}}objectID/{{{DM}}}type") == "DMUser"


def test_parse_due_keeps_time_and_defaults_to_end_of_day() -> None:
    assert dok_create.parse_due("2026-09-25T14:30") == datetime(2026, 9, 25, 14, 30)
    assert dok_create.parse_due("2026-09-25") == datetime(2026, 9, 25, 23, 59, 59)
    with pytest.raises(ValueError):
        dok_create.parse_due("2026-09-25T25:00")


def test_performer_template_keeps_structure_and_drops_old_task() -> None:
    template = ET.fromstring(
        f'<m:performers xmlns:m="{DM}" xmlns:xsi="{XSI}" xsi:type="m:DMBusinessProcessPerformanceParticipant">'
        "<m:user><m:name>Старый</m:name><m:objectID><m:id>old</m:id><m:type>DMUser</m:type></m:objectID></m:user>"
        "<m:personalDueDate>2026-01-01T00:00:00</m:personalDueDate>"
        "<m:personalDescription/><m:personalTaskName>старая</m:personalTaskName>"
        "<m:task><m:name>старая задача</m:name></m:task>"
        "<m:responsible>false</m:responsible>"
        "<m:performanceOrder><m:name>Параллельно</m:name></m:performanceOrder>"
        "<m:passed>true</m:passed>"
        "<m:dueDateSpecificationOption><m:name>Точный срок</m:name></m:dueDateSpecificationOption>"
        "<m:dueDate>2019-05-13T23:59:59</m:dueDate>"
        "</m:performers>"
    )
    node = dok_create.performance_participant(
        COLLEAGUE, due=None, note="", task_name="Новая", responsible=True, template=template
    )
    names = _names(node)
    assert "task" not in names and "passed" not in names and "dueDate" not in names
    assert names.index("performanceOrder") < names.index("user") < names.index("dueDateSpecificationOption")
    assert node.findtext(f"{{{DM}}}user/{{{DM}}}name") == COLLEAGUE["name"]
    assert node.findtext(f"{{{DM}}}personalTaskName") == "Новая"
    assert node.find(f"{{{DM}}}personalDueDate").get(f"{{{XSI}}}nil") == "true"


def test_performer_due_switches_relative_option_to_exact_date() -> None:
    template = ET.fromstring(
        f'<m:performers xmlns:m="{DM}">'
        "<m:dueDateSpecificationOption>"
        "<m:name>Относительный срок</m:name>"
        "<m:objectID><m:id>ОтносительныйСрок</m:id>"
        "<m:presentation>Относительный срок</m:presentation>"
        "<m:type>DMDueDateSpecificationOption</m:type></m:objectID>"
        "</m:dueDateSpecificationOption>"
        "<m:dueDateDays>3</m:dueDateDays>"
        "</m:performers>"
    )
    node = dok_create.performance_participant(
        COLLEAGUE,
        due=datetime(2026, 12, 7, 23, 59, 59),
        note="",
        task_name="Задача 2",
        responsible=False,
        template=template,
    )
    assert node.findtext(f"{{{DM}}}dueDate") == "2026-12-07T23:59:59"
    assert node.findtext(f"{{{DM}}}personalDueDate") == "2026-12-07T23:59:59"
    assert node.findtext(f"{{{DM}}}dueDateSpecificationOption/{{{DM}}}name") == "Точный срок"
    assert node.findtext(f"{{{DM}}}dueDateSpecificationOption/{{{DM}}}objectID/{{{DM}}}id") == "ТочныйСрок"
    assert node.findtext(f"{{{DM}}}dueDateDays") is None


def test_launch_request_wraps_process_with_type(monkeypatch) -> None:
    sent: list[str] = []

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return ET.fromstring(
            f'<r xmlns:m="{DM}"><m:businessProcess><m:name>Исполнение</m:name>'
            "<m:objectID><m:id>bp-1</m:id><m:type>DMBusinessProcessPerformance</m:type></m:objectID>"
            "<m:started>true</m:started></m:businessProcess></r>"
        )

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    monkeypatch.setattr(dok_create, "_save_debug", lambda *_args: None)
    node = _new_process("DMBusinessProcessAcquaintance")
    dok_create.fill_process(
        node, "DMBusinessProcessAcquaintance", title="Ознакомиться", description="", due=None,
        performers=[{"user": COLLEAGUE}],
    )
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    result = dok_create.launch_business_process(config, node, timeout=10.0)
    assert result == {"id": "bp-1", "type": "DMBusinessProcessPerformance", "name": "Исполнение", "started": "true"}
    request = sent[0]
    assert 'xsi:type="dm:DMLaunchBusinessProcessRequest"' in request
    assert "<dm:businessProcess" in request and 'xsi:type="dm:DMBusinessProcessAcquaintance"' in request
    assert ET.fromstring(envelope(request)) is not None


def test_missing_target_creates_internal_document(monkeypatch) -> None:
    sent: list[str] = []
    blank = ET.fromstring(
        f'<r xmlns:m="{DM}" xmlns:xsi="{XSI}"><m:object xsi:type="m:DMInternalDocument">'
        "<m:name></m:name><m:objectID><m:id></m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:summary></m:summary><m:title></m:title>"
        "<m:documentType><m:name></m:name><m:objectID><m:id></m:id>"
        "<m:type>DMInternalDocumentType</m:type></m:objectID></m:documentType>"
        "</m:object></r>"
    )
    created = ET.fromstring(
        f'<r xmlns:m="{DM}"><m:object><m:name>АСТ00-00124 Поручение</m:name>'
        "<m:objectID><m:id>doc-new</m:id><m:type>DMInternalDocument</m:type></m:objectID></m:object></r>"
    )

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return created if "DMCreateRequest" in request_xml else blank

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    monkeypatch.setattr(
        dok_create,
        "list_internal_document_types",
        lambda config, *, timeout: [{"id": "type-1", "name": "Поручение"}],
    )
    missing = ET.fromstring(
        f'<m:object xmlns:m="{DM}"><m:target><m:name>&lt;Объект не найден&gt; (1100:abc)</m:name></m:target></m:object>'
    )
    assert dok_create.process_target_missing(missing)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    result = dok_create.create_internal_document(
        config, title="АСТ00-00124 Поручение", summary="Тестовое поручение", timeout=10.0
    )
    assert result["id"] == "doc-new"
    request = sent[-1]
    assert 'xsi:type="dm:DMCreateRequest"' in request
    assert "АСТ00-00124 Поручение" in request
    assert "type-1" in request
    assert "Поручение" in request


def test_rename_signs_number_and_registration_date(monkeypatch) -> None:
    sent: list[str] = []
    retrieved = ET.fromstring(
        f'<r xmlns:m="{DM}"><m:objects>'
        "<m:name>Поручение</m:name>"
        "<m:objectID><m:id>doc-1</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:title>старое</m:title>"
        "</m:objects></r>"
    )

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return retrieved

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    dok_create.rename_internal_document(
        config,
        "doc-1",
        title="Поручения (ТД) АСТ00-00137 от 03.12.2026 09:28:20",
        reg_number="АСТ00-00137",
        timeout=10.0,
        assignment_id="doc-1",
        registered_at="2026-12-03T09:28:20",
    )
    update = sent[-1]
    assert "DMUpdateRequest" in update
    assert "<dm:regDate>2026-12-03T09:28:20</dm:regDate>" in update
    assert update.index("<dm:regDate>") < update.index("<dm:regNumber>")
    assert "<dm:externalObject" not in update


def test_rename_puts_registration_date_before_responsible(monkeypatch) -> None:
    """Живая карточка уже содержит responsible и status. regDate перед status ломает XDTO."""
    sent: list[str] = []
    retrieved = ET.fromstring(
        f'<r xmlns:m="{DM}"><m:objects>'
        "<m:name>тестирование переноса и карточки поручения</m:name>"
        "<m:objectID><m:id>doc-1</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:organization><m:name>ТУРБУЛЕНТНОСТЬ-ДОН</m:name></m:organization>"
        "<m:responsible><m:name>Ильченко Екатерина Александровна</m:name></m:responsible>"
        "<m:status><m:name>Проект</m:name></m:status>"
        "<m:subdivision><m:name>Управление делами</m:name></m:subdivision>"
        "<m:title>тестирование переноса и карточки поручения</m:title>"
        "</m:objects></r>"
    )

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return retrieved

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    dok_create.rename_internal_document(
        config,
        "doc-1",
        title="Поручения (ТД) АСТ00-00142 от 07.12.2026 11:13:46",
        reg_number="АСТ00-00142",
        timeout=10.0,
        assignment_id="doc-1",
        registered_at="2026-12-07T11:13:46",
    )
    update = sent[-1]
    assert update.index("<dm:regDate>") < update.index("<dm:responsible>")
    assert update.index("<dm:responsible>") < update.index("<dm:regNumber>")
    assert update.index("<dm:regNumber>") < update.index("<dm:status>")
    assert "<dm:externalObject" not in update


def test_create_writes_external_assignment_on_create(monkeypatch) -> None:
    sent: list[str] = []
    blank = ET.fromstring(
        f'<r xmlns:m="{DM}" xmlns:xsi="{XSI}"><m:return xsi:type="m:DMInternalDocument">'
        "<m:name></m:name><m:objectID><m:id></m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:summary></m:summary><m:title></m:title>"
        "</m:return></r>"
    )
    created = ET.fromstring(
        f'<r xmlns:m="{DM}"><m:object><m:name>Поручение</m:name>'
        "<m:objectID><m:id>preset-1</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:externalObject><m:name>Поручение</m:name><m:id>preset-1</m:id>"
        "<m:type>Документ.ТД_Поручения</m:type></m:externalObject></m:object></r>"
    )

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return created if "DMCreateRequest" in request_xml else blank

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    monkeypatch.setattr(dok_create, "list_internal_document_types", lambda config, *, timeout: [])
    monkeypatch.setattr(dok_create, "list_internal_document_folders", lambda config, *, query, timeout: [])
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    result = dok_create.create_internal_document(
        config,
        title="Поручение",
        summary="Тема",
        timeout=10.0,
        document_id="preset-1",
        assignment_id="preset-1",
        assignment_title="Поручения (ТД)",
    )
    assert result["id"] == "preset-1"
    create = sent[-1]
    assert create.index("</dm:objectID>") < create.index("<dm:externalObject")
    assert "<dm:id>preset-1</dm:id>" in create
    assert "<dm:type>Документ.ТД_Поручения</dm:type>" in create
    assert "Поручения (ТД)" in create


def test_link_request_binds_assignment_to_its_card(monkeypatch) -> None:
    sent: list[str] = []

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return ET.fromstring(f'<r xmlns:m="{DM}"><m:return/></r>')

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    dok_create.link_assignment_document(
        config,
        "65d190fa-dc30-11f1-98c0-6cb31113810c",
        "65d19140-dc30-11f1-98c0-6cb31113810c",
        title="Поручения (ТД) АСТ00-00124 от 09.11.2026 14:26:23",
        timeout=10.0,
    )
    dok_create.link_assignment_document(
        config,
        "c16a001e-eee2-11f1-98d9-6cb31113810e",
        "c16a001e-eee2-11f1-98d9-6cb31113810e",
        title="Поручение",
        timeout=10.0,
    )
    assert len(sent) == 2
    assert sent[1].count("c16a001e-eee2-11f1-98d9-6cb31113810e") == 2
    assert "DMAddObjectLinkRequest" in sent[0]
    assert "Документ.ТД_Поручения" in sent[0]
    assert "65d190fa-dc30-11f1-98c0-6cb31113810c" in sent[0]
    assert "65d19140-dc30-11f1-98c0-6cb31113810c" in sent[0]


def test_live_blank_gets_title_type_and_folder(monkeypatch) -> None:
    sent: list[str] = []
    blank = ET.fromstring(
        f'<r xmlns:m="{DM}" xmlns:xsi="{XSI}"><m:return xsi:type="m:DMInternalDocument">'
        "<m:name></m:name><m:objectID><m:id></m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:subdivision></m:subdivision><m:organizationEnabled>false</m:organizationEnabled>"
        "<m:useCaseFiles>false</m:useCaseFiles>"
        "<m:author><m:name></m:name><m:objectID><m:id></m:id><m:type>DMUser</m:type></m:objectID></m:author>"
        "<m:openEnded>false</m:openEnded>"
        "</m:return></r>"
    )
    created = ET.fromstring(
        f'<r xmlns:m="{DM}" xmlns:xsi="{XSI}"><m:return xsi:type="m:DMInternalDocument">'
        "<m:name>АСТ00-00125 Тестовое поручение 2</m:name>"
        "<m:objectID><m:id>doc-live</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "</m:return></r>"
    )

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return created if "DMCreateRequest" in request_xml else blank

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    monkeypatch.setattr(
        dok_create,
        "list_internal_document_types",
        lambda config, *, timeout: [
            {"id": "expeditor", "name": "Поручение экспедитору"},
            {"id": "assignments", "name": "Поручения"},
        ],
    )
    monkeypatch.setattr(
        dok_create,
        "list_internal_document_folders",
        lambda config, *, query, timeout: [
            {"id": "folder-expeditor", "name": "Поручения экспедитору"},
            {"id": "folder-assignments", "name": "Поручения"},
        ],
    )
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    result = dok_create.create_internal_document(
        config, title="АСТ00-00125 Тестовое поручение 2", summary="Тестовое поручение 2", timeout=10.0
    )
    assert result["id"] == "doc-live"
    request = sent[-1]
    root = ET.fromstring(envelope(request))
    names = [child.tag.split("}")[-1] for child in root.find(f".//{{{DM}}}object")]
    assert names.index("summary") < names.index("title") < names.index("organizationEnabled")
    assert names.index("documentType") < names.index("folder") < names.index("author")
    assert "expeditor" not in request
    assert "folder-expeditor" not in request
    assert "assignments" in request
    assert "folder-assignments" in request


def test_internal_document_blank_comes_as_return_element() -> None:
    from app.tools.onec.dok_create import response_object

    root = ET.fromstring(
        f'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:m="{DM}">'
        '<soap:Body><m:executeResponse><m:return xsi:type="m:DMInternalDocument" '
        f'xmlns:xsi="{XSI}">'
        "<m:name></m:name><m:objectID><m:id></m:id><m:type>DMInternalDocument</m:type></m:objectID>"
        "<m:title></m:title><m:summary></m:summary>"
        "</m:return></m:executeResponse></soap:Body></soap:Envelope>"
    )
    node = response_object(root)
    assert node is not None
    assert node.find("m:title", {"m": DM}) is not None


def test_soap_fault_text_keeps_whole_reason() -> None:
    from app.tools.onec.dok_soap import soap_fault_text

    reason = "Чтение объекта типа: X " * 60 + "Проверка свойства 'personalTaskName': не заполнено"
    text = f"<soap:Envelope><soap:Body><soap:Fault><faultstring>{reason}</faultstring></soap:Fault></soap:Body></soap:Envelope>"
    assert soap_fault_text(text).endswith("Проверка свойства 'personalTaskName': не заполнено")


def test_consideration_takes_exactly_one_performer() -> None:
    node = _new_process("DMBusinessProcessConsideration")
    with pytest.raises(ValueError):
        dok_create.fill_process(
            node, "DMBusinessProcessConsideration", title="Рассмотреть", description="", due=None,
            performers=[{"user": ME}, {"user": COLLEAGUE}],
        )


def _service(monkeypatch, launched: list[ET.Element]) -> None:
    monkeypatch.setattr(
        "app.services.docflow_create.load_config",
        lambda **_kwargs: type("Cfg", (), {"timeout": 5})(),
    )
    monkeypatch.setattr(
        "app.services.docflow_create.find_user",
        lambda _config, fio: {"name": fio, "id": f"id:{fio}", "type": "DMUser"},
    )
    monkeypatch.setattr(
        "app.services.docflow_create.new_business_process",
        lambda _config, process_type, target, *, timeout: _new_process(process_type),
    )
    monkeypatch.setattr(
        "app.services.docflow_create.sample_performer",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr("app.services.docflow_create.open_task_ids_by_step", lambda *_args, **_kwargs: [])

    def fake_launch(_config, node, *, timeout):
        launched.append(node)
        return {"id": "bp-9", "type": "x", "name": "n", "started": "true"}

    monkeypatch.setattr("app.services.docflow_create.launch_business_process", fake_launch)


def _launch_args(**extra) -> dict:
    base = {
        "action": "launch",
        "fio": ME["name"],
        "erp_password": "secret",
        "kind": "protocol",
        "process": "performance",
        "document": {"id": "doc-1", "type": "DMInternalDocument"},
        "title": "Подготовить сводку",
        "due": "2026-09-25",
        "performers": [{"fio": COLLEAGUE["name"]}],
        "confirm": True,
    }
    base.update(extra)
    return base


def test_launch_requires_explicit_confirm(monkeypatch) -> None:
    launched: list[ET.Element] = []
    _service(monkeypatch, launched)
    with pytest.raises(DocflowError, match="подтверждения"):
        handle_docflow_create(_launch_args(confirm=None))
    assert launched == []


def test_launch_rejects_process_not_used_for_document_kind(monkeypatch) -> None:
    launched: list[ET.Element] = []
    _service(monkeypatch, launched)
    with pytest.raises(DocflowError, match="не используется"):
        handle_docflow_create(_launch_args(kind="contract", process="acquaintance"))
    assert launched == []


def test_launch_performance_defaults_verifier_to_author(monkeypatch) -> None:
    launched: list[ET.Element] = []
    _service(monkeypatch, launched)
    result = handle_docflow_create(_launch_args())
    assert result["performers"] == [COLLEAGUE["name"]]
    node = launched[0]
    assert node.findtext(f"{{{DM}}}verifier/{{{DM}}}user/{{{DM}}}name") == ME["name"]
    assert node.findtext(f"{{{DM}}}performers/{{{DM}}}user/{{{DM}}}name") == COLLEAGUE["name"]
    # Единственного исполнителя ДО ответственным не принимает.
    assert node.findtext(f"{{{DM}}}performers/{{{DM}}}responsible") == "false"


def test_search_filters_by_author_and_query_locally(monkeypatch) -> None:
    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        return ET.fromstring(
            f'<r xmlns:m="{DM}">'
            "<m:items><m:object><m:name>Протокол ДР__062_О_427</m:name>"
            "<m:objectID><m:id>d1</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
            "<m:title>Совещание по дашбордам</m:title><m:regDate>2026-09-21T14:56:11</m:regDate>"
            f"<m:author><m:name>{ME['name']}</m:name></m:author></m:object></m:items>"
            "<m:items><m:object><m:name>Протокол ОД1_152</m:name>"
            "<m:objectID><m:id>d2</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
            "<m:title>Совещание по дашбордам</m:title>"
            "<m:author><m:name>Донцова Анна Егоровна</m:name></m:author></m:object></m:items>"
            "<m:items><m:object><m:name>Протокол ДР__062_О_426</m:name>"
            "<m:objectID><m:id>d3</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
            "<m:title>Бюджет</m:title>"
            f"<m:author><m:name>{ME['name']}</m:name></m:author></m:object></m:items>"
            "</r>"
        )

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    rows = dok_create.search_documents(
        config, "DMInternalDocument", document_type_id="t1", author=ME, query="дашборд", timeout=5.0
    )
    assert [row["id"] for row in rows] == ["d1"]
    assert rows[0]["reg_date"] == "2026-09-21"


def test_search_period_uses_date_from_name_when_not_registered(monkeypatch) -> None:
    sent: list[str] = []

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return ET.fromstring(
            f'<r xmlns:m="{DM}">'
            "<m:items><m:object><m:name>Протокол ____143_О_006 от 04.08.2026 8:21:18</m:name>"
            "<m:objectID><m:id>new</m:id><m:type>DMInternalDocument</m:type></m:objectID>"
            "<m:regDate>0001-01-01T00:00:00</m:regDate></m:object></m:items>"
            "<m:items><m:object><m:name>Протокол ОД1_001 от 12.03.2019 10:00:00</m:name>"
            "<m:objectID><m:id>old</m:id><m:type>DMInternalDocument</m:type></m:objectID></m:object></m:items>"
            "</r>"
        )

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    rows = dok_create.search_documents(
        config,
        "DMInternalDocument",
        date_from=datetime(2026, 7, 1),
        date_to=datetime(2026, 9, 30, 23, 59, 59),
        timeout=5.0,
    )
    assert [row["id"] for row in rows] == ["new"]
    assert rows[0]["reg_date"] == "2026-08-04"
    assert "<dm:property>regDate</dm:property>" in sent[0] and "&gt;=" in sent[0]


def test_parse_approval_sheet_skips_empty_rows() -> None:
    root = ET.fromstring(
        f'<r xmlns:m="{DM}">'
        "<m:items><m:position>Начальник отдела</m:position><m:name>Лапина Арина Антоновна</m:name>"
        "<m:date>2026-09-20</m:date><m:result>Согласовано</m:result><m:comment>без замечаний</m:comment></m:items>"
        "<m:items><m:position></m:position><m:name></m:name><m:date>0001-01-01</m:date></m:items>"
        "</r>"
    )
    items = dok_create.parse_approval_sheet(root)
    assert items == [
        {
            "name": "Лапина Арина Антоновна",
            "position": "Начальник отдела",
            "date": "2026-09-20",
            "result": "Согласовано",
            "comment": "без замечаний",
        }
    ]


def test_fetch_approval_sheet_puts_name_before_object_id(monkeypatch) -> None:
    sent: list[str] = []

    def fake_execute(_config, request_xml: str, *, timeout: float) -> ET.Element:
        sent.append(request_xml)
        return ET.fromstring(f'<r xmlns:m="{DM}"/>')

    monkeypatch.setattr(dok_create, "execute_dm", fake_execute)
    config = DokConfig(server="h", port=81, user="u", password="p", timeout=30.0, base_path="/doc")
    assert dok_create.fetch_approval_sheet(config, "doc-1", "DMInternalDocument", name="Приказ 1", timeout=5.0) == []
    request = sent[0]
    assert request.index("<dm:name>") < request.index("<dm:objectID>")
    assert "<dm:id>doc-1</dm:id>" in request
    assert "DMGetApprovalSheetRequest" in request


def test_pick_document_prefers_registration_number() -> None:
    rows = [
        {"id": "a", "name": "Приказ про другое", "title": "", "reg_number": "НП00-000001", "summary": ""},
        {"id": "b", "name": "Приказ НП00-000336", "title": "О назначении", "reg_number": "", "summary": ""},
    ]
    picked = _pick_document(rows, "НП00-000336", "О назначении лица")
    assert picked is not None
    assert picked["id"] == "b"
