from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.jwt import AuthContext
from app.db.base import Base
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchDocument, ScreenWatchFragment, ScreenWatchPause
from app.services.screen_watch import analyst, campaigns, documents

DAY = date(2026, 11, 12)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'watch.db'}", future=True)
    Base.metadata.create_all(
        engine,
        tables=[
            ScreenWatchCampaign.__table__,
            ScreenWatchFragment.__table__,
            ScreenWatchPause.__table__,
            ScreenWatchDocument.__table__,
        ],
    )
    monkeypatch.setattr(campaigns.settings, "screen_watch_storage_dir", tmp_path)
    monkeypatch.setattr(campaigns, "_today", lambda: DAY)
    factory = sessionmaker(bind=engine, future=True)
    for module in (analyst, documents):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(analyst, "WORK_ROOT", tmp_path / "analysis")
    monkeypatch.setattr(analyst, "SDK_ROOT", tmp_path / "analysis" / ".sdk")
    monkeypatch.setattr(analyst.access_advisor, "runner_problem", lambda: "")
    monkeypatch.setattr(analyst.access_advisor, "_remember_history", lambda **_: None)
    session = factory()
    yield session
    session.close()


def _campaign(db, count: int, *, hint=lambda index: f"процесс {index // 10}", active=lambda index: True):
    """count фрагментов по 30 секунд с 09:00, все расшифрованы и ждут разбора."""
    row, _ = campaigns.create(db, AuthContext(user_id="u1", fio="Ильченко Екатерина Александровна"), 1)
    start = datetime(2026, 11, 12, 9, 0, 0)
    for index in range(count):
        moment = (start + timedelta(seconds=30 * index)).strftime("%H:%M:%S")
        campaigns.accept_fragment(
            db, row, day=DAY.isoformat(), local_time=moment, started_ms=1_700_000_000_000 + index * 30_000,
            duration_ms=30_000, mime="video/webm;codecs=vp9", data=b"webm", events=[],
        )
        item = db.query(ScreenWatchFragment).filter_by(local_time=moment).one()
        item.status = "done"
        item.transcript = {
            "active": active(index),
            "summary": f"Действие {index}",
            "steps": [f"Шаг {index}"],
            "apps": ["Outlook"],
            "objects": [],
            "process_hint": hint(index),
        }
    db.commit()
    return row


