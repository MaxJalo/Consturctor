"""Постановка и комментарий исполнителя для задачи «Проверить»."""

from app.tools.onec.docflow_check_context import enrich_check_tasks, execution_for_check


def _execute(number: str, name: str, performer: str, comment: str, description: str, end: str) -> dict:
    return {
        "number": number,
        "name": name,
        "step": "Исполнить",
        "executed": True,
        "performer": performer,
        "comment": comment,
        "description": description,
        "end": end,
    }


def test_execution_matches_numbered_task_and_strips_history():
    check = {
        "name": 'Проверить: Задача №3: исполнить "Протокол"',
        "step": "Проверить исполнение",
        "number": "ДО-00000000000000000000000000000000000044664200007",
        "description": "",
    }
    siblings = [
        _execute(
            "ДО-00000000000000000000000000000000000044664200003",
            "Исполнить задачу №1",
            "Бутова Татьяна Николаевна",
            "другой комментарий",
            "Другая постановка",
            "2026-08-01T10:00:00",
        ),
        _execute(
            "ДО-00000000000000000000000000000000000044664200006",
            "Исполнить задачу №3",
            "Сысоева Ирина Леонидовна",
            "Посадить их на % как в БДР 2026 v.2",
            "Пересчитать тарифы по аутсорсингу\n\nИстория выполнения:\n01.09.2026 10:00, Сысоева И.Л. Задача выполнена.",
            "2026-09-01T10:00:00",
        ),
    ]
    found = execution_for_check(check, siblings)
    assert found["executor"] == "Сысоева Ирина Леонидовна"
    assert found["comment"] == "Посадить их на % как в БДР 2026 v.2"
    assert found["subject"] == "Пересчитать тарифы по аутсорсингу"


def test_execution_prefers_the_same_process_chain():
    check = {
        "name": 'Проверить исполнение "Служебная записка"',
        "step": "Проверить исполнение",
        "number": "ДО-00000000000000000000000000000000000010000000002",
        "description": "",
    }
    siblings = [
        _execute(
            "ДО-00000000000000000000000000000000000020000000001",
            "Исполнить",
            "Чужой Исполнитель",
            "не этот",
            "Чужая постановка",
            "2026-10-02T10:00:00",
        ),
        _execute(
            "ДО-00000000000000000000000000000000000010000000001",
            "Исполнить",
            "Нужный Исполнитель",
            "готово",
            "Согласовать договор",
            "2026-10-01T10:00:00",
        ),
    ]
    found = execution_for_check(check, siblings)
    assert found["executor"] == "Нужный Исполнитель"
    assert found["comment"] == "готово"
    assert found["subject"] == "Согласовать договор"


def test_enrich_puts_subject_and_executor_on_open_checks_only():
    calls: list[tuple[str, str]] = []

    def load(target_id: str, target_type: str) -> list[dict]:
        calls.append((target_id, target_type))
        return [
            _execute(
                "ДО-00000000000000000000000000000000000010000000001",
                "Исполнить задачу №1",
                "Иванова Мария Сергеевна",
                "сделано",
                "Подать заявление в ИФНС",
                "2026-10-01T10:00:00",
            )
        ]

    execute_row = {
        "kind": "execute",
        "done": False,
        "target_id": "other",
        "title": "Подать заявление",
        "task_name": "Исполнить задачу №1",
        "step": "Исполнить",
        "number": "ДО-00000000000000000000000000000000000010000000001",
    }
    check_row = {
        "kind": "check",
        "done": False,
        "target_id": "doc-1",
        "target_type": "DMInternalDocument",
        "title": "Служебная записка",
        "task_name": 'Проверить: Задача №1: исполнить "Служебная записка"',
        "step": "Проверить исполнение",
        "number": "ДО-00000000000000000000000000000000000010000000002",
    }
    enrich_check_tasks([execute_row, check_row], load_siblings=load)
    assert calls == [("doc-1", "DMInternalDocument")]
    assert execute_row["title"] == "Подать заявление"
    assert "executor_name" not in execute_row
    assert check_row["title"] == "Служебная записка"
    assert check_row["statement"] == "Подать заявление в ИФНС"
    assert check_row["executor_name"] == "Иванова Мария Сергеевна"
    assert check_row["executor_comment"] == "сделано"
