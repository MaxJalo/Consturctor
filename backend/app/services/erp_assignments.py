"""Porucheniya journal in 1C ERP via OData (Document_TD_Porucheniya)."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import Any

from app.services.moscow_time import MOSCOW, moscow_day, odata_moscow

logger = logging.getLogger(__name__)

ASSIGNMENT_ENTITY = "Document_ТД_Поручения"
ASSIGNMENT_LINES_ENTITY = "Document_ТД_Поручения_Поручения"
ASSIGNMENT_LINES_NAV = "Поручения"
_LINES_FETCH_WORKERS = 12
_USER_LOOKUP_CHUNK = 25
_USER_LOOKUP_WORKERS = 4
ORGANIZATION_ENTITY = "Catalog_Организации"

# Lite journal list: header fields only (tabular part loaded on demand).
ASSIGNMENT_LIST_SELECT = (
    "Ref_Key,Number,Date,Posted,DeletionMark,Статус,ОЧем,Основание,"
    "Руководитель_Key,СекретарьРК_Key,КтоДоложитОЗавершенииМероприятий_Key,Организация_Key,"
    "СрокПолногоУстраненияНарушений,ДатаЕженедельногоОтчетаОВыполненииМероприятий,ДатаИтоговогоДоклада"
)
ASSIGNMENT_FILES_ENTITY = "Catalog_ТД_ПорученияПрисоединенныеФайлы"
PROTOCOL_ENTITY = "Document_ТД_Протокол"
USER_ENTITY = "Catalog_Пользователи"
TASK_ENTITY = "Task_ЗадачаИсполнителя"
NUMBER_PREFIX = "АСТ"

OPEN_STATUSES = {
    "создано",
    "вработе",
    "в работе",
    "приостановлено",
    "выполнено",
    "выполнено (ожидает приемки)",
    "напроверке",
    "на проверке",
}
CLOSED_STATUSES = {
    "принято",
    "исполнено",
    "закрыто",
    "принято и закрыто",
    "отменено",
    "отменен",
}

_GUID_EMPTY = "00000000-0000-0000-0000-000000000000"
_FILE_LIST_SELECT = (
    "Ref_Key,Description,Расширение,Размер,ПутьКФайлу,"
    "ДатаСоздания,ВладелецФайла_Key,Изменил_Key"
)


class AssignmentError(RuntimeError):
    pass


def _odata_get(args: dict[str, Any]) -> dict[str, Any]:
    from app.services.onec_tools import _fetch_odata_list

    return _fetch_odata_list(args)


def _odata_post(args: dict[str, Any]) -> dict[str, Any]:
    from app.services.onec_tools import _odata_post

    return _odata_post(args)


def _odata_patch(args: dict[str, Any]) -> dict[str, Any]:
    from app.services.onec_tools import _odata_patch

    return _odata_patch(args)


def _odata_delete(args: dict[str, Any]) -> dict[str, Any]:
    from app.services.onec_tools import _odata_delete

    return _odata_delete(args)


def _empty_guid(value: Any) -> bool:
    text = str(value or "").strip()
    return not text or text.startswith(_GUID_EMPTY)


def _odata_datetime(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S")


def normalize_assignment_number(number: str) -> str:
    """Journal series is Cyrillic АСТ00. Models often send Latin ACT."""
    text = str(number or "").strip()
    if len(text) < 3:
        return text
    mapped: list[str] = []
    for char in text[:3]:
        if char in "Aa":
            mapped.append("А")
        elif char in "CcСс":
            mapped.append("С")
        elif char in "TtТт":
            mapped.append("Т")
        else:
            mapped.append(char)
    if "".join(mapped) == "АСТ" and text[:3] != "АСТ":
        return "АСТ" + text[3:]
    return text


def _parse_day(raw: str, *, end: bool = False) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y"):
        try:
            parsed = datetime.strptime(text[:19], fmt)
            if end and parsed.hour == 0 and parsed.minute == 0 and len(text) <= 10:
                parsed = parsed.replace(hour=23, minute=59, second=59)
            return parsed
        except ValueError:
            continue
    raise AssignmentError(f"Nepopyatnaya data: {text}")


def _status_open(status: str) -> bool:
    key = "".join(str(status or "").casefold().split())
    if not key:
        return True
    if key in {"".join(item.split()) for item in CLOSED_STATUSES}:
        return False
    if key in {"".join(item.split()) for item in OPEN_STATUSES}:
        return True
    return key not in {"".join(item.split()) for item in CLOSED_STATUSES}


def _overdue(due_raw: Any, *, open_item: bool) -> bool:
    if not open_item or not due_raw:
        return False
    text = str(due_raw)
    if text.startswith("0001-01-01"):
        return False
    try:
        due = datetime.fromisoformat(text[:19])
    except ValueError:
        return False
    return due.date() < datetime.now().date()


def _name_of(row: dict[str, Any], key: str) -> str:
    for item in (f"{key}_Name", key):
        value = row.get(item)
        text = str(value or "").strip()
        if text and not _empty_guid(text) and "@" not in item:
            return text
    return ""


def pick_user_row(rows: list[dict[str, Any]], query: str) -> dict[str, Any] | None:
    needle = " ".join(str(query or "").split()).casefold()
    if not needle or not rows:
        return None
    scored: list[tuple[int, dict[str, Any]]] = []
    for row in rows:
        name = str(row.get("Description") or row.get("Subject") or "").strip()
        low = name.casefold()
        if low == needle:
            scored.append((0, row))
        elif low.startswith(needle) or needle.startswith(low):
            scored.append((1, row))
        elif needle in low:
            scored.append((2 + len(low), row))
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], len(str(item[1].get("Description") or ""))))
    return scored[0][1]


def resolve_user(query: str) -> dict[str, str]:
    text = " ".join(str(query or "").split())
    if not text:
        raise AssignmentError("Nuzhno FIO zakazchika ili ispolnitelya")
    if len(text) == 36 and text.count("-") == 4:
        return {"ref_key": text, "fio": text}
    result = _odata_get(
        {
            "entity": USER_ENTITY,
            "top": 20,
            "filter": f"substringof('{text.replace(chr(39), chr(39)+chr(39))}', Description)",
        }
    )
    rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
    chosen = pick_user_row(rows, text)
    if chosen is None:
        raise AssignmentError(f"Polzovatel 1C ne nayden: {text}")
    return {
        "ref_key": str(chosen.get("Ref_Key") or ""),
        "fio": str(chosen.get("Description") or chosen.get("Subject") or text),
    }


def build_assignment_filter(
    *,
    customer_key: str = "",
    number: str = "",
    query: str = "",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    only_open: bool = False,
    changed_since: datetime | None = None,
    number_prefix: str = NUMBER_PREFIX,
) -> str:
    parts: list[str] = ["DeletionMark eq false"]
    if number_prefix:
        safe = number_prefix.replace("'", "''")
        parts.append(f"startswith(Number,'{safe}')")
    if number:
        parts.append(f"Number eq '{number.replace(chr(39), chr(39)+chr(39))}'")
    if customer_key:
        parts.append(f"Руководитель_Key eq guid'{customer_key}'")
    if query:
        safe = query.replace("'", "''")
        parts.append(f"substringof('{safe}', ОЧем)")
    if date_from is not None:
        parts.append(f"Date ge datetime'{_odata_datetime(date_from)}'")
    if date_to is not None:
        parts.append(f"Date le datetime'{_odata_datetime(date_to)}'")
    if only_open and changed_since is None:
        opened = " or ".join(f"Статус eq '{item}'" for item in ("Создано", "ВРаботе"))
        parts.append(f"({opened})")
    elif changed_since is not None:
        opened = " or ".join(f"Статус eq '{item}'" for item in ("Создано", "ВРаботе"))
        parts.append(
            f"(({opened}) or Date ge datetime'{_odata_datetime(changed_since)}')"
        )
    return " and ".join(parts)


def _normalize_line(row: dict[str, Any]) -> dict[str, Any]:
    due = row.get("СрокИсполнения")
    executor = _name_of(row, "ОтветственноеЛицо")
    open_item = True
    return {
        "line": int(str(row.get("LineNumber") or "0") or 0),
        "text": str(row.get("Мероприятие") or "").strip(),
        "due": str(due or ""),
        "report": str(
            row.get("Комментарий") or row.get("Результат") or row.get("Отчет") or ""
        ).strip(),
        "executor": executor,
        "executor_key": str(row.get("ОтветственноеЛицо_Key") or ""),
        "priority": str(row.get("Приоритет") or "").strip(),
        "overdue": _overdue(due, open_item=open_item),
    }


def _normalize_file(row: dict[str, Any]) -> dict[str, Any]:
    from app.services.task_file_mark import split_task_mark

    name, task_id = split_task_mark(str(row.get("Description") or row.get("Subject") or "").strip())
    file = {
        "name": name,
        "extension": str(row.get("Расширение") or "").strip(),
        "size": row.get("Размер") or 0,
        "path": str(row.get("ПутьКФайлу") or "").strip(),
        "created": str(row.get("ДатаСоздания") or ""),
        "ref_key": str(row.get("Ref_Key") or ""),
        "owner_key": str(row.get("ВладелецФайла_Key") or ""),
        "uploaded_by_key": str(row.get("Изменил_Key") or ""),
        "uploaded_by": "",
    }
    if task_id:
        file["task_id"] = task_id
    return file


def _name_uploaders(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Автор_Key у файлов поручений пуст: загрузившего хранит Изменил."""
    keys = [
        file["uploaded_by_key"]
        for file in files
        if _looks_like_guid(file["uploaded_by_key"]) and not _empty_guid(file["uploaded_by_key"])
    ]
    if not keys:
        return files
    try:
        names = _user_names_by_keys(list(dict.fromkeys(keys)))
    except Exception:  # noqa: BLE001
        return files
    for file in files:
        file["uploaded_by"] = names.get(file["uploaded_by_key"], "")
    return files


