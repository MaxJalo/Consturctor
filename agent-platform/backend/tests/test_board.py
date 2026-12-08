import asyncio
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import board as board_api
from app.board import consent, frame, services, tiles
from app.board.core import MAX_TILES, Agent, Board, BoardError
from app.board.repo import MemoryRepo
from app.board.services import Supervisor
from app.tools.invoke import caller
from app.tools.providers import board as board_tools

OWNER = "Иванов Иван Иванович"
ANNA = Agent("custom:anna", "Анна")
OLEG = Agent("custom:oleg", "Олег")


def make_board(owner: str = OWNER) -> Board:
    return Board(MemoryRepo(), owner=lambda: owner)


def plan_fact(**extra):
    return {
        "kind": "plan_fact",
        "title": "Выручка",
        "plan": 100,
        "fact": 95,
        "bad_when": "less",
        "thresholds": {"green": 100, "yellow": 90},
        **extra,
    }


def wait_for(check, seconds: float = 10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.1)
    return False


# -- плитки -------------------------------------------------------------------
@pytest.mark.parametrize(("fact", "expected"), [(100, "green"), (130, "green"), (95, "yellow"), (90, "yellow"), (80, "red")])
def test_plan_fact_is_bad_when_less(fact, expected):
    assert tiles.tone(tiles.clean(plan_fact(fact=fact))) == expected


@pytest.mark.parametrize(("fact", "expected"), [(90, "green"), (100, "green"), (105, "yellow"), (120, "red")])
def test_plan_fact_is_bad_when_more(fact, expected):
    content = tiles.clean(plan_fact(fact=fact, bad_when="more", thresholds={"green": 100, "yellow": 110}))
    assert tiles.tone(content) == expected


def test_percent_and_zero_plan():
    assert tiles.percent(tiles.clean(plan_fact(fact=95))) == 95.0
    zero = tiles.clean(plan_fact(plan=0, fact=0))
    assert tiles.percent(zero) is None
    assert tiles.tone(zero) == "green"
    assert tiles.tone(tiles.clean(plan_fact(plan=0, fact=3, bad_when="more", thresholds={"green": 100, "yellow": 110}))) == "red"


def test_value_tile_number_string_and_tone():
    number = tiles.clean({"kind": "value", "title": "Просрочки", "value": 4, "bad_when": "more", "thresholds": {"green": 0, "yellow": 5}})
    assert tiles.tone(number) == "yellow"
    text = tiles.clean({"kind": "value", "title": "Статус", "value": "в работе", "tone": "green"})
    assert text["value"] == "в работе"
    assert tiles.tone(text) == "green"
    assert tiles.tone(tiles.clean({"kind": "value", "title": "Статус", "value": "в работе"})) == ""


@pytest.mark.parametrize(
    "raw",
    [
        plan_fact(title="Т" * (tiles.TITLE_CHARS + 1)),
        plan_fact(description="о" * (tiles.DESCRIPTION_CHARS + 1)),
        plan_fact(thresholds={"green": 80, "yellow": 90}),
        plan_fact(bad_when="more", thresholds={"green": 120, "yellow": 110}),
        plan_fact(bad_when=None),
        plan_fact(thresholds=None),
        plan_fact(plan="100"),
        plan_fact(title=" "),
        {"kind": "chart", "title": "График"},
        {"kind": "value", "title": "Статус", "value": "   "},
        {"kind": "value", "title": "Статус", "value": "з" * (tiles.VALUE_CHARS + 1)},
        {"kind": "value", "title": "Статус", "value": "в работе", "bad_when": "less", "thresholds": {"green": 1, "yellow": 0}},
        {"kind": "value", "title": "Статус", "value": "в работе", "tone": "blue"},
    ],
)
def test_bad_tiles_are_rejected(raw):
    with pytest.raises(tiles.TileError):
        tiles.clean(raw)


