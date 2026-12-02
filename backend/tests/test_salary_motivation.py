"""Мотивация на вкладке «Зарплата»: запись KPI агентом, действующий список и архив, текст положения."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.salary_motivation import MotivationKpi, MotivationUpload
from app.services import salary_motivation as motivation
from app.services.server_agents import motivation_agent, motivation_tools

COMPANY = "ИТЦ"


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine, tables=[MotivationUpload.__table__, MotivationKpi.__table__])
    session = sessionmaker(bind=engine, future=True)()
    yield session
    session.close()


def _position(name: str, department: str = "Служба качества / Группа ОТК / Участок 1", **extra) -> dict:
    return {
        "position": name,
        "department": department,
        "kpis": [
            {"name": "Выполнение плана", "weight_pct": 60, "formula": "факт / план", "source": "1С"},
            {"name": "Качество", "weight_pct": 40},
        ],
        **extra,
    }


def _upload(db, run_id: str = "run-1") -> MotivationUpload:
    return motivation.create_upload(db, company=COMPANY, file_name="положение.docx", author="Тест", run_id=run_id)


def _workspace(tmp_path, upload: MotivationUpload):
    (tmp_path / motivation_tools.RUN_FILE).write_text(
        json.dumps({"upload_id": upload.id, "run_id": upload.run_id}), encoding="utf-8"
    )
    return tmp_path


def test_split_org_takes_service_and_group():
    assert motivation.split_org("Производство / Участок сборки") == ("Производство", "", "Участок сборки")
    assert motivation.split_org("Служба качества / Группа ОТК / Участок 1") == (
        "Служба качества",
        "Группа ОТК",
        "Участок 1",
    )


def test_save_publishes_and_archives_previous(db, tmp_path):
    first = _upload(db, "run-1")
    motivation_tools.save(db, _workspace(tmp_path, first), {"positions": [_position("Мастер участка")]})
    assert motivation.finish_upload(db, first.id, "finished") == "current"

    second = _upload(db, "run-2")
    result = motivation_tools.save(
        db,
        _workspace(tmp_path, second),
        {
            "document_title": "Положение о премировании",
            "calculation_rule": "Премия = оклад × коэффициент",
            "positions": [_position("Мастер участка", card_no=1), _position("Диспетчер", card_no=2)],
        },
    )
    assert (result["positions_total"], result["kpis_total"], result["warnings"]) == (2, 4, [])
    assert motivation.finish_upload(db, second.id, "finished") == "current"

    uploads = {row["id"]: row for row in motivation.list_uploads(db, COMPANY)}
    assert uploads[first.id]["status"] == "archived" and uploads[first.id]["archived_at"]
    assert uploads[second.id]["status"] == "current"
    assert uploads[second.id]["document_title"] == "Положение о премировании"
    cards = motivation.positions(db, second.id)
    assert [card["position"] for card in cards] == ["Мастер участка", "Диспетчер"]
    assert cards[0]["service"] == "Служба качества" and cards[0]["group"] == "Группа ОТК"
    assert cards[0]["kpis"][0] == {
        "no": 1,
        "name": "Выполнение плана",
        "weight_pct": 60,
        "formula": "факт / план",
        "source": "1С",
    }
    assert len(motivation.positions(db, first.id)) == 1


def test_one_parse_per_company(db):
    _upload(db, "run-1")
    with pytest.raises(motivation.MotivationError) as busy:
        _upload(db, "run-2")
    assert busy.value.status_code == 409


def test_same_position_replaces_card_and_weights_are_checked(db, tmp_path):
    upload = _upload(db)
    workspace = _workspace(tmp_path, upload)
    motivation_tools.save(db, workspace, {"positions": [_position("Мастер участка")]})
    fixed = _position("мастер участка")
    fixed["kpis"] = [{"name": "Выполнение плана", "weight_pct": 70}]
    result = motivation_tools.save(db, workspace, {"positions": [fixed]})
    assert result["replaced"] == 1
    assert result["positions_total"] == 1 and result["kpis_total"] == 1
    assert result["warnings"] == ["«мастер участка»: веса KPI дают 70% — сверь с документом"]


def test_tool_refuses_foreign_or_closed_run(db, tmp_path):
    upload = _upload(db)
    (tmp_path / motivation_tools.RUN_FILE).write_text(
        json.dumps({"upload_id": upload.id, "run_id": "чужой"}), encoding="utf-8"
    )
    with pytest.raises(motivation.MotivationError):
        motivation_tools.save(db, tmp_path, {"positions": [_position("Мастер участка")]})
    workspace = _workspace(tmp_path, upload)
    with pytest.raises(motivation_tools.ToolRefused):
        motivation_tools.save(db, workspace, {"positions": [{"position": " ", "kpis": [{"name": "А", "weight_pct": 1}]}]})
    motivation_tools.save(db, workspace, {"positions": [_position("Мастер участка")]})
    assert motivation.finish_upload(db, upload.id, "error", "сбой") == "error"
    assert db.query(MotivationKpi).count() == 0
    with pytest.raises(motivation.MotivationError):
        motivation_tools.save(db, workspace, {"positions": [_position("Мастер участка")]})


def test_finish_without_positions_is_error(db):
    upload = _upload(db)
    assert motivation.finish_upload(db, upload.id, "finished") == "error"
    assert motivation.get_upload(db, upload.id)["error"] == "Агент закончил работу, но не записал ни одной должности"


def test_cancel_reaches_agent_and_stale_parse_is_closed(db):
    upload = _upload(db)
    assert motivation.beat(db, upload.id, "Читает документ") is True
    motivation.request_cancel(db, upload.id)
    assert motivation.beat(db, upload.id, "Читает документ") is False

    stale = db.get(MotivationUpload, upload.id)
    stale.heartbeat_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    db.commit()
    assert motivation.close_stale(db, COMPANY) is True
    assert motivation.get_upload(db, upload.id)["status"] == "cancelled"


def test_document_text_keeps_table_rows():
    from docx import Document

    document = Document()
    document.add_paragraph("Карта KPI 5.1. Мастер участка")
    table = document.add_table(rows=2, cols=3)
    for cell, value in zip(table.rows[0].cells, ("№", "Показатель", "Вес, %")):
        cell.text = value
    for cell, value in zip(table.rows[1].cells, ("1", "Выполнение плана", "60")):
        cell.text = value
    buffer = io.BytesIO()
    document.save(buffer)
    text = motivation_agent.document_text("положение.docx", buffer.getvalue())
    assert text.splitlines()[:3] == [
        "Карта KPI 5.1. Мастер участка",
        "| № | Показатель | Вес, % |",
        "| 1 | Выполнение плана | 60 |",
    ]


def test_activity_names_the_save_command():
    assert motivation_agent.activity(
        {"type": "tool_call", "status": "running", "name": "shell", "args": "tool.cmd motivation-save batches/batch-1.json"}
    ) == "Записывает должности в базу"
    assert motivation_agent.activity({"type": "tool_call", "status": "running", "name": "read"}) == "Читает документ"
    assert motivation_agent.activity({"type": "status", "text": "Инструменты: 40"}) == ""