def _normalize_assignment(row: dict[str, Any], *, files: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    status = str(row.get("Статус") or "").strip()
    due = row.get("СрокПолногоУстраненияНарушений")
    lines_raw = row.get("Поручения")
    if not isinstance(lines_raw, list):
        parts = row.get("tabular_parts")
        if isinstance(parts, dict):
            lines_raw = parts.get(ASSIGNMENT_LINES_ENTITY)
    lines = [_normalize_line(item) for item in lines_raw or [] if isinstance(item, dict)]
    opened = _status_open(status)
    return {
        "number": str(row.get("Number") or ""),
        "ref_key": str(row.get("Ref_Key") or ""),
        "date": str(row.get("Date") or ""),
        "posted": bool(row.get("Posted")),
        "status": status,
        "open": opened,
        "topic": str(row.get("ОЧем") or row.get("Subject") or "").strip(),
        "basis": str(row.get("Основание") or "").strip(),
        "customer": _name_of(row, "Руководитель"),
        "customer_key": str(row.get("Руководитель_Key") or ""),
        "secretary": _name_of(row, "СекретарьРК"),
        "reporter": _name_of(row, "КтоДоложитОЗавершенииМероприятий"),
        "organization": _name_of(row, "Организация"),
        "due": str(due or ""),
        "weekly_report_date": str(row.get("ДатаЕженедельногоОтчетаОВыполненииМероприятий") or ""),
        "final_report_date": str(row.get("ДатаИтоговогоДоклада") or ""),
        "overdue": _overdue(due, open_item=opened),
        "lines": lines,
        "files": files or [],
    }


def _looks_like_guid(value: str) -> bool:
    text = str(value or "").strip()
    return len(text) == 36 and text.count("-") == 4


def _flag_on(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().casefold()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _fetch_lines_for_document(ref_key: str) -> tuple[str, list[dict[str, Any]]]:
    """Tabular rows: navigation from document, not Ref_Key on the lines register."""
    path = f"{ASSIGNMENT_ENTITY}(guid'{ref_key}')/{ASSIGNMENT_LINES_NAV}"
    try:
        result = _odata_get({"path": path, "entity": ASSIGNMENT_ENTITY, "top": 500})
    except Exception:  # noqa: BLE001
        return ref_key, []
    rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
    return ref_key, rows


def _fetch_lines_map(ref_keys: list[str]) -> dict[str, list[dict[str, Any]]]:
    keys = [key for key in dict.fromkeys(ref_keys) if _looks_like_guid(key)]
    if not keys:
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    workers = min(_LINES_FETCH_WORKERS, len(keys))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_fetch_lines_for_document, key) for key in keys]
        for future in as_completed(futures):
            doc_key, rows = future.result()
            if rows:
                out[doc_key] = rows
    return out


def _odata_list_assignments(
    *, top: int, filt: str, include_lines: bool, skip: int = 0
) -> dict[str, Any]:
    """Journal list. Without lines: $select only (fast). With lines: $expand or navigation fallback."""
    base: dict[str, Any] = {
        "entity": ASSIGNMENT_ENTITY,
        "top": top,
        "filter": filt,
        "skip": max(0, skip),
    }
    if not include_lines:
        return _odata_get({**base, "select": ASSIGNMENT_LIST_SELECT})
    try:
        return _odata_get({**base, "expand": ASSIGNMENT_LINES_NAV})
    except Exception:  # noqa: BLE001
        return _odata_get(base)


def _attach_missing_lines(rows: list[dict[str, Any]]) -> None:
    missing = []
    for row in rows:
        lines = row.get("Поручения")
        if isinstance(lines, list) and lines:
            continue
        parts = row.get("tabular_parts")
        if isinstance(parts, dict) and parts.get(ASSIGNMENT_LINES_ENTITY):
            row["Поручения"] = parts.get(ASSIGNMENT_LINES_ENTITY)
            continue
        key = str(row.get("Ref_Key") or "")
        if _looks_like_guid(key):
            missing.append(key)
    if not missing:
        return
    found = _fetch_lines_map(missing)
    for row in rows:
        key = str(row.get("Ref_Key") or "")
        if key in found:
            row["Поручения"] = found[key]


def _user_names_erp_sql(keys: list[str]) -> dict[str, str]:
    unique = [key for key in dict.fromkeys(keys) if _looks_like_guid(key)]
    if not unique:
        return {}
    try:
        from app.clients.erp_sql import ErpSqlError, _connect
        from app.services.onec_access import odata_guid_to_sql_hex, sql_hex_to_odata_guid
        from app.services.onec_tools import _erp_sql_ready
    except ImportError:
        return {}
    if not _erp_sql_ready():
        return {}
    names: dict[str, str] = {}
    try:
        conn = _connect()
        try:
            cursor = conn.cursor()
            for index in range(0, len(unique), 80):
                chunk = unique[index : index + 80]
                in_list = ",".join(f"0x{odata_guid_to_sql_hex(key)}" for key in chunk)
                cursor.execute(
                    f"""
                    SELECT CONVERT(varchar(64), _IDRRef, 2) AS hid,
                           CAST(_Description AS nvarchar(512)) AS descr
                    FROM dbo._Reference366 WITH (NOLOCK)
                    WHERE _IDRRef IN ({in_list})
                    """
                )
                for hid, descr in cursor.fetchall():
                    guid = sql_hex_to_odata_guid(str(hid or ""))
                    label = str(descr or "").strip()
                    if guid and label:
                        names[guid] = label
        finally:
            from app.clients.erp_sql import _release_connection

            _release_connection(conn)
    except ErpSqlError:
        return {}
    return names


def _catalog_names_by_keys_odata(entity: str, keys: list[str]) -> dict[str, str]:
    unique = [key for key in dict.fromkeys(keys) if _looks_like_guid(key)]
    if not unique:
        return {}

    def _fetch_chunk(chunk: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        filt = " or ".join(f"Ref_Key eq guid'{key}'" for key in chunk)
        try:
            result = _odata_get({"entity": entity, "top": len(chunk), "filter": filt})
        except Exception:  # noqa: BLE001
            return out
        for row in result.get("value") or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("Ref_Key") or "")
            name = str(row.get("Description") or row.get("Subject") or "").strip()
            if key and name:
                out[key] = name
        return out

    chunks = [
        unique[index : index + _USER_LOOKUP_CHUNK]
        for index in range(0, len(unique), _USER_LOOKUP_CHUNK)
    ]
    names: dict[str, str] = {}
    workers = min(_USER_LOOKUP_WORKERS, len(chunks))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for chunk_names in pool.map(_fetch_chunk, chunks):
            names.update(chunk_names)
    return names


def _catalog_names_by_keys(entity: str, keys: list[str]) -> dict[str, str]:
    if entity == USER_ENTITY:
        sql_names = _user_names_erp_sql(keys)
        missing = [
            key
            for key in dict.fromkeys(keys)
            if _looks_like_guid(key) and key not in sql_names
        ]
        if not missing:
            return sql_names
        sql_names.update(_catalog_names_by_keys_odata(entity, missing))
        return sql_names
    return _catalog_names_by_keys_odata(entity, keys)


def _user_names_by_keys(keys: list[str]) -> dict[str, str]:
    return _catalog_names_by_keys(USER_ENTITY, keys)


def _enrich_assignment_names(
    items: list[dict[str, Any]],
    *,
    customer: str = "",
    customer_key: str = "",
    raw_rows: list[dict[str, Any]] | None = None,
    enrich_line_executors: bool = True,
    enrich_organizations: bool = True,
) -> None:
    user_keys: list[str] = []
    org_keys: list[str] = []
    header_fields = (
        ("Руководитель_Key", "customer"),
        ("СекретарьРК_Key", "secretary"),
        ("КтоДоложитОЗавершенииМероприятий_Key", "reporter"),
    )
    rows = raw_rows or []
    for index, item in enumerate(items):
        if customer and not item.get("customer"):
            item["customer"] = customer
        if customer_key and not item.get("customer_key"):
            item["customer_key"] = customer_key
        row = rows[index] if index < len(rows) else {}
        for key_field, attr in header_fields:
            if item.get(attr) and str(item.get(attr)).strip() not in {"", "—"}:
                continue
            guid = str(row.get(key_field) or item.get(f"{attr}_key") or "")
            if _looks_like_guid(guid):
                user_keys.append(guid)
        if enrich_organizations and (
            not item.get("organization") or str(item.get("organization")).strip() in {"", "—"}
        ):
            org_guid = str(row.get("Организация_Key") or "")
            if _looks_like_guid(org_guid):
                org_keys.append(org_guid)
        if enrich_line_executors:
            for line in item.get("lines") or []:
                if isinstance(line, dict) and not line.get("executor"):
                    user_keys.append(str(line.get("executor_key") or ""))
    names = _user_names_by_keys(user_keys) if user_keys else {}
    org_names = _catalog_names_by_keys(ORGANIZATION_ENTITY, org_keys) if org_keys else {}
    for index, item in enumerate(items):
        row = rows[index] if index < len(rows) else {}
        for key_field, attr in header_fields:
            if item.get(attr) and str(item.get(attr)).strip() not in {"", "—"}:
                continue
            guid = str(row.get(key_field) or "")
            if guid in names:
                item[attr] = names[guid]
        if org_names and (
            not item.get("organization") or str(item.get("organization")).strip() in {"", "—"}
        ):
            org_guid = str(row.get("Организация_Key") or "")
            if org_guid in org_names:
                item["organization"] = org_names[org_guid]
        if not enrich_line_executors:
            continue
        for line in item.get("lines") or []:
            if not isinstance(line, dict) or line.get("executor"):
                continue
            line["executor"] = names.get(str(line.get("executor_key") or ""), "")


