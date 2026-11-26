"""Внешний вид карточки служебной записки: набор блоков зависит от темы."""

from __future__ import annotations

import re
from typing import Any

_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_EMPTY_GUID = "00000000-0000-0000-0000-000000000000"
_DAY_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?")
_MAX_ROWS = 40

_DIRECTIONS = {
    "ПрочиеВнутренние": "Прочие внутренние",
    "УправлениеДелами": "Управление делами",
    "ОперационныйДиректор": "Операционный директор",
    "ФинансовыйДиректор": "Финансовый директор",
    "КоммерческийДиректор": "Коммерческий директор",
    "РевизионнаяКомиссия": "Ревизионная комиссия",
    "ДиректорПоПроизводству": "Директор по производству",
    "НачальникСервиснойСлужбы": "Начальник сервисной службы",
    "ДиректорГлавныйКонструктор": "Директор — главный конструктор",
    "ДиректорНПО": "Директор НПО",
    "ТехническийДиректор": "Технический директор",
    "ДиректорПроизводства2": "Директор производства",
    "ЗаместительДиректораПоЭкономическойБезопасности": "Зам. директора по экономической безопасности",
    "ИсполнительныйДиректор": "Исполнительный директор",
}

_TYPE_TITLES = {
    "Document_ТД_ВходящаяКорреспонденция": "Входящая корреспонденция",
    "Document_ТД_СлужебнаяЗаписка": "Служебная записка",
    "Document_ТД_КартаЗаказаUFG": "Карта заказа",
    "Document_ЗаказПоставщику": "Заказ поставщику",
    "Document_ТД_ЗаявкаОПотребностиРынка": "Заявка о потребности рынка",
    "Document_ЗаказКлиента": "Заказ клиента",
    "Document_ПлановаяКалькуляция": "Плановая калькуляция",
    "Document_УстановкаЦенНоменклатуры": "Установка цен",
    "Catalog_CRM_Помещения": "Помещение",
}

_NAV_ENTITY = {
    "Организация": "Catalog_Организации",
    "Подразделение": "Catalog_СтруктураПредприятия",
    "Ответственный": "Catalog_Пользователи",
    "ГрифДоступа": "Catalog_ТД_ГрифыДоступа",
    "Приоритет": "Catalog_Приоритеты",
    "Проект": "Catalog_Проекты",
    "ИсполнительУД": "Catalog_Пользователи",
    "РуководительСовещания": "Catalog_Пользователи",
    "УстановкаЦен": "Document_УстановкаЦенНоменклатуры",
    "УТО_ПодразделениеТендер": "Catalog_СтруктураПредприятия",
    "МестоПроведенияСовещанияФакт": "Catalog_CRM_Помещения",
    "Участник": "Catalog_ФизическиеЛица",
    "Принял": "Catalog_Пользователи",
    "Разместил": "Catalog_Пользователи",
    "Номенклатура": "Catalog_Номенклатура",
    "АрхивныйДокумент": "Catalog_ТД_АрхивныеДокументы",
}

# key, label, kind. kind: nav | text | plain | day | bool | choice | money | composite
_COMMON = [
    ("Организация", "Организация", "nav"),
    ("Подразделение", "Подразделение", "nav"),
    ("Ответственный", "От кого", "nav"),
    ("Направление", "Кому", "choice"),
    ("ГрифДоступа", "Гриф доступа", "nav"),
    ("СрокИсполнения", "Срок исполнения", "day"),
    ("Проект", "Проект", "nav"),
    ("Приоритет", "Приоритет", "nav"),
    ("ДокументОснование", "Основание", "composite"),
    ("Комментарий", "Комментарий", "text"),
]