# -- лист -------------------------------------------------------------------------
def test_agent_changes_only_own_tiles():
    board = make_board()
    anna = board.save_tile(ANNA, plan_fact())
    oleg = board.save_tile(OLEG, {"kind": "value", "title": "Письма", "value": 12})

    assert [tile["id"] for tile in board.agent_view(ANNA)["tiles"]] == [anna["id"]]
    assert [tile["agent"]["title"] for tile in board.view()["tiles"]] == ["Анна", "Олег"]

    with pytest.raises(BoardError) as foreign:
        board.save_tile(ANNA, {**plan_fact(fact=1), "tile_id": oleg["id"]})
    assert foreign.value.status_code == 404
    with pytest.raises(BoardError):
        board.delete_tile(ANNA, oleg["id"])

    updated = board.save_tile(ANNA, {**plan_fact(fact=100), "tile_id": anna["id"]})
    assert updated["id"] == anna["id"]
    assert updated["tone"] == "green"
    assert len(board.view()["tiles"]) == 2
    assert board.delete_tile(ANNA, anna["id"]) == {"deleted": anna["id"]}


def test_tile_limit_per_agent():
    board = make_board()
    for _ in range(MAX_TILES):
        board.save_tile(ANNA, plan_fact())
    with pytest.raises(BoardError):
        board.save_tile(ANNA, plan_fact())
    assert board.save_tile(OLEG, plan_fact())["agent"]["key"] == OLEG.key


def test_one_area_per_agent_and_revisions():
    board = make_board()
    with pytest.raises(BoardError):
        board.save_area(ANNA, {"title": "Без разметки"})

    first = board.save_area(ANNA, {"title": "Календарь", "html": "<div id=cal></div>", "js": "1"})
    assert (first["code_rev"], first["data_rev"], first["width"], first["height"]) == (1, 0, "half", 360)

    data = board.save_area(ANNA, {"data": {"days": [1, 2]}})
    assert (data["id"], data["code_rev"], data["data_rev"]) == (first["id"], 1, 1)

    same = board.save_area(ANNA, {"js": "1", "width": "full", "height": 500})
    assert (same["code_rev"], same["width"], same["height"]) == (1, "full", 500)

    changed = board.save_area(ANNA, {"css": "#cal{color:red}"})
    assert changed["code_rev"] == 2
    own = board.agent_view(ANNA)["area"]
    assert (own["html"], own["js"], own["css"]) == ("<div id=cal></div>", "1", "#cal{color:red}")

    board.save_area(OLEG, {"html": "<ul></ul>"})
    assert len(board.view()["areas"]) == 2
    assert board.delete_area(ANNA) == {"deleted": first["id"]}
    assert board.agent_view(ANNA)["area"] is None
    with pytest.raises(BoardError):
        board.delete_area(ANNA)


@pytest.mark.parametrize(
    "args",
    [
        {"height": 100},
        {"height": 1000},
        {"height": 400.5},
        {"width": "third"},
        {"title": "З" * 61},
        {"html": "x" * 200_001},
        {"data": "x" * 500_001},
    ],
)
def test_area_limits(args):
    board = make_board()
    board.save_area(ANNA, {"html": "<p></p>"})
    with pytest.raises(BoardError):
        board.save_area(ANNA, args)


def test_board_belongs_to_signed_in_person():
    repo = MemoryRepo()
    mine = Board(repo, owner=lambda: OWNER)
    area = mine.save_area(ANNA, {"html": "<p></p>"})
    other = Board(repo, owner=lambda: "Петров Пётр Петрович")
    assert other.view()["areas"] == []
    with pytest.raises(BoardError) as hidden:
        other.area_by_id(area["id"])
    assert hidden.value.status_code == 404
    with pytest.raises(BoardError) as signed_out:
        Board(repo, owner=lambda: " ").view()
    assert signed_out.value.status_code == 409


def test_revision_moves_and_data_from_service():
    board = make_board()
    start = board.rev
    area = board.save_area(ANNA, {"html": "<p></p>"})
    assert board.rev > start
    before = board.rev
    assert board.set_data(area["id"], {"rows": [1]}) == {"data_rev": 1}
    assert board.rev > before
    assert board.view()["areas"][0]["data"] == {"rows": [1]}