def _fetch_files(ref_key: str) -> list[dict[str, Any]]:
    if _empty_guid(ref_key):
        return []
    result = _odata_get(
        {
            "entity": ASSIGNMENT_FILES_ENTITY,
            "path": f"{ASSIGNMENT_FILES_ENTITY}?$select={_FILE_LIST_SELECT}",
            "top": 50,
            "filter": f"ВладелецФайла_Key eq guid'{ref_key}' and DeletionMark eq false",
        }
    )
    return _name_uploaders([_normalize_file(row) for row in (result.get("value") or []) if isinstance(row, dict)])


def _batch_assignment_lines(args: dict[str, Any]) -> dict[str, Any]:
    raw_keys = args.get("ref_keys") or args.get("ref_key") or []
    if isinstance(raw_keys, str):
        raw_keys = [raw_keys]
    ref_keys = [
        str(key).strip()
        for key in raw_keys
        if isinstance(key, (str, int)) and _looks_like_guid(str(key).strip())
    ][:50]
    if not ref_keys:
        raise AssignmentError("Nuzhen ref_keys (do 50 GUID)")
    found = _fetch_lines_map(ref_keys)
    lines_by_ref: dict[str, list[dict[str, Any]]] = {}
    for doc_key, raw_lines in found.items():
        lines_by_ref[doc_key] = [_normalize_line(row) for row in raw_lines if isinstance(row, dict)]
    wrappers = [{"lines": lines_by_ref[key]} for key in lines_by_ref]
    _enrich_assignment_names(wrappers, enrich_line_executors=True)
    for key, wrapper in zip(lines_by_ref, wrappers, strict=False):
        lines_by_ref[key] = wrapper.get("lines") or lines_by_ref[key]
    return {
        "summary": f"Stroki TCh: {len(lines_by_ref)} porucheniy",
        "count": len(lines_by_ref),
        "lines_by_ref": lines_by_ref,
        "source": "odata",
    }


def _fetch_files_map(ref_keys: list[str]) -> dict[str, list[dict[str, Any]]]:
    """One OData call per 15 owners — list+include_files must not N+1 to 1C."""
    keys = [key for key in dict.fromkeys(ref_keys) if _looks_like_guid(key)]
    out: dict[str, list[dict[str, Any]]] = {}
    for index in range(0, len(keys), 15):
        chunk = keys[index : index + 15]
        owners = " or ".join(f"ВладелецФайла_Key eq guid'{key}'" for key in chunk)
        # Files marked for deletion are purged from 1C storage; download answers HTTP 500.
        filt = f"({owners}) and DeletionMark eq false"
        try:
            result = _odata_get(
                {
                    "entity": ASSIGNMENT_FILES_ENTITY,
                    "path": f"{ASSIGNMENT_FILES_ENTITY}?$select={_FILE_LIST_SELECT}",
                    "top": 200,
                    "filter": filt,
                }
            )
        except Exception:  # noqa: BLE001
            for key in chunk:
                out.setdefault(key, []).extend(_fetch_files(key))
            continue
        for row in result.get("value") or []:
            if not isinstance(row, dict):
                continue
            owner = str(row.get("ВладелецФайла_Key") or "")
            if owner:
                out.setdefault(owner, []).append(_normalize_file(row))
    _name_uploaders([file for files in out.values() for file in files])
    return out


def _arg_flag(value: Any, default: bool | None = None) -> bool | None:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().casefold()
    if text in {"1", "true", "yes", "да", "истина"}:
        return True
    if text in {"0", "false", "no", "нет", "ложь", ""}:
        return False
    return default


_ASSIGNMENT_PAGE = 100


def _odata_assignment_pages(
    filt: str,
    *,
    top: int,
    full_journal: bool,
) -> tuple[list[dict[str, Any]], bool]:
    if not full_journal:
        result = _odata_get({"entity": ASSIGNMENT_ENTITY, "top": top, "filter": filt})
        rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
        return rows, False
    rows: list[dict[str, Any]] = []
    skip = 0
    while len(rows) < top:
        take = min(_ASSIGNMENT_PAGE, top - len(rows))
        result = _odata_get(
            {"entity": ASSIGNMENT_ENTITY, "top": take, "skip": skip, "filter": filt}
        )
        batch = [row for row in (result.get("value") or []) if isinstance(row, dict)]
        rows.extend(batch)
        if len(batch) < take:
            return rows, False
        skip += len(batch)
    return rows, True


def assignment_due_day(raw: str) -> str:
    """День срока для action=list: YYYY-MM-DD, «сегодня» или «завтра» по Москве."""
    text = (raw or "").strip()
    folded = text.casefold().replace("ё", "е")
    if folded in {"сегодня", "today"}:
        return moscow_day()
    if folded in {"завтра", "tomorrow"}:
        return (datetime.now(MOSCOW).date() + timedelta(days=1)).isoformat()
    parsed = _parse_day(text)
    if parsed is None:
        raise AssignmentError("due: YYYY-MM-DD, сегодня или завтра")
    return parsed.date().isoformat()


def _due_prefix(value: Any) -> str:
    text = str(value or "").strip()
    if text.startswith("0001"):
        return ""
    return text[:10] if len(text) >= 10 and text[4] == "-" else ""