_MEETING = [
    ("ВидСовещания", "Вид", "text"),
    ("ТемаСовещания", "Тема совещания", "text"),
    ("ЖелаемаяДатаПроведенияСовещания", "Желаемая дата", "day"),
    ("МестоПроведенияСовещания", "Место", "composite"),
    ("РуководительСовещания", "Руководитель", "nav"),
    ("ЦельПланаСовещания", "Цель", "text"),
    ("ДатаПроведенияСовещания", "Дата проведения", "day"),
    ("ВремяНачалаСовещания", "Начало", "day"),
    ("ВремяОкончанияСовещания", "Окончание", "day"),
    ("МестоПроведенияСовещанияФакт", "Место, факт", "nav"),
    ("ВремяНачалаСовещанияФакт", "Начало, факт", "day"),
    ("ВремяОкончанияСовещанияФакт", "Окончание, факт", "day"),
    ("КоличествоПереносов", "Переносов", "plain"),
    ("ИсторияПереносов", "История переносов", "text"),
    ("УтвержденоНачальникомУД", "Утверждено начальником УД", "bool"),
    ("ИсполнительУД", "Исполнитель УД", "nav"),
    ("ДатаИсполненияУД", "Исполнено УД", "day"),
]

_TENDER = [
    ("УТО_НомерТендера", "Номер тендера", "text"),
    ("УТО_НаименованиеТендера", "Наименование", "text"),
    ("УТО_Заказчик", "Заказчик", "text"),
    ("УТО_ПредметЗакупки", "Предмет закупки", "text"),
    ("УТО_Лот", "Лот", "plain"),
    ("УТО_Площадка", "Площадка", "composite"),
    ("УТО_ПодразделениеТендер", "Подразделение", "nav"),
    ("УТО_ДатаОграниченияПодачиЗаявки", "Ограничение подачи", "day"),
    ("УТО_ДатаПодведенияИтогов", "Подведение итогов", "day"),
    ("УТО_ДатаТендера", "Дата тендера", "day"),
    ("УТО_ДатаДозапроса", "Дозапрос", "day"),
    ("УТО_ДатаПереторгов", "Переторжка", "day"),
    ("ДатаПодачиТендера", "Подача", "day"),
    ("ДатаРезультатаТендера", "Результат, дата", "day"),
    ("СрокПоставки", "Срок поставки", "text"),
    ("УТО_СрокОплаты", "Срок оплаты", "composite"),
    ("УТО_УсловияОплаты", "Условия оплаты", "composite"),
    ("УТО_ТипОборудованияТКП", "Тип оборудования", "text"),
    ("УТО_СуммаНМЦ", "НМЦ", "money"),
    ("УТО_СуммаТКПТендера", "Сумма ТКП", "money"),
    ("УТО_ОкончательноеЦеновоеПредложение", "Окончательная цена", "money"),
    ("УТО_ЭтапТендера", "Этап", "text"),
    ("УТО_РезультатТендера", "Результат", "plain"),
    ("УТО_РешениеТендерногоКомитета", "Решение комитета", "text"),
    ("УТО_КомментарийТендерногоАналитика", "Комментарий аналитика", "text"),
    ("УТО_КомментарийПоРезультатуТендера", "Комментарий по результату", "text"),
    ("НаправленПроцессНаЗаполнениеПравойЧастиТендера", "Правая часть тендера", "bool"),
    ("УТО_БезИтогов", "Без итогов", "bool"),
]

_PRICES = [
    ("ИзменениеЦенСогласованоСФинДиректором", "Согласовано с фин. директором", "choice"),
    ("ПринятоРешениеПоИзменениюЦен", "Решение принято", "choice"),
    ("УстановкаЦен", "Установка цен", "nav"),
]

_GPH = [
    ("ТиповойДоговор", "Типовой договор", "choice"),
    ("СуммаДоговораГПХ", "Сумма", "money"),
]

_ARCHIVE_OUT = [
    ("ДатаВозврата", "Дата возврата", "day"),
    ("ОснованиеДляПолученияДокументаВоВременноеПользование", "Основание выдачи", "text"),
    ("КоличествоДокументовИтого", "Документов", "plain"),
    ("КоличествоЛистовИтого", "Листов", "plain"),
]