def _write_processes(workspace: Path, until: str) -> None:
    data = {
        "summary": "Почта",
        "processes": [
            {
                "id": "bp-1",
                "name": "Разбор почты",
                "intervals": [{"day": DAY.isoformat(), "from": "09:00", "to": until, "what": "письма"}],
            }
        ],
    }
    (workspace / "processes.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _last_time(workspace: Path) -> str:
    timeline = json.loads((workspace / "timeline.json").read_text(encoding="utf-8"))
    return timeline[-1]["to"][:5]


def _analyzed(db) -> int:
    db.expire_all()
    return db.query(ScreenWatchFragment).filter_by(analyzed=True).count()


def test_compact_drops_idle_and_glues_fragments_of_one_process():
    def item(start: str, end: str, hint: str, *, active: bool = True, summary: str = "") -> dict:
        return {
            "day": "2026-11-12", "from": start, "to": end, "active": active, "apps": ["Outlook"],
            "summary": summary or f"{start}", "steps": [start], "objects": [], "process_hint": hint,
        }

    timeline = [
        item("09:00:00", "09:00:30", "почта"),
        item("09:00:30", "09:01:00", "почта"),
        item("09:01:00", "09:01:30", "", active=False),
        item("09:01:30", "09:02:00", "почта"),
        item("09:10:00", "09:10:30", "почта"),
        item("09:10:30", "09:11:00", "КП"),
        item("09:11:00", "09:11:30", ""),
        item("09:11:30", "09:12:00", ""),
    ]
    out = analyst.compact(timeline)
    # Простой убран; почта до перерыва — один промежуток, после разрыва в 8 минут — новый; без подсказки не склеиваем.
    assert [(row["from"], row["to"], row["process_hint"]) for row in out] == [
        ("09:00:00", "09:02:00", "почта"),
        ("09:10:00", "09:10:30", "почта"),
        ("09:10:30", "09:11:00", "КП"),
        ("09:11:00", "09:11:30", ""),
        ("09:11:30", "09:12:00", ""),
    ]
    assert out[0]["steps"] == ["09:00:00", "09:00:30", "09:01:30"] and "active" not in out[0]


def test_long_recording_is_analyzed_in_half_hour_portions_with_medium_fast_and_30_minutes(db, monkeypatch):
    row = _campaign(db, 135)
    calls: list[dict] = []

    def agent(run_id, workspace, prompt, title, **params):
        timeline = json.loads((workspace / "timeline.json").read_text(encoding="utf-8"))
        calls.append({"params": params, "timeline": len(timeline), "prompt": prompt})
        _write_processes(workspace, _last_time(workspace))
        return []

    monkeypatch.setattr(analyst, "run_agent", agent)
    assert analyst.analyze(row.id) is True
    # 135 фрагментов (час с небольшим) — три хода: 60 + 60 + 15, каждый — полчаса записи.
    assert [call["prompt"].split("Новая часть записи: ")[1].split(" ")[0] for call in calls] == ["60", "60", "15"]
    # Лента сжата: десять фрагментов одной подсказки — один промежуток.
    assert [call["timeline"] for call in calls] == [6, 6, 2]
    assert all(call["params"] == {"model_params": analyst.MODEL_PARAMS, "timeout_s": 30 * 60} for call in calls)
    assert analyst.MODEL_PARAMS == [{"id": "reasoning_effort", "value": "medium"}, {"id": "fast", "value": "true"}]
    assert analyst.RUN_LEASE > timedelta(seconds=analyst.TURN_TIMEOUT_S)
    assert _analyzed(db) == 135
    db.refresh(row)
    assert (row.analysis_status, row.analysis_failures) == ("ok", 0)


def test_timeout_keeps_the_saved_draft_and_continues_with_a_smaller_portion(db, monkeypatch):
    row = _campaign(db, 60)
    calls: list[int] = []

    def agent(run_id, workspace, prompt, title, **_):
        calls.append(int(prompt.split("Новая часть записи: ")[1].split(" ")[0]))
        if len(calls) == 1:
            # Черновик до 09:14 готов, но ход не уложился.
            _write_processes(workspace, "09:14")
            raise TimeoutError("ход конфигурации 2 не уложился в 30 мин")
        _write_processes(workspace, _last_time(workspace))
        return []

    monkeypatch.setattr(analyst, "run_agent", agent)
    assert analyst.analyze(row.id) is True
    # Первый ход сохранил фрагменты до 09:14 включительно (30 штук), остаток — порцией вдвое меньше.
    assert calls == [60, 30]
    assert _analyzed(db) == 60
    db.refresh(row)
    assert (row.analysis_status, row.analysis_failures) == ("ok", 0)
    assert row.processes[0]["intervals"][-1]["to"] == "09:30"


def test_three_failures_in_a_row_stop_the_analysis_until_the_button(db, monkeypatch):
    row = _campaign(db, 60)
    calls: list[int] = []

    def agent(run_id, workspace, prompt, title, **_):
        calls.append(int(prompt.split("Новая часть записи: ")[1].split(" ")[0]))
        raise TimeoutError("ход конфигурации 2 не уложился в 30 мин")

    monkeypatch.setattr(analyst, "run_agent", agent)
    assert analyst.analyze(row.id) is False
    # Каждый повтор — вдвое меньшей порцией, после третьей неудачи — стоп с понятной ошибкой.
    assert calls == [60, 30, 15]
    db.refresh(row)
    assert row.analysis_failures == 3 and row.analysis_status == "error"
    assert "сам больше не повторится" in row.analysis_error and "Разобрать сейчас" in row.analysis_error
    assert _analyzed(db) == 0

    # Тик и конец периода тех же данных больше не берут, страница объясняет, что делать.
    assert analyst._campaigns_with_news() == []
    assert analyst.analyze(row.id) is False and len(calls) == 3
    campaigns.finish(db, row)
    monkeypatch.setattr(analyst, "analyze_soon", lambda *a, **k: pytest.fail("разбор повторился сам"))
    documents.settle(db, row)
    assert "Разобрать сейчас" in documents.readiness(db, row)["reason"]

    # Кнопка «Разобрать сейчас» начинает снова с полной порции.
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    monkeypatch.setattr(
        analyst,
        "run_agent",
        lambda run_id, workspace, prompt, title, **_: _write_processes(workspace, _last_time(workspace)) or [],
    )
    assert analyst.analyze(row.id, manual=True) is True
    assert _analyzed(db) == 60
    db.refresh(row)
    assert row.analysis_failures == 0


def test_idle_portion_is_marked_without_running_the_agent(db, monkeypatch):
    row = _campaign(db, 10, active=lambda index: False)
    monkeypatch.setattr(analyst, "run_agent", lambda *a, **k: pytest.fail("агенту нечего разбирать"))
    assert analyst.analyze(row.id) is True
    assert _analyzed(db) == 10


def test_screen_watch_turn_uses_its_own_sdk_store_and_removes_it(db, monkeypatch, tmp_path):
    seen: list[Path] = []

    def turn(request, *, timeout_s):
        store = Path(request["storeDir"])
        assert store.is_dir() and store.parent == analyst.SDK_ROOT
        (store / "checkpoints.ndjson").write_text("{}\n", encoding="utf-8")
        seen.append(store)
        return []

    monkeypatch.setattr(analyst.access_advisor, "_model", lambda: ("grok-4.7", []))
    monkeypatch.setattr(analyst.access_advisor, "_turn", turn)
    workspace = tmp_path / "turn"
    workspace.mkdir()
    analyst.run_agent("run-1", workspace, "prompt", "title")
    assert seen and not seen[0].exists()
