"""Карточка предмета задачи 1С:Документооборот, для которого в Оркестраторе нет журнала.

Задача «Ознакомиться» ссылается на документ ДО (распоряжение, договор и любой другой
внутренний документ). Журнал на вкладке «Документооборот» есть не у каждого вида,
поэтому карточку и файлы читаем прямо из dm.1cws.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
import threading
import xml.etree.ElementTree as ET
from typing import Any

from app.tools.onec.dok_soap import execute_dm, load_config, xml_escape

logger = logging.getLogger(__name__)

_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DAY_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?")
_BINARY_TAGS = frozenset({"binarydata", "binarydatabase64"})
_FALLBACK_TYPES = ("DMInternalDocument", "DMIncomingDocument", "DMOutgoingDocument")
_HEADER_TAGS = {
    "name": "Наименование",
    "title": "Заголовок",
    "regNumber": "Номер",
    "regDate": "Дата",
    "status": "Статус",
    "organization": "Организация",
    "subdivision": "Подразделение",
    "responsible": "Ответственный",
    "author": "Автор",
    "documentType": "Вид документа",
    "accessLevel": "Гриф",
    "project": "Проект",
    "comment": "Комментарий",
    "summary": "Содержание",
}
_SOAP_SKIP = frozenset(
    {
        "objectid",
        "files",
        "additionalproperties",
        "binarydata",
        "binarydatabase64",
        "externalobject",
        "externalobjects",
        "signature",
        "edition",
        "performance",
        "dataversion",
        "activeversion",
        "currentversion",
    }
)
_ERP_TYPE_RE = re.compile(
    r"^(?:StandardODATA\.)?(?:Документ|Document)\.(?P<name>[^\s]+)$|^(?P<entity>Document_[^\s]+)$"
)
_WORD_RE = re.compile(r"[A-ZА-ЯЁ][a-zа-яё0-9]*|[a-zа-яё]+|[0-9]+")
_ABBREVIATIONS = ("ТНВЭД", "РНПТ", "НДС", "ГТД", "ИНН", "КПП")
_TABLE_ROW_LIMIT = 200
_TABLE_COLUMN_LIMIT = 16
_ERP_SKIP_KEYS = frozenset(
    {
        "Ref_Key",
        "DataVersion",
        "DeletionMark",
        "Posted",
        "Number",
        "Date",
        "Code",
        "Subject",
        "Description",
        "odata.metadata",
    }
)
_CARD_TIMEOUT = 60.0
_FILE_TIMEOUT = 120.0
_MAX_FILE_BYTES = 30 * 1024 * 1024

_auth_choice: dict[str, int] = {}
_auth_guard = threading.Lock()


class DocflowTargetCardError(RuntimeError):
    pass


def _tag(node: ET.Element) -> str:
    return node.tag.split("}")[-1]


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _child_text(node: ET.Element, tag: str) -> str:
    for child in list(node):
        if _tag(child) == tag:
            return _clean(child.text)
    return ""


def _show_day(value: str) -> str:
    text = _clean(value)
    if not text or text.startswith("0001"):
        return ""
    match = _DAY_RE.match(text)
    if not match:
        return text
    day = f"{match.group(3)}.{match.group(2)}.{match.group(1)}"
    if match.group(4) and not (match.group(4) == "00" and match.group(5) == "00"):
        return f"{day} {match.group(4)}:{match.group(5)}"
    return day


def _field_value(node: ET.Element) -> str:
    direct = _clean(node.text)
    if direct:
        return _show_day(direct) if _tag(node) == "regDate" else direct
    named = _child_text(node, "name")
    return _show_day(named) if _tag(node) == "regDate" else named


def _object_id(obj: ET.Element) -> str:
    for child in list(obj):
        if _tag(child) == "objectID":
            found = _child_text(child, "id")
            if _GUID_RE.match(found):
                return found
    return ""


def _file_row(node: ET.Element) -> dict[str, str] | None:
    file_id = ""
    name = ""
    extension = ""
    size = ""
    for child in list(node):
        tag = _tag(child)
        if tag == "objectID" and not file_id:
            file_id = _child_text(child, "id")
        elif tag == "id" and not file_id:
            file_id = _clean(child.text)
        elif tag == "name" and not name:
            name = _clean(child.text)
        elif tag == "extension":
            extension = _clean(child.text).lstrip(".")
        elif tag == "size":
            size = _clean(child.text)
    if not _GUID_RE.match(file_id):
        return None
    return {"id": file_id, "name": name or "Файл", "extension": extension, "size": size}


def files_of(obj: ET.Element, owner_id: str = "") -> list[dict[str, str]]:
    """Файлы — прямые `files` документа, не вложенные ссылки других объектов."""
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    owner = owner_id.casefold()
    for node in list(obj):
        if _tag(node) != "files":
            continue
        nested = [child for child in list(node) if _tag(child) == "file"]
        rows = [_file_row(child) for child in nested] if nested else [_file_row(node)]
        for row in rows:
            if not row:
                continue
            key = row["id"].casefold()
            if key == owner or key in seen:
                continue
            seen.add(key)
            found.append(row)
    return found


def _split_abbreviation(token: str) -> list[str]:
    for known in _ABBREVIATIONS:
        if token.endswith(known) and len(token) > len(known):
            return [token[: -len(known)], known]
    return [token]


def _spaced(name: str) -> str:
    tail = _clean(name).split("_")[-1]
    parts = _WORD_RE.findall(tail)
    words: list[str] = []
    abbreviation = ""
    for part in parts:
        if len(part) == 1 and part.isupper():
            abbreviation += part
            continue
        if abbreviation:
            words.extend(_split_abbreviation(abbreviation))
            abbreviation = ""
        words.append(part)
    if abbreviation:
        words.extend(_split_abbreviation(abbreviation))
    if len(words) <= 1:
        return tail[:1].upper() + tail[1:] if tail else name

    def word(part: str, *, first: bool) -> str:
        if part.isupper() and len(part) >= 2:
            return part
        if first:
            return part[:1].upper() + part[1:]
        return part.lower()

    return " ".join(word(part, first=index == 0) for index, part in enumerate(words))


def _label_from_tag(tag: str) -> str:
    if tag.endswith("_Key"):
        tag = tag[: -len("_Key")]
    if tag in _HEADER_TAGS:
        return _HEADER_TAGS[tag]
    if tag == "LineNumber":
        return "№"
    return _spaced(tag)


def _is_row_group(node: ET.Element) -> bool:
    children = [child for child in list(node) if isinstance(child.tag, str)]
    if not children:
        return False
    tags = {_tag(child) for child in children}
    if len(tags) != 1:
        return False
    return any(list(child) for child in children)


def _soap_scalar_fields(obj: ET.Element, known: set[str]) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    for child in list(obj):
        tag = _tag(child)
        if tag in _HEADER_TAGS or tag.lower() in _SOAP_SKIP or _is_row_group(child):
            continue
        value = _field_value(child)
        if not value or value.startswith("0001-01-01") or _GUID_RE.match(value):
            continue
        label = _label_from_tag(tag)
        if not label or label.casefold() in known:
            continue
        known.add(label.casefold())
        fields.append({"label": label, "value": value})
    return fields


def _soap_tables(obj: ET.Element) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    for child in list(obj):
        tag = _tag(child)
        if tag in _HEADER_TAGS or tag.lower() in _SOAP_SKIP or not _is_row_group(child):
            continue
        keys: list[str] = []
        matrix: list[dict[str, str]] = []
        for row in list(child):
            values: dict[str, str] = {}
            for cell in list(row):
                cell_tag = _tag(cell)
                if cell_tag.lower() in {"objectid", "id", "type"}:
                    continue
                text = _field_value(cell)
                if not text or text.startswith("0001-01-01") or _GUID_RE.match(text):
                    continue
                values[cell_tag] = text
                if cell_tag not in keys:
                    keys.append(cell_tag)
            matrix.append(values)
        keys = keys[:_TABLE_COLUMN_LIMIT]
        if not keys or not any(matrix):
            continue
        shown = matrix[:_TABLE_ROW_LIMIT]
        tables.append(
            {
                "title": _label_from_tag(tag),
                "columns": [{"key": key, "label": _label_from_tag(key)} for key in keys],
                "rows": [[row.get(key, "") for key in keys] for row in shown],
                "more": max(0, len(matrix) - len(shown)),
            }
        )
    return tables


def _extra_fields(obj: ET.Element) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    for node in list(obj):
        if _tag(node) != "additionalProperties":
            continue
        label = _child_text(node, "name")
        value = ""
        for child in list(node):
            tag = _tag(child)
            if tag == "propertySimpleValue":
                value = _show_day(_clean(child.text))
            elif tag == "propertyObjectValue":
                value = _child_text(child, "name") or _clean(child.text)
        if label and value and not value.startswith("0001-01-01"):
            fields.append({"label": label, "value": value})
    return fields


def parse_document(obj: ET.Element) -> dict[str, Any]:
    values: dict[str, str] = {}
    for child in list(obj):
        tag = _tag(child)
        if tag not in _HEADER_TAGS:
            continue
        value = _field_value(child)
        if value and not value.startswith("0001-01-01"):
            values[tag] = value
    title = values.get("title") or values.get("name") or "Документ"
    text = values.get("summary") or ""
    if not text:
        text = values.get("comment") or ""
    skip = {"title", "name", "summary", "regNumber", "regDate", "status", "documentType"}
    if text and text == values.get("comment"):
        skip.add("comment")
    fields = [
        {"label": _HEADER_TAGS[key], "value": value}
        for key, value in values.items()
        if key not in skip and value != title
    ]
    fields.extend(_extra_fields(obj))
    owner = _object_id(obj)
    return {
        "title": title,
        "number": values.get("regNumber", ""),
        "date": values.get("regDate", ""),
        "status": values.get("status", ""),
        "kind": values.get("documentType", ""),
        "text": text if text != title else "",
        "fields": fields,
        "tables": _soap_tables(obj),
        "files": files_of(obj, owner),
    }


def erp_links(obj: ET.Element) -> list[tuple[str, str]]:
    """Ссылки на документ ERP внутри карточки документооборота."""
    own = _object_id(obj).casefold()
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for node in obj.iter():
        type_name = ""
        ident = ""
        for child in list(node):
            tag = _tag(child)
            text = _clean(child.text)
            if tag in {"type", "externalType", "typeName"} and text:
                type_name = text
            elif tag in {"id", "externalId"} and _GUID_RE.match(text):
                ident = text
        match = _ERP_TYPE_RE.match(type_name)
        if not match or not ident or ident.casefold() == own:
            continue
        entity = match.group("entity") or f"Document_{match.group('name').replace('.', '_')}"
        key = (entity, ident.casefold())
        if key in seen:
            continue
        seen.add(key)
        found.append((entity, ident))
    return found


def _erp_text(row: dict[str, Any], key: str) -> str:
    base = key[: -len("_Key")] if key.endswith("_Key") else key
    named = row.get(f"{base}_Name")
    if named is not None and not isinstance(named, (dict, list)):
        text = _clean(named)
        if text and not _GUID_RE.match(text):
            return _show_day(text)
    if key.endswith("_Key"):
        alt = row.get(key[: -len("_Key")])
        if alt is not None and not isinstance(alt, (dict, list)):
            text = _clean(alt)
            if text and not _GUID_RE.match(text):
                return _show_day(text)
    value = row.get(key)
    if isinstance(value, dict):
        for name_key in ("Description", "Наименование", "FullName", "name"):
            text = _clean(value.get(name_key))
            if text and not _GUID_RE.match(text):
                return text
        return ""
    if isinstance(value, list) or value is None:
        return ""
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, float):
        text = f"{value:.2f}".rstrip("0").rstrip(".")
        return text.replace(".", ",")
    if isinstance(value, int):
        return str(value)
    text = _clean(value)
    if not text or text.startswith("0001-01-01") or _GUID_RE.match(text):
        return ""
    shown = _show_day(text)
    if shown != text:
        return shown
    parts = _WORD_RE.findall(text)
    if len(parts) > 1 and "".join(parts) == text and any(char.islower() for char in text):
        return _spaced(text)
    return text


def _erp_skip_key(key: str) -> bool:
    if key in _ERP_SKIP_KEYS or key.startswith("odata.") or "@" in key:
        return True
    return key.endswith(("_Type", "_Name", "_Base64Data")) or "Base64" in key


def _table_from_rows(title: str, rows: list[Any]) -> dict[str, Any] | None:
    records = [row for row in rows if isinstance(row, dict)]
    if not records:
        return None
    keys: list[str] = []
    for row in records:
        for key in row:
            if _erp_skip_key(str(key)) or str(key) in keys:
                continue
            label = _label_from_tag(str(key)).casefold()
            if any(_label_from_tag(item).casefold() == label for item in keys):
                continue
            if any(_erp_text(item, str(key)) for item in records):
                keys.append(str(key))
            if len(keys) >= _TABLE_COLUMN_LIMIT:
                break
        if len(keys) >= _TABLE_COLUMN_LIMIT:
            break
    if not keys:
        return None
    shown = records[:_TABLE_ROW_LIMIT]
    return {
        "title": _spaced(title),
        "columns": [{"key": key, "label": _label_from_tag(key)} for key in keys],
        "rows": [[_erp_text(row, key) for key in keys] for row in shown],
        "more": max(0, len(records) - len(shown)),
    }


def present_erp_document(row: dict[str, Any], tabular: dict[str, Any] | None = None) -> dict[str, Any]:
    """Шапка и табличные части документа ERP без списка полей конкретного вида."""
    fields: list[dict[str, str]] = []
    seen: set[str] = set()
    tables: list[dict[str, Any]] = []
    for key, value in row.items():
        name = str(key)
        if _erp_skip_key(name):
            continue
        if isinstance(value, list):
            table = _table_from_rows(name, value)
            if table:
                tables.append(table)
            continue
        if isinstance(value, dict) and name == "tabular_parts":
            continue
        text = _erp_text(row, name)
        label = _label_from_tag(name[: -len("_Key")] if name.endswith("_Key") else name)
        if not text or text in {"Нет", "0"} or not label or label.casefold() in seen:
            continue
        seen.add(label.casefold())
        fields.append({"label": label, "value": text})
    parts = tabular if isinstance(tabular, dict) else row.get("tabular_parts")
    if isinstance(parts, dict):
        for title, part_rows in parts.items():
            if not isinstance(part_rows, list):
                continue
            table = _table_from_rows(str(title), part_rows)
            if table:
                tables.append(table)
    tables = _dedupe_tables(tables)
    posted = row.get("Posted")
    status = ""
    if posted is True:
        status = "Проведён"
    elif posted is False:
        status = "Не проведён"
    return {
        "number": _clean(row.get("Number") or row.get("Code")),
        "date": _show_day(_clean(row.get("Date") or row.get("Дата"))),
        "status": status,
        "fields": fields,
        "tables": tables,
    }


def _dedupe_tables(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    chosen: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for table in tables:
        title = str(table.get("title") or "")
        if not title:
            continue
        current = chosen.get(title)
        if current is None:
            order.append(title)
            chosen[title] = table
            continue
        if len(table.get("columns") or []) > len(current.get("columns") or []):
            chosen[title] = table
    return [chosen[title] for title in order]


def document_entity_for(kind_name: str, names: Any) -> str:
    """Имя документа OData по названию вида, без табличных частей и файлов."""
    from app.services.odata_local_catalog import compact_text, tokens

    query_tokens = [token for token in tokens(kind_name) if len(token) >= 4]
    if len(query_tokens) < 2:
        return ""
    best = ""
    best_rank: tuple[int, int, str] | None = None
    for name in names:
        entity = str(name or "").strip()
        if not entity.startswith("Document_") or "ПрисоединенныеФайлы" in entity:
            continue
        compact = compact_text(entity)
        if not all(token in compact for token in query_tokens):
            continue
        rank = (entity.count("_"), len(entity), entity)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best = entity
    return best


def _kind_name(obj: ET.Element) -> str:
    for child in list(obj):
        if _tag(child) == "documentType":
            return _child_text(child, "name")
    return ""


def _merge_erp(card: dict[str, Any], view: dict[str, Any]) -> None:
    if not card.get("number") and view.get("number"):
        card["number"] = view["number"]
    if not card.get("date") and view.get("date"):
        card["date"] = view["date"]
    if not card.get("status") and view.get("status"):
        card["status"] = view["status"]
    incoming = [
        field
        for field in view.get("fields") or []
        if field.get("value") and field.get("label") != "Комментарий"
    ]
    comment = next(
        (
            str(field.get("value") or "")
            for field in view.get("fields") or []
            if field.get("label") == "Комментарий" and field.get("value")
        ),
        "",
    )
    if comment:
        card["text"] = comment
    if incoming:
        known = {str(field.get("label") or "").casefold() for field in incoming}
        kept = [
            field
            for field in card.get("fields") or []
            if str(field.get("label") or "").casefold() not in known
        ]
        card["fields"] = [*incoming, *kept]
    if view.get("tables"):
        card["tables"] = list(view["tables"])


def _resolve_table_names(parts: dict[str, Any]) -> None:
    from app.services.onec_tools import _resolve_navigation_names

    for rows in parts.values():
        if not isinstance(rows, list):
            continue
        for start in range(0, min(len(rows), 30), 10):
            _resolve_navigation_names({"rows": rows[start : start + 10]}, {}, budget=8)


def _catalog_names() -> list[str]:
    from app.services.onec_tools import _load_odata_catalog

    try:
        return [str(item.get("name") or "") for item in _load_odata_catalog()]
    except Exception as exc:  # noqa: BLE001
        logger.info("Каталог OData не прочитан: %s", str(exc)[:200])
        return []


def tabular_section_names(entity: str, names: Any) -> list[str]:
    """Все табличные части документа, без вложенных строк и присоединенных файлов."""
    prefix = f"{entity}_"
    sections: list[str] = []
    for name in names:
        child = str(name or "").strip()
        if not child.startswith(prefix) or "ПрисоединенныеФайлы" in child:
            continue
        section = child[len(prefix) :]
        if not section or "_" in section or section in sections:
            continue
        sections.append(section)
    return sections


def _load_sections(entity: str, ref: str, sections: list[str]) -> dict[str, list[dict[str, Any]]]:
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from urllib.parse import quote

    from app.services.onec_tools import _normalize_odata_rows, _odata_get

    def read(section: str) -> tuple[str, list[dict[str, Any]]]:
        path = f"{entity}(guid'{ref}')/{quote(section, safe='')}?$format=json&$top={_TABLE_ROW_LIMIT}"
        raw = _odata_get({"path": path})
        data = raw.get("data") if isinstance(raw, dict) else {}
        rows = [row for row in _normalize_odata_rows(data) if isinstance(row, dict)]
        return section, rows

    parts: dict[str, list[dict[str, Any]]] = {}
    if not sections:
        return parts
    with ThreadPoolExecutor(max_workers=min(6, len(sections))) as pool:
        pending = [pool.submit(read, section) for section in sections]
        for future in as_completed(pending):
            try:
                section, rows = future.result()
            except Exception as exc:  # noqa: BLE001
                logger.info("Табличная часть %s не прочитана: %s", entity, str(exc)[:200])
                continue
            if rows:
                parts[section] = rows
    return parts


def _read_erp(entity: str, ref: str) -> dict[str, Any] | None:
    from app.services.onec_tools import _normalize_odata_row, _odata_get, _resolve_navigation_names

    try:
        raw = _odata_get({"path": f"{entity}(guid'{ref}')?$format=json"})
    except Exception as exc:  # noqa: BLE001
        logger.info("Документ ERP %s не прочитан: %s", entity, str(exc)[:200])
        return None
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        return None
    row = _normalize_odata_row(data)
    if not (row.get("Number") or row.get("Date") or row.get("Ref_Key")):
        return None
    parts = _load_sections(entity, ref, tabular_section_names(entity, _catalog_names()))
    try:
        _resolve_navigation_names(row, {}, budget=20)
    except Exception as exc:  # noqa: BLE001
        logger.info("Названия реквизитов не подставлены: %s", str(exc)[:200])
    if parts:
        try:
            _resolve_table_names(parts)
        except Exception as exc:  # noqa: BLE001
            logger.info("Названия табличной части не подставлены: %s", str(exc)[:200])
    return present_erp_document(row, parts)


def _attach_erp(card: dict[str, Any], node: ET.Element) -> None:
    attempts: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(entity: str, ref: str) -> None:
        key = (entity, ref.casefold())
        if entity and _GUID_RE.match(ref) and key not in seen:
            seen.add(key)
            attempts.append((entity, ref))

    for entity, ref in erp_links(node):
        add(entity, ref)
    kind = _kind_name(node)
    names = _catalog_names() if kind else []
    entity = document_entity_for(kind, names)
    own = _object_id(node)
    if entity and own:
        add(entity, own)
    for entity, ref in attempts[:3]:
        view = _read_erp(entity, ref)
        if view and (view.get("fields") or view.get("tables")):
            _merge_erp(card, view)
            return


def _version_ref(obj: ET.Element) -> tuple[str, str] | None:
    for child in list(obj):
        if _tag(child).lower() not in {"activeversion", "currentversion", "edition"}:
            continue
        ident = ""
        type_name = "DMFileVersion"
        for part in child.iter():
            tag = _tag(part)
            if tag == "id" and _GUID_RE.match(_clean(part.text or "")):
                ident = _clean(part.text)
            elif tag == "type" and _clean(part.text or ""):
                type_name = _clean(part.text)
        if ident and ident.casefold() != _object_id(obj).casefold():
            return ident, type_name
    return None


def binary_of(obj: ET.Element) -> bytes:
    for node in obj.iter():
        if _tag(node).lower() not in _BINARY_TAGS:
            continue
        payload = "".join((node.text or "").split())
        if len(payload) < 8:
            continue
        try:
            content = base64.b64decode(payload, validate=False)
        except (ValueError, binascii.Error):
            continue
        if content:
            if len(content) > _MAX_FILE_BYTES:
                raise DocflowTargetCardError("Файл больше 30 МБ — откройте его в веб-клиенте 1С")
            return content
    raise DocflowTargetCardError("Документооборот не отдал содержимое файла")


def _document_node(root: ET.Element) -> ET.Element | None:
    for node in root.iter():
        if _tag(node) == "objects" and _object_id(node):
            return node
    return None


def _retrieve_xml(object_id: str, type_name: str) -> str:
    return (
        '<dm:request xsi:type="dm:DMRetrieveRequest">'
        f"<dm:objectIds><dm:id>{xml_escape(object_id)}</dm:id>"
        f"<dm:type>{xml_escape(type_name)}</dm:type></dm:objectIds>"
        "</dm:request>"
    )


def _types_to_try(explicit: str) -> list[str]:
    ordered: list[str] = []
    for name in (explicit, *_FALLBACK_TYPES):
        cleaned = _clean(name)
        if cleaned and cleaned not in ordered:
            ordered.append(cleaned)
    return ordered


def _run(args: dict[str, Any], work):
    from app.tools.onec.docflow_inbox_fetch import _is_soap_http_auth_error, _soap_login_attempts

    attempts = _soap_login_attempts(args)
    if not attempts:
        raise DocflowTargetCardError("Нет пароля 1С с экрана входа. Войдите с паролем 1С.")
    key = attempts[0][0].casefold()
    order = list(range(len(attempts)))
    with _auth_guard:
        remembered = _auth_choice.get(key)
    if remembered is not None and remembered < len(attempts):
        order = [remembered] + [index for index in order if index != remembered]
    last = ""
    for index in order:
        username, password = attempts[index]
        try:
            result = work(load_config(username=username, password=password))
        except DocflowTargetCardError:
            raise
        except (RuntimeError, ValueError, OSError) as exc:
            last = str(exc)
            if _is_soap_http_auth_error(last):
                continue
            raise DocflowTargetCardError(last) from exc
        with _auth_guard:
            _auth_choice[key] = index
        return result
    raise DocflowTargetCardError(last or "Документооборот не принял логин и пароль 1С.")


def _listed_files(config, object_id: str, type_name: str) -> list[dict[str, str]]:
    """Если карточка пришла без состава файлов, спрашиваем файлы по владельцу."""
    from app.tools.onec.dok_soap import condition, object_id_value

    request = (
        '<dm:request xsi:type="dm:DMGetObjectListRequest">'
        "<dm:type>DMFile</dm:type>"
        "<dm:query>"
        f"{condition('owner', object_id_value(object_id, type_name))}"
        "<dm:limit>50</dm:limit>"
        "<dm:columnSet>name</dm:columnSet>"
        "<dm:columnSet>extension</dm:columnSet>"
        "<dm:columnSet>size</dm:columnSet>"
        "</dm:query>"
        "</dm:request>"
    )
    try:
        root = execute_dm(config, request, timeout=25)
    except (RuntimeError, ValueError, OSError) as exc:
        logger.info("Файлы документа %s отдельно не прочитаны: %s", object_id, str(exc)[:200])
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for node in root.iter():
        if _tag(node) not in {"objects", "object"}:
            continue
        row = _file_row(node)
        if not row:
            continue
        key = row["id"].casefold()
        if key == object_id.casefold() or key in seen:
            continue
        seen.add(key)
        found.append(row)
    return found


def _retrieve_document(config, object_id: str, types: list[str]) -> tuple[ET.Element, str]:
    from app.tools.onec.docflow_inbox_fetch import _is_soap_http_auth_error

    last = "Документооборот не вернул документ"
    for type_name in types:
        try:
            root = execute_dm(config, _retrieve_xml(object_id, type_name), timeout=_CARD_TIMEOUT)
        except RuntimeError as exc:
            last = str(exc)
            if _is_soap_http_auth_error(last):
                raise
            logger.info("Карточка %s как %s не прочитана: %s", object_id, type_name, last[:200])
            continue
        node = _document_node(root)
        if node is not None:
            return node, type_name
    raise DocflowTargetCardError(last[:300])


def route_steps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Шаги маршрута документа: задачи ДО по времени, включая уже исполненные."""
    steps: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        step_id = _clean(row.get("id"))
        if not step_id:
            continue
        comment = _clean(row.get("comment")) or _clean(row.get("check_comment"))
        steps.append(
            {
                "id": step_id,
                "number": _clean(row.get("number")),
                "step": _clean(row.get("step")),
                "name": _clean(row.get("name")),
                "performer": _clean(row.get("performer")),
                "begin": _clean(row.get("begin")),
                "due": _clean(row.get("due")),
                "end": _clean(row.get("end")),
                "executed": bool(row.get("executed")),
                "mark": _clean(row.get("execution_mark")),
                "comment": comment,
                "state": _clean(row.get("state")),
            }
        )
    steps.sort(key=lambda item: (item["begin"], item["name"], item["id"]))
    return steps


