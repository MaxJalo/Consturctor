from app.tools.assignment_due import narrow_assignments_due


def test_narrow_assignments_due_keeps_matching_lines() -> None:
    payload = {
        "count": 2,
        "assignments": [
            {
                "number": "АСТ00-1",
                "topic": "Нужное",
                "due": "2026-12-01T00:00:00",
                "lines": [
                    {"text": "Сегодня", "due": "2026-10-28T23:59:59", "executor": "Иванов"},
                    {"text": "Позже", "due": "2026-11-02T00:00:00", "executor": "Иванов"},
                ],
            },
            {
                "number": "АСТ00-2",
                "topic": "Мимо",
                "due": "2026-10-29T00:00:00",
                "lines": [{"text": "Завтра", "due": "2026-10-29T00:00:00", "executor": "Петров"}],
            },
        ],
    }
    result = narrow_assignments_due(payload, "2026-10-28")
    assert result["count"] == 1
    assert result["assignments"][0]["number"] == "АСТ00-1"
    assert [line["text"] for line in result["assignments"][0]["lines"]] == ["Сегодня"]
    assert result["assignments"][0]["lines"][0]["report"] == ""