def test_script_errors_reach_agent_until_code_changes():
    board = make_board()
    area = board.save_area(ANNA, {"html": "<p></p>", "js": "boom()"})
    board.note_frame_error(area["id"], "ReferenceError:   boom is not defined")
    assert [item["message"] for item in board.agent_view(ANNA)["area"]["script_errors"]] == [
        "ReferenceError: boom is not defined"
    ]
    board.save_area(ANNA, {"js": "ok()"})
    assert board.agent_view(ANNA)["area"]["script_errors"] == []


# -- страница области ----------------------------------------------------------------
def test_frame_policy_opens_network_only_to_own_service():
    closed = frame.policy(0)
    assert "connect-src 'none'" in closed
    assert "http://" not in closed
    opened = frame.policy(8123)
    assert "connect-src http://127.0.0.1:8123 ws://127.0.0.1:8123" in opened
    assert "default-src 'none'" in opened
    assert frame.service_port({"state": "error", "port": 8123}) == 0
    assert frame.service_port({"state": "running", "port": 8123}) == 8123


def test_frame_page_keeps_agent_code_inside_its_tags():
    area = {
        "id": "a1",
        "title": "<b>Задачи</b>",
        "html": "<div id=x></div>",
        "css": "</style><script>alert(1)</script>",
        "js": "const s = '</script><img src=x>';",
        "data": {"note": "</script><script>alert(2)</script>\u2028"},
    }
    page = frame.page(area, 0)
    assert "<style><\\/style><script>alert(1)</script></style>" in page
    assert "<script>const s = '<\\/script><img src=x>';</script></body>" in page
    assert "<title>&lt;b&gt;Задачи&lt;/b&gt;</title>" in page
    assert "\\u003c/script\\u003e" in page
    assert "\u2028" not in page


def test_frame_page_styles_like_today_and_reports_its_height():
    page = frame.page({"id": "a1", "title": "Т", "html": "", "css": ".week{}", "js": "", "data": None}, 0)
    assert "Segoe UI" in page
    assert page.index(".rows > li") < page.index(".pill-red") < page.index(".week{}")
    assert "'board:size'" in page


# -- просьба человека вывести результат на «Сегодня» ------------------------------------
ASKS = "Собери выручку за неделю и покажи на вкладке «Сегодня»"


def session(agent_id, title, prompt="", *, events=(), clarifications=(), source="custom"):
    return SimpleNamespace(
        source=source,
        agent_id=agent_id,
        agent_title=title,
        prompt=prompt,
        events=list(events),
        clarifications=list(clarifications),
    )


def said(text, label=""):
    return SimpleNamespace(type="user", parent="", label=label, text=text)


def agent_record(request="", instruction=""):
    return SimpleNamespace(request=request, instruction=instruction)


@pytest.fixture
def people(monkeypatch):
    from app.platform import sessions as platform_sessions

    sessions: dict[str, SimpleNamespace] = {}
    agents: dict[str, SimpleNamespace] = {}
    monkeypatch.setattr(platform_sessions.store, "get", lambda session_id: sessions.get(session_id))
    monkeypatch.setattr(platform_sessions.store, "get_agent", lambda agent_id: agents.get(agent_id))
    return SimpleNamespace(sessions=sessions, agents=agents)


@pytest.mark.parametrize(
    "text",
    [
        "Покажи результат на вкладке Сегодня",
        "выведи таблицу во вкладку «Сегодня»",
        "Хочу видеть это на «Сегодня» каждое утро",
        "Размести календарь на листе ИИ-агентов",
        "сделай плитку план-факт по выручке на сегодня",
        "Сегодняшние просрочки — на странице СЕГОДНЯ",
    ],
)
def test_explicit_request_for_today_tab(text):
    assert consent.asks_for_today(text)


