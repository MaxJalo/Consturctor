from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.tools.assignment_due import assignment_due_day, narrow_assignments_due

TODAY = datetime.now(ZoneInfo("Europe/Moscow")).date()


@pytest.mark.parametrize("raw", ["сегодня", "Сегодня ", "today"])
def test_today(raw):
    assert assignment_due_day(raw) == TODAY.isoformat()


@pytest.mark.parametrize("raw", ["завтра", "tomorrow"])
def test_tomorrow(raw):
    assert assignment_due_day(raw) == (TODAY + timedelta(days=1)).isoformat()


def test_iso_date_and_datetime():
    assert assignment_due_day("2026-11-26") == "2026-11-26"
    assert assignment_due_day("2026-11-26T18:00:00") == "2026-11-26"


@pytest.mark.parametrize("raw", ["", "26.11.2026", "вчера"])
def test_unknown_due_is_refused(raw):
    with pytest.raises(ValueError):
        assignment_due_day(raw)


def _payload():
    return {
        "assignments": [
            {
                "id": "with-lines",
                "lines": [
                    {"due": "2026-11-26T00:00:00", "report": "  готово  "},
                    {"due": "2026-11-27T00:00:00", "report": "позже"},
                ],
            },
            {"id": "no-lines-match", "due": "2026-11-26T00:00:00"},
            {"id": "no-lines-other", "due": "2026-11-30T00:00:00"},
            {"id": "lines-none-match", "lines": [{"due": "2026-12-01"}]},
            {"id": "empty-date", "due": "0001-01-01T00:00:00"},
            "не словарь",
        ],
        "count": 6,
    }


def test_only_assignments_due_that_day_are_kept():
    out = narrow_assignments_due(_payload(), "2026-11-26")
    assert [item["id"] for item in out["assignments"]] == ["with-lines", "no-lines-match"]
    assert out["count"] == 2
    assert out["due"] == "2026-11-26"
    assert out["summary"] == "Поручения со сроком 2026-11-26: 2"
    assert "hint" not in out


def test_only_matching_lines_are_kept_and_report_trimmed():
    out = narrow_assignments_due(_payload(), "2026-11-26")
    lines = out["assignments"][0]["lines"]
    assert lines == [{"due": "2026-11-26T00:00:00", "report": "готово"}]


def test_source_payload_is_not_modified():
    payload = _payload()
    narrow_assignments_due(payload, "2026-11-26")
    assert payload["count"] == 6
    assert len(payload["assignments"][0]["lines"]) == 2


def test_empty_result_tells_agent_not_to_search_again():
    out = narrow_assignments_due(_payload(), "2027-01-01")
    assert out["assignments"] == []
    assert out["count"] == 0
    assert "Другой запрос в 1С не нужен" in out["hint"]


def test_error_and_foreign_payloads_pass_through():
    error = {"error": "1С недоступна"}
    assert narrow_assignments_due(error, "2026-11-26") is error
    other = {"documents": []}
    assert narrow_assignments_due(other, "2026-11-26") is other
