from datetime import datetime
from pathlib import Path

from openpyxl import Workbook

from app.services.psd_assignment_registry import (
    PsdRegistryError,
    canonical_number,
    read_psd_assignments,
    resolve_workbook_path,
    series_of,
)


def _book(path: Path) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "ПОРУЧЕНИЯ 2026"
    sheet["A1"] = "ПРИЛОЖЕНИЕ №1"
    headers = (
        "ID",
        "Источник (CEO/ОКМ/комитет)",
        "Дата решения",
        "Поручение (результат/артефакт)",
        "Заказчик",
        "Владелец",
        "Срок",
        "Приоритет",
        "Статус",
        "Риск/\nэскалация",
        "Ссылка на результат/\nдок-ты",
        "Комментарий",
    )
    for column, header in enumerate(headers, start=1):
        sheet.cell(4, column, header)
    rows = (
        ("АСТ-0010", "Поручение", datetime(2026, 2, 6), "Уже в НПО", "CEO", "Иванов", datetime(2026, 2, 11), "критический", "CLOSED принято и закрыто", "", "", ""),
        ("АВЦБ-000014", "СЕО", datetime(2026, 10, 2), "О закупке образцов", "СЕО", "Тищенко Н.П", "05.10.2026 на 15.10.2026", "критический", " IN PROGRESS \nв работе", "", "", "закуплены"),
        ("  ГКЦБ-000015", "СЕО", datetime(2026, 11, 12), "Актуализация плана", "СЕО", "Чапкин В.В.", datetime(2026, 11, 20), "высокий", "CLOSED принято и закрыто", "срыв", "отчёт.pdf", ""),
        ("ИЦЦБ-000023", "СЕО", datetime(2026, 11, 5), "Воинский учёт", "СЕО", "Долгих А.А.", "01.12.0206", "высокий", "IN PROGRESS в работе", "", "", ""),
        ("АСТИТЦ-000001", "СЕО", datetime(2026, 3, 1), "Смешанный номер НПО", "CEO", "Петров", datetime(2026, 3, 2), "высокий", "В работе", "", "", ""),
        ("ИЦЦБ-000099", "СЕО", datetime(2026, 11, 1), "Уже пришло из 1С", "СЕО", "Сидоров", datetime(2026, 11, 2), "высокий", "В работе", "", "", ""),
    )
    for offset, row in enumerate(rows):
        for column, value in enumerate(row, start=1):
            sheet.cell(5 + offset, column, value)
    book.save(path)


def test_series_skips_npo_prefixes() -> None:
    assert series_of("АВЦБ-000014") == ("avion", "Авион")
    assert series_of("ACT-0001") is None
    assert series_of("АСТИТЦ-1") is None
    assert canonical_number(" act-10 ") == "АСТ-10"


def test_read_keeps_tracked_series_and_current_due(tmp_path: Path) -> None:
    path = tmp_path / "psd.xlsx"
    _book(path)
    payload = read_psd_assignments(path, exclude_numbers={"ИЦЦБ-000099"})
    numbers = [item["number"] for item in payload["assignments"]]
    assert numbers == ["АВЦБ-000014", "ИЦЦБ-000023", "ГКЦБ-000015"]

    avion = payload["assignments"][0]
    assert avion["organization"] == "Авион"
    assert avion["date"] == "2026-10-02"
    assert avion["due"] == "2026-10-15"
    assert avion["due_text"] == "05.10.2026 на 15.10.2026"
    assert avion["status"] == "В работе"
    assert avion["open"] is True
    assert avion["lines"][0]["text"] == "закуплены"
    assert avion["reporter"] == "Тищенко Н.П"

    itc = payload["assignments"][1]
    assert itc["due"] == ""
    assert itc["due_text"] == "01.12.0206"

    gk = payload["assignments"][2]
    assert gk["source"] == "gk"
    assert gk["organization"] == "Авион ГК"
    assert gk["open"] is False
    assert gk["status"] == "Принято и закрыто"
    assert "Риск: срыв" in gk["lines"][0]["text"]
    assert "Результат: отчёт.pdf" in gk["lines"][0]["text"]


def test_local_copy_wins_over_the_share(tmp_path: Path) -> None:
    local = tmp_path / "local.xlsx"
    share = tmp_path / "share.xlsx"
    local.write_bytes(b"local")
    chosen = resolve_workbook_path([local, share])
    assert chosen == local


def test_missing_sheet_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "empty.xlsx"
    book = Workbook()
    book.active.title = "KPI"
    book.save(path)
    try:
        read_psd_assignments(path)
    except PsdRegistryError as exc:
        assert "ПОРУЧЕНИЯ" in str(exc)
    else:
        raise AssertionError("expected PsdRegistryError")