@pytest.mark.parametrize(
    "text",
    [
        "Покажи мои задачи на сегодня",
        "Сегодня отправь отчёт руководителю",
        "Собери сегодняшние письма и пришли список",
        "Закупка: керамическая плитка для офиса",
        "Перечень агентов в Excel, лист «Итоги»",
    ],
)
def test_today_as_a_date_is_not_a_request(text):
    assert not consent.asks_for_today(text)


def test_request_comes_from_human_words_not_from_model_plan(people):
    from app.api.platform import LABEL_RUN

    plan = "1. Посчитать выручку.\n2. Вывести плитку на вкладку «Сегодня»."
    people.sessions["run"] = session("anna", "Анна", "Посчитай выручку", events=[said(plan, LABEL_RUN)])
    people.agents["anna"] = agent_record(request="Посчитай выручку", instruction=plan)
    assert not consent.requested("run")

    people.sessions["run"].events.append(said(f"{plan}\n\n## Задача этого запуска\nи покажи на вкладке Сегодня", LABEL_RUN))
    assert consent.requested("run")


@pytest.mark.parametrize(
    "where",
    ["request", "notes", "chat", "answer", "constructor"],
)
def test_request_survives_in_every_human_source(people, where):
    plan = "1. Посчитать выручку."
    people.agents["anna"] = agent_record(
        request=ASKS if where == "request" else "Посчитай выручку",
        instruction=f"{plan}\n\n## Уточнения из диалога\n\n{ASKS}" if where == "notes" else plan,
    )
    people.sessions["s"] = session(
        "anna",
        "Анна",
        ASKS if where == "constructor" else "Посчитай выручку",
        events=[said(ASKS)] if where == "chat" else [],
        clarifications=[ASKS] if where == "answer" else [],
        source="constructor" if where == "constructor" else "custom",
    )
    assert consent.requested("s")


def test_no_agent_or_session_is_never_a_request(people):
    people.sessions["bare"] = session("", "", ASKS)
    assert not consent.requested("bare")
    assert not consent.requested("missing")
    assert not consent.requested("")


# -- инструменты агента ----------------------------------------------------------------
@pytest.fixture
def tools(monkeypatch, people):
    board = make_board()
    monkeypatch.setattr(board_tools, "board", board)
    people.sessions.update(
        {
            "s-anna": session("anna", "Анна", ASKS),
            "s-oleg": session("oleg", "Олег", ASKS),
            "s-quiet": session("quiet", "Тихий", "Собери выручку за неделю и пришли письмом"),
            "s-none": session("", "", ASKS),
        }
    )
    found = {tool.name: tool for tool in board_tools.discover()}

    def call(name, session_id, arguments):
        async def run():
            token = caller.set(session_id)
            try:
                return await found[name].invoker(arguments)
            finally:
                caller.reset(token)

        return asyncio.run(run())

    return SimpleNamespace(board=board, call=call, found=found)


def test_tools_are_described_for_catalog(tools):
    assert set(tools.found) == {
        "board.view",
        "board.tile_save",
        "board.tile_delete",
        "board.area_save",
        "board.area_delete",
        "board.service_start",
        "board.service_stop",
    }
    assert tools.found["board.service_start"].side_effect == "write"
    assert {tools.found[name].side_effect for name in tools.found if name != "board.service_start"} <= {"read", "create_draft"}
    from app.tools.passports import GROUPS

    described = {passport.name for group in GROUPS for passport in group.tools}
    assert set(tools.found) <= described


def test_tools_take_agent_from_session_not_arguments(tools):
    saved = tools.call("board.tile_save", "s-anna", {**plan_fact(), "agent_id": "s-oleg"})
    assert saved["agent"] == {"key": "custom:anna", "title": "Анна"}
    assert tools.call("board.view", "s-oleg", {})["tiles"] == []
    with pytest.raises(BoardError):
        tools.call("board.tile_delete", "s-oleg", {"tile_id": saved["id"]})


def test_only_service_start_waits_for_a_human():
    from app.platform.approvals import classify
    from app.tools import catalog

    catalog.load()
    for name in ("board__view", "board__tile_save", "board__tile_delete", "board__area_save", "board__service_stop"):
        assert classify("MCP", {"toolName": name, "arguments": {}}) is None
    asked = classify("MCP", {"toolName": "board__service_start", "arguments": {"runtime": "python"}})
    assert asked is not None
    assert asked.subject == "board.service_start"