def _process_key(number: str) -> str:
    """Номер процесса ДО: номер задачи без пяти цифр шага."""
    number = str(number or "").strip()
    if len(number) > 5 and number[-5:].isdigit():
        return number[:-5]
    return ""


def keep_task_chain(
    steps: list[dict[str, Any]], *, task_id: str = "", task_number: str = ""
) -> list[dict[str, Any]]:
    """История одной задачи документа, а не всех процессов на этом предмете.

    Номер шага ДО — номер процесса плюс пять цифр. Открытой проверки в списке
    исполненных может не быть: тогда цепочку узнаём по номеру самой задачи.
    """
    wanted = str(task_id or "").strip().casefold()
    own = next((step for step in steps if wanted and str(step.get("id") or "").casefold() == wanted), None)
    key = _process_key(str((own or {}).get("number") or "")) or _process_key(task_number)
    if not key:
        return steps
    same = [step for step in steps if _process_key(str(step.get("number") or "")) == key]
    return same


def fetch_target_route(args: dict[str, Any]) -> dict[str, Any]:
    """Задачи предмета. Если передана текущая задача — только её процесс, не весь документ."""
    object_id = str(args.get("target_id") or args.get("ref_key") or args.get("id") or "").strip()
    if not _GUID_RE.match(object_id):
        raise DocflowTargetCardError("У документа нет ссылки 1С")
    explicit = _clean(args.get("target_type"))
    types = [explicit] if explicit else list(_FALLBACK_TYPES)
    task_id = _clean(args.get("task_id") or args.get("current_id"))
    task_number = _clean(args.get("task_number") or args.get("number"))

    def work(config) -> dict[str, Any]:
        from app.tools.onec.dok_soap import tasks_for_target

        found: list[dict[str, Any]] = []
        used = explicit
        for type_name in types:
            found = tasks_for_target(config, object_id, type_name, timeout=40.0)
            used = type_name
            if found:
                break
        steps = keep_task_chain(route_steps(found), task_id=task_id, task_number=task_number)
        return {
            "summary": f"Маршрут: {len(steps)}",
            "target_id": object_id,
            "target_type": used,
            "steps": steps,
        }

    return _run(args, work)


