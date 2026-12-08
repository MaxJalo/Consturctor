from app.services.workflows.prompts import (
    fold_clarification,
    is_plan_question,
    parse_playbook_from_text,
)
from app.services.workflows.service import (
    _keep_designed_instructions,
    playbook_of,
)


def test_parse_playbook_from_json_fence() -> None:
    text = """
```json
{
  "instructions": "Читай проекты в TurboProject и пришли сводку.",
  "example_run": "Вызвал turboproject, нашёл 3 проекта, отправил список."
}
```
"""
    parsed = parse_playbook_from_text(text)
    assert "TurboProject" in parsed["instructions"]
    assert "turboproject" in parsed["example_run"]


def test_playbook_of_prefers_local_run() -> None:
    row = {
        "local_run": {
            "playbook": {
                "instructions": "из local",
                "example_run": "пример",
                "demo_ok": True,
            }
        },
        "plan_json": {"playbook": {"instructions": "из плана"}},
    }
    assert playbook_of(row)["instructions"] == "из local"


def test_playbook_of_falls_back_to_plan() -> None:
    row = {"local_run": {}, "plan_json": {"playbook": {"instructions": "из плана"}}}
    assert playbook_of(row)["instructions"] == "из плана"


def test_parse_playbook_ignores_raw_chat_question() -> None:
    parsed = parse_playbook_from_text("какой номер последнего протокола?")
    assert parsed["instructions"] == ""


def test_fold_clarification_skips_questions() -> None:
    base = "Готовить приказы по решениям протокола."
    assert fold_clarification(base, "какой номер последнего протокола?") == base
    folded = fold_clarification(base, "Закрытие актом в приказ не переводить.")
    assert "## Уточнения" in folded
    assert "Закрытие актом" in folded


def test_is_plan_question_detects_russian() -> None:
    assert is_plan_question("какой номер последнего протокола?")
    assert is_plan_question("Что делать с закрытыми проектами")
    assert not is_plan_question("Закрытие актом в приказ не переводить.")


def test_keep_designed_instructions_rejects_narrowed_goal() -> None:
    baseline = (
        "Цель: получать протоколы комитета и готовить приказы по решениям без дублей."
    )
    refined = (
        "Назвать человеку номер последнего протокола 1С по теме заседания: номер и дата."
    )
    kept = _keep_designed_instructions(
        baseline=baseline,
        refined=refined,
        draft={"goal": "получать протоколы комитета и готовить приказы по решениям"},
    )
    assert kept == baseline