@pytest.mark.parametrize("session_id", ["", "s-none", "s-missing"])
def test_tools_need_an_agent(tools, session_id):
    with pytest.raises(BoardError):
        tools.call("board.tile_save", session_id, plan_fact())


@pytest.mark.parametrize("name", ["board.view", "board.tile_save", "board.area_save", "board.service_start"])
def test_tools_refuse_when_human_did_not_ask(tools, name):
    with pytest.raises(BoardError) as refused:
        tools.call(name, "s-quiet", plan_fact())
    assert refused.value.status_code == 403
    assert "«Сегодня»" in str(refused.value)
    assert tools.board.view()["tiles"] == []


def test_catalog_hides_board_from_runs_that_did_not_ask(tools):
    from app.api import tools as tools_api
    from app.tools import catalog

    catalog.load()
    app = FastAPI()
    app.include_router(tools_api.router, prefix="/api/v1")
    client = TestClient(app)

    def board_names(**params):
        items = client.get("/api/v1/tools", params=params).json()["items"]
        return {item["name"] for item in items if item["name"].startswith("board.")}

    assert board_names() == set(tools.found)
    assert board_names(session_id="s-anna") == set(tools.found)
    assert board_names(session_id="s-quiet") == set()
    assert board_names(session_id="s-missing") == set()
    assert all("Только по просьбе человека" in tool.description for tool in tools.found.values())


# -- сервисы -------------------------------------------------------------------------
@pytest.fixture
def supervisor(tmp_path, monkeypatch):
    monkeypatch.setattr(services, "START_GRACE_S", 0)
    monkeypatch.setattr(services, "RESTART_DELAY_S", 0)
    board = make_board()
    keeper = Supervisor(board, root=lambda: tmp_path, api_url=lambda: "http://127.0.0.1:1")
    yield SimpleNamespace(board=board, keeper=keeper, root=tmp_path)
    keeper.shutdown()


def test_service_runs_with_own_env_and_stops(supervisor):
    board, keeper = supervisor.board, supervisor.keeper
    with pytest.raises(BoardError):
        keeper.start(ANNA, {"runtime": "python", "script": "server.py"})
    area = board.save_area(ANNA, {"html": "<p></p>"})
    script = (
        "import os, sys, time\n"
        "print(sorted(k for k in os.environ if k.startswith('BOARD_') or k == 'PORT'), flush=True)\n"
        "print('CURSOR_API_KEY' in os.environ, flush=True)\n"
        "time.sleep(60)\n"
    )
    state = keeper.start(ANNA, {"runtime": "python", "script": "server.py", "files": {"server.py": script}})
    assert state["state"] == "running"
    assert state["port"] > 0

    viewed = board.view()["areas"][0]
    assert viewed["service"]["state"] == "running"
    assert viewed["frame_url"].endswith(f"&s={state['port']}")
    assert wait_for(lambda: "False" in keeper.log_tail(ANNA.key))
    assert "['BOARD_AREA_ID', 'BOARD_DATA_URL', 'BOARD_TOKEN', 'BOARD_TOOLS_URL', 'PORT']" in keeper.log_tail(ANNA.key)
    assert not keeper.check_token(area["id"], "wrong")

    assert keeper.stop(ANNA) == {"state": "none"}
    assert board.view()["areas"][0]["service"]["state"] == "none"


@pytest.mark.parametrize("name", ["../evil.py", "C:/evil.py", "/evil.py", "a/../../evil.py"])
def test_service_files_stay_in_agent_folder(supervisor, name):
    supervisor.board.save_area(ANNA, {"html": "<p></p>"})
    with pytest.raises(BoardError):
        supervisor.keeper.start(ANNA, {"runtime": "python", "script": "x.py", "files": {name: "print(1)"}})
    assert not (supervisor.root / "evil.py").exists()