_ARCHIVE_IN = [
    ("КоличествоДокументовИтого", "Документов", "plain"),
    ("КоличествоЛистовИтого", "Листов", "plain"),
]

_PARTICIPANTS = [
    ("Участник", "Участник", "nav"),
    ("РольНаСовещании", "Роль", "composite"),
]
_PLAN = [
    ("Пункт", "Пункт", "text"),
    ("Задача", "Задача", "composite"),
    ("Детализация", "Детализация", "text"),
    ("Комментарий", "Комментарий", "text"),
]
_PRICE_ROWS = [
    ("Номенклатура", "Номенклатура", "nav"),
    ("ДействующаяЦена", "Действующая", "money"),
    ("НоваяЦена", "Новая", "money"),
    ("ОтклонениеПоЦене", "Отклонение", "money"),
    ("Лимит", "Лимит", "money"),
    ("ПревышениеЛимита", "Превышение, %", "money"),
    ("ПревышениеЛимитаВРублях", "Превышение, руб.", "money"),
    ("Комментарий", "Комментарий", "text"),
    ("Отменено", "Отменено", "bool"),
]
_OPIS = [
    ("Индекс", "Индекс", "text"),
    ("ДатаДокумента", "Дата", "day"),
    ("НомерДокумента", "Номер", "text"),
    ("НаименованиеДокумента", "Наименование", "composite"),
    ("ТипДокумента", "Тип", "composite"),
    ("ПериодДействия", "Период", "text"),
    ("КоличествоЛистов", "Листов", "plain"),
    ("ВариантДокументирования", "Вариант", "text"),
    ("МестоХранения", "Место хранения", "text"),
    ("Принял", "Принял", "nav"),
    ("Разместил", "Разместил", "nav"),
]
_ISSUE = [
    ("АрхивныйДокумент", "Документ", "nav"),
    ("КоличествоЛистов", "Листов", "plain"),
    ("МестоХранения", "Место хранения", "text"),
    ("ПериодДействия", "Период", "text"),
    ("Выдан", "Выдан", "bool"),
    ("ДатаВыдачи", "Дата выдачи", "day"),
]
_ERRORS = [
    ("КодНоменклатуры", "Код", "text"),
    ("Номенклатура", "Номенклатура", "composite"),
    ("ОписаниеОшибки", "Ошибка", "composite"),
    ("Комментарий", "Комментарий", "text"),
    ("Отмена", "Отмена", "bool"),
]
_TENDER_DOCS = [
    ("Документ", "Документ", "text"),
    ("СсылкаНаЗагрузку", "Ссылка", "text"),
]

# title, fields, tables as (key, title, columns)
_LAYOUTS: dict[str, tuple[str, list, list]] = {
    "meeting": ("Совещание", _MEETING, [
        ("СписокУчастников", "Участники", _PARTICIPANTS),
        ("ПланСовещания", "План совещания", _PLAN),
    ]),
    "tender": ("Тендер", _TENDER, [
        ("УТО_Документация", "Документация", _TENDER_DOCS),
    ]),
    "prices": ("Изменение цен", _PRICES, [
        ("НоменклатураДляИзмененияЦен", "Номенклатура", _PRICE_ROWS),
    ]),
    "project_price": ("Проектная цена", [], [
        ("НоменклатураДляИзмененияЦен", "Номенклатура", _PRICE_ROWS),
    ]),
    "explosion": ("Ошибки разузлования", [], [
        ("ТаблицаОшибокРазузлования", "Ошибки", _ERRORS),
    ]),
    "archive_in": ("Сдача в архив", _ARCHIVE_IN, [
        ("Опись", "Опись", _OPIS),
    ]),
    "archive_out": ("Выдача из архива", _ARCHIVE_OUT, [
        ("ВыдачаДокументовИзАрхива", "Документы", _ISSUE),
    ]),
    "gph": ("Договор ГПХ", _GPH, []),
    "plain": ("", [], []),
}

