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
        "files": files_of(obj, owner),
    }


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


def fetch_target_route(args: dict[str, Any]) -> dict[str, Any]:
    """Все задачи предмета — маршрут любого документа, не только поручения."""
    object_id = str(args.get("target_id") or args.get("ref_key") or args.get("id") or "").strip()
    if not _GUID_RE.match(object_id):
        raise DocflowTargetCardError("У документа нет ссылки 1С")
    explicit = _clean(args.get("target_type"))
    types = [explicit] if explicit else list(_FALLBACK_TYPES)

    def work(config) -> dict[str, Any]:
        from app.tools.onec.dok_soap import tasks_for_target

        found: list[dict[str, Any]] = []
        used = explicit
        for type_name in types:
            found = tasks_for_target(config, object_id, type_name, timeout=40.0)
            used = type_name
            if found:
                break
        steps = route_steps(found)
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
