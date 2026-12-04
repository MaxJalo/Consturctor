from __future__ import annotations

import json
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.jwt import AuthContext
from app.db.base import Base
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchDocument, ScreenWatchFragment, ScreenWatchPause
from app.services.screen_watch import analyst, campaigns, documents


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
    factory = sessionmaker(bind=engine, future=True)
    monkeypatch.setattr(documents, "SessionLocal", factory)
    monkeypatch.setattr(documents, "WORK_ROOT", tmp_path / "work")
    monkeypatch.setattr(documents.access_advisor, "runner_problem", lambda: "")
    monkeypatch.setattr(documents.access_advisor, "_remember_history", lambda **_: None)
    session = factory()
    yield session
    session.close()


def _today(monkeypatch, value: date) -> None:
    monkeypatch.setattr(campaigns, "_today", lambda: value)


def _auth() -> AuthContext:
    return AuthContext(user_id="u1", fio="Иванов Иван Иванович", position="Менеджер")


def _fragment(db, row, day: str, time: str = "10:00:00"):
    return campaigns.accept_fragment(
        db, row, day=day, local_time=time, started_ms=1_700_000_000_000, duration_ms=30_000,
        mime="video/webm;codecs=vp9", data=b"webm", events=[],
    )


def test_two_days_count_only_days_at_the_computer(db, monkeypatch):
    first = date(2026, 11, 12)
    _today(monkeypatch, first)
    row, key = campaigns.create(db, _auth(), 2)
    assert campaigns.by_key(db, key).id == row.id
    assert campaigns.start_day(db, row, first.isoformat())["recording"] is True
    assert campaigns.start_day(db, row, first.isoformat())["days"] == ["2026-11-12"]

    # Завтра его не было, послезавтра он снова сел за компьютер — это второй день.
    third = first + timedelta(days=2)
    _today(monkeypatch, third)
    state = campaigns.start_day(db, row, third.isoformat())
    assert state["recording"] is True
    assert state["days"] == ["2026-11-12", "2026-11-14"]

    fourth = third + timedelta(days=1)
    _today(monkeypatch, fourth)
    state = campaigns.start_day(db, row, fourth.isoformat())
    assert state["recording"] is False
    assert state["finished"] is True
    assert row.status == campaigns.FINISHED


