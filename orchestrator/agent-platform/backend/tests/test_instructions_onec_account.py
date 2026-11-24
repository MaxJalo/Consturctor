"""Промпт запуска не отправляет агента подбирать учётку 1С."""

from pathlib import Path

from app.platform.instructions import dialog_task, fold_clarification, planning_prompt, run_prompt


def test_run_prompt_keeps_onec_on_tools() -> None:
    text = run_prompt("Дополни протокол.", Path("C:/work"))
    assert "учётка уже стоит на сервере" in text
    assert "Не открывай .env" in text
    assert "один повтор того же вызова" in text
    assert "Адреса и учётки бери" not in text
    assert "desktop\\.env" not in text


def test_dialog_task_keeps_details_added_later() -> None:
    text = dialog_task(
        "В 1С ведутся протоколы с темой",
        ["В 1С ведутся протоколы с темой"],
        "Создавать приказы трёх видов и не записывать их без подтверждения.",
    )
    assert text.count("В 1С ведутся протоколы с темой") == 1
    assert "Создавать приказы трёх видов" in text


def test_fold_clarification_appends_dialog_details_once() -> None:
    first = fold_clarification("# План\n\nШаг 1.", "Не создавать приказ на неуспешное закрытие.")
    assert first.startswith("# План")
    assert "## Уточнения из диалога" in first
    assert "Не создавать приказ на неуспешное закрытие." in first
    assert fold_clarification(first, "Не создавать приказ на неуспешное закрытие.") == first
    more = fold_clarification(first, "Перед записью показывать черновик.")
    assert more.count("## Уточнения из диалога") == 1
    assert "Перед записью показывать черновик." in more
    assert "# План" in more


def test_plan_does_not_replace_onec_auth_with_a_script() -> None:
    text = planning_prompt("Запиши решения в протокол.")
    assert "своим клиентом не заменяй" in text or "другим клиентом не заменяй" in text
    assert "Адреса и учётки бери" not in text