_BY_PREDEFINED = {
    "ОрганизацияСовещаний": "meeting",
    "ЗапросДокументовПоТендеру": "tender",
    "ИзменениеЦенКомплектующих": "prices",
    "РегламентноеИзменениеПроектнойЦены": "project_price",
    "ИсправлениеОшибокРазузлования": "explosion",
    "СдачаДокументовВАрхив": "archive_in",
    "ВыдачаДокументовИзАрхива": "archive_out",
    "ЗаключениеДоговораГПХ": "gph",
}

_BY_TITLE = {
    "организация совещаний": "meeting",
    "запрос документов по тендеру": "tender",
    "изменение цен комплектующих": "prices",
    "изменение цен комплектующих (продукции)": "prices",
    "регламентное изменение проектной цены": "project_price",
    "исправление ошибок разузлования": "explosion",
    "сдача документов в архив": "archive_in",
    "выдача документов из архива": "archive_out",
    "заключение договора гпх": "gph",
}


def layout_id(description: str, predefined: str = "") -> str:
    if predefined in _BY_PREDEFINED:
        return _BY_PREDEFINED[predefined]
    title = _norm(description)
    if title in _BY_TITLE:
        return _BY_TITLE[title]
    if title.startswith("изменение цен комплектующих"):
        return "prices"
    return "plain"


def memo_ref_buckets(row: dict[str, Any], *, description: str = "", predefined: str = "") -> dict[str, set[str]]:
    """Ссылки, которым нужно имя: сущность 1С → набор Ref_Key."""
    buckets: dict[str, set[str]] = {}
    layout = layout_id(description, predefined)
    _, fields, tables = _LAYOUTS[layout]
    specs = [*_COMMON, *fields]
    for key, _label, kind in specs:
        _collect(buckets, row, key, kind)
    for table_key, _title, columns in tables:
        for line in row.get(table_key) or []:
            if isinstance(line, dict):
                for key, _label, kind in columns:
                    _collect(buckets, line, key, kind)
    return buckets


def present_memo(
    row: dict[str, Any],
    names: dict[str, str],
    *,
    description: str = "",
    predefined: str = "",
) -> dict[str, Any]:
    layout = layout_id(description, predefined)
    title, fields, tables = _LAYOUTS[layout]
    sections: list[dict[str, Any]] = []
    own = _fields(row, names, fields)
    if own:
        sections.append({"title": title, "fields": own})
    common = _fields(row, names, _COMMON)
    if common:
        sections.append({"title": "Реквизиты", "fields": common})
    shown = []
    for key, table_title, columns in tables:
        table = _table(row, names, key, table_title, columns)
        if table:
            shown.append(table)
    return {"layout": layout, "sections": sections, "tables": shown}


def _norm(value: str) -> str:
    text = value.lower().replace("ё", "е")
    text = text.replace("(регл.)", " ")
    return re.sub(r"\s+", " ", text).strip()


def _text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    text = str(value).strip()
    if not text or text.startswith("0001-01-01") or text == _EMPTY_GUID:
        return ""
    return text


def _bool(value: Any) -> bool:
    return value is True or str(value).strip().lower() == "true"


def _entity_of(type_name: str) -> str:
    name = type_name.removeprefix("StandardODATA.")
    if name.startswith(("Catalog_", "Document_")):
        return name
    return ""


def _guid(row: dict[str, Any], key: str) -> str:
    direct = _text(row.get(f"{key}_Key"))
    if _GUID_RE.match(direct):
        return direct
    raw = _text(row.get(key))
    return raw if _GUID_RE.match(raw) else ""