def test_crashing_service_ends_in_error(supervisor):
    supervisor.board.save_area(ANNA, {"html": "<p></p>"})
    supervisor.keeper.start(
        ANNA, {"runtime": "python", "script": "crash.py", "files": {"crash.py": "raise SystemExit(3)"}}
    )
    area = supervisor.board.own_area(ANNA)
    assert wait_for(lambda: supervisor.keeper.state(area)["state"] == "error")
    assert "код 3" in supervisor.keeper.state(area)["error"]


SLEEPER = "import time\nprint('hello', flush=True)\ntime.sleep(60)\n"


def test_service_files_are_kept_with_the_area(supervisor, monkeypatch):
    board, keeper = supervisor.board, supervisor.keeper
    board.save_area(ANNA, {"html": "<p></p>"})
    keeper.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"s.py": SLEEPER, "lib\\util.py": "X = 1"}})
    first = board.own_area(ANNA)["service"]
    assert first["files"] == {"s.py": SLEEPER, "lib/util.py": "X = 1"}

    keeper.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"lib/util.py": "X = 2"}})
    second = board.own_area(ANNA)["service"]
    assert second["files"] == {"s.py": SLEEPER, "lib/util.py": "X = 2"}
    assert second["rev"] != first["rev"]

    with pytest.raises(BoardError):
        keeper.start(ANNA, {"runtime": "python", "script": "missing.py"})
    monkeypatch.setattr(services, "MAX_SERVICE_BYTES", 10)
    with pytest.raises(BoardError):
        keeper.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"big.py": "x" * 11}})


@pytest.fixture
def two_platforms(tmp_path, monkeypatch):
    """Конструктор и Оркестратор одного компьютера пишут в один лист."""
    monkeypatch.setattr(services, "START_GRACE_S", 0)
    monkeypatch.setattr(services, "REPORT_LOG_S", 0)
    repo = MemoryRepo()
    builder_board, keeper_board = Board(repo, owner=lambda: OWNER), Board(repo, owner=lambda: OWNER)
    builder = Supervisor(builder_board, root=lambda: tmp_path / "c", api_url=lambda: "http://127.0.0.1:1", run_services=False)
    keeper = Supervisor(keeper_board, root=lambda: tmp_path / "o", api_url=lambda: "http://127.0.0.1:2")
    yield SimpleNamespace(builder=builder, builder_board=builder_board, keeper=keeper, keeper_board=keeper_board, repo=repo, root=tmp_path)
    keeper.shutdown()


def test_constructor_saves_service_and_orchestrator_runs_it(two_platforms):
    builder, keeper, board = two_platforms.builder, two_platforms.keeper, two_platforms.builder_board
    area_id = board.save_area(ANNA, {"html": "<p></p>"})["id"]

    started = builder.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"s.py": SLEEPER}})
    assert started["state"] == "waiting"
    assert not builder._runs
    assert not (two_platforms.root / "c" / "board").exists()

    keeper.reconcile()
    first = keeper._runs[area_id]
    assert first.process is not None and first.process.poll() is None
    assert board.view()["areas"][0]["service"]["state"] == "running"
    assert wait_for(lambda: "hello" in keeper.log_tail(ANNA.key))
    keeper.reconcile()
    assert "hello" in builder.log(ANNA.key, board.own_area(ANNA))

    builder.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"s.py": SLEEPER + "# v2\n"}})
    assert board.view()["areas"][0]["service"]["state"] == "waiting"
    keeper.reconcile()
    second = keeper._runs[area_id]
    assert second is not first and first.process.poll() is not None
    assert "# v2" in (two_platforms.root / "o" / "board" / "custom_anna" / "service" / "s.py").read_text(encoding="utf-8")

    builder.stop(ANNA)
    keeper.reconcile()
    assert area_id not in keeper._runs
    assert second.process.poll() is not None


