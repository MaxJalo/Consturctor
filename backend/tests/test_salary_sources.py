"""Документы-источники мотивации: прикрепление, описание агентом или человеком, учёт в задании агентов KPI."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.salary_motivation import SalarySource
from app.services import salary_sources
from app.services.salary_motivation import INTERRUPTED, MotivationError
from app.services.server_agents import headless, salary_kpi_agent, source_agent, source_tools

COMPANY = "ИТЦ"
DESCRIPTION = "План выпуска по участкам за ноябрь 2026: колонки участок, изделие, план, факт, шт."


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(salary_sources, "storage_root", lambda: tmp_path / "storage")
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine, tables=[SalarySource.__table__])
    session = sessionmaker(bind=engine, future=True)()
    yield session
    session.close()


def _attach(db, name: str = "план.xlsx", description: str = "", run_id: str = "run-1") -> SalarySource:
    return salary_sources.create_source(
        db, company=COMPANY, file_name=name, data=b"data", author="Тест", run_id=run_id, description=description
    )


def _workspace(tmp_path, row: SalarySource):
    workspace = tmp_path / "work"
    workspace.mkdir(exist_ok=True)
    (workspace / source_tools.RUN_FILE).write_text(
        json.dumps({"source_id": row.id, "run_id": row.run_id}), encoding="utf-8"
    )
    return workspace


def test_attach_without_description_waits_for_agent(db):
    row = _attach(db)
    assert row.status == "processing" and row.run_id == "run-1"
    assert salary_sources.file_path(row).read_bytes() == b"data"
    described = _attach(db, "нормы.docx", description=" Нормы времени по операциям ")
    assert (described.status, described.described_by, described.description) == ("ready", "user", "Нормы времени по операциям")
    assert [item["file_name"] for item in salary_sources.list_sources(db, COMPANY)] == ["план.xlsx", "нормы.docx"]
    assert [item.file_name for item in salary_sources.ready_sources(db, COMPANY)] == ["нормы.docx"]


def test_check_file_rejects_unknown_type():
    with pytest.raises(MotivationError):
        salary_sources.check_file("архив.zip", b"x")
    assert salary_sources.check_file("C:\\docs\\план.csv", b"x") == "план.csv"


def test_agent_description_makes_source_ready(db, tmp_path):
    row = _attach(db)
    workspace = _workspace(tmp_path, row)
    assert source_tools.save(db, workspace, {"description": DESCRIPTION})["status"] == "ready"
    assert salary_sources.beat(db, row.id, "Читает документ") is True
    assert salary_sources.finish(db, row.id, "finished") == "ready"
    view = salary_sources.source_view(db.get(SalarySource, row.id))
    assert (view["described_by"], view["description"], view["activity"]) == ("agent", DESCRIPTION, "")
    with pytest.raises(MotivationError):
        source_tools.save(db, workspace, {"description": DESCRIPTION})


def test_agent_question_asks_person(db, tmp_path):
    row = _attach(db)
    workspace = _workspace(tmp_path, row)
    with pytest.raises(source_tools.ToolRefused):
        source_tools.save(db, workspace, {"description": DESCRIPTION, "question": "Что это?"})
    with pytest.raises(source_tools.ToolRefused):
        source_tools.save(db, workspace, {"description": "Таблица"})
    source_tools.save(db, workspace, {"question": "Колонки без подписей: что в них?"})
    assert salary_sources.finish(db, row.id, "finished") == "needs_input"
    view = salary_sources.source_view(db.get(SalarySource, row.id))
    assert (view["question"], view["error"]) == ("Колонки без подписей: что в них?", "")


def test_failed_agent_asks_for_description(db):
    row = _attach(db)
    assert salary_sources.finish(db, row.id, "error", "runner упал") == "needs_input"
    view = salary_sources.source_view(db.get(SalarySource, row.id))
    assert (view["question"], view["error"]) == (salary_sources.NEED_DESCRIPTION, "runner упал")


def test_person_description_stops_agent(db, tmp_path):
    row = _attach(db)
    salary_sources.describe(db, row.id, COMPANY, DESCRIPTION)
    assert salary_sources.beat(db, row.id, "Читает документ") is False
    assert salary_sources.finish(db, row.id, "cancelled") is None
    assert db.get(SalarySource, row.id).described_by == "user"
    with pytest.raises(MotivationError):
        salary_sources.describe(db, row.id, COMPANY, "  ")


def test_detach_removes_row_and_file(db):
    row = _attach(db)
    path = salary_sources.file_path(row)
    salary_sources.detach(db, row.id, COMPANY)
    assert not path.exists()
    assert salary_sources.list_sources(db, COMPANY) == []
    assert salary_sources.beat(db, row.id, "Читает документ") is False
    with pytest.raises(MotivationError) as missing:
        salary_sources.detach(db, row.id, COMPANY)
    assert missing.value.status_code == 404


def test_stale_agent_is_closed(db):
    row = _attach(db)
    row.heartbeat_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.commit()
    assert salary_sources.close_stale(db, COMPANY) is True
    view = salary_sources.source_view(db.get(SalarySource, row.id))
    assert (view["status"], view["error"]) == ("needs_input", INTERRUPTED)


def test_source_agent_runs_config2_without_plan_on_medium_fast(db, tmp_path, monkeypatch):
    row = _attach(db, "план.csv")
    sent: list[dict] = []

    def run_turn(workspace, turn_request, **kwargs):
        sent.append(turn_request)
        return headless.Turn("finished")

    monkeypatch.setattr(source_agent, "SessionLocal", lambda: sessionmaker(bind=db.get_bind(), future=True)())
    monkeypatch.setattr(source_agent, "WORK_ROOT", tmp_path / "agents")
    monkeypatch.setattr(source_agent.access_advisor, "runner_problem", lambda: "")
    monkeypatch.setattr(source_agent.headless, "run_turn", run_turn)
    monkeypatch.setattr(source_agent.headless, "remember", lambda **kwargs: None)
    source_agent._run(row.id, row.run_id)

    assert source_agent.access_advisor.CONFIG_ID == "02-plan-instruction"
    assert sent[0]["mode"] == "agent"
    assert sent[0]["modelParams"] == [{"id": "reasoning_effort", "value": "medium"}, {"id": "fast", "value": "true"}]
    db.expire_all()
    assert db.get(SalarySource, row.id).status == "needs_input"


def test_turn_uses_its_own_sdk_store_and_removes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(headless, "SDK_ROOT", tmp_path / "sdk-runs")
    old = tmp_path / "sdk-runs" / "оборванный"
    old.mkdir(parents=True)
    os.utime(old, (0, 0))
    seen: list[Path] = []

    def run_process(workspace, turn_request, events, *args):
        store = Path(turn_request["storeDir"])
        assert store.is_dir() and store.parent == headless.SDK_ROOT
        (store / "checkpoints.ndjson").write_text("{}\n", encoding="utf-8")
        seen.append(store)
        events.append({"type": "done", "status": "finished"})
        return SimpleNamespace(cancelled=False, timed_out=False, proc=None)

    monkeypatch.setattr(headless, "_run_process", run_process)
    request = headless.request(run_id="run-1", prompt="p", title="t", workspace=tmp_path)
    turn = headless.run_turn(tmp_path, request, beat=lambda _: True, activity=lambda _: "", timeout_s=60, cancelled_text="")
    assert turn.outcome == "finished"
    assert seen == [tmp_path / "sdk-runs" / "run-1"] and not seen[0].exists()
    assert not old.exists()


def test_turn_error_carries_sdk_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(headless, "SDK_ROOT", tmp_path / "sdk-runs")
    (tmp_path / "runner.err").write_bytes(b"")

    def run_process(workspace, turn_request, events, *args):
        events.append(
            {"type": "trace", "kind": "результат хода", "data": {"status": "error", "error": {"message": "Weekly usage limit reached"}}}
        )
        events.append({"type": "done", "status": "error"})
        return SimpleNamespace(cancelled=False, timed_out=False, proc=SimpleNamespace(returncode=0))

    monkeypatch.setattr(headless, "_run_process", run_process)
    request = headless.request(run_id="run-2", prompt="p", title="t", workspace=tmp_path)
    turn = headless.run_turn(tmp_path, request, beat=lambda _: True, activity=lambda _: "", timeout_s=60, cancelled_text="")
    assert turn.outcome == "error" and turn.error == "Weekly usage limit reached"


def test_kpi_task_lists_ready_sources(db, tmp_path):
    workspace = tmp_path / "kpi"
    workspace.mkdir()
    assert salary_kpi_agent._documents(db, COMPANY, workspace) == ""
    _attach(db, "черновик.xlsx")
    ready = salary_sources.create_source(
        db, company=COMPANY, file_name="план.csv", data="участок;план\nА;10".encode(), author="", run_id="", description=DESCRIPTION
    )
    section = salary_kpi_agent._documents(db, COMPANY, workspace)
    assert "documents.json" in section and "«Документ: <name>»" in section
    listed = json.loads((workspace / "documents.json").read_text(encoding="utf-8"))
    assert [(item["name"], item["description"]) for item in listed] == [("план.csv", DESCRIPTION)]
    assert (workspace / "documents" / f"{ready.id}-план.csv").exists()
    assert "участок;план" in (workspace / "documents" / f"{ready.id}.txt").read_text(encoding="utf-8")
