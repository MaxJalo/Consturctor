"""План агента Конструктора забирает вариант модели из playbook."""

from app.constructor.brief import build_brief


def _row(playbook: dict) -> dict:
    return {
        "id": "wf",
        "title": "Формирование протокола по аудиозаписи совещания",
        "phase": "done",
        "status": "published",
        "published": "true",
        "plan_json": {"title": "Формирование протокола по аудиозаписи совещания", "goal": "протокол"},
        "playbook": playbook,
    }


def test_playbook_model_params_are_kept_for_the_launch() -> None:
    brief = build_brief(
        _row(
            {
                "instructions": "Читай части по порядку. Повторно эту часть не читай.",
                "model_params": [
                    {"id": "reasoning_effort", "value": "medium"},
                    {"id": "fast", "value": "true"},
                    {"id": "", "value": "x"},
                ],
            }
        )
    )
    assert brief.model_params == [
        {"id": "reasoning_effort", "value": "medium"},
        {"id": "fast", "value": "true"},
    ]
    assert "reasoning_effort" not in brief.plan


def test_missing_model_params_leave_the_config_defaults() -> None:
    brief = build_brief(_row({"instructions": "Инструкция"}))
    assert brief.model_params == []