def fetch_target_card(args: dict[str, Any]) -> dict[str, Any]:
    object_id = str(args.get("target_id") or args.get("ref_key") or args.get("id") or "").strip()
    if not _GUID_RE.match(object_id):
        raise DocflowTargetCardError("У документа нет ссылки 1С")
    types = _types_to_try(str(args.get("target_type") or ""))

    def work(config) -> dict[str, Any]:
        node, type_name = _retrieve_document(config, object_id, types)
        card = parse_document(node)
        if not card["files"]:
            card["files"] = _listed_files(config, object_id, type_name)
        _attach_erp(card, node)
        label = card["kind"] or "Документ"
        number = f" {card['number']}" if card["number"] else ""
        return {
            "summary": f"{label}{number}".strip(),
            "source": "docflow",
            "ref_key": object_id,
            **card,
        }

    return _run(args, work)


def _safe_filename(name: str, extension: str, file_id: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", _clean(name) or file_id)
    ext = extension.lstrip(".").lower()
    if ext and not cleaned.lower().endswith(f".{ext}"):
        cleaned = f"{cleaned}.{ext}"
    return cleaned or file_id


def fetch_target_file(args: dict[str, Any]) -> dict[str, Any]:
    file_id = str(args.get("file_id") or args.get("id") or "").strip()
    if not _GUID_RE.match(file_id):
        raise DocflowTargetCardError("У файла нет ссылки 1С")
    name = str(args.get("name") or "")
    extension = str(args.get("extension") or "")

    def work(config) -> dict[str, Any]:
        from app.tools.onec.docflow_inbox_fetch import _is_soap_http_auth_error

        try:
            root = execute_dm(config, _retrieve_xml(file_id, "DMFile"), timeout=_FILE_TIMEOUT)
        except RuntimeError as exc:
            text = str(exc)
            if _is_soap_http_auth_error(text):
                raise
            raise DocflowTargetCardError(text[:300]) from exc
        node = _document_node(root)
        if node is None:
            raise DocflowTargetCardError("Документооборот не вернул файл")
        row = _file_row(node) or {"name": name, "extension": extension}
        try:
            content = binary_of(node)
        except DocflowTargetCardError:
            version = _version_ref(node)
            if version is None:
                raise
            version_id, version_type = version
            version_root = execute_dm(
                config, _retrieve_xml(version_id, version_type), timeout=_FILE_TIMEOUT
            )
            version_node = _document_node(version_root)
            if version_node is None:
                raise
            content = binary_of(version_node)
        filename = _safe_filename(str(row.get("name") or name), str(row.get("extension") or extension), file_id)
        from app.services.onec_artifacts import _write_cached_bytes

        _write_cached_bytes(file_id, filename, content)
        return {
            "summary": f"Файл {filename}",
            "file_id": file_id,
            "filename": filename,
            "size": len(content),
        }

    return _run(args, work)


def handle_docflow_target_card(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    from app.services.onec_tools import OnecToolError

    action = str(args.get("action") or "card").strip().lower()
    try:
        if action in {"", "card"}:
            return fetch_target_card(args)
        if action == "file":
            return fetch_target_file(args)
        if action == "route":
            return fetch_target_route(args)
        raise DocflowTargetCardError("Нужно действие card, file или route")
    except DocflowTargetCardError as exc:
        raise OnecToolError(str(exc)) from exc


def stub_docflow_target_card(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    _ = args
    from app.services.onec_tools import OnecToolError

    raise OnecToolError("Карточка документа недоступна: нет подключения к 1С:Документооборот")