def test_orchestrator_closing_marks_service_stopped(two_platforms):
    builder, keeper, board = two_platforms.builder, two_platforms.keeper, two_platforms.builder_board
    board.save_area(ANNA, {"html": "<p></p>"})
    builder.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"s.py": SLEEPER}})
    keeper.reconcile()
    keeper.shutdown()
    service = board.view()["areas"][0]["service"]
    assert service["state"] == "stopped"
    assert "Оркестратор закрыт" in service["error"]


def test_reconcile_skips_other_computers_and_does_not_retry_failures(two_platforms, monkeypatch):
    keeper, board = two_platforms.keeper, two_platforms.keeper_board
    board.save_area(ANNA, {"html": "<p></p>"})
    board.save_area(OLEG, {"html": "<p></p>"})
    board.set_service(ANNA, {"runtime": "python", "script": "s.py", "args": [], "host": "other-pc", "rev": "1", "files": {"s.py": SLEEPER}})
    board.set_service(OLEG, {"runtime": "node", "script": "s.js", "args": [], "host": services.socket.gethostname(), "rev": "1", "files": {"s.js": ""}})
    monkeypatch.setattr(services.shutil, "which", lambda _: None)

    keeper.reconcile()
    keeper.reconcile()
    states = {area["agent"]["key"]: area["service"] for area in board.view()["areas"]}
    assert states[ANNA.key]["state"] == "stopped" and "other-pc" in states[ANNA.key]["error"]
    assert states[OLEG.key]["state"] == "error" and "Node.js" in states[OLEG.key]["error"]
    assert two_platforms.builder.state(board.own_area(OLEG))["state"] == "error"


def test_area_save_keeps_what_orchestrator_reported():
    repo = MemoryRepo()
    board = Board(repo, owner=lambda: OWNER)
    area_id = board.save_area(ANNA, {"html": "<p></p>"})["id"]
    board.report_service(area_id, {"rev": "1", "state": "running"})
    board.save_area(ANNA, {"html": "<b></b>"})
    assert repo.areas[area_id]["service_state"] == {"rev": "1", "state": "running"}
    assert board.set_data(area_id, {"n": 1}) == {"data_rev": 1}
    assert repo.areas[area_id]["html"] == "<b></b>"


# -- API окна Оркестратора ------------------------------------------------------------
@pytest.fixture
def api(monkeypatch, tmp_path):
    board = make_board()
    keeper = Supervisor(board, root=lambda: tmp_path, api_url=lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(board_api, "board", board)
    monkeypatch.setattr(board_api, "supervisor", keeper)
    app = FastAPI()
    app.include_router(board_api.router, prefix="/api/v1")
    return SimpleNamespace(board=board, client=TestClient(app))


def test_api_reads_board_and_serves_frame(api):
    area = api.board.save_area(ANNA, {"title": "Задачи", "html": "<ul></ul>"})
    view = api.client.get("/api/v1/board").json()
    assert [item["id"] for item in view["areas"]] == [area["id"]]

    started = time.monotonic()
    same = api.client.get("/api/v1/board", params={"rev": view["rev"], "wait": 0.5}).json()
    assert time.monotonic() - started >= 0.4
    assert same["rev"] == view["rev"]

    page = api.client.get(area["frame_url"])
    assert page.status_code == 200
    assert "connect-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    assert "<ul></ul>" in page.text
    assert api.client.get("/api/v1/board/areas/not-an-id/frame").status_code == 404


def test_api_takes_data_only_from_service_token(api):
    area = api.board.save_area(ANNA, {"html": "<ul></ul>"})
    url = f"/api/v1/board/areas/{area['id']}/data"
    assert api.client.post(url, json={"data": [1]}).status_code == 403
    assert api.client.post(url, json={"data": [1]}, headers={"X-Board-Token": "guess"}).status_code == 403
    assert api.client.post(f"/api/v1/board/areas/{area['id']}/errors", json={"message": "boom"}).json() == {"ok": True}


def test_service_token_posts_data(api, monkeypatch):
    keeper = board_api.supervisor
    monkeypatch.setattr(services, "START_GRACE_S", 0)
    area = api.board.save_area(ANNA, {"html": "<ul></ul>"})
    keeper.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"s.py": "import time\ntime.sleep(60)\n"}})
    try:
        token = keeper._runs[area["id"]].token
        answer = api.client.post(f"/api/v1/board/areas/{area['id']}/data", json={"data": {"n": 1}}, headers={"X-Board-Token": token})
        assert answer.json() == {"data_rev": 1}
        assert api.board.view()["areas"][0]["data"] == {"n": 1}
    finally:
        keeper.shutdown()


