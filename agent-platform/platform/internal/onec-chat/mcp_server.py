"""MCP stdio-сервер чат-бота 1С: инструменты odata_* (OData) и onec_* (сеанс COM) платформы.

Протокол MCP stdio: одна JSON-RPC строка на сообщение. Данные — backend TurboTester
(TURBOTESTER_API_URL, /api/v1/platform/onec/*) под учётной записью пользователя Оркестратора,
только чтение. odata_* — быстрый путь через стандартный OData базы; onec_* — сеанс COM к erp_pm,
первое обращение подключается до полутора минут: раннер отдаёт инструменты агенту как customTools,
у них SDK не ограничивает длительность вызова.

odata_export и onec_export пишут файл сами — в папку results сессии (TURBOTESTER_SESSION_DIR).
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

PROTOCOL_OUT = sys.stdout.buffer
# Канал протокола должен оставаться чистым: случайный print уходит в stderr.
sys.stdout = sys.stderr

MAX_TEXT_CHARS = 60_000
QUERY_ROWS_DEFAULT = 200
QUERY_ROWS_MAX = 1000
EXPORT_ROWS_MAX = 200_000
PREVIEW_ROWS = 5
# Подключение к базе (до 240 с на стороне backend) плюс сам запрос (до 600 с) и запас.
CALL_TIMEOUT_S = 900.0
RESULTS_DIR = "results"
_send_lock = threading.Lock()
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$")
_BAD_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

_PARAMS_SCHEMA = {
    "type": "object",
    "description": (
        "Параметры запроса (&Имя): строка, число, true/false, дата строкой ГГГГ-ММ-ДД или ГГГГ-ММ-ДДTЧЧ:ММ:СС, "
        "список таких значений — для В (&Список)"
    ),
    "additionalProperties": True,
}

_CHART_SCHEMA = {
    "type": "object",
    "description": "Диаграмма на листе xlsx по колонкам результата",
    "properties": {
        "type": {"type": "string", "enum": ["bar", "line", "pie"], "default": "bar"},
        "category": {"type": "string", "description": "Колонка подписей (ось X)"},
        "values": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Колонки значений (для pie — первая)",
        },
        "title": {"type": "string"},
    },
    "required": ["category", "values"],
}

_ODATA_QUERY_PROPERTIES: dict[str, Any] = {
    "resource": {
        "type": "string",
        "description": (
            "Набор OData и при необходимости виртуальная таблица: Catalog_Номенклатура, "
            "Document_РеализацияТоваровУслуг_Товары, "
            "AccumulationRegister_ТоварыНаСкладах/Balance(Period=datetime'2026-11-01T00:00:00'), "
            "AccumulationRegister_ВыручкаИСебестоимостьПродаж/Turnovers(StartPeriod=datetime'…',EndPeriod=datetime'…'), "
            "InformationRegister_ЦеныНоменклатуры/SliceLast()"
        ),
    },
    "filter": {
        "type": "string",
        "description": (
            "$filter: Date ge datetime'2026-01-01T00:00:00' and Posted eq true, "
            "Контрагент_Key eq guid'…', substringof('Иванов', Description), Номенклатура/Description eq '…'"
        ),
    },
    "select": {"type": "string", "description": "$select: поля через запятую, у связей — Склад/Description"},
    "expand": {"type": "string", "description": "$expand: связи (links из odata_describe), чтобы получить Description вместо GUID"},
    "orderby": {"type": "string", "description": "$orderby: Date desc"},
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "check_access",
        "description": (
            "Проверить права текущего пользователя перед чтением через OData. "
            "Вызывай перед odata_query и odata_export, когда известно имя объекта. "
            "Перед dok_http отдельно можно не вызывать: он сам проверяет любой object и режет ответ HTTP. "
            "Перед onec_query и onec_export не вызывай: язык запросов COM применяет права сам. "
            "object — набор OData (Document_РеализацияТоваровУслуг) или полное имя (Документ.РеализацияТоваровУслуг). "
            "query — несколько объектов сразу, полными именами 1С. "
            "action=read для чтения и выгрузки, write — если просят изменить (чат всё равно только читает). "
            "allowed=false — OData не читай и скажи, что прав нет. "
            "rls=true — право есть только на allowed_values: добавь эти ссылки в $filter и не показывай остальные строки. "
            "card_restricted=true — карточку можно открыть только если в card_fields указан текущий пользователь "
            "(actor_refs). Это любое такое поле, не только поручения. Чужие карточки, их строки и файлы не читай. "
            "Для конкретной карточки передай ref (Ref_Key). "
            "confidential=true — грифы hidden_stamps пользователю закрыты. "
            "В $filter оставь только visible_stamps. Строки, карточки и файлы с закрытым грифом не читай."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object": {
                    "type": "string",
                    "description": "Набор OData или полное имя 1С, например Document_ТД_Поручения или Документ.ТД_Поручения",
                },
                "query": {
                    "type": "string",
                    "description": "Текст запроса 1С, если нужно проверить все объекты в нём",
                },
                "action": {"type": "string", "enum": ["read", "write"], "default": "read"},
                "ref": {
                    "type": "string",
                    "description": "Ref_Key карточки. Тогда проверяется, можно ли её открыть этому пользователю",
                },
            },
        },
    },
    {
        "name": "odata_entities",
        "description": (
            "OData 1С — основной и быстрый путь (доли секунды). Найти опубликованные наборы по словам из имени: "
            "Catalog_ (справочники), Document_ (документы и их табличные части Document_Х_Товары), "
            "AccumulationRegister_, InformationRegister_, AccountingRegister_ … "
            "kind — вид по-русски или по-английски (Документ / Document). Синонимов в OData нет — ищи по имени "
            "объекта конфигурации. Первый вызов после запуска может занять до минуты (загрузка схемы)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Слова из имени, например «ТоварыНаСкладах» или «реализация»"},
                "kind": {"type": "string", "description": "Вид объекта: Документ, Справочник, РегистрНакопления…"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 300, "default": 50},
            },
        },
    },
    {
        "name": "odata_describe",
        "description": (
            "Структура набора OData: fields (поля с типами; ссылки — Имя_Key с GUID), links (связи для $expand и "
            "путей вида Склад/Description), virtual_tables (Balance, Turnovers, BalanceAndTurnovers, SliceLast… "
            "с параметрами и полями результата), related_sets (табличные части, RecordType регистров). "
            "Принимает имя набора (Document_РеализацияТоваровУслуг) или полное имя 1С (Документ.РеализацияТоваровУслуг)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Имя набора OData или Вид.Имя"}},
            "required": ["name"],
        },
    },
    {
        "name": "odata_query",
        "description": (
            "Прочитать строки из OData 1С (только чтение). Вложенные поля связей приходят колонками "
            "«Склад.Description». Агрегатов в OData нет: считай по остаткам и оборотам виртуальных таблиц "
            "(Balance, Turnovers с параметром Dimensions/Condition) или выгрузи и посчитай сам. "
            f"max_rows — по умолчанию {QUERY_ROWS_DEFAULT}, не больше {QUERY_ROWS_MAX}; truncated=true — строк больше."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_ODATA_QUERY_PROPERTIES,
                "skip": {"type": "integer", "minimum": 0, "default": 0},
                "max_rows": {"type": "integer", "minimum": 1, "maximum": QUERY_ROWS_MAX, "default": QUERY_ROWS_DEFAULT},
            },
            "required": ["resource"],
        },
    },
    {
        "name": "odata_export",
        "description": (
            f"Выгрузить строки OData 1С целиком (до {EXPORT_ROWS_MAX}) в файл папки results: xlsx (по умолчанию, "
            "при желании с диаграммой) или csv (UTF-8, «;»). Возвращает путь к файлу, число строк и первые строки."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                **_ODATA_QUERY_PROPERTIES,
                "file_name": {"type": "string", "description": "Имя файла без пути, например «Остатки на складах»"},
                "format": {"type": "string", "enum": ["xlsx", "csv"], "default": "xlsx"},
                "sheet_name": {"type": "string", "description": "Имя листа xlsx"},
                "chart": _CHART_SCHEMA,
            },
            "required": ["resource", "file_name"],
        },
    },
    {
        "name": "onec_metadata",
        "description": (
            "Найти объекты базы 1С по названию: справочники, документы, регистры, перечисления, отчёты. "
            "search — слова из имени или синонима (все должны встретиться), kind — вид объекта по-русски "
            "(Справочник, Документ, РегистрНакопления, РегистрСведений, РегистрБухгалтерии, Перечисление…). "
            "Возвращает полные имена (Документ.РеализацияТоваровУслуг) с синонимами и список видов."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Слова для поиска, например «реализация товаров»"},
                "kind": {"type": "string", "description": "Вид объекта, например Документ"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 300, "default": 50},
            },
        },
    },
    {
        "name": "onec_describe",
        "description": (
            "Структура объекта 1С по полному имени (Документ.РеализацияТоваровУслуг, РегистрНакопления.ТоварыНаСкладах): "
            "стандартные реквизиты, реквизиты с типами, табличные части с колонками, измерения и ресурсы регистров, "
            "значения перечислений. Нужна, чтобы писать запрос по настоящим именам полей."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Полное имя объекта: Вид.Имя"}},
            "required": ["name"],
        },
    },
    {
        "name": "onec_query",
        "description": (
            "Выполнить запрос на языке запросов 1С (ВЫБРАТЬ … ИЗ …) и получить строки. Только чтение. "
            "Ссылки возвращаются представлением, даты — ISO-строкой, числа — числом. "
            f"max_rows — сколько строк вернуть (по умолчанию {QUERY_ROWS_DEFAULT}, не больше {QUERY_ROWS_MAX}); "
            "total — сколько строк дал запрос всего. Для больших выборок — onec_export."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Текст запроса 1С"},
                "params": _PARAMS_SCHEMA,
                "max_rows": {"type": "integer", "minimum": 1, "maximum": QUERY_ROWS_MAX, "default": QUERY_ROWS_DEFAULT},
            },
            "required": ["query"],
        },
    },
    {
        "name": "onec_export",
        "description": (
            f"Выгрузить результат запроса 1С целиком (до {EXPORT_ROWS_MAX} строк) в файл папки results: "
            "xlsx (по умолчанию; даты и числа — настоящими значениями, автофильтр, при желании диаграмма) "
            "или csv (UTF-8, разделитель «;» — открывается в Excel). Возвращает путь к файлу, число строк "
            "и первые строки для проверки."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Текст запроса 1С"},
                "params": _PARAMS_SCHEMA,
                "file_name": {"type": "string", "description": "Имя файла без пути, например «Продажи за май»"},
                "format": {"type": "string", "enum": ["xlsx", "csv"], "default": "xlsx"},
                "sheet_name": {"type": "string", "description": "Имя листа xlsx"},
                "chart": _CHART_SCHEMA,
            },
            "required": ["query", "file_name"],
        },
    },
    {
        "name": "dok_http",
        "description": (
            "Любое чтение 1С:Документооборот по HTTP. Сервис отвечает под служебной учёткой, "
            "поэтому инструмент сам вызывает check_access для object — какого угодно объекта — "
            "и отдаёт только то, что эта проверка оставляет текущему пользователю. "
            "Новый объект и новый читающий инструмент передаются сюда же, отдельная доработка не нужна. "
            "object — объект, который читаешь (Document_Х, Документ.Х, Задача.Х, Catalog_Х). "
            "tool — читающий инструмент onec.* (список или карточка). Запись, SQL и действия не вызываются. "
            "ref — Ref_Key карточки. file_id — её присоединённый файл: каталог файлов берётся из object, "
            "байты отдаются только если файл принадлежит ref и карточку можно открыть. "
            "Строка без признака этого пользователя в ответ не попадает. "
            "file_name — записать уже отобранную выборку в results (xlsx или csv)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "object": {
                    "type": "string",
                    "description": "Любой объект 1С: Document_Х, Документ.Х, Задача.Х, Catalog_Х",
                },
                "ref": {"type": "string", "description": "Ref_Key карточки, если читаешь одну карточку или её файл"},
                "file_id": {"type": "string", "description": "GUID присоединённого файла этой карточки"},
                "tool": {
                    "type": "string",
                    "description": "Читающий инструмент Constructor onec.*. Новое имя передаётся так же",
                },
                "arguments": {
                    "type": "object",
                    "description": "Аргументы tool. fio, пароль и токен не передавай: сессия берётся сама",
                },
                "file_name": {"type": "string", "description": "Если задано — выгрузить уже отобранные строки в results"},
                "format": {"type": "string", "enum": ["xlsx", "csv"], "default": "xlsx"},
                "sheet_name": {"type": "string"},
            },
            "required": ["object"],
        },
    },
]


def _log(text: str) -> None:
    print(f"[onec-mcp] {text}", file=sys.stderr, flush=True)


def _api_base() -> str:
    base = os.environ.get("TURBOTESTER_API_URL", "").strip().rstrip("/")
    if not base:
        raise RuntimeError("Платформа не передала TURBOTESTER_API_URL")
    return f"{base}/api/v1/platform/onec"


def _session_dir() -> Path:
    return Path(os.environ.get("TURBOTESTER_SESSION_DIR") or os.getcwd())


def _request(method: str, path: str, *, params: dict[str, Any] | None = None, payload: dict[str, Any] | None = None) -> Any:
    import httpx

    with httpx.Client(timeout=CALL_TIMEOUT_S, trust_env=False) as client:
        response = client.request(method, f"{_api_base()}{path}", params=params, json=payload)
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text[:1000]
        raise RuntimeError(str(detail or f"HTTP {response.status_code}"))
    return response.json()


def _result_text(result: Any) -> str:
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    if len(text) <= MAX_TEXT_CHARS:
        return text
    folder = _session_dir() / "tool_results"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"result_{len(list(folder.iterdir())) + 1}.json"
    target.write_text(text, encoding="utf-8")
    return json.dumps(
        {
            "result_file": str(target),
            "size_chars": len(text),
            "preview": text[:4000],
            "next_step": "Полный ответ в result_file. Читай его частями встроенным Read или выгрузи odata_export / onec_export.",
        },
        ensure_ascii=False,
    )


def _query(arguments: dict[str, Any], max_rows: int) -> dict[str, Any]:
    text = str(arguments.get("query") or "").strip()
    if not text:
        raise RuntimeError("Пустой текст запроса")
    params = arguments.get("params") if isinstance(arguments.get("params"), dict) else {}
    return _request("POST", "/query", payload={"query": text, "params": params, "max_rows": max_rows})


def _metadata(arguments: dict[str, Any]) -> Any:
    limit = int(arguments.get("limit") or 50)
    return _request(
        "GET",
        "/metadata",
        params={"search": str(arguments.get("search") or ""), "kind": str(arguments.get("kind") or ""), "limit": limit},
    )


def _describe(arguments: dict[str, Any]) -> Any:
    name = str(arguments.get("name") or "").strip()
    if not name:
        raise RuntimeError("Укажите полное имя объекта: Вид.Имя")
    return _request("GET", "/describe", params={"name": name})


def _run_query(arguments: dict[str, Any]) -> Any:
    max_rows = max(1, min(int(arguments.get("max_rows") or QUERY_ROWS_DEFAULT), QUERY_ROWS_MAX))
    return _query(arguments, max_rows)


def _file_path(name: str, extension: str) -> Path:
    stem = _BAD_NAME_RE.sub("_", Path(str(name or "").strip()).stem).strip(" .") or "Выгрузка 1С"
    folder = _session_dir() / RESULTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}.{extension}"
    number = 2
    while target.exists():
        target = folder / f"{stem} ({number}).{extension}"
        number += 1
    return target


def _cell(value: Any) -> Any:
    if isinstance(value, str) and _ISO_DATE_RE.match(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def _write_csv(target: Path, columns: list[str], rows: list[list[Any]]) -> None:
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if value is None else value for value in row])


def _add_chart(sheet: Any, chart_spec: dict[str, Any], columns: list[str], row_count: int) -> str:
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference

    if row_count == 0:
        return "диаграмма не построена: нет строк"
    category = str(chart_spec.get("category") or "")
    values = [str(item) for item in chart_spec.get("values") or []]
    missing = [name for name in [category, *values] if name not in columns]
    if not category or not values or missing:
        return f"диаграмма не построена: нет колонок {', '.join(missing) or 'category/values'}; есть {', '.join(columns)}"
    kind = str(chart_spec.get("type") or "bar")
    chart = {"line": LineChart, "pie": PieChart}.get(kind, BarChart)()
    chart.title = str(chart_spec.get("title") or "") or None
    chart.width, chart.height = 24, 12
    if kind == "pie":
        values = values[:1]
    for name in values:
        column = columns.index(name) + 1
        chart.add_data(Reference(sheet, min_col=column, min_row=1, max_row=row_count + 1), titles_from_data=True)
    category_column = columns.index(category) + 1
    chart.set_categories(Reference(sheet, min_col=category_column, min_row=2, max_row=row_count + 1))
    anchor = sheet.cell(row=2, column=len(columns) + 2).coordinate
    sheet.add_chart(chart, anchor)
    return "диаграмма добавлена"


def _write_xlsx(target: Path, columns: list[str], rows: list[list[Any]], sheet_name: str, chart_spec: Any) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    book = Workbook()
    sheet = book.active
    sheet.title = (_BAD_NAME_RE.sub("_", sheet_name).replace("[", "(").replace("]", ")").strip() or "Данные")[:31]
    sheet.append(columns)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    widths = [len(str(name)) for name in columns]
    # Колонка дат с временем, если хоть одно значение не в полночь.
    with_time: dict[int, bool] = {}
    for row in rows:
        values = [_cell(value) for value in row]
        sheet.append(values)
        for index, value in enumerate(values[: len(widths)]):
            widths[index] = max(widths[index], min(len(str(value)) if value is not None else 0, 60))
            if isinstance(value, datetime):
                with_time[index] = with_time.get(index, False) or bool(value.hour or value.minute or value.second)
    for index, timed in with_time.items():
        for (cell,) in sheet.iter_rows(min_row=2, min_col=index + 1, max_col=index + 1):
            if isinstance(cell.value, datetime):
                cell.number_format = "DD.MM.YYYY HH:MM" if timed else "DD.MM.YYYY"
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = max(8, width + 2)
    sheet.freeze_panes = "A2"
    if columns:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    note = _add_chart(sheet, chart_spec, columns, len(rows)) if isinstance(chart_spec, dict) else ""
    book.save(target)
    return note


def _check_access(arguments: dict[str, Any]) -> Any:
    return _request(
        "POST",
        "/access",
        payload={
            "object": str(arguments.get("object") or ""),
            "query": str(arguments.get("query") or ""),
            "action": str(arguments.get("action") or "read"),
            "ref": str(arguments.get("ref") or ""),
        },
    )


def _odata_entities(arguments: dict[str, Any]) -> Any:
    return _request(
        "GET",
        "/odata/entities",
        params={
            "search": str(arguments.get("search") or ""),
            "kind": str(arguments.get("kind") or ""),
            "limit": int(arguments.get("limit") or 50),
        },
    )


def _odata_describe(arguments: dict[str, Any]) -> Any:
    name = str(arguments.get("name") or "").strip()
    if not name:
        raise RuntimeError("Укажите имя набора OData, например Document_РеализацияТоваровУслуг")
    return _request("GET", "/odata/describe", params={"name": name})


def _odata_fetch(arguments: dict[str, Any], max_rows: int) -> dict[str, Any]:
    resource = str(arguments.get("resource") or "").strip()
    if not resource:
        raise RuntimeError("Укажите набор OData в resource")
    payload: dict[str, Any] = {"resource": resource, "max_rows": max_rows, "skip": int(arguments.get("skip") or 0)}
    for key in ("filter", "select", "expand", "orderby"):
        payload[key] = str(arguments.get(key) or "")
    return _request("POST", "/odata/query", payload=payload)


def _odata_query(arguments: dict[str, Any]) -> Any:
    max_rows = max(1, min(int(arguments.get("max_rows") or QUERY_ROWS_DEFAULT), QUERY_ROWS_MAX))
    return _odata_fetch(arguments, max_rows)


def _export(arguments: dict[str, Any]) -> dict[str, Any]:
    return _write_export(arguments, _query(arguments, EXPORT_ROWS_MAX))


def _odata_export(arguments: dict[str, Any]) -> dict[str, Any]:
    return _write_export(arguments, _odata_fetch(arguments, EXPORT_ROWS_MAX))


def _dok_http(arguments: dict[str, Any]) -> Any:
    import base64

    raw_args = arguments.get("arguments")
    data = _request(
        "POST",
        "/dok/http",
        payload={
            "object": str(arguments.get("object") or ""),
            "ref": str(arguments.get("ref") or ""),
            "file_id": str(arguments.get("file_id") or ""),
            "tool": str(arguments.get("tool") or ""),
            "arguments": raw_args if isinstance(raw_args, dict) else {},
        },
    )
    if not isinstance(data, dict):
        raise RuntimeError("Документооборот вернул пустой ответ")
    encoded = str(data.pop("content_base64", "") or "")
    if encoded and data.get("allowed") is not False:
        try:
            content = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise RuntimeError("Файл документооборота пришёл повреждённым") from exc
        target = _save_named(str(data.get("filename") or "Файл"), content)
        return {
            "file": str(target),
            "name": target.name,
            "ref": data.get("ref"),
            "object": data.get("object"),
            "user": data.get("user"),
        }
    if data.get("allowed") is False or not str(arguments.get("file_name") or "").strip():
        return data
    exported = _write_export(arguments, data)
    exported["user"] = data.get("user")
    exported["note"] = data.get("note")
    exported["object"] = data.get("object")
    return exported


def _save_named(name: str, content: bytes) -> Path:
    clean = _BAD_NAME_RE.sub("_", Path(str(name or "")).name).strip(" .") or "Файл"
    folder = _session_dir() / RESULTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / clean
    number = 2
    while target.exists():
        target = folder / f"{Path(clean).stem} ({number}){Path(clean).suffix}"
        number += 1
    target.write_bytes(content)
    return target


def _write_export(arguments: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    columns = [str(name) for name in data.get("columns") or []]
    rows = data.get("rows") or []
    extension = "csv" if str(arguments.get("format") or "xlsx").lower() == "csv" else "xlsx"
    target = _file_path(str(arguments.get("file_name") or ""), extension)
    note = ""
    if extension == "csv":
        _write_csv(target, columns, rows)
    else:
        note = _write_xlsx(target, columns, rows, str(arguments.get("sheet_name") or ""), arguments.get("chart"))
    result: dict[str, Any] = {
        "file": str(target),
        "name": target.name,
        "rows": len(rows),
        "total": data.get("total"),
        "columns": columns,
        "preview": rows[:PREVIEW_ROWS],
    }
    if data.get("truncated"):
        result["warning"] = f"Запрос дал {data.get('total')} строк, выгружены первые {len(rows)}. Сузьте отбор."
    if note:
        result["chart"] = note
    return result


HANDLERS = {
    "check_access": _check_access,
    "odata_entities": _odata_entities,
    "odata_describe": _odata_describe,
    "odata_query": _odata_query,
    "odata_export": _odata_export,
    "onec_metadata": _metadata,
    "onec_describe": _describe,
    "onec_query": _run_query,
    "onec_export": _export,
    "dok_http": _dok_http,
}


def _call_in_background(request_id: Any, name: str, arguments: dict[str, Any]) -> None:
    """Каждый вызов — в своём потоке: цикл протокола отвечает на ping, пока идёт долгий запрос к 1С."""

    def run() -> None:
        handler = HANDLERS.get(name)
        try:
            if handler is None:
                ok, text = False, f"Неизвестный инструмент: {name}"
            else:
                ok, text = True, _result_text(handler(arguments))
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            ok, text = False, str(exc) or exc.__class__.__name__
        _reply(request_id, {"content": [{"type": "text", "text": text}], "isError": not ok})

    threading.Thread(target=run, name=f"call-{name}", daemon=True).start()


def _send(payload: dict[str, Any]) -> None:
    with _send_lock:
        PROTOCOL_OUT.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        PROTOCOL_OUT.flush()


def _reply(request_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": request_id, "result": result})


def _fail(request_id: Any, text: str, code: int = -32000) -> None:
    _send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": text}})


def _preload() -> None:
    # На Windows загрузка DLL numpy (её тянет openpyxl) из потока вызова зависает навсегда, пока главный
    # поток стоит в чтении stdin, — поэтому библиотеки грузятся здесь, до цикла протокола.
    import httpx  # noqa: F401
    import openpyxl  # noqa: F401
    from openpyxl.chart import BarChart  # noqa: F401


def main() -> int:
    _preload()
    _log(f"инструментов 1С: {len(TOOLS)}")
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        method = str(message.get("method") or "")
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if method == "initialize":
            _reply(
                request_id,
                {
                    "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "onec-chat", "version": "1.0.0"},
                },
            )
        elif method.startswith("notifications/"):
            continue
        elif method == "ping":
            _reply(request_id, {})
        elif method == "tools/list":
            _reply(request_id, {"tools": TOOLS})
        elif method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            _call_in_background(request_id, name, arguments)
        elif request_id is not None:
            _fail(request_id, f"Unknown method: {method}", code=-32601)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
