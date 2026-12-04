from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.jwt import AuthContext
from app.db.base import Base
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchDocument, ScreenWatchFragment, ScreenWatchPause
from app.services.screen_watch import analyst, campaigns, documents, screen_agent

DAY = date(2026, 12, 4)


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
    for module in (screen_agent, analyst, documents):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(screen_agent, "WORK_ROOT", tmp_path / "work")
    monkeypatch.setattr(screen_agent.access_advisor, "runner_problem", lambda: "")
    monkeypatch.setattr(screen_agent.access_advisor, "_remember_history", lambda **_: None)
    # Ход агента — в этом же потоке теста, а не в фоне.
    monkeypatch.setattr(screen_agent, "kick", lambda campaign_id: None)
    session = factory()
    yield session
    session.close()


def _auth() -> AuthContext:
    return AuthContext(user_id="u1", fio="Иванов Иван Иванович", position="Менеджер")


def _fragment(db, row, time: str, summary: str = "", *, done: bool = True) -> None:
    campaigns.accept_fragment(
        db, row, day=DAY.isoformat(), local_time=time, started_ms=1_700_000_000_000, duration_ms=30_000,
        mime="video/webm", data=b"webm", events=[],
    )
    item = db.query(ScreenWatchFragment).filter_by(local_time=time).one()
    if done:
        item.status = "done"
        item.transcript = {"active": True, "summary": summary, "steps": [summary], "apps": ["1С:ERP"], "objects": []}
    db.commit()


def _instruction(name: str) -> str:
    return f"# Инструкция: {name}\n\n## Цель и результат\n\n" + "Счёт регистрируется в 1С:ERP. " * 20


def _after_tail(monkeypatch, row) -> None:
    finished = analyst._utc(row.finished_at)
    monkeypatch.setattr(screen_agent, "_now", lambda: finished + timedelta(minutes=1))


def test_agent_recording_has_no_period_and_never_overlaps_another_recording(db, monkeypatch):
    watch, _ = campaigns.create(db, _auth(), 1)
    with pytest.raises(campaigns.WatchError, match="наблюдение для регламента"):
        campaigns.create_for_agent(db, _auth())
    campaigns.stop(db, watch)

    row, key = campaigns.create_for_agent(db, _auth())
    assert row.purpose == campaigns.AGENT and campaigns.by_key(db, key).id == row.id
    with pytest.raises(campaigns.WatchError, match="уже идёт"):
        campaigns.create_for_agent(db, _auth())
    # Наблюдение для регламента не останавливает запись для агента — оно просто не начинается.
    with pytest.raises(campaigns.WatchError, match="ИИ-агента"):
        campaigns.create(db, _auth(), 1)
    assert row.status == campaigns.ACTIVE

    # Запись идёт, пока сотрудник её не остановит: дни не кончаются.
    for offset in range(2):
        day = DAY + timedelta(days=offset)
        monkeypatch.setattr(campaigns, "_today", lambda day=day: day)
        assert campaigns.start_day(db, row, day.isoformat())["recording"] is True
    assert campaigns.period_ended(row, (DAY + timedelta(days=30)).isoformat()) is False
    # Страница «Видео экрана» (регламент) запись для агента не показывает.
    assert campaigns.latest_for(db, "u1").id == watch.id
    assert campaigns.latest_for(db, "u1", campaigns.AGENT).id == row.id


def test_agent_recording_is_not_split_into_processes_by_the_half_hour_analyst(db):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Открыл счёт")
    assert analyst._campaigns_with_news() == []


