"""Ознакомительный реестр поручений ПСД из Excel секретаря РК.

В журнал НПО (серия АСТ) эти строки не пишутся. Берутся только номера,
которые начинаются с АВЦБ (Авион), ИЦЦБ (ИТЦ) и ГКЦБ (Авион ГК).
Номера серии АСТ и те, что уже есть в загруженном журнале НПО, пропускаются.
"""

from __future__ import annotations

import re
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app.config import settings

TRACKED_SERIES: tuple[tuple[str, str, str], ...] = (
    ("АВЦБ", "avion", "Авион"),
    ("ИЦЦБ", "itc", "ИТЦ"),
    ("ГКЦБ", "gk", "Авион ГК"),
)
_NPO_PREFIXES = ("АСТ", "НП")
_LATIN_TO_CYRILLIC = str.maketrans(
    {
        "A": "А",
        "B": "В",
        "C": "С",
        "E": "Е",
        "H": "Н",
        "K": "К",
        "M": "М",
        "O": "О",
        "P": "Р",
        "T": "Т",
        "X": "Х",
        "Y": "У",
    }
)
_HEADER_FIELDS = (
    ("id", "id"),
    ("источник", "source"),
    ("дата решения", "decided"),
    ("поручение", "topic"),
    ("заказчик", "customer"),
    ("владелец", "owner"),
    ("срок", "due"),
    ("приоритет", "priority"),
    ("статус", "status"),
    ("риск", "risk"),
    ("ссылка", "link"),
    ("комментарий", "comment"),
)
_DATE_IN_TEXT = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{2,4})")
_cache_lock = threading.Lock()
_cache: tuple[str, int, float, dict[str, Any]] | None = None


class PsdRegistryError(Exception):
    pass


def canonical_number(value: str) -> str:
    compact = "".join(str(value or "").split()).upper()
    return compact.translate(_LATIN_TO_CYRILLIC)


def series_of(number: str) -> tuple[str, str] | None:
    key = canonical_number(number)
    if not key or key.startswith(_NPO_PREFIXES):
        return None
    for prefix, source, organization in TRACKED_SERIES:
        if key.startswith(prefix):
            return source, organization
    return None


