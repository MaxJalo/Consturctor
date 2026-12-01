import base64
import xml.etree.ElementTree as ET

import pytest

from app.services.docflow_target_card import (
    DocflowTargetCardError,
    binary_of,
    document_entity_for,
    erp_links,
    files_of,
    parse_document,
    present_erp_document,
    keep_task_chain,
    route_steps,
    tabular_section_names,
)
from app.services.onec_tools import ONEC_TOOLS, REAL_HANDLERS, STUB_HANDLERS

DOC_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
FILE_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

CARD_XML = f"""
<dm:objects xmlns:dm="http://www.1c.ru/dm">
  <dm:objectID>
    <dm:id>{DOC_ID}</dm:id>
    <dm:type>DMInternalDocument</dm:type>
  </dm:objectID>
  <dm:name>Распоряжение НП00-000108 от 25.11.2026</dm:name>
  <dm:title>О назначении ответственных</dm:title>
  <dm:regNumber>НП00-000108</dm:regNumber>
  <dm:regDate>2026-11-25T00:00:00</dm:regDate>
  <dm:summary>Текст распоряжения для ознакомления</dm:summary>
  <dm:comment>Служебная пометка</dm:comment>
  <dm:organization><dm:name>НП</dm:name></dm:organization>
  <dm:documentType><dm:name>Распоряжение</dm:name></dm:documentType>
  <dm:status><dm:name>Утверждён</dm:name></dm:status>
  <dm:responsible><dm:name>Акинина Татьяна Владимировна</dm:name></dm:responsible>
  <dm:files>
    <dm:objectID><dm:id>{FILE_ID}</dm:id><dm:type>DMFile</dm:type></dm:objectID>
    <dm:name>Распоряжение</dm:name>
    <dm:extension>pdf</dm:extension>
    <dm:size>1200</dm:size>
  </dm:files>
  <dm:additionalProperties>
    <dm:name>Проект</dm:name>
    <dm:propertySimpleValue>Склад</dm:propertySimpleValue>
  </dm:additionalProperties>
</dm:objects>
"""


def _root(xml: str) -> ET.Element:
    return ET.fromstring(xml)


def test_parse_directive_card_keeps_text_files_and_requisites() -> None:
    card = parse_document(_root(CARD_XML))
    assert card["title"] == "О назначении ответственных"
    assert card["number"] == "НП00-000108"
    assert card["date"] == "25.11.2026"
    assert card["status"] == "Утверждён"
    assert card["kind"] == "Распоряжение"
    assert card["text"] == "Текст распоряжения для ознакомления"
    labels = {field["label"]: field["value"] for field in card["fields"]}
    assert labels["Организация"] == "НП"
    assert labels["Ответственный"] == "Акинина Татьяна Владимировна"
    assert labels["Комментарий"] == "Служебная пометка"
    assert labels["Проект"] == "Склад"
    assert "Содержание" not in labels
    assert card["files"] == [
        {"id": FILE_ID, "name": "Распоряжение", "extension": "pdf", "size": "1200"}
    ]


def test_parse_hides_service_flags_and_reads_external_link() -> None:
    xml = f"""
    <dm:objects xmlns:dm="http://www.1c.ru/dm">
      <dm:objectID><dm:id>{DOC_ID}</dm:id><dm:type>DMInternalDocument</dm:type></dm:objectID>
      <dm:title>Договор</dm:title>
      <dm:organizationEnabled>true</dm:organizationEnabled>
      <dm:keyPropertiesValue>77u/PNCe0YD</dm:keyPropertiesValue>
      <dm:externalObject>
        <dm:id>cccccccc-cccc-cccc-cccc-cccccccccccc</dm:id>
        <dm:type>Документ.ПриобретениеУслугПрочихАктивов</dm:type>
      </dm:externalObject>
    </dm:objects>
    """
    card = parse_document(_root(xml))
    labels = [field["label"] for field in card["fields"]]
    assert "Organization enabled" not in labels
    assert "Key properties value" not in labels
    assert erp_links(_root(xml)) == [
        ("Document_ПриобретениеУслугПрочихАктивов", "cccccccc-cccc-cccc-cccc-cccccccccccc")
    ]


def test_tabular_section_names_lists_every_direct_table() -> None:
    entity = "Document_ПриобретениеУслугПрочихАктивов"
    names = [
        entity,
        f"{entity}_Расходы",
        f"{entity}_ДополнительныеРеквизиты",
        f"{entity}_РасшифровкаПлатежа",
        f"{entity}_Расходы_Серии",
        "Catalog_ПриобретениеУслугПрочихАктивовПрисоединенныеФайлы",
    ]
    assert tabular_section_names(entity, names) == [
        "Расходы",
        "ДополнительныеРеквизиты",
        "РасшифровкаПлатежа",
    ]


def test_document_entity_matches_header_not_tabular_part() -> None:
    names = [
        "Document_ПриобретениеТоваровУслуг",
        "Document_ПриобретениеУслугПрочихАктивов_Расходы",
        "Document_ПриобретениеУслугПрочихАктивов",
        "Catalog_ПриобретениеУслугПрочихАктивовПрисоединенныеФайлы",
    ]
    assert (
        document_entity_for("Приобретение услуг и прочих активов", names)
        == "Document_ПриобретениеУслугПрочихАктивов"
    )


