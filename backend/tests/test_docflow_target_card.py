import base64
import xml.etree.ElementTree as ET

import pytest

from app.services.docflow_target_card import (
    DocflowTargetCardError,
    binary_of,
    files_of,
    parse_document,
    route_steps,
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


def test_target_card_tool_is_registered() -> None:
    assert "onec.docflow_target_card" in ONEC_TOOLS
    assert "onec.docflow_target_card" in REAL_HANDLERS
    assert "onec.docflow_target_card" in STUB_HANDLERS
