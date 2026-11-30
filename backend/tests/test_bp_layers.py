"""Три слоя регламента, расхождения и предложения без перезаписи действующей версии."""

from app.services.bp_discovery.layers import (
    accept_standing,
    branches_from_model,
    compose_regulation,
    documented_steps,
    infer_discrepancies,
    journal_row,
    proposals_from_discrepancies,
    proposed_steps,
    regulation_markdown,
    stages_from_model,
    sync_layers,
    uncovered,
)


def test_documented_steps_from_passport_stages():
    steps = documented_steps("1. Открыть заявку — Исполнитель — карточка\n2. Согласовать — Руководитель")
    assert [step["title"] for step in steps] == ["Открыть заявку", "Согласовать"]
    assert steps[1]["actor"] == "Руководитель"


def test_infer_marks_new_step_skip_and_order():
    documented = documented_steps("1. Открыть заявку\n2. Согласовать\n3. Закрыть")
    model = {
        "steps": [
            {"id": "S1", "title": "Согласовать", "actor": "Исполнитель", "status": "observed"},
            {"id": "S2", "title": "Открыть заявку", "actor": "Исполнитель", "status": "observed"},
            {"id": "S3", "title": "Позвонить заказчику", "actor": "Исполнитель", "status": "observed", "action": "звонок"},
        ],
        "gateways": [],
        "exceptions": [],
        "untested_scenarios": [],
    }
    kinds = {row["kind"] for row in infer_discrepancies(documented, model)}
    assert "new_step" in kinds
    assert "skip" in kinds
    assert "order" in kinds


def test_same_order_is_not_a_reorder():
    documented = documented_steps("1. Открыть заявку\n2. Согласовать")
    model = {
        "steps": [
            {"id": "S1", "title": "Открыть заявку", "status": "observed"},
            {"id": "S2", "title": "Согласовать", "status": "observed"},
        ]
    }
    assert "order" not in {row["kind"] for row in infer_discrepancies(documented, model)}


def test_only_shown_and_told_branches_stay_on_the_card():
    model = {
        "steps": [],
        "gateways": [
            {
                "id": "X1",
                "question": "Клиент российский?",
                "branches": [
                    {"condition": "Российский", "status": "observed"},
                    {"condition": "Иностранный", "status": "hypothesis"},
                    {"condition": "Словами", "status": "confirmed"},
                ],
            }
        ],
        "untested_scenarios": ["Отказ после подачи"],
    }
    rows = branches_from_model(model)
    assert [row["coverage"] for row in rows] == ["shown", "told"]
    assert [row["condition"] for row in rows] == ["Российский", "Словами"]
    assert uncovered(rows) == []


def test_proposal_waits_and_rejected_change_does_not_rewrite():
    documented = documented_steps("1. Открыть заявку — Исполнитель")
    proposals = proposals_from_discrepancies(
        "Закупка",
        [{"kind": "detail", "current": "Открыть заявку", "proposed": "Открыть заявку в 1С", "reason": "На записи указана система", "evidence": ["I1"], "timecode": "12"}],
    )
    assert proposals[0]["status"] == "pending"
    assert proposed_steps(documented, proposals) == []
    proposals[0]["status"] = "rejected"
    assert proposed_steps(documented, proposals) == []
    proposals[0]["status"] = "approved"
    proposed = proposed_steps(documented, proposals)
    assert proposed[0]["title"] == "Открыть заявку в 1С"
    title, markdown = compose_regulation({"name": "Закупка"}, proposed, proposals)
    assert "Открыть заявку в 1С" in markdown
    assert title.startswith("Инструкция")


def test_sync_layers_keeps_regulation_until_approval():
    process = {
        "passport": {"fields": {"stages": {"value": "1. Открыть заявку"}}},
        "discovery": {"model": {"steps": [{"id": "S1", "title": "Позвонить", "status": "observed"}]}, "proposals": []},
    }
    sync_layers(process)
    assert process["discovery"]["regulation_stages"] == "1. Открыть заявку"
    assert process["discovery"]["documented"][0]["title"] == "Открыть заявку"
    assert process["discovery"]["actual"][0]["title"] == "Позвонить"
    assert process["discovery"]["proposed"][0]["title"] == "Позвонить"
    process["passport"]["fields"]["stages"] = {"value": "1. Позвонить", "basis": "observed"}
    sync_layers(process)
    assert process["discovery"]["documented"][0]["title"] == "Открыть заявку"


def test_stages_from_demonstration_skip_untested_branch():
    stages = stages_from_model(
        {
            "steps": [
                {"id": "S1", "title": "Открыть заявку", "actor": "Исполнитель", "action": "в 1С", "status": "observed"},
                {"id": "S2", "title": "Догадка", "status": "untested"},
            ],
            "gateways": [
                {
                    "id": "X1",
                    "after": "S1",
                    "question": "Клиент российский?",
                    "branches": [
                        {"condition": "Российский", "status": "observed"},
                        {"condition": "Иностранный", "status": "hypothesis"},
                    ],
                }
            ],
        }
    )
    assert "1. Открыть заявку — Исполнитель — в 1С" in stages
    assert "Российский" in stages
    assert "Иностранный" not in stages
    assert "Догадка" not in stages
    steps = documented_steps(stages)
    assert steps[0]["title"] == "Открыть заявку"
    title, markdown = regulation_markdown({"name": "Закупка"}, stages)
    assert title.startswith("Инструкция")
    assert "Открыть заявку" in markdown


def test_standing_review_keeps_steps_and_forks():
    draft = "1. Оформить файл за ноябрь\n   Развилка: Есть записки?\n   - Есть\n2. Положить в папку"
    assert accept_standing(draft, "1. Оформить файл за период сдачи\n   Развилка: Есть записки?\n   - Есть\n2. Положить в папку отчёта")
    assert accept_standing(draft, "1. Оформить файл за период сдачи") == ""
    assert accept_standing(draft, "1. Оформить файл за период сдачи\n2. Положить в папку отчёта") == ""


def test_one_recording_does_not_become_the_standing_rule():
    stages = stages_from_model(
        {
            "steps": [
                {
                    "id": "S1",
                    "title": "Оформить файл служебных записок за ноябрь",
                    "actor": "Помощник",
                    "outputs": "Файл «Служебные записки за ноябрь.docx» в папке «Отчет о проделанной работе ноябрь»",
                    "status": "observed",
                },
                {
                    "id": "S2",
                    "title": "Выбрать руководителя совещания и нажать «Продолжить»",
                    "actor": "Помощник",
                    "outputs": "Отчёт с выбранным руководителем совещания «Докудов Анна Егоровна»",
                    "status": "confirmed",
                },
            ],
            "gateways": [],
        }
    )
    assert "ноябрь" not in stages.casefold()
    assert "Докудов" not in stages
    assert "отчётный месяц" in stages
    assert documented_steps(stages)[0]["title"] == "Оформить файл служебных записок за отчётный месяц"


def test_journal_row_has_timecode_and_step_without_typed_text():
    row = journal_row(
        {"ts": 5_000, "action": "type", "chars": 8},
        session_id="s1",
        started_ms=1_000,
        step="S2",
        text="ввод текста, 8 симв., поле «Пароль»",
    )
    assert row == {"session": "s1", "ts": 5000, "offset_s": 4, "text": "ввод текста, 8 симв., поле «Пароль»", "step": "S2"}
    assert "secret" not in row["text"]