def test_stop_waits_for_transcription_then_asks_questions_then_writes_the_instruction(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Открыл входящий счёт поставщика в 1С:ERP")
    _fragment(db, row, "10:00:30", "", done=False)
    campaigns.finish(db, row)
    assert row.status == campaigns.FINISHED and not row.documents_requested
    assert screen_agent.state_out(row)["stage"] == screen_agent.TRANSCRIBING

    # Хвост ещё расшифровывается — агент ждёт.
    _after_tail(monkeypatch, row)
    assert screen_agent._step(row.id) == "wait"
    pending = db.query(ScreenWatchFragment).filter_by(local_time="10:00:30").one()
    pending.status = "done"
    pending.transcript = {"active": True, "summary": "Провёл счёт", "steps": ["Провёл счёт"], "apps": [], "objects": []}
    db.commit()

    turns: list[dict] = []

    def agent(run_id, workspace, prompt, title, **params):
        timeline = json.loads((workspace / "timeline.json").read_text(encoding="utf-8"))
        answers = json.loads((workspace / "answers.json").read_text(encoding="utf-8"))
        turns.append({"timeline": len(timeline), "answers": answers, "params": params, "prompt": prompt})
        result = {
            "reply": "Вижу регистрацию входящих счетов." if not answers else "Понял, счета приходят на почту.",
            "process": {"name": "Регистрация входящих счетов", "description": "Счёт поставщика проводится в 1С:ERP"},
        }
        if not answers:
            result["questions"] = [{"text": "Откуда приходят счета?", "why": "агент должен знать, где их брать"}]
        else:
            result["questions"] = []
            (workspace / "instruction.md").write_text(_instruction("Регистрация входящих счетов"), encoding="utf-8")
        (workspace / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return []

    monkeypatch.setattr(screen_agent.analyst, "run_agent", agent)
    screen_agent.run(row.id)
    db.expire_all()
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.QUESTIONS
    assert state["process"]["name"] == "Регистрация входящих счетов"
    assert [item["text"] for item in state["questions"]] == ["Откуда приходят счета?"]
    assert turns[0]["timeline"] == 2 and "Иванов Иван Иванович, Менеджер" in turns[0]["prompt"]
    # Тот же режим, что у инструкций наблюдения: без хода планирования, medium, fast, 30 минут.
    assert turns[0]["params"] == {"model_params": documents.MODEL_PARAMS, "timeout_s": 30 * 60}
    with pytest.raises(campaigns.WatchError):
        screen_agent.claim(db, row)

    with pytest.raises(campaigns.WatchError, match="Напишите ответ"):
        screen_agent.answer(db, row, "  ")
    screen_agent.answer(db, row, "С почты бухгалтерии")
    assert screen_agent.state_out(row)["stage"] == screen_agent.THINKING
    screen_agent.run(row.id)
    db.expire_all()
    assert turns[1]["answers"] == [{"round": 1, "questions": ["Откуда приходят счета?"], "answer": "С почты бухгалтерии"}]
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.READY and state["instruction"].startswith("# Инструкция")

    task = screen_agent.claim(db, row)
    assert task["title"] == "Регистрация входящих счетов"
    assert "Создай ИИ-агента" in task["prompt"] and _instruction("Регистрация входящих счетов").strip() in task["prompt"]
    # Второе окно не создаёт второго агента по той же инструкции.
    with pytest.raises(campaigns.WatchError, match="уже создаётся"):
        screen_agent.claim(db, row)
    screen_agent.link(db, row, session_id="s-1", agent_id="a-1")
    state = screen_agent.state_out(row)
    assert (state["stage"], state["sessionId"], state["agentId"]) == (screen_agent.DONE, "s-1", "a-1")
    # Ход разбора — переписка: реплика ИИ с вопросами, ответ сотрудника, итог ИИ. Расшифровки остаются в базе.
    assert state["chat"] == [
        {
            "role": "ai",
            "text": "Вижу регистрацию входящих счетов.",
            "questions": [{"text": "Откуда приходят счета?", "why": "агент должен знать, где их брать"}],
        },
        {"role": "user", "text": "С почты бухгалтерии", "questions": []},
        {"role": "ai", "text": "Понял, счета приходят на почту.", "questions": []},
    ]
    assert db.query(ScreenWatchFragment).filter_by(campaign_id=row.id, status="done").count() == 2


def test_enough_questions_or_the_last_round_forces_the_instruction(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Открыл счёт")
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    prompts: list[str] = []
    answers: list[list] = []

    def agent(run_id, workspace, prompt, title, **_):
        prompts.append(prompt)
        answers.append(json.loads((workspace / "answers.json").read_text(encoding="utf-8")))
        result = {"process": {"name": "Счета"}, "questions": [{"text": "Ещё вопрос?"}]}
        (workspace / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        if "Вопросов больше не задавай" in prompt:
            (workspace / "instruction.md").write_text(_instruction("Счета"), encoding="utf-8")
        return []

    monkeypatch.setattr(screen_agent.analyst, "run_agent", agent)
    screen_agent.run(row.id)
    db.expire_all()
    assert screen_agent.state_out(row)["stage"] == screen_agent.QUESTIONS
    # «Сформировать агента» без ответа: агенту — «Не знаю», следующий ход пишет инструкцию, даже если спросил бы ещё.
    screen_agent.answer(db, row, "", enough=True)
    screen_agent.run(row.id)
    db.expire_all()
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.READY and state["questions"] == []
    assert answers[-1] == [{"round": 1, "questions": ["Ещё вопрос?"], "answer": screen_agent.NO_ANSWER}]
    assert [item["role"] for item in state["chat"]] == ["ai", "note", "ai"]
    assert "Вопросов больше не задавай" in prompts[-1]


def test_questions_go_one_at_a_time_and_the_list_is_rebuilt_after_each_answer(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Скопировал темы писем в Блокнот")
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    previous: list[dict] = []
    lists = [
        ["Какие письма берёте?", "Куда отправляете файл?", "Как часто?"],
        ["Как часто?", "Кому ещё нужен файл?"],
    ]

    def agent(run_id, workspace, prompt, title, **_):
        previous.append(json.loads((workspace / "previous.json").read_text(encoding="utf-8")))
        questions = [{"text": text, "why": ""} for text in lists[len(previous) - 1]]
        result = {"reply": f"Ход {len(previous)}", "process": {"name": "Темы писем"}, "questions": questions}
        (workspace / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return []

    monkeypatch.setattr(screen_agent.analyst, "run_agent", agent)
    screen_agent.run(row.id)
    db.expire_all()
    state = screen_agent.state_out(row)
    # В чате — только первый вопрос, остальные ждут своей очереди.
    assert [item["questions"] for item in state["chat"]] == [[{"text": "Какие письма берёте?", "why": ""}]]
    assert [item["text"] for item in state["questions"]] == lists[0]
    assert previous[0] == {}

    screen_agent.answer(db, row, "Уведомления GitHub, их же и отправляю в чат команды")
    screen_agent.run(row.id)
    db.expire_all()
    state = screen_agent.state_out(row)
    # Агент видел прежний список и пересобрал его: ответ закрыл «Куда отправляете файл?», появился новый вопрос.
    assert previous[1]["openQuestions"] == lists[0]
    assert [item["text"] for item in state["questions"]] == lists[1]
    assert [(item["role"], [q["text"] for q in item["questions"]]) for item in state["chat"]] == [
        ("ai", ["Какие письма берёте?"]),
        ("user", []),
        ("ai", ["Как часто?"]),
    ]


def test_turn_interrupted_by_a_server_restart_starts_again_at_once(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Открыл счёт")
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    assert screen_agent._step(row.id) == "run"
    db.expire_all()
    assert not screen_agent._due(row)
    monkeypatch.setattr(screen_agent, "BOOT", "after-restart")
    assert screen_agent._due(row)


def test_failed_round_can_be_retried_and_failed_creation_returns_the_instruction(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Открыл счёт")
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    monkeypatch.setattr(screen_agent.analyst, "run_agent", lambda *a, **k: [])
    screen_agent.run(row.id)
    db.expire_all()
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.ERROR and "result.json" in state["error"]

    def agent(run_id, workspace, prompt, title, **_):
        (workspace / "result.json").write_text(json.dumps({"process": {"name": "Счета"}, "questions": []}), encoding="utf-8")
        (workspace / "instruction.md").write_text(_instruction("Счета"), encoding="utf-8")
        return []

    monkeypatch.setattr(screen_agent.analyst, "run_agent", agent)
    screen_agent.retry(db, row)
    screen_agent.run(row.id)
    db.expire_all()
    screen_agent.claim(db, row)
    screen_agent.link(db, row, session_id="", agent_id="", error="Платформа агентов недоступна")
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.READY and state["createError"] == "Платформа агентов недоступна"
    assert screen_agent.claim(db, row)["title"] == "Счета"


def test_timeout_keeps_the_saved_turn_and_the_retry_ignores_the_previous_attempt(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    for index in range(4):
        _fragment(db, row, f"10:00:{index * 10:02d}", f"Шаг {index}")
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    timelines: list[list] = []

    def agent(run_id, workspace, prompt, title, **_):
        timelines.append(json.loads((workspace / "timeline.json").read_text(encoding="utf-8")))
        result = {"reply": "Вижу счета", "process": {"name": "Счета"}, "questions": [{"text": "Откуда счета?"}]}
        (workspace / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        raise TimeoutError("ход конфигурации 2 не уложился в 30 мин")

    monkeypatch.setattr(screen_agent.analyst, "run_agent", agent)
    screen_agent.run(row.id)
    db.expire_all()
    # Вопрос был сохранён до конца лимита — ход принят.
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.QUESTIONS and state["questions"][0]["text"] == "Откуда счета?"
    assert len(timelines[0]) == 4

    # Повтор упавшего хода не принимает result.json прошлой попытки за свой.
    screen_agent.answer(db, row, "С почты")

    def silent(run_id, workspace, prompt, title, **_):
        raise TimeoutError("ход конфигурации 2 не уложился в 30 мин")

    monkeypatch.setattr(screen_agent.analyst, "run_agent", silent)
    screen_agent.run(row.id)
    db.expire_all()
    assert screen_agent.state_out(row)["stage"] == screen_agent.ERROR
    stale = screen_agent.WORK_ROOT / row.id / "round-2" / "result.json"
    stale.write_text(json.dumps({"process": {"name": "Счета"}, "questions": []}), encoding="utf-8")
    screen_agent.retry(db, row)
    screen_agent.run(row.id)
    db.expire_all()
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.ERROR and "не уложился" in state["error"]


def test_turn_cut_by_restarts_stops_after_a_few_attempts(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Открыл счёт")
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    for restart in range(screen_agent.MAX_RESTARTS + 1):
        monkeypatch.setattr(screen_agent, "BOOT", f"boot-{restart}")
        assert screen_agent._step(row.id) == "run"
        db.expire_all()
    monkeypatch.setattr(screen_agent, "BOOT", "boot-last")
    assert screen_agent._step(row.id) == ""
    db.expire_all()
    state = screen_agent.state_out(row)
    assert state["stage"] == screen_agent.ERROR and "Повторить" in state["error"]


def test_recording_with_only_idle_fragments_ends_empty(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    _fragment(db, row, "10:00:00", "Экран заблокирован")
    item = db.query(ScreenWatchFragment).one()
    item.transcript = {**item.transcript, "active": False}
    db.commit()
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    monkeypatch.setattr(screen_agent.analyst, "run_agent", lambda *a, **k: pytest.fail("агенту нечего смотреть"))
    screen_agent.run(row.id)
    db.expire_all()
    assert screen_agent.state_out(row)["stage"] == screen_agent.EMPTY


def test_recording_without_transcribed_fragments_ends_empty(db, monkeypatch):
    row, _ = campaigns.create_for_agent(db, _auth())
    campaigns.finish(db, row)
    _after_tail(monkeypatch, row)
    assert screen_agent._step(row.id) == ""
    db.expire_all()
    assert screen_agent.state_out(row)["stage"] == screen_agent.EMPTY