def keep_assignments_due(items: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    """Оставить поручения, у которых строка (или шапка без строк) со сроком day."""
    kept: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        lines = [line for line in (item.get("lines") or []) if isinstance(line, dict)]
        matched = [line for line in lines if _due_prefix(line.get("due")) == day]
        if lines:
            if not matched:
                continue
            chosen = matched
        elif _due_prefix(item.get("due")) == day:
            chosen = []
        else:
            continue
        copy = dict(item)
        copy["lines"] = [
            {**line, "report": str(line.get("report") or "").strip()} for line in chosen
        ]
        copy["due"] = day
        kept.append(copy)
    return kept


def _list_assignments(args: dict[str, Any]) -> dict[str, Any]:
    import time

    profile = _flag_on(args.get("profile"), default=False)
    marks: dict[str, float] = {}
    t0 = time.perf_counter()

    customer = str(args.get("customer") or args.get("zakazchik") or args.get("fio") or "").strip()
    customer_key = str(args.get("customer_key") or args.get("Руководитель_Key") or "").strip()
    resolved = {}
    if customer and not customer_key:
        resolved = resolve_user(customer)
        customer_key = resolved["ref_key"]
        customer = resolved["fio"]
    number = normalize_assignment_number(str(args.get("number") or "").strip())
    query = str(args.get("query") or args.get("topic") or "").strip()
    date_from = _parse_day(str(args.get("date_from") or ""))
    date_to = _parse_day(str(args.get("date_to") or ""), end=True)
    only_open_flag = _arg_flag(args.get("only_open"))
    include_day = _arg_flag(args.get("include_last_day"))
    include_all = _arg_flag(args.get("include_all")) is True
    full_journal = include_all or only_open_flag is False
    changed_since = None
    open_only = False
    if full_journal:
        open_only = False
        changed_since = None
    elif date_from is None and date_to is None:
        if only_open_flag is True and include_day is False:
            open_only = True
        elif only_open_flag is True and include_day is not True:
            open_only = True
        else:
            changed_since = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    elif only_open_flag is True:
        open_only = True
    if full_journal:
        top = 2000
    else:
        top = max(1, min(int(args.get("limit") or args.get("top") or 40), 100))
    skip = max(0, int(args.get("skip") or 0))
    include_files = bool(args.get("include_files"))
    include_lines = _flag_on(args.get("include_lines"), default=True)
    filt = build_assignment_filter(
        customer_key=customer_key,
        number=number,
        query=query,
        date_from=date_from,
        date_to=date_to,
        only_open=open_only,
        changed_since=changed_since,
    )
    if full_journal:
        raw_rows, truncated = _odata_assignment_pages(filt, top=top, full_journal=True)
        result = {"source": "odata"}
    else:
        result = _odata_list_assignments(
            top=top, filt=filt, include_lines=include_lines, skip=skip
        )
        raw_rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
        truncated = False
    if profile:
        marks["odata_list_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if include_lines:
        t_lines = time.perf_counter()
        _attach_missing_lines(raw_rows)
        if profile:
            marks["lines_ms"] = round((time.perf_counter() - t_lines) * 1000, 1)
    file_map = (
        _fetch_files_map([str(row.get("Ref_Key") or "") for row in raw_rows])
        if include_files
        else {}
    )
    items = []
    for row in raw_rows:
        files = file_map.get(str(row.get("Ref_Key") or ""), []) if include_files else []
        items.append(_normalize_assignment(row, files=files))
    t_names = time.perf_counter()
    # Полный журнал 1С отдаёт строки ТЧ и без include_lines — без имён они уйдут с пустым исполнителем.
    has_lines = include_lines or any(item.get("lines") for item in items)
    _enrich_assignment_names(
        items,
        customer=customer,
        customer_key=customer_key,
        raw_rows=raw_rows,
        enrich_line_executors=has_lines,
        enrich_organizations=include_lines,
    )
    if profile:
        marks["names_ms"] = round((time.perf_counter() - t_names) * 1000, 1)
    tasks_note = ""
    if _flag_on(args.get("include_tasks")) and items:
        from app.services.assignment_docflow_tasks import attach_docflow_tasks

        tasks_note = attach_docflow_tasks(items, args)
    if profile:
        marks["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    summary = f"Porucheniya 1C: {len(items)}"
    if customer:
        summary += f" (zakazchik {customer})"
    payload: dict[str, Any] = {
        "summary": summary,
        "entity": ASSIGNMENT_ENTITY,
        "number_series": "АСТ00",
        "customer": customer,
        "customer_key": customer_key,
        "filter": filt,
        "count": len(items),
        "assignments": items,
        "include_lines": include_lines,
        "truncated": truncated,
        "source": result.get("source") or "odata",
    }
    if profile:
        payload["timing_ms"] = marks
    due_raw = str(args.get("due") or "").strip()
    if due_raw:
        day = assignment_due_day(due_raw)
        items = keep_assignments_due(items, day)
        payload["assignments"] = items
        payload["count"] = len(items)
        payload["due"] = day
        payload["summary"] = f"Porucheniya so srokom {day}: {len(items)}"
        if customer:
            payload["summary"] += f" (zakazchik {customer})"
    if tasks_note:
        payload["docflow_note"] = tasks_note
    if not items:
        if due_raw:
            payload["hint"] = (
                f"Поручений со сроком {payload.get('due') or due_raw} нет. "
                "Другой запрос в 1С не нужен."
            )
        else:
            payload["hint"] = (
                "Zhurnal AST00 pust. Esli filtrovali po zakazchiku — povtori action=list "
                "bez customer. Potom excel.create_workbook s tekstom «porucheniy net». "
                "Ne ischi zadachi ispolnitelya, protokoly i ne delai OCR."
            )
    return payload


def _get_assignment(args: dict[str, Any]) -> dict[str, Any]:
    number = normalize_assignment_number(str(args.get("number") or "").strip())
    ref_key = str(args.get("ref_key") or args.get("Ref_Key") or "").strip()
    if not number and not ref_key:
        raise AssignmentError("Nuzhen number (АСТ00-...) ili ref_key")
    try:
        from app.db.session import SessionLocal
        from app.services.assignment_reviews import get_review

        db = SessionLocal()
        try:
            stored = get_review(db, ref_key=ref_key, number=number)
        finally:
            db.close()
        if stored and not stored.get("open"):
            return {
                "summary": f"Kartochka {stored['number']}: снимок проверки {stored.get('checked_at') or ''}",
                "entity": ASSIGNMENT_ENTITY,
                "assignment": stored,
                "count": 1,
                "source": "review",
                "docflow_tasks": stored.get("tasks") or [],
            }
    except Exception:  # noqa: BLE001
        pass
    call: dict[str, Any] = {"entity": ASSIGNMENT_ENTITY, "top": 5}
    if ref_key:
        call["ref_key"] = ref_key
    else:
        call["number"] = number
    result = _odata_get(call)
    rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
    if not rows:
        raise AssignmentError(f"Poruchenie ne naydeno: {number or ref_key}")
    row = rows[0]
    _attach_missing_lines([row])
    files = _fetch_files(str(row.get("Ref_Key") or ""))
    item = _normalize_assignment(row, files=files)
    _enrich_assignment_names([item])
    tasks_note = ""
    if _flag_on(args.get("include_tasks")):
        from app.services.assignment_docflow_tasks import attach_docflow_tasks

        tasks_note = attach_docflow_tasks([item], args)
    payload: dict[str, Any] = {
        "summary": f"Kartochka {item['number']}: {item['status']}, strok {len(item['lines'])}, faylov {len(files)}",
        "entity": ASSIGNMENT_ENTITY,
        "assignment": item,
        "count": 1,
        "source": result.get("source") or "odata",
    }
    if tasks_note:
        payload["docflow_note"] = tasks_note
    return payload


def _list_files(args: dict[str, Any]) -> dict[str, Any]:
    ref_key = str(args.get("ref_key") or args.get("Ref_Key") or "").strip()
    number = str(args.get("number") or "").strip()
    if not ref_key and number:
        card = _get_assignment({"number": number})
        item = card.get("assignment") or {}
        return {
            "summary": f"Fayly {item.get('number')}: {len(item.get('files') or [])}",
            "number": item.get("number"),
            "ref_key": item.get("ref_key"),
            "count": len(item.get("files") or []),
            "files": item.get("files") or [],
            "source": "odata",
        }
    files = _fetch_files(ref_key)
    return {
        "summary": f"Fayly porucheniya: {len(files)}",
        "ref_key": ref_key,
        "count": len(files),
        "files": files,
        "source": "odata",
    }


def _download_assignment_files(args: dict[str, Any]) -> dict[str, Any]:
    from app.services.onec_artifacts import handle_download_artifact

    file_id = str(args.get("file_id") or args.get("file_ref_key") or "").strip()
    if file_id:
        return handle_download_artifact(
            {"file_id": file_id, "entity": str(args.get("entity") or ASSIGNMENT_FILES_ENTITY)}
        )
    listed = _list_files(args)
    items = [row for row in (listed.get("files") or []) if isinstance(row, dict)]
    if not items:
        return {
            "summary": "Net faylov dlya skachivaniya",
            "count": 0,
            "files": [],
            "source": listed.get("source") or "odata",
        }
    downloaded: list[dict[str, Any]] = []
    for item in items:
        fid = str(item.get("ref_key") or "").strip()
        if not fid:
            continue
        downloaded.append(
            handle_download_artifact(
                {"file_id": fid, "entity": ASSIGNMENT_FILES_ENTITY}
            )
        )
    return {
        "summary": f"Skachano faylov: {len(downloaded)}",
        "number": listed.get("number"),
        "ref_key": listed.get("ref_key"),
        "count": len(downloaded),
        "files": downloaded,
        "source": "odata",
    }


def _list_tasks(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    performer = str(args.get("performer") or args.get("fio") or "").strip()
    only_open = args.get("only_open")
    if only_open is None:
        only_open = True
    top = max(1, min(int(args.get("limit") or 20), 100))
    parts: list[str] = []
    if query:
        safe = query.replace("'", "''")
        parts.append(f"(substringof('{safe}', Description) or substringof('{safe}', ПредметСтрокой))")
    if only_open:
        parts.append("Executed eq false")
    if performer:
        user = resolve_user(performer)
        parts.append(f"Исполнитель eq guid'{user['ref_key']}'")
        performer = user["fio"]
    filt = " and ".join(parts)
    try:
        call: dict[str, Any] = {"entity": TASK_ENTITY, "top": top}
        if filt:
            call["filter"] = filt
        result = _odata_get(call)
        rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
        source = result.get("source") or "odata"
    except Exception as exc:  # noqa: BLE001
        return {
            "summary": f"Zadachi 1C po filtru ne prochitalis: {exc}",
            "query": query,
            "count": 0,
            "tasks": [],
            "hint": (
                "Eto ne zhurnal porucheniy. Vozvratis k action=list "
                "(Document_TD_Porucheniya, seriya AST00 kirillicey). "
                "Ne ischi zadachu 'Proverit poruchenie', ne delai OCR."
            ),
            "source": "error",
        }
    tasks = []
    for row in rows:
        tasks.append(
            {
                "number": str(row.get("Number") or ""),
                "title": str(row.get("Description") or row.get("Subject") or "").strip(),
                "subject": str(row.get("ПредметСтрокой") or "").strip(),
                "done": bool(row.get("Executed")),
                "due": str(row.get("СрокИсполнения") or ""),
                "author": _name_of(row, "Автор") or str(row.get("Автор") or ""),
                "performer": _name_of(row, "Исполнитель") or str(row.get("Исполнитель") or ""),
                "comment": str(row.get("РезультатВыполнения") or "").strip(),
                "ref_key": str(row.get("Ref_Key") or ""),
            }
        )
    return {
        "summary": f"Zadachi 1C: {len(tasks)}" + (f" ({performer})" if performer else ""),
        "query": query,
        "filter": filt,
        "count": len(tasks),
        "tasks": tasks,
        "hint": (
            "Esli nuzhen zhurnal porucheniy AST00 - action=list. "
            "Zadachi 'Proverit poruchenie' v 1C net, agent sam chitaet zhurnal."
        ),
        "source": source,
    }


def _list_protocols(args: dict[str, Any]) -> dict[str, Any]:
    psd_mark = _arg_flag(args.get("psd_mark") if "psd_mark" in args else args.get("psd_only")) is True
    raw_from = str(args.get("date_from") or "").strip()
    date_from = _parse_day(raw_from)
    if date_from is None and not psd_mark:
        date_from = datetime.now() - timedelta(days=14)
    date_to = _parse_day(str(args.get("date_to") or ""), end=True)
    number = str(args.get("number") or "").strip()
    filt_parts = ["DeletionMark eq false"]
    if date_from is not None:
        filt_parts.append(f"Date ge datetime'{_odata_datetime(date_from)}'")
    if date_to is not None:
        filt_parts.append(f"Date le datetime'{_odata_datetime(date_to)}'")
    if number:
        filt_parts.append(f"Number eq '{number.replace(chr(39), chr(39)+chr(39))}'")
    elif psd_mark:
        filt_parts.append("startswith(Number,'ПСД')")
    filt = " and ".join(filt_parts)
    truncated = False
    raw_rows: list[dict[str, Any]] = []
    if psd_mark and not number:
        skip = 0
        cap = 2000
        while len(raw_rows) < cap:
            take = min(100, cap - len(raw_rows))
            result = _odata_get(
                {"entity": PROTOCOL_ENTITY, "top": take, "skip": skip, "filter": filt}
            )
            batch = [row for row in (result.get("value") or []) if isinstance(row, dict)]
            raw_rows.extend(batch)
            if len(batch) < take:
                break
            skip += len(batch)
        else:
            truncated = True
    else:
        top = max(1, min(int(args.get("limit") or 10), 100))
        result = _odata_get({"entity": PROTOCOL_ENTITY, "top": top, "filter": filt})
        raw_rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
    items = []
    for row in raw_rows:
        decisions = row.get("Решения")
        if not isinstance(decisions, list):
            parts_map = row.get("tabular_parts")
            if isinstance(parts_map, dict):
                decisions = parts_map.get("Document_ТД_Протокол_Решения")
        items.append(
            {
                "number": str(row.get("Number") or ""),
                "ref_key": str(row.get("Ref_Key") or ""),
                "date": str(row.get("Date") or ""),
                "status": str(row.get("Статус") or ""),
                "people": str(row.get("КраткийСоставДокумента") or "").strip(),
                "comment": str(row.get("Комментарий") or "").strip(),
                "decisions": decisions or [],
            }
        )
    return {
        "summary": f"Protokoly 1C: {len(items)}",
        "entity": PROTOCOL_ENTITY,
        "count": len(items),
        "protocols": items,
        "psd_mark": psd_mark,
        "truncated": truncated,
        "source": result.get("source") or "odata",
    }


def _list_reviewed(args: dict[str, Any]) -> dict[str, Any]:
    from app.db.session import SessionLocal
    from app.services.assignment_reviews import list_reviewed_keys

    _ = args
    db = SessionLocal()
    try:
        return list_reviewed_keys(db)
    finally:
        db.close()


def handle_assignments(
    args: dict[str, Any],
    *,
    actor_fio: str = "",
    actor_user_id: str = "",
    **_: Any,
) -> dict[str, Any]:
    _ = actor_user_id
    action = str(args.get("action") or "list").strip().casefold()
    payload = dict(args)
    if action == "list" and not payload.get("customer") and actor_fio:
        # Customer is the leader, not the session user. Do not substitute.
        pass
    handlers = {
        "list": _list_assignments,
        "get": _get_assignment,
        "lines_batch": _batch_assignment_lines,
        "files": _list_files,
        "download": _download_assignment_files,
        "tasks": _list_tasks,
        "reviewed": _list_reviewed,
        "protocols": _list_protocols,
        "protocol": _list_protocols,
    }
    handler = handlers.get(action)
    if handler is None:
        raise AssignmentError(
            "action: list | get | lines_batch | files | download | tasks | protocols | reviewed. "
            "Zapis - onec.erp_assignments_write."
        )
    return handler(payload)


def _session_catalog_ref_key(
    args: dict[str, Any],
    *,
    actor_onec_ref: str = "",
) -> str:
    trusted = (actor_onec_ref or "").strip()
    if trusted:
        return trusted
    return str(args.get("session_customer_key") or args.get("session_onec_ref") or "").strip()


def _checker_key(raw: dict[str, Any]) -> str:
    """Проверяющий строки: ссылка или ФИО. Пустая ссылка 1С — поля нет."""
    key = str(raw.get("checker_key") or raw.get("Проверяющий_Key") or "").strip()
    named = str(raw.get("checker") or "").strip()
    if key and not _empty_guid(key):
        return key
    if named:
        return resolve_user(named)["ref_key"]
    return ""


def build_create_body(
    args: dict[str, Any],
    *,
    actor_fio: str = "",
    actor_onec_ref: str = "",
) -> dict[str, Any]:
    topic = str(args.get("topic") or args.get("ОЧем") or "").strip()
    if not topic:
        raise AssignmentError("Dlya create nuzhen topic / ОЧем")
    customer = str(args.get("customer") or "").strip()
    customer_key = str(args.get("customer_key") or "").strip()
    session_ref = _session_catalog_ref_key(args, actor_onec_ref=actor_onec_ref)
    if customer and not customer_key:
        customer_key = resolve_user(customer)["ref_key"]
    if not customer_key and not customer and session_ref:
        customer_key = session_ref
        if not customer and actor_fio:
            customer = actor_fio.strip()
    if not customer_key:
        raise AssignmentError("Dlya create nuzhen customer (FIO zakazchika)")
    due = str(args.get("due") or args.get("СрокПолногоУстраненияНарушений") or "").strip()
    lines_in = args.get("lines") or args.get("Поручения") or []
    lines: list[dict[str, Any]] = []
    if isinstance(lines_in, list) and lines_in:
        for index, raw in enumerate(lines_in, start=1):
            if not isinstance(raw, dict):
                continue
            executor_key = str(raw.get("executor_key") or raw.get("ОтветственноеЛицо_Key") or "").strip()
            executor = str(raw.get("executor") or "").strip()
            if executor and not executor_key:
                executor_key = resolve_user(executor)["ref_key"]
            line: dict[str, Any] = {
                "LineNumber": str(raw.get("line") or raw.get("LineNumber") or index),
                "Мероприятие": str(raw.get("text") or raw.get("Мероприятие") or topic),
                "Приоритет": str(raw.get("priority") or raw.get("Приоритет") or ""),
            }
            line_due = str(raw.get("due") or raw.get("СрокИсполнения") or due).strip()
            if line_due:
                parsed = _parse_day(line_due)
                if parsed is not None:
                    line["СрокИсполнения"] = _odata_datetime(parsed)
            if executor_key:
                line["ОтветственноеЛицо_Key"] = executor_key
            checker_key = _checker_key(raw)
            if checker_key:
                line["Проверяющий_Key"] = checker_key
            lines.append(line)
    if not lines:
        lines = [{"LineNumber": "1", "Мероприятие": topic, "Приоритет": ""}]
        if due:
            parsed = _parse_day(due)
            if parsed is not None:
                lines[0]["СрокИсполнения"] = _odata_datetime(parsed)
    body: dict[str, Any] = {
        "Date": odata_moscow(),
        "ОЧем": topic,
        "Основание": str(args.get("basis") or args.get("Основание") or "Устное поручение"),
        "Основание_Type": "Edm.String",
        "Руководитель_Key": customer_key,
        "Статус": str(args.get("status") or "Создано"),
        "Поручения": lines,
    }
    if due:
        parsed = _parse_day(due)
        if parsed is not None:
            body["СрокПолногоУстраненияНарушений"] = _odata_datetime(parsed)
    for src, dest in (
        ("secretary_key", "СекретарьРК_Key"),
        ("reporter_key", "КтоДоложитОЗавершенииМероприятий_Key"),
        ("organization_key", "Организация_Key"),
    ):
        value = str(args.get(src) or args.get(dest) or "").strip()
        if value:
            body[dest] = value
    secretary = str(args.get("secretary") or "").strip()
    if secretary and "СекретарьРК_Key" not in body:
        body["СекретарьРК_Key"] = resolve_user(secretary)["ref_key"]
    reporter = str(args.get("reporter") or "").strip()
    if reporter and "КтоДоложитОЗавершенииМероприятий_Key" not in body:
        body["КтоДоложитОЗавершенииМероприятий_Key"] = resolve_user(reporter)["ref_key"]
    return body


def build_update_body(args: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    status = str(args.get("status") or args.get("Статус") or "").strip()
    if status:
        body["Статус"] = status
    due = str(args.get("due") or args.get("СрокПолногоУстраненияНарушений") or "").strip()
    if due:
        parsed = _parse_day(due)
        if parsed is not None:
            body["СрокПолногоУстраненияНарушений"] = _odata_datetime(parsed)
    report = str(args.get("final_report_date") or args.get("ДатаИтоговогоДоклада") or "").strip()
    if report:
        parsed_report = _parse_day(report)
        if parsed_report is not None:
            body["ДатаИтоговогоДоклада"] = _odata_datetime(parsed_report)
    topic = str(args.get("topic") or args.get("ОЧем") or "").strip()
    if topic:
        body["ОЧем"] = topic
    lines_in = args.get("lines") or args.get("Поручения")
    if isinstance(lines_in, list) and lines_in:
        rebuilt: list[dict[str, Any]] = []
        for index, raw in enumerate(lines_in, start=1):
            if not isinstance(raw, dict):
                continue
            executor_key = str(raw.get("executor_key") or raw.get("ОтветственноеЛицо_Key") or "").strip()
            executor = str(raw.get("executor") or "").strip()
            if executor and not executor_key:
                executor_key = resolve_user(executor)["ref_key"]
            line: dict[str, Any] = {
                "LineNumber": str(raw.get("line") or raw.get("LineNumber") or index),
                "Мероприятие": str(raw.get("text") or raw.get("Мероприятие") or ""),
                "Приоритет": str(raw.get("priority") or raw.get("Приоритет") or ""),
            }
            line_due = str(raw.get("due") or raw.get("СрокИсполнения") or "").strip()
            if line_due:
                parsed = _parse_day(line_due)
                if parsed is not None:
                    line["СрокИсполнения"] = _odata_datetime(parsed)
            if executor_key:
                line["ОтветственноеЛицо_Key"] = executor_key
            checker_key = _checker_key(raw)
            if checker_key:
                line["Проверяющий_Key"] = checker_key
            rebuilt.append(line)
        body["Поручения"] = rebuilt
    if not body:
        raise AssignmentError("Dlya update nuzhen status, due ili lines")
    return body


def raised_full_due(current: str, line_dues: list[str]) -> str:
    """Срок поручения — самая поздняя дата мероприятия, если перенос уводит её дальше текущей.

    Пустая строка значит, что «срок полного устранения нарушений» не меняется:
    новый максимум не позже уже записанного срока.
    """
    latest = max((day for day in line_dues if day), default="")
    header = (current or "")[:10]
    if header.startswith("0001"):
        header = ""
    if latest and (not header or latest > header):
        return latest
    return ""


def build_line_due_args(document: dict[str, Any], *, line_no: str, due: str) -> dict[str, Any]:
    """Тело update_due: срок строки и, если он стал самым поздним, оба срока шапки.

    Вместе со «сроком полного устранения нарушений» сдвигается «дата итогового
    доклада»: доклад не может остаться раньше нового срока поручения.
    """
    ref_key = str(document.get("Ref_Key") or "").strip()
    day = assignment_due_day(due)
    marker = str(line_no or "").strip()
    raw_lines = document.get("Поручения")
    if not isinstance(raw_lines, list):
        raw_lines = []
    lines: list[dict[str, Any]] = []
    matched = marker in {"", "header"}
    for index, raw in enumerate(raw_lines, start=1):
        if not isinstance(raw, dict):
            continue
        number = str(raw.get("LineNumber") or index).strip() or str(index)
        item_due = _due_prefix(raw.get("СрокИсполнения"))
        if marker not in {"", "header"} and number == marker:
            item_due = day
            matched = True
        item: dict[str, Any] = {
            "line": number,
            "text": str(raw.get("Мероприятие") or ""),
            "priority": str(raw.get("Приоритет") or ""),
            "due": item_due,
        }
        executor_key = str(raw.get("ОтветственноеЛицо_Key") or "").strip()
        if executor_key and not _empty_guid(executor_key):
            item["executor_key"] = executor_key
        checker_key = str(raw.get("Проверяющий_Key") or "").strip()
        if checker_key and not _empty_guid(checker_key):
            item["checker_key"] = checker_key
        lines.append(item)
    if not matched:
        raise AssignmentError(f"В поручении нет строки {marker}")
    args: dict[str, Any] = {"action": "update_due", "ref_key": ref_key}
    if lines:
        args["lines"] = lines
    if marker in {"", "header"} or len(lines) <= 1:
        args["due"] = day
    else:
        raised = raised_full_due(
            _due_prefix(document.get("СрокПолногоУстраненияНарушений")),
            [str(item.get("due") or "") for item in lines],
        )
        if raised:
            args["due"] = raised
    if args.get("due"):
        args["final_report_date"] = args["due"]
    if not args.get("lines") and "due" not in args:
        raise AssignmentError("В поручении нечего обновлять")
    return args


_MEASURE_FIELDS = (
    "LineNumber",
    "Мероприятие",
    "СрокИсполнения",
    "ОтветственноеЛицо_Key",
    "Приоритет",
    "Отправлена",
    "Выполнена",
    "Подтверждена",
    "СрокИсполненияНовый",
    "Примечание",
    "ДатаФактическогоИсполнения",
    "ПроцессID",
    "Проверяющий_Key",
)


def _measure_payload(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        name: raw[name]
        for name in _MEASURE_FIELDS
        if name in raw and raw[name] is not None
    }


def _blank_day(value: Any) -> bool:
    text = str(value or "").strip()
    return not text or text.startswith("0001")


def _paint_measure(row: dict[str, Any], change: dict[str, Any], checker: str) -> bool:
    """Ставит флаги строки. Пустая дата 1С и пустой проверяющий заполняются, уже стоящие не затираются."""
    sent = bool(change.get("sent"))
    completed = bool(change.get("completed"))
    confirmed = bool(change.get("confirmed"))
    dirty = False
    for field, wanted in (
        ("Отправлена", sent),
        ("Выполнена", completed),
        ("Подтверждена", confirmed),
    ):
        if bool(row.get(field)) == wanted:
            continue
        if field == "Отправлена" and not wanted:
            continue
        row[field] = wanted
        dirty = True
    if completed and _blank_day(row.get("ДатаФактическогоИсполнения")):
        day = str(change.get("done_on") or "")[:10]
        if len(day) == 10:
            row["ДатаФактическогоИсполнения"] = f"{day}T00:00:00"
            dirty = True
    if not completed and not _blank_day(row.get("ДатаФактическогоИсполнения")):
        row["ДатаФактическогоИсполнения"] = "0001-01-01T00:00:00"
        dirty = True
    if sent and not _empty_guid(checker) and _empty_guid(row.get("Проверяющий_Key")):
        row["Проверяющий_Key"] = checker
        dirty = True
    return dirty


def bind_measure_processes(ref_key: str, bindings: list[dict[str, str]]) -> int:
    """Пишет ПроцессID запущенного «Исполнения» в строку мероприятия.

    Форма поручения показывает задачи только по этому полю. Пустой ПроцессID
    оставляет вкладку «Документооборот» пустой, хотя процесс уже запущен.
    """
    ref_key = str(ref_key or "").strip()
    wanted = [
        item
        for item in bindings
        if _looks_like_guid(str(item.get("process_id") or "").strip())
    ]
    if not _looks_like_guid(ref_key) or not wanted:
        return 0
    head = _odata_get(
        {
            "entity": ASSIGNMENT_ENTITY,
            "ref_key": ref_key,
            "top": 1,
            "select": "Ref_Key,ОЧем,Основание",
        }
    )
    cards = [row for row in (head.get("value") or []) if isinstance(row, dict)]
    if not cards:
        return 0
    topic = " ".join(str(cards[0].get(name) or "") for name in ("ОЧем", "Основание"))
    if is_probe_topic(topic):
        return 0
    _, lines = _fetch_lines_for_document(ref_key)
    if not lines:
        return 0
    by_line = {str(item.get("line") or "").strip(): item for item in wanted if str(item.get("line") or "").strip()}
    by_text = {
        " ".join(str(item.get("text") or "").split()): item
        for item in wanted
        if " ".join(str(item.get("text") or "").split())
    }
    payload: list[dict[str, Any]] = []
    changed = 0
    for raw in lines:
        row = _measure_payload(raw)
        binding = by_line.get(str(raw.get("LineNumber") or "").strip())
        if binding is None:
            binding = by_text.get(" ".join(str(raw.get("Мероприятие") or "").split()))
        process_id = str((binding or {}).get("process_id") or "").strip()
        if binding is not None and process_id and str(row.get("ПроцессID") or "").strip() != process_id:
            row["ПроцессID"] = process_id
            if row.get("Отправлена") is not True:
                row["Отправлена"] = True
            changed += 1
        payload.append(row)
    if not changed:
        return 0
    _odata_patch({"entity": ASSIGNMENT_ENTITY, "ref_key": ref_key, "body": {"Поручения": payload}})
    return changed


def apply_measure_flags(ref_key: str, changes: list[dict[str, Any]]) -> int:
    """Пишет в мероприятие поручения Отправлена / Выполнена / Подтверждена.

    Эти поля показывает форма 1С. Процесс в Документообороте их не двигает,
    пока на строке пустой ПроцессID. Остальные колонки строки сохраняются.
    """
    ref_key = str(ref_key or "").strip()
    wanted = [item for item in changes if str(item.get("line") or "").strip().isdigit()]
    if not _looks_like_guid(ref_key) or not wanted:
        return 0
    head = _odata_get(
        {
            "entity": ASSIGNMENT_ENTITY,
            "ref_key": ref_key,
            "top": 1,
            "select": "Ref_Key,ОЧем,Основание,Руководитель_Key",
        }
    )
    cards = [row for row in (head.get("value") or []) if isinstance(row, dict)]
    if not cards:
        return 0
    topic = " ".join(str(cards[0].get(name) or "") for name in ("ОЧем", "Основание"))
    if is_probe_topic(topic):
        return 0
    checker = str(cards[0].get("Руководитель_Key") or "").strip()
    _, lines = _fetch_lines_for_document(ref_key)
    if not lines:
        return 0
    by_change = {str(item.get("line") or "").strip(): item for item in wanted}
    payload: list[dict[str, Any]] = []
    changed = 0
    for raw in lines:
        row = _measure_payload(raw)
        change = by_change.get(str(raw.get("LineNumber") or "").strip())
        if change is not None and _paint_measure(row, change, checker):
            changed += 1
        payload.append(row)
    if not changed:
        return 0
    _odata_patch({"entity": ASSIGNMENT_ENTITY, "ref_key": ref_key, "body": {"Поручения": payload}})
    return changed


def line_no_for_process(ref_key: str, process_id: str) -> str:
    """Номер мероприятия, в которое записан этот процесс «Исполнение»."""
    process_id = str(process_id or "").strip()
    if not _looks_like_guid(ref_key) or not _looks_like_guid(process_id):
        return ""
    _, lines = _fetch_lines_for_document(ref_key)
    for raw in lines:
        if str(raw.get("ПроцессID") or "").strip().casefold() == process_id.casefold():
            return str(raw.get("LineNumber") or "").strip()
    return ""


def shift_assignment_line_due(*, ref_key: str, line_no: str, due: str) -> dict[str, Any]:
    """Перенос срока мероприятия через уже существующую запись поручения."""
    ref_key = str(ref_key or "").strip()
    if not ref_key:
        raise AssignmentError("Нет карточки поручения")
    result = _odata_get({"entity": ASSIGNMENT_ENTITY, "ref_key": ref_key, "top": 1})
    rows = [row for row in (result.get("value") or []) if isinstance(row, dict)]
    if not rows:
        raise AssignmentError("Поручение не найдено")
    _attach_missing_lines(rows)
    return handle_assignments_write(build_line_due_args(rows[0], line_no=line_no, due=due))


def _notify_created(
    body: dict[str, Any],
    *,
    number: str,
    ref_key: str,
    actor_user_id: str,
    actor_fio: str,
    executions: list[dict[str, str]] | None = None,
) -> list[str]:
    try:
        from app.services.assignment_notifications import notify_assignment_created

        return notify_assignment_created(
            body,
            number=number,
            ref_key=ref_key,
            actor_user_id=actor_user_id,
            actor_fio=actor_fio,
            executions=executions,
        )
    except Exception:  # noqa: BLE001
        logger.exception("Уведомление о поручении не отправлено")
        return []


def handle_assignments_write(
    args: dict[str, Any],
    *,
    actor_fio: str = "",
    actor_user_id: str = "",
    actor_onec_ref: str = "",
    **_: Any,
) -> dict[str, Any]:
    action = str(args.get("action") or "update").strip().casefold()
    if action == "create":
        body = build_create_body(
            args,
            actor_fio=actor_fio,
            actor_onec_ref=actor_onec_ref,
        )
        from app.services.assignment_task_dispatch import (
            dispatch_assignment_tasks,
            release_assignment_task_cache,
            release_shared_assignment_document,
            settle_shared_assignment_document,
            share_assignment_document,
        )

        shared = share_assignment_document(body, actor_fio=actor_fio, args=args)
        if shared:
            body["Ref_Key"] = shared
        try:
            result = _odata_post({"entity": ASSIGNMENT_ENTITY, "body": body})
        except Exception:
            release_shared_assignment_document(shared, actor_fio=actor_fio, args=args)
            raise
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        number = str(data.get("Number") or result.get("number") or "")
        document_key = str(data.get("Ref_Key") or result.get("erp_document_id") or "")
        settle_shared_assignment_document(
            shared,
            actual_ref=document_key,
            number=number,
            topic=str(body.get("ОЧем") or ""),
            when=str(data.get("Date") or body.get("Date") or ""),
            actor_fio=actor_fio,
            args=args,
        )

        dispatched = dispatch_assignment_tasks(
            body,
            ref_key=document_key,
            number=number,
            actor_fio=actor_fio,
            args=args,
        )
        notified = _notify_created(
            body,
            number=number,
            ref_key=document_key,
            actor_user_id=actor_user_id,
            actor_fio=actor_fio,
            executions=list(dispatched.get("execution") or []),
        )
        if dispatched.get("sent"):
            release_assignment_task_cache(document_key)
        summary = "Sozdano poruchenie v 1C (zhdi nomer AST00)"
        extra = str(dispatched.get("summary") or "").strip()
        if extra:
            summary = f"{summary}. {extra}"
        return {
            "entity": ASSIGNMENT_ENTITY,
            "body": body,
            **result,
            "summary": summary,
            "notified": notified,
            "tasks_sent": list(dispatched.get("sent") or []),
        }
    if action in {"update", "update_status", "update_due", "reassign"}:
        ref_key = str(args.get("ref_key") or args.get("Ref_Key") or "").strip()
        number = str(args.get("number") or "").strip()
        if not ref_key and number:
            card = _get_assignment({"number": number})
            ref_key = str((card.get("assignment") or {}).get("ref_key") or "")
        if not ref_key:
            raise AssignmentError("Dlya update nuzhen number ili ref_key")
        body = build_update_body(args)
        result = _odata_patch({"entity": ASSIGNMENT_ENTITY, "ref_key": ref_key, "body": body})
        return {
            "summary": f"Obnovleno poruchenie {number or ref_key}",
            "entity": ASSIGNMENT_ENTITY,
            "ref_key": ref_key,
            "body": body,
            **result,
        }
    if action == "close_if_accepted":
        return close_if_accepted(args)
    if action in {"comment_task", "return_task"}:
        ref_key = str(args.get("task_ref_key") or args.get("ref_key") or "").strip()
        comment = str(args.get("comment") or args.get("РезультатВыполнения") or "").strip()
        if not ref_key:
            raise AssignmentError("Dlya comment_task nuzhen task_ref_key")
        if not comment:
            raise AssignmentError("Dlya comment_task nuzhen comment")
        body = {"РезультатВыполнения": comment}
        result = _odata_patch({"entity": TASK_ENTITY, "ref_key": ref_key, "body": body})
        return {
            "summary": "Kommentariy zapisan v zadachu ispolnitelya",
            "entity": TASK_ENTITY,
            "ref_key": ref_key,
            "body": body,
            **result,
        }
    raise AssignmentError("action: create | update | close_if_accepted | comment_task")


ACCEPTED_STATUS = "Принято"
_TASK_ACCEPTED = "принято проверяющим"


def _not_closed_by_author(tasks: list[dict[str, Any]], other: list[dict[str, Any]]) -> list[str]:
    """Что мешает закрыть: открытые задачи ДО и задачи, которые не принял сам автор поручения."""
    from app.tools.onec.dok_soap import person_names_match

    pending: list[str] = []
    for task in tasks:
        who = task.get("performer") or "исполнителя"
        label = str(task.get("label") or "")
        if label != _TASK_ACCEPTED:
            pending.append(f"задача у {who}: {label or 'нет данных'}")
            continue
        author = str(task.get("author") or "")
        checker = str(task.get("accepted_by") or "")
        if not person_names_match(author, checker):
            pending.append(f"задача у {who}: принял {checker or 'не автор'}, а не автор {author or '(неизвестен)'}")
            continue
        for step in task.get("history") or []:
            if not step.get("executed"):
                pending.append(f"задача у {who}: открыт шаг «{step.get('step')}» у {step.get('performer')}")
    for step in other:
        if not step.get("executed"):
            pending.append(f"открыта задача «{step.get('name') or step.get('step')}» у {step.get('performer')}")
    return pending


def close_if_accepted(args: dict[str, Any]) -> dict[str, Any]:
    """Ставит поручению «Принято», только если все его задачи в ДО закрыты и каждое мероприятие принял автор.

    Решение агента не используется: карточка и задачи ДО перечитываются из 1С.
    """
    number = str(args.get("number") or "").strip()
    ref_key = str(args.get("ref_key") or args.get("target_id") or "").strip()
    login = str(args.get("docflow_login") or args.get("session_login") or args.get("fio") or "").strip()
    password = str(args.get("docflow_password") or args.get("password") or "")
    card = _get_assignment(
        {
            "number": number,
            "ref_key": ref_key if _looks_like_guid(ref_key) else "",
            "include_tasks": True,
            "docflow_login": login,
            "docflow_password": password,
        }
    )
    item = card.get("assignment") or {}
    number = str(item.get("number") or number)
    status = str(item.get("status") or "")
    base = {"number": number, "ref_key": str(item.get("ref_key") or ""), "status": status}
    if not item.get("open"):
        return {**base, "closed": True, "already": True, "summary": f"{number} уже закрыто: {status}"}
    if card.get("docflow_note"):
        return {**base, "closed": False, "summary": "Документооборот недоступен: приёмку задач не проверить"}
    tasks = [task for task in item.get("docflow_tasks") or [] if isinstance(task, dict)]
    if not tasks:
        return {**base, "closed": False, "summary": "По поручению нет задач в Документообороте"}
    pending = _not_closed_by_author(tasks, item.get("docflow_other_tasks") or [])
    if pending:
        return {
            **base,
            "closed": False,
            "pending": pending,
            "summary": "Не все задачи закрыты автором: " + "; ".join(pending),
        }
    _odata_patch({"entity": ASSIGNMENT_ENTITY, "ref_key": base["ref_key"], "body": {"Статус": ACCEPTED_STATUS}})
    after = str((_get_assignment({"ref_key": base["ref_key"]}).get("assignment") or {}).get("status") or "")
    if after != ACCEPTED_STATUS:
        return {**base, "closed": False, "summary": f"1С не сменила статус: {after or 'пусто'}"}
    return {
        **base,
        "status": after,
        "closed": True,
        "summary": f"{number}: автор принял все задачи ({len(tasks)}), статус «{ACCEPTED_STATUS}»",
    }


def stub_assignments(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    action = str(args.get("action") or "list").strip().casefold()
    row = {
        "number": "АСТ00-00001",
        "ref_key": "00000000-0000-0000-0000-000000000001",
        "date": "2026-09-10T09:00:00",
        "posted": True,
        "status": "ВРаботе",
        "open": True,
        "topic": "Stub poruchenie Action Tracker",
        "basis": "Ustnoe rasporyazhenie",
        "customer": str(args.get("customer") or "Amural I.B."),
        "customer_key": "",
        "secretary": "",
        "reporter": "",
        "organization": "",
        "due": "2026-09-20T00:00:00",
        "weekly_report_date": "",
        "final_report_date": "",
        "overdue": False,
        "lines": [
            {
                "line": 1,
                "text": "Podgotovit otchet",
                "due": "2026-09-20T00:00:00",
                "executor": "Ivanov",
                "executor_key": "",
                "priority": "Vysokiy",
                "overdue": False,
            }
        ],
        "files": [],
    }
    if action == "get":
        return {"summary": "stub assignment card", "assignment": row, "count": 1, "source": "stub"}
    if action == "files":
        return {"summary": "stub files", "files": [], "count": 0, "source": "stub"}
    if action == "download":
        from app.services.onec_artifacts import stub_download_artifact

        return stub_download_artifact(args)
    if action == "tasks":
        return {
            "summary": "stub tasks",
            "tasks": [],
            "count": 0,
            "source": "stub",
            "hint": "Use action=list for AST00 journal. There is no 1C task named Check assignments.",
        }
    if action in {"protocols", "protocol"}:
        return {"summary": "stub protocols", "protocols": [], "count": 0, "source": "stub"}
    return {
        "summary": "stub: porucheniya 1C",
        "entity": ASSIGNMENT_ENTITY,
        "number_series": "АСТ00",
        "count": 1,
        "assignments": [row],
        "source": "stub",
    }


def stub_assignments_write(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    action = str(args.get("action") or "update").strip().casefold()
    return {
        "summary": f"stub assignment write ({action})",
        "updated": True,
        "source": "stub",
        "action": action,
    }


PROBE_MARK = "CONSTRUCTOR_PROBE"
PROBE_FROM_STATUS = "Создано"
PROBE_TO_STATUS = "ВРаботе"


def is_probe_topic(topic: str) -> bool:
    return PROBE_MARK in str(topic or "").upper().replace(" ", "")


def build_probe_topic(workflow_id: str = "") -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    tail = str(workflow_id or "").strip()[:12]
    return f"{PROBE_MARK} {tail} {stamp}".strip()


def _assignment_ref_from_write(result: dict[str, Any]) -> tuple[str, str]:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if not data:
        data = result
    ref_key = str(
        data.get("Ref_Key")
        or result.get("erp_document_id")
        or result.get("ref_key")
        or ""
    ).strip()
    number = str(data.get("Number") or result.get("number") or "").strip()
    return ref_key, number


def delete_probe_document(entity: str, ref_key: str) -> None:
    """Physically remove a CONSTRUCTOR_PROBE object. Mark-for-delete is not enough."""
    if not _looks_like_guid(ref_key):
        return
    try:
        _odata_patch({"entity": entity, "ref_key": ref_key, "body": {"Posted": False}})
    except Exception:  # noqa: BLE001
        pass
    try:
        _odata_delete({"entity": entity, "ref_key": ref_key})
        return
    except Exception as first:  # noqa: BLE001
        try:
            _odata_patch(
                {"entity": entity, "ref_key": ref_key, "body": {"DeletionMark": True}}
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            _odata_delete({"entity": entity, "ref_key": ref_key})
            return
        except Exception:  # noqa: BLE001
            raise first


def mark_assignment_deleted(ref_key: str) -> None:
    delete_probe_document(ASSIGNMENT_ENTITY, ref_key)


def list_probe_assignments(*, customer_key: str = "", limit: int = 50) -> list[dict[str, Any]]:
    parts = [f"substringof('{PROBE_MARK}', ОЧем)"]
    if customer_key and _looks_like_guid(customer_key):
        parts.append(f"Руководитель_Key eq guid'{customer_key}'")
    result = _odata_get(
        {"entity": ASSIGNMENT_ENTITY, "top": max(1, min(limit, 50)), "filter": " and ".join(parts)}
    )
    return [row for row in (result.get("value") or []) if isinstance(row, dict)]


def sweep_probe_assignments(*, customer_key: str = "") -> int:
    removed = 0
    for row in list_probe_assignments(customer_key=customer_key, limit=50):
        topic = " ".join(str(row.get(name) or "") for name in ("ОЧем", "Основание"))
        if not is_probe_topic(topic):
            continue
        key = str(row.get("Ref_Key") or "")
        try:
            mark_assignment_deleted(key)
            removed += 1
        except Exception:  # noqa: BLE001
            continue
    return removed


def assignment_write_recipe(
    *,
    from_status: str = PROBE_FROM_STATUS,
    to_status: str = PROBE_TO_STATUS,
    source: str = "odata",
    verified: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    fields = list(verified or [])
    if not fields and (from_status or to_status):
        fields = [{"field": "Статус", "from": from_status, "to": to_status}]
    return {
        "entity": ASSIGNMENT_ENTITY,
        "tool": "onec.erp_assignments_write",
        "create": {
            "action": "create",
            "fields": ["ОЧем", "Основание", "Руководитель_Key", "Статус", "Поручения"],
        },
        "update_status": {
            "action": "update",
            "field": "Статус",
            "via": "odata_patch",
        },
        "delete": {"via": "odata_delete"},
        "verified_status_from": from_status,
        "verified_status_to": to_status,
        "verified": fields,
        "source": source,
    }


def stub_write_probe(args: dict[str, Any], **_: Any) -> dict[str, Any]:
    recipe = assignment_write_recipe(source="stub")
    return {
        "ok": True,
        "cleaned": True,
        "source": "stub",
        "summary": "stub write probe: create -> status -> delete",
        "recipe": recipe,
        "test_number": "АСТ00-PROBE",
        "test_left": False,
        **recipe,
    }


def probe_assignment_write(
    args: dict[str, Any],
    *,
    actor_fio: str = "",
    actor_user_id: str = "",
    **_: Any,
) -> dict[str, Any]:
    """Create a marked test card, apply requested changes, remember the call, delete it."""
    from app.services.onec_tools import odata_configured

    if not odata_configured():
        return stub_write_probe(args)
    _ = actor_user_id
    customer = str(args.get("customer") or actor_fio or "").strip()
    workflow_id = str(args.get("workflow_id") or args.get("agent_id") or "").strip()
    raw_changes = args.get("changes")
    if isinstance(raw_changes, list) and raw_changes:
        changes = {str(item).strip().casefold() for item in raw_changes if str(item).strip()}
    else:
        changes = {"status"}
    need_status = bool(changes & {"status", "update"}) or not (changes & {"due", "create"})
    need_due = bool(changes & {"due"})
    if "create" in changes and not (changes & {"status", "update", "due"}):
        need_status = False
    to_status = str(args.get("to_status") or PROBE_TO_STATUS).strip()
    topic = build_probe_topic(workflow_id)
    created_key = ""
    try:
        if customer:
            resolved = resolve_user(customer)
            customer_key = resolved["ref_key"]
            customer = resolved["fio"]
        else:
            raise AssignmentError(
                "Dlya probe nuzhen customer ili FIO sessii: sozdat testovoe poruchenie"
            )
        sweep_probe_assignments(customer_key=customer_key)
        created = handle_assignments_write(
            {
                "action": "create",
                "topic": topic,
                "basis": PROBE_MARK,
                "customer_key": customer_key,
                "status": PROBE_FROM_STATUS,
                "lines": [{"text": topic}],
            }
        )
        created_key, number = _assignment_ref_from_write(created)
        if not created_key:
            raise AssignmentError("Create ne vernul Ref_Key")
        card = _get_assignment({"ref_key": created_key})
        item = card.get("assignment") or {}
        number = str(item.get("number") or number)
        before = str(item.get("status") or PROBE_FROM_STATUS)
        verified: list[dict[str, str]] = []
        after = before
        if need_status:
            handle_assignments_write(
                {
                    "action": "update",
                    "ref_key": created_key,
                    "status": to_status,
                }
            )
            again = _get_assignment({"ref_key": created_key})
            after = str((again.get("assignment") or {}).get("status") or "")
            if after != to_status:
                raise AssignmentError(
                    f"Status ne smenilsya: zhili {before}, stalo {after or 'pust'}"
                )
            verified.append({"field": "Статус", "from": before, "to": after})
        if need_due:
            due_to = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")
            handle_assignments_write(
                {
                    "action": "update",
                    "ref_key": created_key,
                    "due": due_to,
                }
            )
            due_card = _get_assignment({"ref_key": created_key})
            due_after = str((due_card.get("assignment") or {}).get("due") or "")
            if due_to not in due_after:
                raise AssignmentError(
                    f"Srok ne smenilsya: zhili {due_after or 'pust'}, zhdali {due_to}"
                )
            verified.append(
                {
                    "field": "СрокПолногоУстраненияНарушений",
                    "from": str(item.get("due") or ""),
                    "to": due_after,
                }
            )
        mark_assignment_deleted(created_key)
        recipe = assignment_write_recipe(
            from_status=before if need_status else "",
            to_status=after if need_status else "",
            verified=verified,
        )
        bits = [f"created {number or created_key}"]
        for item in verified:
            bits.append(f"{item['field']} {item.get('from') or '-'} -> {item.get('to') or '-'}")
        bits.append("deleted")
        return {
            "ok": True,
            "cleaned": True,
            "source": "odata",
            "summary": "Write probe ok: " + ", ".join(bits),
            "recipe": recipe,
            "test_number": number,
            "test_ref_key": created_key,
            "test_left": False,
            "customer": customer,
            **recipe,
        }
    except Exception as exc:  # noqa: BLE001
        cleaned = False
        if created_key:
            try:
                mark_assignment_deleted(created_key)
                cleaned = True
            except Exception:  # noqa: BLE001
                cleaned = False
        try:
            sweep_probe_assignments()
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": False,
            "cleaned": cleaned,
            "source": "odata",
            "summary": f"Write probe failed: {exc}",
            "error": str(exc),
            "test_left": bool(created_key) and not cleaned,
            "recipe": {},
        }
