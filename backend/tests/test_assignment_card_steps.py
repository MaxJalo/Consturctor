from app.services.docflow_assignments import card_steps


def test_card_steps_keep_execution_check_and_time():
    steps = card_steps(
        [
            {
                "task_id": "e1",
                "kind": "execute",
                "name": "Исполнить поручение",
                "step": "Исполнить",
                "performer": "Карташова Анастасия Эдуардовна",
                "begin": "2026-11-06T11:28:34",
                "end": "",
                "due": "2026-11-12T23:59:59",
                "executed": True,
                "mark": "",
                "comment": "Файл во вложении",
            },
            {
                "task_id": "c1",
                "kind": "check",
                "name": "Проверить исполнение",
                "step": "Проверить исполнение",
                "performer": "Ильченко Екатерина Александровна",
                "begin": "2026-11-06T12:01:00",
                "end": "",
                "due": "",
                "executed": False,
                "mark": "",
                "check_comment": "Нужен разбор дефектов",
            },
            "не шаг",
        ]
    )

    assert [step["id"] for step in steps] == ["e1", "c1"]
    assert steps[0]["due"] == "2026-11-12"
    assert steps[0]["begin"] == "2026-11-06T11:28:34"
    assert steps[1]["kind"] == "check"
    assert steps[1]["step"] == "Проверить исполнение"
    assert steps[1]["executed"] is False
    assert steps[0]["comment"] == "Файл во вложении"
    assert steps[1]["comment"] == "Нужен разбор дефектов"
