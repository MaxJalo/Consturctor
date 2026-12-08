"""Чтение отдельной 1С ИТЦ через OData (публикация standard.odata в сети Radmin).

Только GET: агенты вкладки «Зарплата» ищут таблицы, читают строки и состав сотрудников.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx

from app.config import BACKEND_ROOT, settings

EMPTY_KEY = "00000000-0000-0000-0000-000000000000"
SEED_FILE = BACKEND_ROOT / "app" / "data" / "itc_onec_tables.json"
KNOWN_FILE = BACKEND_ROOT / "var" / "itc-onec" / "known.json"
ROW_LIMIT = 200
NESTED_ROWS = 20
VALUE_CHARS = 300
ENTITY_MATCHES = 150
PAGE = 1000
PING_TIMEOUT_S = 8.0
STAFF = "InformationRegister_КадроваяИсторияСотрудников_RecordType"
EMPLOYEES = "Catalog_Сотрудники"
POSITIONS = "Catalog_Должности"
DEPARTMENTS = "Catalog_ПодразделенияОрганизаций"
ORGANIZATIONS = "Catalog_Организации"
_PATH_SAFE = "/()=,'$:._-"
_QUERY_SAFE = "'(),:$/"


class ItcOnecError(RuntimeError):
    """1С ИТЦ не ответила или ответила ошибкой; текст понятен человеку и агенту."""


def _root() -> str:
    root = (settings.itc_onec_odata_url or "").strip().rstrip("/")
    if not root or not settings.itc_onec_odata_user:
        raise ItcOnecError("В backend/.env не задано подключение к 1С ИТЦ (ITC_ONEC_ODATA_URL и логин)")
    return root


def url(path: str, params: dict[str, Any] | None = None) -> str:
    """Адрес запроса. Пробелы в $filter кодируются %20: «+» 1С не понимает."""
    query = "&".join(
        f"{key}={quote(str(value), safe=_QUERY_SAFE)}"
        for key, value in (params or {}).items()
        if value not in (None, "")
    )
    target = f"{_root()}/{quote(path.strip().lstrip('/'), safe=_PATH_SAFE)}"
    return f"{target}?{query}" if query else target


def _get(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    timeout: float | None = None,
    accept: str = "application/json",
) -> httpx.Response:
    address = url(path, params)
    try:
        # Radmin-адрес ходит напрямую: системный прокси его не знает.
        with httpx.Client(
            auth=(settings.itc_onec_odata_user, settings.itc_onec_odata_password),
            timeout=timeout or settings.itc_onec_odata_timeout,
            trust_env=False,
        ) as client:
            response = client.get(address, headers={"Accept": accept})
    except httpx.TimeoutException as exc:
        raise ItcOnecError("1С ИТЦ не ответила вовремя") from exc
    except httpx.HTTPError as exc:
        raise ItcOnecError(f"Нет связи с 1С ИТЦ: {exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        raise ItcOnecError(f"1С ИТЦ ответила {response.status_code}: {_odata_error(response)}")
    return response


def _odata_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        message = payload.get("odata.error", {}).get("message", {})
        text = message.get("value") if isinstance(message, dict) else str(message)
    except (ValueError, AttributeError):
        text = response.text
    return " ".join(str(text or "").split())[:500]


def _json(path: str, params: dict[str, Any] | None = None) -> Any:
    response = _get(path, {"$format": "json", **(params or {})})
    try:
        return response.json()
    except ValueError as exc:
        raise ItcOnecError("1С ИТЦ вернула не JSON") from exc


def ping() -> str:
    """Пусто — 1С ИТЦ отвечает; иначе причина, по которой её не достать."""
    try:
        _get(POSITIONS, {"$format": "json", "$top": 1, "$select": "Ref_Key"}, timeout=PING_TIMEOUT_S)
    except ItcOnecError as exc:
        return str(exc)
    return ""


# ---------- каталог таблиц ----------
# Публикация 1С ИТЦ не отдаёт $metadata и корень сервиса (внутренняя ошибка OData), поэтому каталога нет.
# Известные таблицы — проверенный список из app/data плюс те, что агенты уже нашли сами.


def _base_name(path: str) -> str:
    return re.split(r"[/(]", path.strip().lstrip("/"), maxsplit=1)[0]


def known_tables() -> dict[str, int | None]:
    tables: dict[str, int | None] = {}
    for source in (SEED_FILE, KNOWN_FILE):
        try:
            tables.update(json.loads(source.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return tables


def remember(path: str) -> None:
    name = _base_name(path)
    if not name or name in known_tables():
        return
    try:
        found = json.loads(KNOWN_FILE.read_text(encoding="utf-8")) if KNOWN_FILE.is_file() else {}
    except (OSError, ValueError):
        found = {}
    found[name] = None
    try:
        KNOWN_FILE.parent.mkdir(parents=True, exist_ok=True)
        KNOWN_FILE.write_text(json.dumps(found, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _fold(value: str) -> str:
    return value.casefold().replace("ё", "е").replace("_", "").replace(" ", "")


def find_entities(pattern: str, tables: dict[str, int | None] | None = None) -> dict[str, Any]:
    tables = known_tables() if tables is None else tables
    words = [_fold(word) for word in pattern.split() if word.strip()]
    found = sorted(name for name in tables if all(word in _fold(name) for word in words))
    return {
        "entities": {name: tables[name] for name in found[:ENTITY_MATCHES]},
        "total": len(found),
        "note": (
            "Число — строк в таблице при проверке, null — нашли агенты. Это не весь список: 1С ИТЦ не отдаёт "
            "каталог. Другие объекты ERP проверяй через onec-fields: 404 — таблицы нет или она не опубликована."
        ),
    }


_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _kind(key: str, value: Any) -> str:
    if isinstance(value, bool):
        return "Булево"
    if isinstance(value, int | float):
        return "Число"
    if isinstance(value, list):
        return "Табличная часть"
    text = str(value or "")
    if key.endswith("_Type"):
        return "Тип составной ссылки"
    if key.endswith("_Key") or _GUID.match(text):
        return "Ссылка"
    if _DATE.match(text):
        return "Дата"
    return "Строка"


def _example(value: Any) -> Any:
    if isinstance(value, str):
        return value[:60]
    return value


def fields(path: str) -> dict[str, Any]:
    """Поля таблицы по её первой строке: другого способа у этой публикации нет."""
    rows = query(path, top=1)["rows"]
    if not rows:
        return {"path": path, "fields": [], "note": "Таблица пустая — по строке поля не узнать"}
    described = []
    for key, value in rows[0].items():
        item: dict[str, Any] = {"name": key, "type": _kind(key, value)}
        if isinstance(value, list):
            first = next((row for row in value if isinstance(row, dict)), {})
            item["columns"] = [column for column in first if column not in {"Ref_Key", "LineNumber"}]
        elif value not in ("", None, EMPTY_KEY):
            item["example"] = _example(value)
        described.append(item)
    return {"path": path, "fields": described}

# ---------- выборки ----------


def trim(value: Any) -> Any:
    """Строка ответа без служебных ссылок OData, с обрезанными длинными значениями и табличными частями."""
    if isinstance(value, dict):
        return {
            key: trim(item)
            for key, item in value.items()
            if not key.startswith("odata.") and "@" not in key
        }
    if isinstance(value, list):
        rows = [trim(item) for item in value[:NESTED_ROWS]]
        if len(value) > NESTED_ROWS:
            rows.append(f"… ещё {len(value) - NESTED_ROWS} строк")
        return rows
    if isinstance(value, str) and len(value) > VALUE_CHARS:
        return value[:VALUE_CHARS] + "…"
    return value


def query(
    path: str,
    *,
    filter: str = "",
    select: str = "",
    orderby: str = "",
    expand: str = "",
    top: int = 20,
    skip: int = 0,
    count: bool = False,
) -> dict[str, Any]:
    path = path.strip().lstrip("/")
    if not path or path.startswith("$"):
        raise ItcOnecError("Укажи таблицу: path, например Document_ЭтапПроизводства2_2")
    if count:
        response = _get(f"{path}/$count", {"$filter": filter})
        try:
            total = int(response.text.strip())
        except ValueError as exc:
            raise ItcOnecError(f"1С ИТЦ вернула не число: {response.text[:200]}") from exc
        remember(path)
        return {"path": path, "count": total}
    top = max(1, min(int(top or 20), ROW_LIMIT))
    payload = _json(
        path,
        {
            "$filter": filter,
            "$select": select,
            "$orderby": orderby,
            "$expand": expand,
            "$top": top,
            "$skip": skip or None,
        },
    )
    rows = payload.get("value") if isinstance(payload, dict) else None
    if rows is None:
        rows = [payload] if isinstance(payload, dict) else []
    remember(path)
    return {"path": path, "rows": trim(rows), "returned": len(rows), "maybe_more": len(rows) >= top}


def _all(path: str, select: str, filter: str = "") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    skip = 0
    while skip < 50_000:
        page = _json(path, {"$select": select, "$filter": filter, "$top": PAGE, "$skip": skip or None})
        chunk = page.get("value", []) if isinstance(page, dict) else []
        rows.extend(chunk)
        if len(chunk) < PAGE:
            break
        skip += len(chunk)
    return rows


def _names(entity: str) -> dict[str, str]:
    return {
        str(row.get("Ref_Key") or ""): " ".join(str(row.get("Description") or "").split())
        for row in _all(entity, "Ref_Key,Description")
    }


def staff(as_of: date | None = None) -> list[dict[str, Any]]:
    """Кто работает на дату во всех организациях базы 1С ИТЦ: последний кадровый приказ каждого сотрудника,
    кроме увольнения."""
    day = (as_of or date.today()).isoformat()
    history = _all(
        f"{STAFF}/SliceLast(Period=datetime'{day}T23:59:59')",
        "Сотрудник_Key,Организация_Key,Подразделение_Key,Должность_Key,ВидСобытия,ДействуетДо,КоличествоСтавок",
    )
    people = _names(EMPLOYEES)
    positions = _names(POSITIONS)
    departments = _names(DEPARTMENTS)
    organizations = _names(ORGANIZATIONS)
    result: dict[str, dict[str, Any]] = {}
    for row in history:
        key = str(row.get("Сотрудник_Key") or "")
        event = str(row.get("ВидСобытия") or "")
        until = str(row.get("ДействуетДо") or "")
        if not key or key == EMPTY_KEY or "увольн" in event.casefold():
            continue
        if until and not until.startswith("0001") and until[:10] < day:
            continue
        result[key] = {
            "employee_key": key,
            "fio": people.get(key, ""),
            "position": positions.get(str(row.get("Должность_Key") or ""), ""),
            "department": departments.get(str(row.get("Подразделение_Key") or ""), ""),
            "organization": organizations.get(str(row.get("Организация_Key") or ""), ""),
            "position_key": str(row.get("Должность_Key") or ""),
            "department_key": str(row.get("Подразделение_Key") or ""),
            "event": event,
            "rate": row.get("КоличествоСтавок"),
        }
    return sorted((item for item in result.values() if item["fio"]), key=lambda item: item["fio"])
