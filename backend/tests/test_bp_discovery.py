import asyncio

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models.bp_discovery import BpDocument, BpProcess, BpRecording, BpWorkspace


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def _body(response) -> bytes:
    async def collect() -> bytes:
        out = b""
        async for chunk in response.body_iterator:
            out += chunk
        return out

    return asyncio.run(collect())


def test_merge_processes_keeps_passport_and_discovery() -> None:
    from app.services.bp_discovery.pipeline import merge_processes

    old = [
        {"id": "p1", "code": "П-01", "name": "Приём заявок", "passport": {"fields": {"goal": {"value": "x"}}}, "discovery": {"gaps": [1]}},
        {"id": "p2", "code": "П-02", "name": "Закупка", "passport": {"fields": {}}, "discovery": {}},
        {"id": "p3", "code": "", "name": "Отчётность", "passport": {"fields": {"goal": {"value": "y"}}}, "discovery": {}},
    ]
    new = [
        {"id": "n1", "code": "П-01", "name": "Приём заявок", "passport": {}, "discovery": {}},
        {"id": "n2", "code": "П-07", "name": "Отчётность", "passport": {}, "discovery": {}},
        {"id": "n3", "code": "П-09", "name": "Новый процесс", "passport": {}, "discovery": {}},
    ]

    kept = merge_processes(old, new)

    assert kept == 2
    assert new[0]["id"] == "p1"
    assert new[0]["passport"]["fields"]["goal"]["value"] == "x"
    assert new[0]["discovery"] == {"gaps": [1]}
    assert new[1]["id"] == "p3"
    assert new[1]["passport"]["fields"]["goal"]["value"] == "y"
    assert new[2]["id"] == "n3"


def test_apply_reshape_merges_stack_and_splits_marked_card() -> None:
    from app.services.bp_discovery.pipeline import PipelineError, apply_reshape, reshape_plan

    processes = [
        {"id": "a", "code": "П-01", "name": "Приглашения"},
        {"id": "b", "code": "П-02", "name": "Протокол"},
        {"id": "c", "code": "П-03", "name": "Письма и совещания"},
        {"id": "d", "code": "П-04", "name": "Архив"},
    ]
    plan = reshape_plan(processes, [{"into": "a", "ids": ["b"]}], ["c"])
    assert [item["id"] for item in plan["merges"][0]["processes"]] == ["a", "b"]
    assert plan["splits"][0]["id"] == "c"

    merged = {"id": "new", "code": "П-01", "name": "Совещания"}
    pieces = [
        {"id": "c1", "code": "П-03", "name": "Письма"},
        {"id": "c2", "code": "П-05", "name": "Совещания"},
    ]
    result = apply_reshape(
        processes,
        merges=[{"into": "a", "ids": ["b"], "processes": [merged]}],
        splits=[{"id": "c", "processes": pieces}],
    )
    assert [item["id"] for item in result] == ["new", "c1", "c2", "d"]

    try:
        reshape_plan(processes, [{"into": "a", "ids": ["c"]}], ["c"])
    except PipelineError as exc:
        assert "двух" in str(exc)
    else:
        raise AssertionError("expected overlap to fail")


def test_source_files_names_only_cited_documents() -> None:
    from app.services.bp_discovery.pipeline import source_files

    documents = [
        {"name": "Тестовый регламент.docx", "text_file": "docs/01_Тестовый регламент.md"},
        {
            "name": "СТО-34-238 Организация работ в отделе управления делами.pdf",
            "text_file": "docs/02_СТО-34-238 Организация работ в отделе управления делами.md",
        },
    ]
    both = source_files(
        {
            "related_docs": [
                "docs/01_Тестовый регламент.md — порядок организации совещания",
                "docs/02_СТО-34-238 Организация работ в отделе управления делами.md — разд. 6.4",
            ]
        },
        documents,
    )
    one = source_files(
        {"related_docs": ["docs/01_Тестовый регламент.md — обработка входящей корреспонденции"]},
        documents,
    )

    assert both == [doc["name"] for doc in documents]
    assert one == ["Тестовый регламент.docx"]
    assert source_files({"related_docs": []}, documents) == []


