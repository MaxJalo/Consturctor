"""OData базы 1С для чат-бота: быстрый путь чтения данных под учётной записью пользователя Оркестратора.

Стандартный интерфейс OData (ONEC_ODATA_URL, группа «1С: OData») отвечает за доли секунды, тогда как
сеанс COM подключается до полутора минут. Логин и пароль — те же, что у COM (ERP_LOGIN и ERP_PASSWORD
от Оркестратора): права пользователя в 1С действуют и здесь. Нет доступа, объект не опубликован или
сервис не отвечает — ошибка с fallback=True: агент переходит на COM (onec_*).

$metadata erp_pm весит десятки мегабайт и скачивается ~20 с, поэтому из него один раз строится
компактный индекс (наборы, поля, связи, виртуальные таблицы) и хранится на диске сутки.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app import tool_settings
from app.config import settings
from app.platform import onec_com

STANDARD_PATH = "/odata/standard.odata"
DEFAULT_TIMEOUT_S = 120.0
METADATA_TIMEOUT_S = 300.0
METADATA_TTL_S = 24 * 3600
PAGE_ROWS = 1000
MAX_ROWS = 200_000
SEARCH_LIMIT = 300
FALLBACK_HINT = "Сделай это через COM: onec_metadata, onec_describe, onec_query, onec_export."

KINDS: dict[str, str] = {
    "Catalog": "Справочник",
    "Document": "Документ",
    "DocumentJournal": "ЖурналДокументов",
    "Constant": "Константа",
    "ExchangePlan": "ПланОбмена",
    "ChartOfAccounts": "ПланСчетов",
    "ChartOfCalculationTypes": "ПланВидовРасчета",
    "ChartOfCharacteristicTypes": "ПланВидовХарактеристик",
    "InformationRegister": "РегистрСведений",
    "AccumulationRegister": "РегистрНакопления",
    "AccountingRegister": "РегистрБухгалтерии",
    "CalculationRegister": "РегистрРасчета",
    "BusinessProcess": "БизнесПроцесс",
    "Task": "Задача",
}
_ENGLISH_KIND = {russian.casefold(): english for english, russian in KINDS.items()}


class OneCODataError(RuntimeError):
    def __init__(self, message: str, *, fallback: bool = False) -> None:
        super().__init__(f"{message} {FALLBACK_HINT}" if fallback else message)
        self.fallback = fallback


def base_url() -> str:
    tool_settings.ensure_applied()
    raw = os.environ.get("ONEC_ODATA_URL", "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.endswith("/$metadata"):
        raw = raw[: -len("/$metadata")]
    return raw if raw.endswith(STANDARD_PATH) else f"{raw}{STANDARD_PATH}"


def _timeout() -> float:
    try:
        return max(5.0, float(os.environ.get("ONEC_ODATA_TIMEOUT") or DEFAULT_TIMEOUT_S))
    except ValueError:
        return DEFAULT_TIMEOUT_S


def _auth() -> tuple[str, str]:
    login = onec_com.user_login()
    password = tool_settings.orchestrator_value("ERP_PASSWORD")
    if not login or not password:
        raise OneCODataError("Нет пароля 1С текущего пользователя для OData.", fallback=True)
    return login, password


def status() -> dict[str, Any]:
    base = base_url()
    login = onec_com.user_login()
    error = ""
    if not base:
        error = "Не задан адрес OData (ONEC_ODATA_URL) в настройках платформы агентов."
    elif not login or not tool_settings.orchestrator_value("ERP_PASSWORD"):
        error = "Нет пароля 1С: выйдите из Оркестратора и войдите снова с паролем 1С."
    return {"url": base, "login": login, "ready": not error, "error": error, "metadata_cached": _index.loaded}


def _error_text(response: httpx.Response) -> str:
    try:
        error = response.json().get("odata.error") or {}
        message = error.get("message")
        text = message.get("value") if isinstance(message, dict) else message
        if text:
            return str(text)
    except (ValueError, AttributeError):
        pass
    return response.text.strip()[:500] or f"HTTP {response.status_code}"


def _get(url: str, timeout: float) -> httpx.Response:
    try:
        with httpx.Client(auth=_auth(), timeout=timeout, trust_env=False) as client:
            response = client.get(url, headers={"Accept": "application/json"})
    except httpx.TimeoutException as exc:
        raise OneCODataError(f"OData 1С не ответил за {int(timeout)} с.", fallback=True) from exc
    except httpx.HTTPError as exc:
        raise OneCODataError(f"OData 1С недоступен: {exc.__class__.__name__}.", fallback=True) from exc
    if response.status_code == 401:
        raise OneCODataError("OData 1С не принял учётную запись пользователя (нет доступа к OData).", fallback=True)
    if response.status_code == 403:
        raise OneCODataError(f"Нет прав на этот объект в OData: {_error_text(response)}.", fallback=True)
    return response


# -- индекс метаданных ----------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _short(type_name: str) -> str:
    inner = type_name[len("Collection(") : -1] if type_name.startswith("Collection(") else type_name
    return inner.rsplit(".", 1)[-1]


def _build_index(raw: bytes) -> dict[str, Any]:
    types: dict[str, dict[str, Any]] = {}
    sets: dict[str, str] = {}
    associations: dict[str, dict[str, str]] = {}
    functions: dict[str, list[dict[str, Any]]] = {}
    nav_pending: list[tuple[str, str, str, str]] = []
    for _event, element in ET.iterparse(BytesIO(raw), events=("end",)):
        tag = _local(element.tag)
        if tag in ("EntityType", "ComplexType"):
            name = element.get("Name") or ""
            props: list[list[str]] = []
            for child in element:
                child_tag = _local(child.tag)
                if child_tag == "Property":
                    props.append([child.get("Name") or "", child.get("Type") or ""])
                elif child_tag == "NavigationProperty":
                    relationship = _short(child.get("Relationship") or "")
                    nav_pending.append((name, child.get("Name") or "", relationship, child.get("ToRole") or ""))
            types[name] = {"props": props, "nav": []}
            element.clear()
        elif tag == "Association":
            associations[element.get("Name") or ""] = {
                end.get("Role") or "": _short(end.get("Type") or "") for end in element if _local(end.tag) == "End"
            }
            element.clear()
        elif tag == "EntitySet":
            sets[element.get("Name") or ""] = _short(element.get("EntityType") or "")
        elif tag == "FunctionImport" and element.get("IsBindable") == "true":
            params = [item.get("Name") or "" for item in element if _local(item.tag) == "Parameter"]
            bound = params.pop(0) if params else ""
            binding = next(
                (_short(item.get("Type") or "") for item in element if _local(item.tag) == "Parameter" and item.get("Name") == bound),
                "",
            )
            functions.setdefault(binding, []).append(
                {"name": element.get("Name") or "", "params": params, "returns": _short(element.get("ReturnType") or "")}
            )
            element.clear()
    for owner, name, relationship, role in nav_pending:
        target = associations.get(relationship, {}).get(role, "")
        if owner in types and name:
            types[owner]["nav"].append([name, target])
    return {"sets": sets, "types": types, "functions": functions}


class _Index:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, Any] | None = None
        self._base = ""

    @property
    def loaded(self) -> bool:
        return self._data is not None

    def _file(self, base: str) -> Path:
        digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:12]
        return Path(settings.platform_data_dir) / "onec_odata" / f"metadata-{digest}.json"

    def get(self) -> dict[str, Any]:
        base = base_url()
        if not base:
            raise OneCODataError("Не задан адрес OData (ONEC_ODATA_URL).", fallback=True)
        with self._lock:
            if self._data is not None and self._base == base:
                return self._data
            cache = self._file(base)
            if cache.is_file() and time.time() - cache.stat().st_mtime < METADATA_TTL_S:
                try:
                    self._data, self._base = json.loads(cache.read_text(encoding="utf-8")), base
                    return self._data
                except ValueError:
                    pass
            response = _get(f"{base}/$metadata", METADATA_TIMEOUT_S)
            if response.status_code >= 400:
                raise OneCODataError(f"OData 1С не отдал описание: {_error_text(response)}.", fallback=True)
            data = _build_index(response.content)
            if not data["sets"]:
                raise OneCODataError("В OData 1С не опубликован ни один объект.", fallback=True)
            cache.parent.mkdir(parents=True, exist_ok=True)
            temp = cache.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            temp.replace(cache)
            self._data, self._base = data, base
            return data


_index = _Index()


def _onec_name(entity_set: str) -> str:
    prefix, _, rest = entity_set.removesuffix("_RecordType").partition("_")
    return f"{KINDS[prefix]}.{rest}" if prefix in KINDS and rest else ""


def _set_name(name: str) -> str:
    """Имя набора OData из «Document_Х» или из полного имени 1С «Документ.Х»."""
    text = str(name or "").strip()
    kind, dot, rest = text.partition(".")
    if dot and kind.casefold() in _ENGLISH_KIND:
        return f"{_ENGLISH_KIND[kind.casefold()]}_{rest.replace('.', '_')}"
    return text


def entities(search: str = "", kind: str = "", limit: int = 50) -> dict[str, Any]:
    data = _index.get()
    wanted = kind.strip()
    prefix = _ENGLISH_KIND.get(wanted.casefold(), wanted)
    words = search.casefold().split()
    found = [
        name
        for name in data["sets"]
        if (not prefix or name.partition("_")[0] == prefix) and all(word in name.casefold() for word in words)
    ]
    found.sort(key=lambda name: (name.count("_"), len(name)))
    limit = max(1, min(int(limit or 50), SEARCH_LIMIT))
    return {
        "total": len(found),
        "items": [{"name": name, "onec": _onec_name(name)} for name in found[:limit]],
        "kinds": sorted({name.partition("_")[0] for name in data["sets"]}),
    }


def describe(name: str) -> dict[str, Any]:
    data = _index.get()
    entity_set = _set_name(name)
    if entity_set not in data["sets"]:
        raise OneCODataError(f"Объект «{name}» не опубликован в OData.", fallback=True)
    # Регистр: сам набор — наборы записей по регистратору, плоские записи с полями — в «_RecordType».
    records = f"{entity_set}_RecordType"
    shape_set = records if records in data["sets"] else entity_set
    shape = data["types"].get(data["sets"][shape_set], {"props": [], "nav": []})
    target_sets = {type_: set_ for set_, type_ in data["sets"].items()}
    fields = [{"name": prop, "type": kind.removeprefix("Edm.")} for prop, kind in shape["props"]]
    links = [{"name": nav, "target": target_sets.get(target, target)} for nav, target in shape["nav"]]
    virtual = []
    for owner in dict.fromkeys((entity_set, shape_set)):
        for function in data["functions"].get(data["sets"][owner], []):
            returns = data["types"].get(function["returns"], {"props": []})
            args = ",".join(f"{param}=…" for param in function["params"])
            virtual.append(
                {
                    "resource": f"{owner}/{function['name']}({args})",
                    "fields": [prop for prop, _kind in returns["props"]],
                }
            )
    related = sorted(
        other for other in data["sets"] if other.startswith(f"{entity_set}_") and not other.startswith(f"{records}_")
    )
    result: dict[str, Any] = {"name": entity_set, "onec": _onec_name(entity_set), "fields": fields}
    if shape_set != entity_set:
        result["records_set"] = shape_set
    if links:
        result["links"] = links
    if virtual:
        result["virtual_tables"] = virtual
        result["virtual_hint"] = "Параметры необязательны: Condition='…' — отбор, Dimensions='Склад,Номенклатура' — разрезы"
    if related:
        result["related_sets"] = related
    return result


# -- запрос ---------------------------------------------------------------------

_SAFE_PATH = "/()=',:$-_.~"
_SAFE_QUERY = "'(),/:$=-_.~*"


def _flatten(value: Any, prefix: str, out: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if "@" in key or key.startswith("odata."):
                continue
            _flatten(item, f"{prefix}.{key}" if prefix else key, out)
    elif isinstance(value, list):
        out[prefix] = json.dumps(value, ensure_ascii=False)[:2000] if value else ""
    else:
        out[prefix] = value


def query(
    resource: str,
    *,
    filter: str = "",
    select: str = "",
    expand: str = "",
    orderby: str = "",
    skip: int = 0,
    max_rows: int = 100,
) -> dict[str, Any]:
    base = base_url()
    if not base:
        raise OneCODataError("Не задан адрес OData (ONEC_ODATA_URL).", fallback=True)
    path = str(resource or "").strip().lstrip("/")
    if not path:
        raise OneCODataError("Укажите набор OData, например Catalog_Номенклатура или AccumulationRegister_Х/Balance()")
    entity_set = path.split("/", 1)[0].split("(", 1)[0]
    if _index.loaded and entity_set not in _index.get()["sets"]:
        raise OneCODataError(f"Набор «{entity_set}» не опубликован в OData.", fallback=True)
    limit = max(1, min(int(max_rows or 1), MAX_ROWS))
    options = {"$filter": filter, "$select": select, "$expand": expand, "$orderby": orderby}
    fixed = "&".join(f"{key}={quote(value.strip(), safe=_SAFE_QUERY)}" for key, value in options.items() if value and value.strip())
    url = f"{base}/{quote(path, safe=_SAFE_PATH)}"
    timeout = _timeout()
    records: list[dict[str, Any]] = []
    offset = max(0, int(skip or 0))
    wanted = limit + 1
    while len(records) < wanted:
        page = min(PAGE_ROWS, wanted - len(records))
        query_string = "&".join(part for part in ("$format=json", fixed, f"$top={page}", f"$skip={offset}" if offset else "") if part)
        response = _get(f"{url}?{query_string}", timeout)
        if response.status_code == 404:
            raise OneCODataError(f"OData: {_error_text(response)}.", fallback=True)
        if response.status_code >= 400:
            raise OneCODataError(f"OData отклонил запрос (HTTP {response.status_code}): {_error_text(response)}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise OneCODataError("OData вернул не JSON.", fallback=True) from exc
        items = payload.get("value") if isinstance(payload, dict) and "value" in payload else [payload]
        records.extend(item for item in items if isinstance(item, dict))
        offset += len(items)
        if len(items) < page:
            break
    truncated = len(records) > limit
    flat: list[dict[str, Any]] = []
    for record in records[:limit]:
        row: dict[str, Any] = {}
        _flatten(record, "", row)
        flat.append(row)
    columns: list[str] = []
    seen: set[str] = set()
    for row in flat:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    rows = [[row.get(column) for column in columns] for row in flat]
    return {"columns": columns, "rows": rows, "total": len(rows), "truncated": truncated}