def tool_spec(name, side_effect="read", *, requires_approval=False, available=True):
    return SimpleNamespace(name=name, side_effect=side_effect, requires_approval=requires_approval, available=available)


@pytest.mark.parametrize(
    "spec, allowed",
    [
        (tool_spec("onec.erp_tasks_current"), True),
        (tool_spec("outlook.read_calendar"), True),
        (tool_spec("onec.register_incoming_from_mail"), False),
        (tool_spec("onec.open_form"), False),
        (tool_spec("onec.create_task", "write"), False),
        (tool_spec("onec.search_tasks", requires_approval=True), False),
        (tool_spec("onec.search_tasks", available=False), False),
        (tool_spec("board.view"), False),
        (tool_spec("browser.open_page"), False),
        (tool_spec("agent.wait"), False),
    ],
)
def test_service_reads_only_data_sources(spec, allowed):
    assert services.service_may_call(spec) is allowed


def test_service_tool_calls_are_rate_limited(supervisor, monkeypatch):
    monkeypatch.setattr(services, "TOOL_CALLS_PER_MINUTE", 2)
    keeper = supervisor.keeper
    assert keeper.allow_tool_call("a") and keeper.allow_tool_call("a")
    assert not keeper.allow_tool_call("a")
    assert keeper.allow_tool_call("b")


def test_service_calls_read_tools_with_its_token(api, monkeypatch):
    keeper = board_api.supervisor
    monkeypatch.setattr(services, "START_GRACE_S", 0)
    specs = {"onec.erp_tasks_current": tool_spec("onec.erp_tasks_current"), "onec.create_task": tool_spec("onec.create_task", "write")}
    called = []

    async def fake_invoke(name, arguments=None, **_):
        called.append((name, arguments))
        return board_api.ToolCallResult(tool=name, ok=True, result={"items": [1, 2]})

    monkeypatch.setattr(board_api, "get_tool", specs.get)
    monkeypatch.setattr(board_api, "invoke_tool", fake_invoke)
    area = api.board.save_area(ANNA, {"html": "<ul></ul>"})
    keeper.start(ANNA, {"runtime": "python", "script": "s.py", "files": {"s.py": "import time\ntime.sleep(60)\n"}})
    try:
        token = {"X-Board-Token": keeper._runs[area["id"]].token}
        url = f"/api/v1/board/areas/{area['id']}/tools"
        body = {"arguments": {"limit": 5}}
        assert api.client.post(f"{url}/onec.erp_tasks_current", json=body).status_code == 403
        assert api.client.post(f"{url}/onec.create_task", json=body, headers=token).status_code == 403
        assert api.client.post(f"{url}/missing.tool", json=body, headers=token).status_code == 403
        answer = api.client.post(f"{url}/onec.erp_tasks_current", json=body, headers=token)
        assert answer.json()["result"] == {"items": [1, 2]}
        assert called == [("onec.erp_tasks_current", {"limit": 5})]
        monkeypatch.setattr(services, "TOOL_CALLS_PER_MINUTE", 1)
        assert api.client.post(f"{url}/onec.erp_tasks_current", json=body, headers=token).status_code == 429
    finally:
        keeper.shutdown()


def test_board_tools_explain_today_and_how_to_refresh():
    found = {tool.name: tool.description for tool in board_tools.discover()}
    assert "главная вкладка Оркестратора" in found["board.view"]
    assert "создают в Конструкторе" in found["board.view"]
    assert "BOARD_TOOLS_URL" in found["board.service_start"]
    assert "waiting" in found["board.service_start"]
    assert "расписание агента" in found["board.area_save"]