def _named(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    if isinstance(value, dict):
        return _text(value.get("Description") or value.get("Наименование") or value.get("Number"))
    return ""


def _collect(buckets: dict[str, set[str]], row: dict[str, Any], key: str, kind: str) -> None:
    if _named(row, key):
        return
    if kind == "nav":
        entity = _NAV_ENTITY.get(key, "")
        guid = _guid(row, key)
    elif kind == "composite":
        entity = _entity_of(_text(row.get(f"{key}_Type")))
        guid = _guid(row, key)
    else:
        return
    if entity and guid:
        buckets.setdefault(entity, set()).add(guid)


def _day(value: Any) -> str:
    text = _text(value)
    match = _DAY_RE.search(text)
    if not match:
        return text
    year, month, day, hours, minutes = match.groups()
    if hours and minutes and (hours, minutes) != ("00", "00"):
        return f"{day}.{month}.{year} {hours}:{minutes}"
    return f"{day}.{month}.{year}"


def _money(value: Any) -> str:
    text = _text(value).replace(" ", "").replace(",", ".")
    if text in {"", "0", "0.0"}:
        return ""
    try:
        number = float(text)
    except ValueError:
        return _text(value)
    if number == 0:
        return ""
    formatted = f"{number:,.2f}".replace(",", " ").replace(".", ",")
    return formatted[:-3] if formatted.endswith(",00") else formatted


def _plain(value: Any) -> str:
    text = _text(value)
    return "" if text in {"0", "0.0"} else text


def _value(row: dict[str, Any], names: dict[str, str], key: str, kind: str) -> str:
    if kind == "nav":
        ready = _named(row, key)
        if ready and key == "УстановкаЦен" and not ready.startswith("№"):
            return f"№ {ready}"
        if ready:
            return ready
        return names.get(_guid(row, key), "")
    if kind == "composite":
        return _composite(row, names, key)
    if kind == "choice":
        if key == "Направление":
            raw = _text(row.get(key))
            return _DIRECTIONS.get(raw, raw)
        return "Да" if _bool(row.get(key)) else "Нет"
    if kind == "bool":
        return "Да" if _bool(row.get(key)) else ""
    if kind == "day":
        return _day(row.get(key))
    if kind == "money":
        return _money(row.get(key))
    if kind == "plain":
        return _plain(row.get(key))
    return _text(row.get(key))


def _composite(row: dict[str, Any], names: dict[str, str], key: str) -> str:
    ready = _named(row, key)
    if ready:
        return ready
    text = _text(row.get(key))
    if not text:
        return ""
    entity = _entity_of(_text(row.get(f"{key}_Type")))
    if _GUID_RE.match(text):
        label = names.get(text, "")
        title = _TYPE_TITLES.get(entity, "")
        if title and label:
            return f"{title} {label}" if label.startswith("№") else f"{title}, {label}"
        return label or title
    return "" if text in {"0", "0.0"} else text


def _fields(row: dict[str, Any], names: dict[str, str], specs: list[tuple[str, str, str]]) -> list[dict[str, str]]:
    fields = []
    for key, label, kind in specs:
        value = _value(row, names, key, kind)
        if value:
            fields.append({"key": key, "label": label, "value": value, "type": "day" if kind == "day" else "text"})
    return fields


def _table(
    row: dict[str, Any],
    names: dict[str, str],
    key: str,
    title: str,
    columns: list[tuple[str, str, str]],
) -> dict[str, Any] | None:
    lines = [line for line in (row.get(key) or []) if isinstance(line, dict)]
    filled: list[list[str]] = []
    used = [False] * len(columns)
    for line in lines:
        cells = [_value(line, names, column[0], column[2]) for column in columns]
        if not any(cells):
            continue
        for index, cell in enumerate(cells):
            used[index] = used[index] or bool(cell)
        filled.append(cells)
    if not filled:
        return None
    kept = [index for index, show in enumerate(used) if show]
    visible = filled[:_MAX_ROWS]
    return {
        "key": key,
        "title": title,
        "columns": [{"key": columns[index][0], "label": columns[index][1]} for index in kept],
        "rows": [[line[index] for index in kept] for line in visible],
        "more": max(0, len(filled) - _MAX_ROWS),
    }