def test_present_erp_document_splits_header_and_table() -> None:
    view = present_erp_document(
        {
            "Ref_Key": DOC_ID,
            "Number": "НП00-003856",
            "Date": "2026-11-20T00:00:00",
            "Posted": True,
            "Комментарий": "ЮО",
            "Контрагент_Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            "Контрагент_Name": "СМАРТВЭЙ ООО",
            "СуммаДокумента": 1500.5,
            "DeletionMark": False,
        },
        {
            "Document_ПриобретениеУслугПрочихАктивов_РасходыИПрочиеАктивы": [
                {
                    "LineNumber": "1",
                    "Содержание": "Услуга",
                    "Сумма": 1500.5,
                    "Контрагент_Key": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                }
            ]
        },
    )
    assert view["number"] == "НП00-003856"
    assert view["date"] == "20.11.2026"
    assert view["status"] == "Проведён"
    labels = {field["label"]: field["value"] for field in view["fields"]}
    assert labels["Контрагент"] == "СМАРТВЭЙ ООО"
    assert labels["Сумма документа"] == "1500,5"
    nds = present_erp_document({"Number": "1", "СуммаНДС": 10, "ХозяйственнаяОперация": "ЗакупкаУПоставщика"})
    nds_labels = {field["label"]: field["value"] for field in nds["fields"]}
    assert nds_labels["Сумма НДС"] == "10"
    assert nds_labels["Хозяйственная операция"] == "Закупка у поставщика"
    with_vat = present_erp_document({"Number": "1", "СуммаСНДС": 135})
    assert with_vat["fields"][0]["label"] == "Сумма с НДС"
    assert labels["Комментарий"] == "ЮО"
    assert "Ref key" not in labels
    table = view["tables"][0]
    assert table["title"] == "Расходы и прочие активы"
    assert [column["label"] for column in table["columns"]] == ["№", "Содержание", "Сумма"]
    assert table["rows"] == [["1", "Услуга", "1500,5"]]


def test_files_skip_the_document_itself() -> None:
    xml = f"""
    <dm:objects xmlns:dm="http://www.1c.ru/dm">
      <dm:objectID><dm:id>{DOC_ID}</dm:id><dm:type>DMInternalDocument</dm:type></dm:objectID>
      <dm:files>
        <dm:objectID><dm:id>{DOC_ID}</dm:id><dm:type>DMInternalDocument</dm:type></dm:objectID>
        <dm:name>Само документ</dm:name>
      </dm:files>
    </dm:objects>
    """
    assert files_of(_root(xml), DOC_ID) == []


def test_binary_of_decodes_file_and_rejects_empty() -> None:
    payload = base64.b64encode(b"%PDF-1.4").decode("ascii")
    xml = f"""
    <dm:objects xmlns:dm="http://www.1c.ru/dm">
      <dm:objectID><dm:id>{FILE_ID}</dm:id><dm:type>DMFile</dm:type></dm:objectID>
      <dm:name>Распоряжение</dm:name>
      <dm:binaryData>{payload}</dm:binaryData>
    </dm:objects>
    """
    assert binary_of(_root(xml)).startswith(b"%PDF")
    empty = f"""
    <dm:objects xmlns:dm="http://www.1c.ru/dm">
      <dm:objectID><dm:id>{FILE_ID}</dm:id><dm:type>DMFile</dm:type></dm:objectID>
    </dm:objects>
    """
    with pytest.raises(DocflowTargetCardError):
        binary_of(_root(empty))


def test_route_steps_keep_executed_and_sort_by_begin() -> None:
    steps = route_steps(
        [
            {
                "id": "later",
                "step": "Проверить",
                "name": "Проверить исполнение",
                "performer": "Автор",
                "begin": "2026-03-02T10:00:00",
                "due": "2026-03-03T18:00:00",
                "executed": False,
                "execution_mark": "",
                "check_comment": "",
                "comment": "",
            },
            {
                "id": "earlier",
                "step": "Исполнить",
                "name": "Исполнить",
                "performer": "Исполнитель",
                "begin": "2026-03-01T09:00:00",
                "due": "2026-03-02T18:00:00",
                "end": "2026-03-02T11:00:00",
                "executed": True,
                "execution_mark": "ExecutedPositive",
                "comment": "Готово",
            },
            {"id": "", "name": "пусто"},
        ]
    )
    assert [step["id"] for step in steps] == ["earlier", "later"]
    assert steps[0]["comment"] == "Готово"
    assert steps[0]["executed"] is True
    assert steps[1]["step"] == "Проверить"
    assert steps[1]["mark"] == ""


def test_keep_task_chain_drops_other_processes_of_the_document() -> None:
    steps = [
        {"id": "old-exec", "number": "ДО00-1000000001"},
        {"id": "old-check", "number": "ДО00-1000000002"},
        {"id": "exec", "number": "ДО00-2000000005"},
        {"id": "check", "number": "ДО00-2000000006"},
    ]
    kept = keep_task_chain(steps, task_id="check")
    assert [step["id"] for step in kept] == ["exec", "check"]
    by_number = keep_task_chain(steps, task_number="ДО00-2000000006")
    assert [step["id"] for step in by_number] == ["exec", "check"]
    assert keep_task_chain(steps) == steps


def test_target_card_tool_is_registered() -> None:
    assert "onec.docflow_target_card" in ONEC_TOOLS
    assert "onec.docflow_target_card" in REAL_HANDLERS
    assert "onec.docflow_target_card" in STUB_HANDLERS