def test_parse_vision_pages_keeps_table_when_json_would_break() -> None:
    from app.services.bp_discovery.jsonparse import parse_vision_pages

    table = '| 8 | ДПИ отделы продаж | Председатель совета директоров | Помощник ПСД |\n| 11 | ДПИ КБ | "главный конструктор" | Помощник ПСД |'
    answer = (
        "[[[page:p058]]]\n"
        f"{table}\n"
        "[[[end:p058]]]\n"
        "[[[page:p059]]]\n"
        "ДПИ ГСПП — Помощник ПСД\n"
        "[[[end:p059]]]"
    )

    found = parse_vision_pages(answer, ["p058", "p059", "p060"])

    assert "Помощник ПСД" in found["p058"]
    assert '"главный конструктор"' in found["p058"]
    assert found["p059"] == "ДПИ ГСПП — Помощник ПСД"
    assert "p060" not in found


def test_parse_vision_pages_accepts_json_and_plain_page() -> None:
    from app.services.bp_discovery.jsonparse import parse_vision_pages

    json_answer = '```json\n{"items": [{"id": "p012", "text": "Проверка писем за подписью ПСД"}]}\n```'
    plain = "Лист 12. Ответственный: Помощник ПСД. Проверка исходящей корреспонденции за подписью ПСД."

    assert parse_vision_pages(json_answer, ["p012"]) == {"p012": "Проверка писем за подписью ПСД"}
    assert parse_vision_pages(plain, ["p012"])["p012"].startswith("Лист 12")
    assert parse_vision_pages("Не удалось распознать изображение", ["p012"]) == {}
    assert parse_vision_pages(plain, ["p012", "p013"]) == {}


def test_find_json_takes_agent_reply_from_fenced_block() -> None:
    from app.services.bp_discovery.jsonparse import find_json

    text = 'Готово.\n```json\n{"processes": [{"code": "П-01", "name": "Приём"}]}\n```\nКонец'

    data = find_json(text, lambda item: "processes" in item)

    assert data == {"processes": [{"code": "П-01", "name": "Приём"}]}
    assert find_json("нет json", lambda item: True) is None


def test_ranged_video_response(tmp_path) -> None:
    from app.api.v1.bp_discovery import _ranged

    video = tmp_path / "screen.webm"
    video.write_bytes(b"0123456789")

    full = _ranged(video, None, "video/webm")
    assert full.status_code == 200
    assert _body(full) == b"0123456789"

    part = _ranged(video, "bytes=2-5", "video/webm")
    assert part.status_code == 206
    assert part.headers["content-range"] == "bytes 2-5/10"
    assert _body(part) == b"2345"

    tail = _ranged(video, "bytes=-3", "video/webm")
    assert _body(tail) == b"789"

    assert _ranged(video, "bytes=20-", "video/webm").status_code == 416