def test_late_fragment_of_a_counted_day_is_still_accepted(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    assert _fragment(db, row, day.isoformat())["accepted"] is True
    _today(monkeypatch, day + timedelta(days=1))
    assert _fragment(db, row, (day + timedelta(days=1)).isoformat())["accepted"] is False
    # Фрагмент первого дня ждал связи и пришёл уже после конца наблюдения.
    assert _fragment(db, row, day.isoformat(), "18:30:00")["accepted"] is True
    assert db.query(ScreenWatchFragment).count() == 2
    assert db.query(ScreenWatchFragment).first().mime == "video/webm"


def test_new_campaign_stops_previous_and_revokes_its_key(db, monkeypatch):
    _today(monkeypatch, date(2026, 11, 12))
    old, old_key = campaigns.create(db, _auth(), 5)
    new, _ = campaigns.create(db, _auth(), 1)
    assert old.status == campaigns.STOPPED
    with pytest.raises(PermissionError):
        campaigns.by_key(db, old_key)
    assert campaigns.active_for(db, "u1").id == new.id


def test_week_is_five_days_and_other_periods_are_rejected(db, monkeypatch):
    _today(monkeypatch, date(2026, 11, 12))
    assert campaigns.create(db, _auth(), 5)[0].days_total == 5
    with pytest.raises(campaigns.WatchError):
        campaigns.create(db, _auth(), 7)


def test_custom_period_records_every_day_until_the_chosen_date(db, monkeypatch):
    first = date(2026, 11, 12)
    _today(monkeypatch, first)
    row, _ = campaigns.create(db, _auth(), 0, "2026-11-14")
    assert row.until_day == "2026-11-14" and row.days_total == 3
    for offset in range(3):
        day = first + timedelta(days=offset)
        _today(monkeypatch, day)
        assert campaigns.start_day(db, row, day.isoformat())["recording"] is True
    assert not documents.period_over(row)
    assert documents.readiness(db, row)["reason"].endswith("14.11.2026")
    after = first + timedelta(days=3)
    _today(monkeypatch, after)
    state = campaigns.start_day(db, row, after.isoformat())
    assert state["finished"] is True and state["days"] == ["2026-11-12", "2026-11-13", "2026-11-14"]
    assert row.status == campaigns.FINISHED and documents.period_over(row)


def test_custom_period_date_is_checked(db, monkeypatch):
    _today(monkeypatch, date(2026, 11, 12))
    for bad in ("2026-11-11", "2026-13-01", "завтра", "2027-03-01"):
        with pytest.raises(campaigns.WatchError):
            campaigns.create(db, _auth(), 0, bad)
    assert campaigns.create(db, _auth(), 0, "2026-11-12")[0].days_total == 1


def test_finish_now_opens_documents_and_keeps_the_queue_key(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, key = campaigns.create(db, _auth(), 5)
    _transcribed(db, row, "09:10:00", "Письмо")
    row.processes = PROCESSES
    campaigns.set_paused(db, row, True, source="page", comment="на обед")
    campaigns.finish(db, row)
    assert row.status == campaigns.FINISHED
    assert db.query(ScreenWatchPause).one().ended_by == "stop"
    assert documents.readiness(db, row)["ready"] is True
    # Хвост очереди с этого компьютера ещё дойдёт.
    assert campaigns.by_key(db, key).id == row.id
    assert _fragment(db, row, day.isoformat(), "17:00:00")["accepted"] is True


def test_rest_stops_recording_until_tomorrow(db, monkeypatch):
    first = date(2026, 11, 12)
    _today(monkeypatch, first)
    row, _ = campaigns.create(db, _auth(), 2)
    campaigns.start_day(db, row, first.isoformat())
    campaigns.set_paused(db, row, True, source="page", comment="к руководителю")
    state = campaigns.set_rest(db, row, True, first.isoformat())
    assert state["recording"] is False and state["restDay"] == "2026-11-12" and state["finished"] is False
    # Пауза до завтра не тянется.
    assert state["paused"] is False and db.query(ScreenWatchPause).one().ended_by == "rest"
    assert campaigns.start_day(db, row, first.isoformat())["recording"] is False
    second = first + timedelta(days=1)
    _today(monkeypatch, second)
    state = campaigns.start_day(db, row, second.isoformat())
    assert state["recording"] is True and state["days"] == ["2026-11-12", "2026-11-13"]


def test_rest_day_is_not_counted_and_can_be_undone(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    campaigns.set_rest(db, row, True, day.isoformat())
    assert campaigns.start_day(db, row, day.isoformat())["days"] == []
    state = campaigns.set_rest(db, row, False, day.isoformat())
    assert state["restDay"] == ""
    assert campaigns.start_day(db, row, day.isoformat())["recording"] is True
    campaigns.finish(db, row)
    with pytest.raises(campaigns.WatchError):
        campaigns.set_rest(db, row, True, day.isoformat())


def test_day_far_from_server_clock_is_rejected(monkeypatch):
    _today(monkeypatch, date(2026, 11, 12))
    with pytest.raises(campaigns.WatchError):
        campaigns.valid_day("2026-11-20")


def test_merge_keeps_intervals_the_agent_dropped():
    known = {
        "summary": "",
        "processes": [
            {"id": "bp-1", "name": "Почта", "intervals": [{"day": "2026-11-12", "from": "09:00", "to": "09:20", "what": "письма"}]},
            {"id": "bp-2", "name": "Протоколы", "intervals": [{"day": "2026-11-12", "from": "09:30", "to": "09:40", "what": "задачи"}]},
        ],
    }
    written = {
        "summary": "Работает с почтой",
        "processes": [
            {
                "id": "bp-1",
                "name": "Почта",
                "intervals": [{"day": "2026-11-12", "from": "10:00", "to": "10:30", "what": "новые письма"}],
            }
        ],
    }
    merged = analyst.merge(known, written)
    by_id = {item["id"]: item for item in merged["processes"]}
    assert [item["from"] for item in by_id["bp-1"]["intervals"]] == ["09:00", "10:00"]
    assert "bp-2" in by_id
    assert merged["summary"] == "Работает с почтой"


def test_merge_does_not_return_interval_merged_into_a_longer_one():
    known = {"processes": [{"id": "bp-1", "name": "Почта", "intervals": [{"day": "2026-11-12", "from": "09:00", "to": "09:20"}]}]}
    written = {"processes": [{"id": "bp-1", "name": "Почта", "intervals": [{"day": "2026-11-12", "from": "09:00", "to": "09:45"}]}]}
    intervals = analyst.merge(known, written)["processes"][0]["intervals"]
    assert [(item["from"], item["to"]) for item in intervals] == [("09:00", "09:45")]


def test_state_counts_fragments_and_process_minutes(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    _fragment(db, row, day.isoformat())
    row.processes = [{"id": "bp-1", "name": "Почта", "intervals": [{"day": "2026-11-12", "from": "09:00", "to": "09:45"}]}]
    db.commit()
    state = campaigns.state_out(db, row)
    assert state["fragments"]["pending"] == 1
    assert state["processes"][0]["minutes"] == 45


def test_pause_is_logged_and_stops_recording(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    assert campaigns.start_day(db, row, day.isoformat())["recording"] is True
    paused = campaigns.set_paused(
        db, row, True, source="recorder", day=day.isoformat(), local_time="11:20:00", comment="  на обед  "
    )
    assert paused["paused"] is True and paused["recording"] is False
    # Второе нажатие не открывает новую паузу.
    campaigns.set_paused(db, row, True, source="recorder", day=day.isoformat(), local_time="11:21:00")
    assert db.query(ScreenWatchPause).count() == 1
    resumed = campaigns.set_paused(db, row, False, source="recorder", day=day.isoformat(), local_time="11:35:00")
    assert resumed["paused"] is False and resumed["recording"] is True
    state = campaigns.state_out(db, row)
    assert state["paused"] is False
    assert [(p["timeFrom"], p["timeTo"], p["endedBy"], p["comment"]) for p in state["pauses"]] == [
        ("11:20:00", "11:35:00", "resume", "на обед")
    ]


def test_pause_without_comment_is_allowed(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    paused = campaigns.set_paused(db, row, True, source="page", day=day.isoformat(), local_time="11:00:00", comment="   ")
    assert paused["paused"] is True and paused["pausedComment"] == ""
    assert db.query(ScreenWatchPause).one().comment == ""


def test_paused_day_is_not_counted_and_stop_closes_the_pause(db, monkeypatch):
    first = date(2026, 11, 12)
    _today(monkeypatch, first)
    row, _ = campaigns.create(db, _auth(), 2)
    campaigns.start_day(db, row, first.isoformat())
    campaigns.set_paused(db, row, True, source="page", comment="к руководителю")
    # Назавтра пауза ещё стоит — этот день в срок не входит.
    second = first + timedelta(days=1)
    _today(monkeypatch, second)
    state = campaigns.start_day(db, row, second.isoformat())
    assert state["days"] == ["2026-11-12"] and state["recording"] is False and state["paused"] is True
    campaigns.stop(db, row)
    pause = db.query(ScreenWatchPause).one()
    assert pause.ended_at is not None and pause.ended_by == "stop"
    with pytest.raises(campaigns.WatchError):
        campaigns.set_paused(db, row, True, source="page")


def test_pause_time_from_the_future_falls_back_to_server_time(db, monkeypatch):
    _today(monkeypatch, date(2026, 11, 12))
    row, _ = campaigns.create(db, _auth(), 1)
    future = int((campaigns._now() + timedelta(hours=3)).timestamp() * 1000)
    campaigns.set_paused(db, row, True, source="recorder", at_ms=future, comment="в банк")
    pause = db.query(ScreenWatchPause).one()
    assert campaigns._utc(pause.started_at) <= campaigns._now()


PROCESSES = [
    {
        "id": "bp-1",
        "name": "Регистрация входящих писем",
        "description": "Письма клиентов регистрируются в 1С",
        "apps": ["Outlook", "1С:ERP"],
        "steps": ["Открыть письмо", "Создать входящий документ"],
        "intervals": [{"day": "2026-11-12", "from": "09:00", "to": "09:30", "what": "регистрировал письма"}],
    },
    {
        "id": "bp-2",
        "name": "Подготовка коммерческого предложения",
        "description": "КП по запросу клиента",
        "apps": ["Word"],
        "steps": ["Заполнить шаблон КП"],
        "intervals": [{"day": "2026-11-12", "from": "11:00", "to": "11:20", "what": "готовил КП"}],
    },
]


def _transcribed(db, row, time: str, summary: str) -> None:
    _fragment(db, row, "2026-11-12", time)
    item = db.query(ScreenWatchFragment).filter_by(local_time=time).one()
    item.status, item.analyzed = "done", True
    item.transcript = {"active": True, "summary": summary, "steps": [summary], "apps": [], "objects": []}
    db.commit()


def _finished_campaign(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    _transcribed(db, row, "09:10:00", "Письмо ООО Ромашка зарегистрировано")
    _transcribed(db, row, "11:05:00", "КП для ООО Ромашка")
    row.processes = PROCESSES
    db.commit()
    _today(monkeypatch, day + timedelta(days=1))
    documents.settle(db, row)
    return row


def _markdown(title: str) -> str:
    return f"# {title}\n\n**Исполнитель:** Иванов Иван Иванович, Менеджер\n\n## 1. Общие положения\n\n" + "Текст нормы. " * 30


def test_documents_open_only_after_the_whole_period(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 2)
    _transcribed(db, row, "09:10:00", "Письмо")
    row.processes = PROCESSES
    db.commit()
    assert documents.readiness(db, row)["stage"] == "recording"
    with pytest.raises(campaigns.WatchError):
        documents.start(db, row)
    # Прошёл календарный день, но записан только один из двух — период не закончился.
    _today(monkeypatch, day + timedelta(days=1))
    documents.settle(db, row)
    assert row.status == campaigns.ACTIVE
    assert documents.readiness(db, row)["stage"] == "recording"
    campaigns.stop(db, row)
    info = documents.readiness(db, row)
    assert info["stage"] == "incomplete" and info["ready"] is False
    with pytest.raises(campaigns.WatchError):
        documents.start(db, row)
    assert db.query(ScreenWatchDocument).count() == 0


def test_stopped_on_the_last_day_opens_documents_the_next_day(db, monkeypatch):
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    _transcribed(db, row, "09:10:00", "Письмо")
    row.processes = PROCESSES
    campaigns.stop(db, row)
    info = documents.readiness(db, row)
    assert info["stage"] == "recording" and "12.11.2026" in info["reason"]
    _today(monkeypatch, day + timedelta(days=1))
    assert documents.readiness(db, row)["ready"] is True


def test_documents_wait_for_last_transcription_and_analysis(db, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(documents.analyst, "analyze_soon", lambda campaign_id: calls.append(campaign_id) or True)
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 1)
    _fragment(db, row, day.isoformat(), "17:59:30")
    _today(monkeypatch, day + timedelta(days=1))
    documents.settle(db, row)
    assert row.status == campaigns.FINISHED
    assert documents.readiness(db, row)["stage"] == "settling" and calls == []
    fragment = db.query(ScreenWatchFragment).one()
    fragment.status = "done"
    db.commit()
    documents.settle(db, row)
    assert calls == [row.id]
    assert documents.readiness(db, row)["stage"] == "settling"
    fragment.analyzed = True
    db.commit()
    assert documents.readiness(db, row)["stage"] == "empty"
    row.processes = PROCESSES
    db.commit()
    assert documents.readiness(db, row) == {"stage": "ready", "ready": True, "reason": ""}


def test_next_builds_instruction_per_process_and_regulation_last(db, monkeypatch, tmp_path):
    row = _finished_campaign(db, monkeypatch)
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    seen: list[str] = []

    def agent(run_id, workspace, prompt, title, **_):
        if (workspace / "process.json").is_file():
            process = json.loads((workspace / "process.json").read_text(encoding="utf-8"))
            fragments = json.loads((workspace / "fragments.json").read_text(encoding="utf-8"))
            seen.append(process["id"])
            # В инструкцию по процессу идут только расшифровки его интервалов.
            assert [item["from"] for item in fragments] == (["09:10:00"] if process["id"] == "bp-1" else ["11:05:00"])
            assert "Иванов Иван Иванович, Менеджер" in prompt
            (workspace / "instruction.md").write_text(_markdown(f"Инструкция по выполнению процесса «{process['name']}»"), encoding="utf-8")
        else:
            seen.append("regulation")
            assert len(list((workspace / "instructions").glob("*.md"))) == 2
            assert "## 6. Организация работы" in prompt
            (workspace / "regulation.md").write_text(_markdown("Регламент работы менеджера"), encoding="utf-8")
        return []

    monkeypatch.setattr(documents.analyst, "run_agent", agent)
    documents.start(db, row)
    assert documents.state_out(db, row)["status"] == "running"
    documents.run(row.id)
    assert seen == ["bp-1", "bp-2", "regulation"]
    db.expire_all()
    state = documents.state_out(db, row)
    assert state["status"] == "done"
    assert [(item["kind"], item["file"]) for item in state["items"]] == [
        ("instruction", True),
        ("instruction", True),
        ("regulation", True),
    ]
    first = documents.document_file(db, row, state["items"][0]["id"])
    assert first.name == "01 Инструкция по выполнению процесса «Регистрация входящих писем».docx"
    with zipfile.ZipFile(first) as docx:
        assert "Регистрация входящих писем" in docx.read("word/document.xml").decode("utf-8")
    # Второе «Далее» не заводит документы заново.
    documents.start(db, row)
    assert db.query(ScreenWatchDocument).count() == 3


def test_yes_create_regulation_builds_documents_without_next(db, monkeypatch):
    kicked: list[str] = []
    analyzed: list[str] = []
    monkeypatch.setattr(documents, "kick", lambda campaign_id: kicked.append(campaign_id))
    monkeypatch.setattr(documents.analyst, "analyze_soon", lambda campaign_id: analyzed.append(campaign_id) or True)
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 5)
    _transcribed(db, row, "09:10:00", "Письмо")
    # Хвост записи расшифрован, но агент процессов его ещё не разобрал.
    tail = db.query(ScreenWatchFragment).one()
    tail.analyzed = False
    row.processes = PROCESSES
    db.commit()
    campaigns.finish(db, row)
    assert row.documents_requested is True
    documents.settle(db, row)
    assert analyzed == [row.id] and db.query(ScreenWatchDocument).count() == 0
    assert documents.state_out(db, row)["requested"] is True

    tail.analyzed = True
    db.commit()
    documents.settle(db, row)
    kinds = [item.kind for item in db.query(ScreenWatchDocument).order_by(ScreenWatchDocument.position)]
    assert kinds == ["instruction", "instruction", "regulation"]
    assert kicked == [row.id]
    # Повторный заход на страницу очередь не дублирует.
    documents.settle(db, row)
    assert db.query(ScreenWatchDocument).count() == 3


def test_period_end_still_waits_for_next(db, monkeypatch):
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    row = _finished_campaign(db, monkeypatch)
    assert row.status == campaigns.FINISHED and row.documents_requested is False
    assert documents.readiness(db, row)["ready"] is True
    documents.start_all_requested()
    assert db.query(ScreenWatchDocument).count() == 0


def test_tick_builds_requested_documents_when_the_page_is_closed(db, monkeypatch):
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    _today(monkeypatch, date(2026, 11, 12))
    row, _ = campaigns.create(db, _auth(), 1)
    _transcribed(db, row, "09:10:00", "Письмо")
    row.processes = PROCESSES
    db.commit()
    campaigns.finish(db, row)
    documents.start_all_requested()
    assert db.query(ScreenWatchDocument).count() == 3
    documents.start_all_requested()
    assert db.query(ScreenWatchDocument).count() == 3


def test_rebuild_reanalyzes_everything_and_rebuilds_documents(db, monkeypatch, tmp_path):
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    row = _finished_campaign(db, monkeypatch)
    assert analyst.has_news(db, row.id) is False
    documents.start(db, row)
    old = db.query(ScreenWatchDocument).order_by(ScreenWatchDocument.position).first()
    old.status = "running"
    db.commit()
    # Пока документы пишутся, разбирать заново нельзя.
    with pytest.raises(campaigns.WatchError):
        analyst.rebuild(db, row)

    old_file = tmp_path / "old.docx"
    old_file.write_bytes(b"docx")
    for item in db.query(ScreenWatchDocument).all():
        item.status, item.path = "done", str(old_file)
    db.commit()
    analyst.rebuild(db, row)
    assert db.query(ScreenWatchDocument).count() == 0 and not old_file.exists()
    assert analyst.has_news(db, row.id) is True
    assert row.documents_requested is True and row.processes == PROCESSES

    seen: dict[str, object] = {}

    def agent(run_id, workspace, prompt, title, **_):
        seen["known"] = json.loads((workspace / "processes.json").read_text(encoding="utf-8"))
        (workspace / "processes.json").write_text(
            json.dumps({"summary": "Только почта", "processes": [PROCESSES[0]]}, ensure_ascii=False), encoding="utf-8"
        )
        return []

    monkeypatch.setattr(analyst, "SessionLocal", documents.SessionLocal)
    monkeypatch.setattr(analyst, "WORK_ROOT", tmp_path / "analysis")
    monkeypatch.setattr(analyst, "run_agent", agent)
    monkeypatch.setattr(analyst.access_advisor, "_remember_history", lambda **_: None)
    assert analyst.analyze(row.id, fresh=True) is True
    # Разбор заново не видит прежних процессов: лишний процесс из старого разбора уходит.
    assert seen["known"] == {"summary": "", "processes": []}
    db.expire_all()
    assert [item["id"] for item in row.processes] == ["bp-1"]
    kinds = [item.kind for item in db.query(ScreenWatchDocument).order_by(ScreenWatchDocument.position)]
    assert kinds == ["instruction", "regulation"]


def test_analyze_button_builds_regulation_in_the_middle_of_recording(db, monkeypatch, tmp_path):
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    day = date(2026, 11, 12)
    _today(monkeypatch, day)
    row, _ = campaigns.create(db, _auth(), 5)
    _transcribed(db, row, "09:10:00", "Письмо")
    fresh = db.query(ScreenWatchFragment).one()
    fresh.analyzed = False
    # Запись идёт дальше: следующий фрагмент ещё у Gemini.
    _fragment(db, row, day.isoformat(), "09:10:30")
    db.commit()
    assert documents.readiness(db, row)["stage"] == "recording"

    def agent(run_id, workspace, prompt, title, **_):
        (workspace / "processes.json").write_text(
            json.dumps({"summary": "Почта", "processes": [PROCESSES[0]]}, ensure_ascii=False), encoding="utf-8"
        )
        return []

    monkeypatch.setattr(analyst, "SessionLocal", documents.SessionLocal)
    monkeypatch.setattr(analyst, "WORK_ROOT", tmp_path / "analysis")
    monkeypatch.setattr(analyst, "run_agent", agent)
    monkeypatch.setattr(analyst.access_advisor, "_remember_history", lambda **_: None)
    # «Разобрать сейчас»: так делает эндпоинт, когда есть новые фрагменты.
    documents.discard(db, row)
    db.commit()
    assert analyst.analyze(row.id) is True
    db.expire_all()
    assert row.status == campaigns.ACTIVE
    kinds = [item.kind for item in db.query(ScreenWatchDocument).order_by(ScreenWatchDocument.position)]
    assert kinds == ["instruction", "regulation"]

    # Следующий разбор по расписанию готовые документы не трогает.
    assert analyst.analyze(row.id) is True
    assert db.query(ScreenWatchDocument).count() == 2


def test_yes_create_regulation_rebuilds_documents_made_mid_recording(db, monkeypatch, tmp_path):
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    _today(monkeypatch, date(2026, 11, 12))
    row, _ = campaigns.create(db, _auth(), 5)
    _transcribed(db, row, "09:10:00", "Письмо")
    row.processes = PROCESSES
    documents.discard(db, row)
    db.commit()
    documents.start_requested(row.id)
    old_file = tmp_path / "early.docx"
    old_file.write_bytes(b"docx")
    early = {item.id for item in db.query(ScreenWatchDocument).all()}
    for item in db.query(ScreenWatchDocument).all():
        item.status, item.path = "done", str(old_file)
    db.commit()

    campaigns.finish(db, row)
    assert db.query(ScreenWatchDocument).count() == 0 and not old_file.exists()
    documents.settle(db, row)
    rebuilt = {item.id for item in db.query(ScreenWatchDocument).all()}
    assert len(rebuilt) == 3 and not rebuilt & early


def test_documents_run_in_agent_mode_with_medium_fast_and_30_minutes(db, monkeypatch):
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)
    row = _finished_campaign(db, monkeypatch)
    turns: list[tuple[dict, int]] = []

    def turn(request, *, timeout_s):
        turns.append((request, timeout_s))
        name = "instruction.md" if (Path(request["cwd"]) / "process.json").is_file() else "regulation.md"
        (Path(request["cwd"]) / name).write_text(_markdown("Документ"), encoding="utf-8")
        return []

    monkeypatch.setattr(analyst.access_advisor, "_model", lambda: ("grok-4.7", [{"id": "reasoning_effort", "value": "xhigh"}]))
    monkeypatch.setattr(analyst.access_advisor, "SDK_STORE", documents.WORK_ROOT / "sdk")
    monkeypatch.setattr(analyst.access_advisor, "_turn", turn)
    documents.start(db, row)
    documents.run(row.id)
    assert len(turns) == 3
    for request, timeout_s in turns:
        assert request["mode"] == "agent" and request["model"] == "grok-4.7"
        assert request["modelParams"] == [{"id": "reasoning_effort", "value": "medium"}, {"id": "fast", "value": "true"}]
        assert timeout_s == 30 * 60


def test_rebuild_needs_transcribed_fragments(db, monkeypatch):
    _today(monkeypatch, date(2026, 11, 12))
    row, _ = campaigns.create(db, _auth(), 1)
    with pytest.raises(campaigns.WatchError):
        analyst.rebuild(db, row)


def test_failed_document_is_retried_and_others_are_kept(db, monkeypatch):
    row = _finished_campaign(db, monkeypatch)
    monkeypatch.setattr(documents, "kick", lambda campaign_id: None)

    def agent(run_id, workspace, prompt, title, **_):
        if (workspace / "process.json").is_file():
            process = json.loads((workspace / "process.json").read_text(encoding="utf-8"))
            if process["id"] == "bp-2":
                raise RuntimeError("You're out of usage")
            (workspace / "instruction.md").write_text(_markdown("Инструкция"), encoding="utf-8")
        else:
            (workspace / "regulation.md").write_text(_markdown("Регламент"), encoding="utf-8")
        return []

    monkeypatch.setattr(documents.analyst, "run_agent", agent)
    documents.start(db, row)
    documents.run(row.id)
    db.expire_all()
    state = documents.state_out(db, row)
    assert state["status"] == "error"
    assert [item["status"] for item in state["items"]] == ["done", "error", "done"]
    assert "out of usage" in state["items"][1]["error"]
    documents.start(db, row)
    db.expire_all()
    assert [item.status for item in db.query(ScreenWatchDocument).order_by(ScreenWatchDocument.position)] == [
        "done",
        "pending",
        "done",
    ]
