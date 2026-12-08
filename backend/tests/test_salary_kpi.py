"""Расчёт KPI на вкладке «Зарплата»: разбор должности по таблицам 1С, красные KPI, расчёт по сотрудникам."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.salary_motivation import (
    MotivationKpi,
    MotivationUpload,
    SalaryAnalysis,
    SalaryKpiCalc,
    SalaryKpiEmployee,
    SalaryKpiSource,
)
from app.services import itc_onec
from app.services import salary_kpi as kpi_service
from app.services import salary_motivation as motivation
from app.services.server_agents import salary_kpi_agent, salary_tools

TABLES = [MotivationUpload, MotivationKpi, SalaryAnalysis, SalaryKpiSource, SalaryKpiCalc, SalaryKpiEmployee]
LAST_MONTH = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in TABLES])
    session = sessionmaker(bind=engine, future=True)()
    yield session
    session.close()


def _current_upload(db, status: str = "current") -> MotivationUpload:
    upload = MotivationUpload(company="ИТЦ", file_name="положение.docx", status=status, run_id="upload-run")
    db.add(upload)
    db.flush()
    for no, name, weight in ((1, "Выполнение плана выпуска", 60), (2, "Охрана труда", 40)):
        db.add(
            MotivationKpi(
                upload_id=upload.id,
                company="ИТЦ",
                card_no=1,
                position_name="Начальник участка",
                department="Производство / Участок сборки",
                kpi_no=no,
                kpi_name=name,
                weight_pct=weight,
            )
        )
    db.commit()
    return upload


def _workspace(tmp_path, kind: str, row) -> object:
    (tmp_path / salary_tools.RUN_FILE).write_text(
        json.dumps({"kind": kind, "id": row.id, "run_id": row.run_id}), encoding="utf-8"
    )
    return tmp_path


def _computable(no: int = 1) -> dict:
    return {
        "kpi_no": no,
        "computable": True,
        "plan": {"instruction": "Сумма КоличествоУпаковокПлан этапов за месяц", "sources": [{"entity": "Document_A"}]},
        "fact": {"instruction": "Сумма КоличествоУпаковокФакт", "sources": [{"entity": "Document_A"}]},
        "formula": "Факт / План × 100, не больше 100%",
        "employee_link": "Подразделение_Key этапа = подразделение сотрудника",
    }


def _done_analysis(db, tmp_path):
    upload = _current_upload(db)
    analysis, _ = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="a-run")
    workspace = _workspace(tmp_path, "analysis", analysis)
    blocked = {"kpi_no": 2, "computable": False, "reason": "Журнала проверок охраны труда в 1С нет"}
    salary_tools.write(db, "kpi-source-save", workspace, {"kpis": [_computable(), blocked]})
    kpi_service.finish_analysis(db, analysis.id, "finished", summary="KPI 1 считается, KPI 2 нет")
    return upload, analysis


def test_button_starts_analysis_once_and_reports_ready_after(db, tmp_path):
    upload = _current_upload(db)
    first, started = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r1")
    assert started and first.status == "processing"
    again, started = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r2")
    assert not started and again.id == first.id

    salary_tools.write(db, "kpi-source-save", _workspace(tmp_path, "analysis", first), {"kpis": [_computable()]})
    assert kpi_service.finish_analysis(db, first.id, "finished") == "done"
    ready, started = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r3")
    assert not started and ready.status == "done"

    fresh, started = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r4", force=True)
    assert started and fresh.status == "processing"
    assert db.query(SalaryKpiSource).count() == 0


def test_analysis_matches_position_by_kpi_not_by_name(db, tmp_path, monkeypatch):
    upload = _current_upload(db)
    analysis, _ = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="a-run")
    monkeypatch.setattr(salary_kpi_agent, "_documents", lambda *args, **kwargs: "")
    prompt = salary_kpi_agent._analysis_task(db, analysis.id, tmp_path, "tool.cmd")
    assert prompt.index("по KPI, а не по названию") < prompt.index("Найди эту должность в 1С")
    assert "Похожее название с другой работой не бери" in prompt
    assert "какие похожие по названию отброшены" in prompt
    assert "это не повод остановиться" in prompt


def test_only_current_policy_positions_are_analysed(db):
    upload = _current_upload(db, status="archived")
    with pytest.raises(motivation.MotivationError) as error:
        kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r1")
    assert error.value.status_code == 409


def test_unanswered_kpi_turns_red_and_marks_count_it(db, tmp_path):
    upload = _current_upload(db)
    analysis, _ = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r1")
    result = salary_tools.write(
        db, "kpi-source-save", _workspace(tmp_path, "analysis", analysis), {"kpis": [_computable()]}
    )
    assert result["missing"] == [2]
    kpi_service.finish_analysis(db, analysis.id, "finished")

    state = kpi_service.position_state(db, upload.id, 1)
    sources = {item["no"]: item["source"] for item in state["kpis"]}
    assert sources[1]["computable"] is True
    assert sources[2]["computable"] is False and sources[2]["reason"] == kpi_service.NO_ANSWER
    assert kpi_service.marks(db, upload.id) == {1: {"status": "done", "blocked": 1}}


def test_analysis_without_answers_is_an_error(db):
    upload = _current_upload(db)
    analysis, _ = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r1")
    assert kpi_service.finish_analysis(db, analysis.id, "finished") == "error"
    assert "ни по одному KPI" in db.get(SalaryAnalysis, analysis.id).error


def test_source_tool_demands_fact_table_and_reasons(db, tmp_path):
    upload = _current_upload(db)
    analysis, _ = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="r1")
    workspace = _workspace(tmp_path, "analysis", analysis)
    no_fact = {**_computable(), "fact": {"instruction": "Факт", "sources": []}}
    with pytest.raises(salary_tools.ToolRefused, match="fact.sources"):
        salary_tools.write(db, "kpi-source-save", workspace, {"kpis": [no_fact]})
    with pytest.raises(salary_tools.ToolRefused, match="reason"):
        salary_tools.write(db, "kpi-source-save", workspace, {"kpis": [{"kpi_no": 2, "computable": False}]})
    with pytest.raises(motivation.MotivationError, match="нет KPI №7"):
        salary_tools.write(db, "kpi-source-save", workspace, {"kpis": [_computable(7)]})
    norm_plan = {**_computable(), "plan": {"instruction": "По положению — все этапы в срок", "sources": []}}
    assert salary_tools.write(db, "kpi-source-save", workspace, {"kpis": [norm_plan]})["computable"] == [1]
    with pytest.raises(salary_tools.ToolRefused, match="employees-save"):
        salary_tools.write(db, "employees-save", workspace, {"employees": [{"fio": "А", "confidence": 90}]})


def test_red_kpi_cannot_be_calculated(db, tmp_path):
    _, analysis = _done_analysis(db, tmp_path)
    with pytest.raises(motivation.MotivationError, match="Журнала проверок"):
        kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=2, period=LAST_MONTH, author="", run_id="c1")
    with pytest.raises(motivation.MotivationError, match="не начался"):
        future = (date.today().replace(day=1) + timedelta(days=40)).replace(day=1)
        kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=1, period=future, author="", run_id="c1")
    kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=1, period=LAST_MONTH, author="", run_id="c1")
    with pytest.raises(motivation.MotivationError) as busy:
        kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=1, period=LAST_MONTH, author="", run_id="c2")
    assert busy.value.status_code == 409


def test_calculation_keeps_confident_employees_and_explains_percent(db, tmp_path):
    upload, analysis = _done_analysis(db, tmp_path)
    calc = kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=1, period=LAST_MONTH, author="", run_id="c1")
    (tmp_path / "calc").mkdir()
    workspace = _workspace(tmp_path / "calc", "calc", calc)
    employees = {
        "employees": [
            {"employee_key": "AAA", "fio": "Иванов Иван", "position": "Начальник производственного участка",
             "confidence": 85, "reason": "Та же должность, длиннее название"},
            {"employee_key": "BBB", "fio": "Петров Пётр", "position": "Мастер участка", "confidence": 55},
            {"employee_key": "CCC", "fio": "Сидоров", "position": "Кладовщик", "confidence": 20},
        ]
    }
    saved = salary_tools.write(db, "employees-save", workspace, employees)
    assert saved["employees_total"] == 2 and saved["to_calculate"] == 1
    assert saved["skipped_low_confidence"] == ["Сидоров"]

    with pytest.raises(motivation.MotivationError, match="сначала employees-save"):
        salary_tools.write(
            db, "kpi-result-save", workspace, {"results": [{"fio": "Никто", "percent": 50, "explanation": "?"}]}
        )
    with pytest.raises(salary_tools.ToolRefused, match="explanation"):
        salary_tools.write(db, "kpi-result-save", workspace, {"results": [{"fio": "Иванов Иван", "explanation": " "}]})
    result = salary_tools.write(
        db,
        "kpi-result-save",
        workspace,
        {
            "results": [
                {
                    "employee_key": "aaa",
                    "plan": 120,
                    "fact": 96,
                    "percent": 80,
                    "unit": "шт",
                    "explanation": "План 120 упаковок, выпущено 96: 96 / 120 = 80%",
                    "evidence": [{"entity": "Document_A", "filter": "Date ge …", "value": 96}],
                }
            ]
        },
    )
    assert result["not_calculated_yet"] == []
    kpi_service.finish_calc(db, calc.id, "finished", summary="Один сотрудник, 80%")

    calc_state = kpi_service.position_state(db, upload.id, 1)["kpis"][0]["calc"]
    assert calc_state["status"] == "done" and calc_state["period"] == LAST_MONTH.strftime("%Y-%m")
    ivanov, petrov = calc_state["employees"]
    assert ivanov["fio"] == "Иванов Иван" and ivanov["percent"] == 80 and ivanov["plan"] == 120
    assert ivanov["evidence"][0]["value"] == "96" and "80%" in ivanov["explanation"]
    assert petrov["computed"] is False and petrov["percent"] is None


def test_percent_over_hundred_is_flagged(db, tmp_path):
    _, analysis = _done_analysis(db, tmp_path)
    calc = kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=1, period=LAST_MONTH, author="", run_id="c1")
    (tmp_path / "calc").mkdir()
    workspace = _workspace(tmp_path / "calc", "calc", calc)
    salary_tools.write(db, "employees-save", workspace, {"employees": [{"fio": "Иванов", "confidence": 90}]})
    result = salary_tools.write(
        db, "kpi-result-save", workspace, {"results": [{"fio": "иванов", "percent": 130, "explanation": "130%"}]}
    )
    assert result["warnings"] and "130" in result["warnings"][0]


def test_stop_and_stale_agents(db, tmp_path):
    upload, analysis = _done_analysis(db, tmp_path)
    calc = kpi_service.start_calc(db, analysis_id=analysis.id, kpi_no=1, period=LAST_MONTH, author="", run_id="c1")
    assert kpi_service.beat(db, SalaryKpiCalc, calc.id, "Читает данные 1С") is True
    kpi_service.request_cancel(db, SalaryKpiCalc, calc.id)
    assert kpi_service.beat(db, SalaryKpiCalc, calc.id, "ещё") is False

    second, _ = kpi_service.open_analysis(db, upload_id=upload.id, card_no=1, author="", run_id="a2", force=True)
    second.heartbeat_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.commit()
    kpi_service.close_stale(db, upload.id, 1)
    assert db.get(SalaryAnalysis, second.id).status == "error"


def test_odata_url_keeps_spaces_and_cyrillic_readable_for_1c(monkeypatch):
    monkeypatch.setattr(itc_onec.settings, "itc_onec_odata_url", "http://1c/ERP2/odata/standard.odata/")
    monkeypatch.setattr(itc_onec.settings, "itc_onec_odata_user", "user")
    address = itc_onec.url(
        "Catalog_Должности(guid'1')", {"$filter": "Date ge datetime'2026-11-01T00:00:00'", "$top": 5, "$skip": None}
    )
    assert address.startswith("http://1c/ERP2/odata/standard.odata/Catalog_%D0%94")
    assert "(guid'1')" in address
    assert "$filter=Date%20ge%20datetime'2026-11-01T00:00:00'" in address
    assert "$top=5" in address and "$skip" not in address


def test_rows_lose_odata_links_and_long_values():
    row = {
        "Ref_Key": "x",
        "Организация@navigationLinkUrl": "…",
        "odata.metadata": "…",
        "Комментарий": "я" * 400,
        "Товары": [{"LineNumber": str(n)} for n in range(25)],
    }
    trimmed = itc_onec.trim(row)
    assert set(trimmed) == {"Ref_Key", "Комментарий", "Товары"}
    assert len(trimmed["Комментарий"]) == itc_onec.VALUE_CHARS + 1
    assert trimmed["Товары"][-1] == "… ещё 5 строк"


def test_entities_search_ignores_case_and_underscores():
    tables = {"Document_ЭтапПроизводства2_2": 28, "Document_ПланПроизводства": 16, "Catalog_Сотрудники": 900}
    found = itc_onec.find_entities("производства этап", tables)
    assert list(found["entities"]) == ["Document_ЭтапПроизводства2_2"]


def test_staff_command_lists_positions_then_people(monkeypatch):
    people = [
        {"employee_key": "1", "fio": "Иванов", "position": "Начальник участка", "department": "Цех №1",
         "organization": "Авион ООО", "event": "Прием", "rate": 1},
        {"employee_key": "2", "fio": "Петров", "position": "Мастер участка", "department": "Цех №1",
         "organization": "Авион ООО", "event": "Прием", "rate": 1},
        {"employee_key": "3", "fio": "Сидоров", "position": "Бухгалтер", "department": "Бухгалтерия",
         "organization": "ИТЦ ООО", "event": "Прием", "rate": 1},
        {"employee_key": "4", "fio": "Орлов", "position": "Мастер участка", "department": "Цех №2",
         "organization": "Авион ООО", "event": "Прием", "rate": 1},
        {"employee_key": "5", "fio": "Зуев", "position": "Мастер участка", "department": "Цех №2",
         "organization": "Авион ООО", "event": "Прием", "rate": 1},
    ]
    seen = {}

    def fake_staff(as_of):
        seen["as_of"] = as_of
        return people

    monkeypatch.setattr(itc_onec, "staff", fake_staff)
    summary = salary_tools.staff([])
    assert summary["positions"] == {
        "Бухгалтер": {"people": 1, "departments": ["Бухгалтерия · ИТЦ ООО"]},
        "Мастер участка": {"people": 3, "departments": ["Цех №2 · Авион ООО", "Цех №1 · Авион ООО"]},
        "Начальник участка": {"people": 1, "departments": ["Цех №1 · Авион ООО"]},
    }
    found = salary_tools.staff(["2026-11-30", "участка", "цех", "авион"])
    assert seen["as_of"] == date(2026, 11, 30)
    assert [person["fio"] for person in found["people"]] == ["Иванов", "Петров", "Орлов", "Зуев"]
    assert found["people"][0]["organization"] == "Авион ООО"


def test_agent_activity_names_salary_commands():
    shell = {"type": "tool_call", "status": "running", "name": "shell", "args": "tool.cmd onec-query queries/q1.json"}
    assert salary_kpi_agent.activity(shell) == "Читает данные 1С"
    save = {**shell, "args": "tool.cmd kpi-result-save results.json"}
    assert salary_kpi_agent.activity(save) == "Записывает проценты сотрудников"