def test_frame_path_stays_inside_session_folder(tmp_path, monkeypatch) -> None:
    from app.api.v1 import bp_discovery as api

    (tmp_path / "frames").mkdir()
    (tmp_path / "frames" / "q1-demo-start-1.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(api, "_session_folder", lambda user_id, session_id: tmp_path)

    assert api._frame_path("u", "s", "q1-demo-start-1") == str(tmp_path / "frames" / "q1-demo-start-1.jpg")
    assert api._frame_path("u", "s", "../../etc/passwd") == ""
    assert api._frame_path("u", "s", "") == ""


def test_store_round_trip_writes_rows_and_recordings(tmp_path, monkeypatch) -> None:
    from app.services.bp_discovery import store as store_module

    Session = _session_factory()
    monkeypatch.setattr(store_module, "SessionLocal", Session)
    store = store_module.Store(tmp_path)

    store.set_profile("user-1", "Иванов Иван", "Бухгалтер")
    with store.edit("user-1") as project:
        project["documents"].append(
            {"id": "d1", "name": "Регламент.docx", "status": "ready", "type": "regulation", "analyzed": True, "chars": 100}
        )
        project["processes"].append(
            {
                "id": "p1",
                "code": "П-01",
                "name": "Приём заявок",
                "passport": {"status": "done", "fields": {"goal": {"value": "Цель", "basis": "doc", "source": ""}}},
                "discovery": {
                    "sessions": [
                        {"id": "s1", "status": "recording", "started": "2026-11-06T10:00:00", "author": "Иванов Иван"}
                    ]
                },
            }
        )

    with Session() as db:
        assert db.get(BpWorkspace, "user-1").position == "Бухгалтер"
        assert db.get(BpDocument, "d1").type == "regulation"
        assert db.get(BpProcess, "p1").code == "П-01"
        recording = db.get(BpRecording, "s1")
        assert recording.process_id == "p1"
        assert recording.status == "recording"

    fresh = store_module.Store(tmp_path)
    project = fresh.get("user-1")
    assert project["fio"] == "Иванов Иван"
    assert [doc["id"] for doc in project["documents"]] == ["d1"]
    assert project["processes"][0]["passport"]["fields"]["goal"]["value"] == "Цель"
    assert project["processes"][0]["discovery"]["sessions"][0]["status"] == "interrupted"

    with Session() as db:
        assert db.scalars(select(BpRecording).where(BpRecording.user_id == "user-1")).one().id == "s1"


def test_answer_options_keep_one_recommendation_and_drop_repeats() -> None:
    from app.services.bp_discovery.interviewer import answer_options

    raw = [
        {"text": "Смотрю загрузку в 1С", "recommended": True},
        {"text": "смотрю загрузку в 1С", "recommended": False},
        {"text": "Спрашиваю руководителя", "recommended": True},
        "Назначаю тому, кто свободен",
        {"text": "  ", "recommended": False},
        {"text": "Пересылаю письмо", "recommended": False},
        {"text": "Оставляю за собой", "recommended": False},
        {"text": "Шестой вариант", "recommended": False},
    ]
    options = answer_options(raw)
    assert [o["text"] for o in options] == [
        "Смотрю загрузку в 1С",
        "Спрашиваю руководителя",
        "Назначаю тому, кто свободен",
        "Пересылаю письмо",
        "Оставляю за собой",
    ]
    assert [o["recommended"] for o in options] == [True, False, False, False, False]
    assert answer_options([{"text": "Один вариант", "recommended": True}]) == []
    assert answer_options(None) == []


def test_webm_duration_is_written_once(tmp_path) -> None:
    from app.services.bp_discovery.webm import ensure_duration

    info = bytes.fromhex("2ad7b1830f42404d80864368726f6d655741864368726f6d65")
    header = bytes.fromhex("1a45dfa39f4286810142f7810142f2810442f381084282847765626d42878104428581021853806701ffffffffffffff1549a96699")
    cluster = bytes.fromhex("1f43b67584e7821388")
    path = tmp_path / "screen.webm"
    path.write_bytes(header + info + cluster)
    assert len(info) == 25

    assert ensure_duration(path) is True
    fixed = path.read_bytes()
    assert b"\x44\x89\x88" in fixed
    assert ensure_duration(path) is False
    assert path.read_bytes() == fixed


def test_action_log_rebases_client_clock_and_drops_typed_text() -> None:
    from app.services.bp_discovery.observer import ActionLog, describe_event

    log = ActionLog()
    now = 1_700_000_000_000
    sent = now - 5_000
    batch = log.apply(
        sent_at=sent,
        events=[
            {
                "id": 7,
                "ts": sent - 400,
                "time": "12:00:00.000",
                "action": "click",
                "app": "EXCEL.EXE",
                "window": "Книга",
                "element": "Сохранить",
                "control": "button",
                "confidence": "ui",
                "text": "секретный ввод",
            },
            {"ts": sent - 200_000, "action": "key", "key": "Enter"},
        ],
        last_action_ms=sent - 400,
        last_key_ms=sent - 80,
        available=True,
        uia=True,
        now=now,
    )
    assert len(batch) == 1
    assert batch[0]["ts"] == now - 400
    assert "text" not in batch[0]
    assert log.last_action_ms == now - 400
    assert log.last_key_ms == now - 80
    assert log.events_since(now - 1_000)[0]["element"] == "Сохранить"
    assert log.changed_mode() == "ui"
    assert log.changed_mode() == ""
    assert "щелчок «Сохранить» (button)" in describe_event(batch[0])


def test_agent_passport_review_keeps_manual_fields() -> None:
    from contextlib import contextmanager

    from app.services.bp_discovery.discovery import Discovery
    from app.services.bp_discovery.discovery_prompts import passport_review_prompt
    from app.services.bp_discovery.pipeline import PipelineError
    from app.services.bp_discovery.schema import MISSING_VALUE

    project = {
        "id": "u1",
        "processes": [
            {
                "id": "p1",
                "code": "П-02",
                "name": "Проверка задач",
                "category": "Основной",
                "passport": {
                    "status": "running",
                    "fields": {
                        "goal": {"value": "Старая цель", "basis": "doc", "source": "Регламент"},
                        "owner": {"value": "Начальник отдела", "basis": "manual", "source": ""},
                        "stages": {"value": "1. Открыть почту", "basis": "doc", "source": "Регламент"},
                    },
                    "error": "",
                    "updated": "",
                },
                "discovery": {
                    "model": {
                        "passport_updates": [
                            {"key": "goal", "value": "Проверяет задачи в протоколах", "source": "Q4"},
                            {"key": "nope", "value": "мимо", "source": ""},
                        ]
                    },
                    "model_applied": "",
                },
            }
        ],
    }

    class Store:
        @contextmanager
        def edit(self, project_id):
            assert project_id == "u1"
            yield project

    class Pipe:
        def __init__(self) -> None:
            self.store = Store()
            self.logs: list[tuple[str, str]] = []

        def _log(self, project_id: str, text: str, level: str = "info") -> None:
            self.logs.append((level, text))

        def snapshot(self, project_id: str) -> dict:
            return project

        def _publish(self, project_id: str) -> None:
            pass

    process = project["processes"][0]
    prompt = passport_review_prompt(process, "observations/p1.json", process["discovery"]["model"], "# Инструкция\n2.1 Открыть протокол")
    assert "2.1 Открыть протокол" in prompt
    assert "Проверяет задачи в протоколах [Q4]" in prompt
    assert "owner сотрудник отредактировал вручную" in prompt

    pipe = Pipe()
    discovery = Discovery(pipe)  # type: ignore[arg-type]
    changed = discovery._merge_passport(
        "u1",
        "p1",
        {
            "stages": {"value": "1. Открыть протокол в 1С\n2. Проверить статус задачи", "basis": "observed", "source": "Q4; Инструкция, п. 2.1"},
            "owner": {"value": "Директор", "basis": "doc", "source": ""},
            "goal": {"value": "Старая цель", "basis": "doc", "source": "Регламент"},
            "kpi_result": {"value": MISSING_VALUE, "basis": "missing", "source": ""},
            "nope": {"value": "мимо"},
        },
    )
    passport = process["passport"]
    assert changed == ["stages"]
    assert passport["fields"]["stages"]["basis"] == "observed"
    assert passport["fields"]["owner"]["value"] == "Начальник отдела"
    assert "nope" not in passport["fields"] and "kpi_result" not in passport["fields"]
    assert passport["status"] == "done"
    assert process["discovery"]["model_applied"]

    assert discovery._merge_passport("u1", "p1", {}) == []

    assert discovery._apply_passport_updates("u1", "p1") == 1
    assert passport["fields"]["goal"]["value"] == "Проверяет задачи в протоколах"
    process["discovery"]["model"]["passport_updates"] = []
    try:
        discovery.apply_model("u1", "p1")
    except PipelineError:
        pass
    else:
        raise AssertionError("пустая модель не должна молча считаться применённой")


def test_keyframes_pick_working_monitor_and_ignore_overlay() -> None:
    import numpy as np

    from app.services.bp_discovery import keyframes
    from app.services.bp_discovery.discovery_prompts import instruction_prompt, synthesis_prompt

    width, height = keyframes.SMALL
    base = np.zeros((height, width), dtype=np.uint8)
    form = base.copy()
    form[:, :150] = 200
    # Окно записи: левый край основного (правого) монитора и шов между мониторами.
    chat = form.copy()
    chat[:, 168:240] = 200
    other = form.copy()
    other[:, 260:] = 200
    noise = form.copy()
    noise[height // 2 :, 200:230] = 120
    frames = [base] * 10 + [form, noise] * 7 + [form] + [chat] * 10 + [other] * 10
    samples = [(float(i * 1000), frame) for i, frame in enumerate(frames)]

    chosen = keyframes.select(samples, actions_ms=[12_000.0], notes_ms=[])
    assert [int(g["pick"] // 1000) for g in chosen] == [1, 11, 26, 36]

    focused = keyframes._focus(chosen, 2, clicks=[(12_000.0, -500)])
    assert [(int(g["pick"] // 1000), g["monitor"]) for g in focused] == [(1, 0), (11, 0), (36, 1)]
    assert focused[1]["dwell"] >= 20_000

    process = {"code": "П-02", "name": "Проверка задач", "discovery": {"items": []}}
    for prompt in (
        synthesis_prompt(process, "observations/p.json", sessions=1, screens=4),
        instruction_prompt(process, "observations/p.json", None, position="", screens=4),
    ):
        assert "приложено снимков экрана из записи: 4" in prompt and "sessions[].actions" in prompt
    assert "Снимков экрана нет" in synthesis_prompt(process, "observations/p.json", sessions=1)


def test_agent_task_prompt_carries_passport_and_instruction() -> None:
    from app.services.bp_discovery.discovery_prompts import agent_task_prompt
    from app.services.bp_discovery.schema import MISSING_VALUE

    process = {
        "code": "П-02",
        "name": "Ежедневная проверка задач в протоколах",
        "summary": "Контроль исполнения задач по протоколам совещаний",
        "passport": {
            "fields": {
                "goal": {"value": "Задачи по протоколам исполняются в срок", "basis": "doc", "source": "Регламент"},
                "kpi_result": {"value": MISSING_VALUE, "basis": "missing", "source": ""},
            }
        },
    }
    prompt = agent_task_prompt(process, "## 2. Порядок выполнения\n2.1 Открыть «Протоколы»", position="Руководитель проекта", screens=3)
    assert prompt.startswith("Создай ИИ-агента, который выполняет процесс «Ежедневная проверка задач в протоколах»")
    assert "Руководитель проекта" in prompt and "3 снимков экрана" in prompt
    assert "Задачи по протоколам исполняются в срок" in prompt and "2.1 Открыть «Протоколы»" in prompt
    assert MISSING_VALUE not in prompt and "Регламент" not in prompt
    assert "снимков экрана" not in agent_task_prompt(process, "x", position="", screens=0)

    # Записи ещё нет: агент формируется по одному паспорту, порядок шагов уточняет у человека.
    only_passport = agent_task_prompt(process, "", position="Руководитель проекта", screens=0)
    assert "Задачи по протоколам исполняются в срок" in only_passport
    assert "Инструкция:" not in only_passport and "инструкции по шагам пока нет" in only_passport
    assert "уточни у меня" in only_passport


def test_agent_task_works_from_passport_without_recording() -> None:
    from app.services.bp_discovery.discovery import Discovery
    from app.services.bp_discovery.pipeline import PipelineError
    from app.services.bp_discovery.schema import MISSING_VALUE

    class Store:
        def snapshot(self, project_id: str) -> dict:
            return {"position": "Руководитель сектора"}

    class Pipe:
        store = Store()

    process = {
        "code": "П-02",
        "name": "Проверка email Иннотех",
        "passport": {"fields": {"kpi_result": {"value": MISSING_VALUE, "basis": "missing", "source": ""}}},
        "discovery": {},
    }
    discovery = Discovery(Pipe())  # type: ignore[arg-type]
    discovery._process = lambda project_id, process_id: process  # type: ignore[method-assign]
    discovery._screen_images = lambda project_id, item: []  # type: ignore[method-assign]
    try:
        discovery.agent_task("u1", "p1")
    except PipelineError as exc:
        assert "паспорт" in str(exc)
    else:
        raise AssertionError("пустой паспорт не должен давать задачу агенту")

    process["passport"]["fields"]["goal"] = {"value": "Адрес клиента проверен", "basis": "doc", "source": ""}
    task = discovery.agent_task("u1", "p1")
    assert task["title"] == "Проверка email Иннотех" and task["attachments"] == []
    assert "Адрес клиента проверен" in task["prompt"] and "Руководитель сектора" in task["prompt"]