def _flat(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    return " ".join(str(value or "").replace("\n", " ").split())


def _header_key(value: Any) -> str:
    return " ".join(str(value or "").replace("\n", " ").replace("ё", "е").split()).casefold()


def _plausible_date(day: int, month: int, year: int) -> date | None:
    if year < 100:
        year += 2000
    if year < 2020 or year > 2035:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _decision_day(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    match = _DATE_IN_TEXT.search(_flat(value))
    if not match:
        return ""
    parsed = _plausible_date(*(int(part) for part in match.groups()))
    return parsed.isoformat() if parsed else ""


def _current_due(value: Any) -> tuple[str, str]:
    if isinstance(value, datetime):
        return value.date().isoformat(), value.strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.isoformat(), value.strftime("%d.%m.%Y")
    text = _flat(value)
    found: list[date] = []
    for day, month, year in _DATE_IN_TEXT.findall(text):
        parsed = _plausible_date(int(day), int(month), int(year))
        if parsed is not None:
            found.append(parsed)
    iso = found[-1].isoformat() if found else ""
    return iso, text


def _display_status(raw: str) -> tuple[str, bool]:
    text = _flat(raw)
    folded = text.casefold()
    if "cancel" in folded or "отмен" in folded:
        return "Отменено", False
    if any(mark in folded for mark in ("closed", "закрыт", "принято")):
        return "Принято и закрыто", False
    if "on hold" in folded or "приостанов" in folded:
        return "Приостановлено", True
    if "progress" in folded or "в работе" in folded:
        return "В работе", True
    if folded.startswith("done") or "выполн" in folded:
        return "Выполнено", True
    if folded.startswith("new") or "создан" in folded:
        return "Создано", True
    return text or "—", True


def _column_index(header: tuple[Any, ...]) -> dict[str, int]:
    found: dict[str, int] = {}
    for index, cell in enumerate(header):
        label = _header_key(cell)
        if not label:
            continue
        for marker, field in _HEADER_FIELDS:
            if field not in found and label.startswith(marker):
                found[field] = index
    if "id" not in found or "topic" not in found:
        raise PsdRegistryError("На листе поручений нет колонок ID и «Поручение»")
    return found


def _cell(row: tuple[Any, ...], columns: dict[str, int], field: str) -> Any:
    index = columns.get(field)
    if index is None or index >= len(row):
        return None
    return row[index]


def _assignments_sheet(workbook: Any) -> Any:
    for name in workbook.sheetnames:
        if str(name or "").strip().casefold().startswith("поручения"):
            return workbook[name]
    raise PsdRegistryError("В книге нет листа «ПОРУЧЕНИЯ»")


def read_psd_assignments(
    path: Path,
    *,
    exclude_numbers: set[str] | None = None,
) -> dict[str, Any]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = _assignments_sheet(workbook)
        rows = sheet.iter_rows(values_only=True)
        header: tuple[Any, ...] | None = None
        for raw in rows:
            if any(_header_key(cell) == "id" for cell in raw):
                header = tuple(raw)
                break
        if header is None:
            raise PsdRegistryError("На листе поручений нет строки заголовков")
        columns = _column_index(header)
        excluded = {canonical_number(number) for number in (exclude_numbers or set())}
        by_number: dict[str, dict[str, Any]] = {}
        for raw in rows:
            row = tuple(raw)
            number = _flat(_cell(row, columns, "id"))
            series = series_of(number)
            if series is None:
                continue
            key = canonical_number(number)
            if key in excluded:
                continue
            source, organization = series
            decided = _decision_day(_cell(row, columns, "decided"))
            due, due_text = _current_due(_cell(row, columns, "due"))
            status, is_open = _display_status(_flat(_cell(row, columns, "status")))
            owner = _flat(_cell(row, columns, "owner"))
            priority = _flat(_cell(row, columns, "priority"))
            comment = _flat(_cell(row, columns, "comment"))
            risk = _flat(_cell(row, columns, "risk"))
            link = _flat(_cell(row, columns, "link"))
            notes = [part for part in (comment, f"Риск: {risk}" if risk else "", f"Результат: {link}" if link else "") if part]
            by_number[key] = {
                "ref_key": "",
                "number": key,
                "date": decided,
                "topic": _flat(_cell(row, columns, "topic")) or "—",
                "basis": _flat(_cell(row, columns, "source")) or "—",
                "due": due,
                "due_text": due_text,
                "weekly_report_date": "",
                "reporter": owner or "—",
                "secretary": "",
                "final_report_date": "",
                "status": status,
                "organization": organization,
                "customer": _flat(_cell(row, columns, "customer")) or "—",
                "open": is_open,
                "source": source,
                "lines": [
                    {
                        "line": 1,
                        "text": " · ".join(notes) or "Срок из файла",
                        "due": due_text,
                        "executor": owner or "—",
                        "priority": priority or "—",
                    }
                ],
            }
    finally:
        workbook.close()

    assignments = sorted(by_number.values(), key=lambda item: (item["date"], item["number"]))
    updated = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    return {
        "file_name": path.name,
        "updated_at": updated,
        "assignments": assignments,
    }


# Временный источник, пока общий диск недоступен приложению.
LOCAL_WORKBOOK = Path(r"C:\Users\a.komarkova\Downloads\ПОРУЧЕНИЯ и РЕШЕНИЯ от ПСД 2026.xlsx")


def workbook_candidates() -> list[Path]:
    ordered = [LOCAL_WORKBOOK, Path(settings.psd_assignments_workbook)]
    unique: list[Path] = []
    seen: set[str] = set()
    for path in ordered:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def resolve_workbook_path(paths: list[Path] | None = None) -> Path:
    denied = False
    for path in paths if paths is not None else workbook_candidates():
        try:
            if path.is_file():
                return path
        except OSError:
            denied = True
    if denied:
        raise PsdRegistryError(
            "Нет доступа к файлу «ПОРУЧЕНИЯ и РЕШЕНИЯ от ПСД 2026.xlsx»"
        )
    raise PsdRegistryError(
        "Не удалось открыть файл «ПОРУЧЕНИЯ и РЕШЕНИЯ от ПСД 2026.xlsx»"
    )


def load_psd_assignments(*, exclude_numbers: set[str] | None = None) -> dict[str, Any]:
    path = resolve_workbook_path()
    stat = path.stat()
    cache_key = str(path)
    global _cache
    with _cache_lock:
        if (
            _cache is not None
            and _cache[0] == cache_key
            and _cache[1] == stat.st_size
            and _cache[2] == stat.st_mtime
            and not exclude_numbers
        ):
            return _cache[3]
    try:
        payload = read_psd_assignments(path, exclude_numbers=exclude_numbers)
    except PsdRegistryError:
        raise
    except OSError as exc:
        raise PsdRegistryError(
            "Не удалось прочитать файл «ПОРУЧЕНИЯ и РЕШЕНИЯ от ПСД 2026.xlsx»"
        ) from exc
    if not exclude_numbers:
        with _cache_lock:
            _cache = (cache_key, stat.st_size, stat.st_mtime, payload)
    return payload
