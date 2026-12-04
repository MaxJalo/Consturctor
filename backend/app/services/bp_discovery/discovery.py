"""Уточнение процесса на практике: пробелы в инструкции → наблюдение за работой → модель процесса.

Знания о процессе хранятся в четырёх категориях (schema.ITEM_CATEGORIES):
наблюдаемый факт, объяснение сотрудника, предположение ИИ, подтверждённое правило.
Правилом знание становится только после подтверждения сотрудником.

Во время наблюдения роли разделены (подробно — в interviewer.py):
- Gemini Live смотрит на экран и слышит сотрудника: фиксирует шаги и сомнения, замечает неясности;
- очередь вопросов и решение, спрашивать ли сейчас, — обычный код (Question Orchestrator);
- Gemini Flash определяет этап процесса, формулирует вопрос в контексте действий
  и разбирает каждую реплику сотрудника (Conversation Manager).

Действия, которые точно не относятся к процессу, отбрасываются; при сомнении
сотруднику задаётся вопрос, относится ли это к процессу.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import config, gemini_text, keyframes, knowledge
from .cursor_runner import CursorRunError, RunCancelled, check_ready
from .discovery_prompts import (
    agent_task_prompt,
    gaps_prompt,
    live_gaps_update,
    live_instruction,
    live_tools,
    passport_review_prompt,
    passport_text,
    STANDING_SYSTEM,
    standing_prompt,
    synthesis_prompt,
)
from .interviewer import CONFIRMED, DEMO, DROPPED, OPEN, POOL, READY, SKIPPED, Interviewer, similar
from .layers import (
    compose_regulation,
    documented_steps,
    regulation_markdown,
    accept_standing,
    remember_regulation,
    stages_from_model,
    infer_discrepancies,
    journal_row,
    normalize_discrepancy,
    proposals_from_discrepancies,
    stages_text,
    sync_layers,
)
from .observer import ActionLog, describe_event
from .pipeline import Pipeline, PipelineError, _sync_process_meta, _text
from .schema import FIELD_KEYS, GAP_KINDS, MISSING_VALUE
from .store import now_iso

STEP_EVIDENCE_MS = 15_000
IGNORED_MAX = 200
# Сколько снимков экрана получает агент за один прогон и сколько действий журнала на сеанс.
AGENT_SCREENS = 14
TIMELINE_MAX = 400
# Платформа агентов принимает не больше 10 вложений к задаче.
AGENT_TASK_SCREENS = 10
RELEVANCE = {"process", "unrelated", "unsure"}
# Клиент на другом компьютере шлёт куски видео и пинг; столько тишины — и сеанс считается брошенным.
REMOTE_SILENCE_MS = 120_000
# Новая съёмка того же процесса забирает место у прежней, если та молчит дольше этого.
STALE_TAKEOVER_MS = 45_000
WATCHDOG_PERIOD_S = 20


def _ms() -> int:
    return int(time.time() * 1000)


def _video_bytes(live: LiveSession) -> int:
    try:
        return (live.folder / "screen.webm").stat().st_size
    except OSError:
        return 0


def _proposal_seq(row: dict[str, Any]) -> int:
    raw = str(row.get("id") or "")
    digits = raw[1:] if raw.startswith("P") else ""
    return int(digits) if digits.isdigit() else 0


def empty_discovery() -> dict[str, Any]:
    return {
        "summary": "",
        "steps": [],
        "gaps": [],
        "gaps_status": "",
        "gaps_error": "",
        "gaps_updated": "",
        "sessions": [],
        "questions": [],
        "items": [],
        "rejected": [],
        "ignored": [],
        "model": None,
        "model_status": "",
        "model_error": "",
        "model_updated": "",
        "model_applied": "",
        "instruction": None,
        "instruction_status": "",
        "instruction_error": "",
        "instruction_updated": "",
        "agent": None,
        "documented": [],
        "actual": [],
        "proposed": [],
        "card_status": "from_regulation",
        "branches": [],
        "proposals": [],
        "compliance": [],
        "journal": [],
        "seq": {"Q": 0, "I": 0, "P": 0},
    }


def ensure_discovery(process: dict[str, Any]) -> dict[str, Any]:
    disc = process.get("discovery")
    if not isinstance(disc, dict):
        disc = process["discovery"] = empty_discovery()
    for key, value in empty_discovery().items():
        disc.setdefault(key, value)
    return disc


@dataclass
class LiveSession:
    id: str
    project_id: str
    process_id: str
    folder: Path
    stop: threading.Event = field(default_factory=threading.Event)
    observer: ActionLog | None = None
    video_started_ms: int = 0
    started_ms: int = field(default_factory=_ms)
    demo: dict[str, Any] | None = None
    events_lock: threading.Lock = field(default_factory=threading.Lock)
    events_count: int = 0
    # Question Orchestrator
    busy: str = ""
    last_question_ms: int = 0
    last_turn_ms: int = 0
    paused_until_ms: int = 0
    scores: dict[str, tuple[float, float, int]] = field(default_factory=dict)
    deferred: dict[str, int] = field(default_factory=dict)
    awaiting_moment: bool = False
    last_scores: dict[str, dict[str, float]] = field(default_factory=dict)
    decision: str = ""
    pool_counts: dict[str, int] = field(default_factory=dict)
    # Stage Tracker
    frame: str = ""
    frame_ms: int = 0
    screen_changed_ms: int = 0
    stage: dict[str, Any] = field(default_factory=dict)
    stage_ms: int = 0
    tracking: bool = False
    tracked_ms: int = 0
    events_at_track: int = 0
    significant_ms: int = 0
    # Conversation Manager
    turn_lock: threading.Lock = field(default_factory=threading.Lock)
    dialog: list[dict[str, Any]] = field(default_factory=list)
    # Завершение: сотрудник нажал «стоп» — дозадаём оставшиеся вопросы, затем собираем инструкцию.
    finishing: bool = False
    finalized: bool = False
    # Сколько вопросов ещё можно дозадать при завершении.
    finish_left: int = 0
    # Идёт сверка очереди с ответами — вопросы не задаём, пока она не закончится.
    reviewing: bool = False
    # Клиент на другом компьютере: если он пропал, сеанс закрывает сервер.
    remote: bool = False
    touched_ms: int = field(default_factory=_ms)
    # Включённые сотрудником записи библиотеки инструкций текстом; пусто — ничего не включено.
    library: str = ""


def _live_client(
    key: str,
    settings: dict[str, Any],
    process: dict[str, Any],
    snapshot: dict[str, Any],
    author: str,
    *,
    remote: bool,
    known: list[str] | None = None,
    library: str = "",
) -> dict[str, Any] | None:
    if not key:
        return None
    body = {
        "model": str(settings.get("gemini_model") or "gemini-3.8-live"),
        "systemInstruction": live_instruction(process, snapshot, author, known or [], library),
        "tools": live_tools(),
    }
    # Ключ остаётся на сервере: клиент говорит только с прокси /api/v1/bp/live.
    body["proxyPath"] = "/api/v1/bp/live"
    return body


class Discovery:
    def __init__(self, pipeline: Pipeline) -> None:
        self.pipeline = pipeline
        self.store = pipeline.store
        self._lock = threading.RLock()
        self._live: dict[str, LiveSession] = {}
        self._tasks: dict[tuple[str, str], threading.Event] = {}
        self.interviewer = Interviewer(self)
        self._watchdog: threading.Thread | None = None

    # ----- agent tasks: locked per process, so they run while other passports are being filled -----

    def _begin_task(self, project_id: str, process_id: str, *, local_sdk: bool = True) -> threading.Event:
        check_ready(project_id if local_sdk else "")
        with self._lock:
            if (project_id, process_id) in self._tasks:
                raise PipelineError("Агент уже работает над этим процессом — дождитесь окончания или остановите")
            stop = threading.Event()
            self._tasks[(project_id, process_id)] = stop
        return stop

    def _end_task(self, project_id: str, process_id: str) -> None:
        with self._lock:
            self._tasks.pop((project_id, process_id), None)
        self._publish(project_id)

    def stop_task(self, project_id: str, process_id: str) -> dict[str, Any]:
        stop = self._tasks.get((project_id, process_id))
        if stop is not None:
            stop.set()
        return {"ok": True}

    # ----- storage helpers -----

    @contextmanager
    def _edit(self, project_id: str, process_id: str) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
        with self._lock, self.store.edit(project_id) as project:
            process = next((p for p in project["processes"] if p["id"] == process_id), None)
            if process is None:
                raise PipelineError("Процесс не найден")
            yield process, ensure_discovery(process)

    def _process(self, project_id: str, process_id: str) -> dict[str, Any]:
        project = self.store.snapshot(project_id)
        process = next((p for p in project["processes"] if p["id"] == process_id), None)
        if process is None:
            raise PipelineError("Процесс не найден")
        ensure_discovery(process)
        return process

    @staticmethod
    def _next_id(disc: dict[str, Any], prefix: str) -> str:
        disc["seq"][prefix] = int(disc["seq"].get(prefix) or 0) + 1
        return f"{prefix}{disc['seq'][prefix]}"

    def _session(self, session_id: str) -> LiveSession:
        live = self._live.get(session_id)
        if live is None:
            raise PipelineError("Сеанс наблюдения уже завершён")
        live.touched_ms = _ms()
        return live

    def ping(self, session_id: str) -> dict[str, Any]:
        self._session(session_id)
        return {"ok": True}

    def _ensure_watchdog(self) -> None:
        with self._lock:
            if self._watchdog is not None and self._watchdog.is_alive():
                return
            self._watchdog = threading.Thread(target=self._watch_remote, name="sessions-watchdog", daemon=True)
            self._watchdog.start()

    def _watch_remote(self) -> None:
        """Клиент закрылся или пропала сеть — сеанс не должен висеть «идёт наблюдение» навсегда."""
        while True:
            time.sleep(WATCHDOG_PERIOD_S)
            for live in list(self._live.values()):
                if not live.remote or _ms() - live.touched_ms < REMOTE_SILENCE_MS:
                    continue
                try:
                    self.pipeline._log(live.project_id, f"Клиент наблюдения {live.id} не отвечает больше 2 минут — завершаю запись", "warn")
                    self.stop_session(live.id, _video_bytes(live))
                except Exception as exc:  # noqa: BLE001
                    self.pipeline._log(live.project_id, f"Не удалось закрыть брошенное наблюдение {live.id}: {exc}", "error")

    def _publish(self, project_id: str) -> None:
        self.pipeline._publish(project_id)

    def _emit(self, payload: dict[str, Any]) -> None:
        self.pipeline._emit(payload)

    # ----- card opened: passport, then gaps -----

    def open_process(self, project_id: str, process_id: str) -> dict[str, Any]:
        """Стрелка на карточке. Нет паспорта и записей — паспорт заполняется сам, затем
        сразу ищутся пробелы. Есть паспорт, но пробелы ещё не искали — ищутся пробелы."""
        process = self._process(project_id, process_id)
        disc = process["discovery"]
        if (project_id, process_id) in self._tasks or process["passport"].get("status") in {"queued", "running"}:
            return process
        need_passport = not process["passport"].get("fields") and not disc["sessions"]
        need_gaps = bool(process["passport"].get("fields")) and not disc["gaps"] and disc["gaps_status"] not in {"running", "error"}
        if not need_passport and not need_gaps:
            return process
        check_ready(project_id)
        if need_passport:
            self.pipeline._set_passport(project_id, process_id, status="queued")
        threading.Thread(
            target=self._prepare_process,
            args=(project_id, process_id, need_passport),
            name=f"bp-open-{process_id}",
            daemon=True,
        ).start()
        return self._process(project_id, process_id)

    def _prepare_process(self, project_id: str, process_id: str, need_passport: bool) -> None:
        if need_passport:
            try:
                stop = self._begin_task(project_id, process_id)
            except PipelineError:
                return
            try:
                ok = self.pipeline.fill_passport(project_id, process_id, stop)
            except RunCancelled:
                ok = False
            except Exception as exc:  # noqa: BLE001
                self.pipeline._set_passport(project_id, process_id, status="error", error=str(exc))
                ok = False
            finally:
                self._end_task(project_id, process_id)
            if not ok:
                return
        try:
            self.find_gaps(project_id, process_id)
        except Exception:  # noqa: BLE001
            pass

    def busy_task(self, project_id: str, process_id: str) -> bool:
        return (project_id, process_id) in self._tasks

    def live_session(self, project_id: str, process_id: str) -> str:
        for live in self._live.values():
            if live.project_id == project_id and live.process_id == process_id and not live.stop.is_set():
                return live.id
        return ""

    def session_owner(self, session_id: str) -> str:
        live = self._live.get(session_id)
        return live.project_id if live else ""

    # ----- step 1: gaps in the instruction (Cursor agent) -----

    def find_gaps(self, project_id: str, process_id: str) -> dict[str, Any]:
        process = self._process(project_id, process_id)
        if not process["passport"]["fields"]:
            raise PipelineError("Сначала заполните паспорт процесса")
        stop = self._begin_task(project_id, process_id)
        label = f"{process['code']} {process['name']}"
        try:
            with self._edit(project_id, process_id) as (_, disc):
                disc["gaps_status"] = "running"
                disc["gaps_error"] = ""
            self.pipeline._publish(project_id)
            self.pipeline._log(project_id, f"Ищу пробелы в инструкции: {label}")
            self.pipeline._activity(project_id, "Агент ищет пробелы в инструкции…", process_id)
            self.store.write_index(project_id)
            data = self.pipeline._ask_json(
                project_id,
                gaps_prompt(process),
                lambda obj: isinstance(obj.get("gaps"), list),
                'Формат: {"summary": "...", "steps": [...], "gaps": [{"kind", "priority", "step", "quote", "source", "problem", "question", "observe"}]}',
                stop,
                process_id,
                title=f"Пробелы в инструкции: {label}",
            )
            gaps = [_normalize_gap(item, index) for index, item in enumerate(data["gaps"], start=1)]
            gaps = [gap for gap in gaps if gap["question"]]
            steps = [_normalize_step(item, index) for index, item in enumerate(data.get("steps") or [], start=1)]
            with self._edit(project_id, process_id) as (process, disc):
                disc["gaps"] = gaps
                disc["steps"] = [step for step in steps if step["title"]]
                disc["summary"] = _text(data.get("summary"))
                disc["gaps_status"] = "done"
                disc["gaps_updated"] = now_iso()
                if disc.get("card_status") in {"", "from_regulation"}:
                    disc["card_status"] = "awaiting_demo"
                sync_layers(process)
                live = next((s for s in self._live.values() if s.project_id == project_id and s.process_id == process_id), None)
                added = self.interviewer.seed(disc, live)
                snapshot = json.loads(json.dumps(disc, ensure_ascii=False))
            high = sum(1 for gap in gaps if gap["priority"] == "high")
            self.pipeline._log(project_id, f"{label}: пробелов в инструкции {len(gaps)}, из них важных {high}; в очередь вопросов добавлено {added}")
            self._push_gaps(project_id, process_id, snapshot)
        except RunCancelled:
            self._set_gaps_status(project_id, process_id, "")
            self.pipeline._log(project_id, "Поиск пробелов остановлен", "warn")
        except (CursorRunError, PipelineError) as exc:
            self._set_gaps_status(project_id, process_id, "error", str(exc))
            self.pipeline._log(project_id, f"{label}: не удалось найти пробелы: {exc}", "error")
            self._push_gaps(project_id, process_id, None, str(exc))
            raise
        finally:
            self._end_task(project_id, process_id)
        return self.pipeline.snapshot(project_id)

    def _push_gaps(self, project_id: str, process_id: str, disc: dict[str, Any] | None, error: str = "") -> None:
        """Наблюдение могло начаться раньше, чем агент дочитал регламент: отдаём пробелы в идущий сеанс."""
        if disc is not None:
            payload = {
                "gaps": [gap for gap in disc["gaps"] if gap["status"] not in {"answered", "closed"}],
                "text": live_gaps_update(disc),
            }
        else:
            payload = {"error": error}
        for live in list(self._live.values()):
            if live.project_id == project_id and live.process_id == process_id and not live.stop.is_set():
                self._emit({"event": "gaps", "sessionId": live.id, **payload})

    def _set_gaps_status(self, project_id: str, process_id: str, status: str, error: str = "") -> None:
        with self._edit(project_id, process_id) as (_, disc):
            disc["gaps_status"] = "done" if not status and disc["gaps"] else status
            disc["gaps_error"] = error

    # ----- step 2: observation session -----

    def start_session(
        self,
        project_id: str,
        process_id: str,
        ignore_exe: str = "",
        *,
        find_gaps: bool = False,
        remote: bool = False,
    ) -> dict[str, Any]:
        process = self._process(project_id, process_id)
        if not process["passport"]["fields"]:
            raise PipelineError("Сначала заполните паспорт процесса")
        for other in [s for s in self._live.values() if s.project_id == project_id and s.process_id == process_id]:
            if not (other.remote and _ms() - other.touched_ms > STALE_TAKEOVER_MS):
                raise PipelineError("Наблюдение по этому процессу уже идёт")
            self.pipeline._log(project_id, f"Прежнее наблюдение {other.id} не отвечает — закрываю его", "warn")
            self.stop_session(other.id, _video_bytes(other))
        session_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        folder = self.store.recordings_dir(project_id) / session_id
        (folder / "frames").mkdir(parents=True, exist_ok=True)
        live = LiveSession(session_id, project_id, process_id, folder, remote=remote)
        live.library = knowledge.inline(knowledge.enabled(project_id), knowledge.LIVE_LIMIT)
        author = self.store.author(project_id)
        with self._edit(project_id, process_id) as (process, disc):
            find_gaps = find_gaps and not disc["gaps"] and disc["gaps_status"] != "running"
            if find_gaps:
                disc["gaps_status"] = "running"
                disc["gaps_error"] = ""
            self.interviewer.seed(disc, live)
            disc["sessions"].append(
                {
                    "id": session_id,
                    "status": "recording",
                    "started": now_iso(),
                    "ended": "",
                    "author": author,
                    "video": str(folder / "screen.webm"),
                    "events_file": str(folder / "events.jsonl"),
                    "dialog_file": str(folder / "dialog.jsonl"),
                    "video_started_ms": 0,
                    "duration_s": 0,
                    "events": 0,
                    "observer": "",
                    "gemini": bool(config.gemini_key()),
                }
            )
            disc["card_status"] = "observing"
            sync_layers(process)
            snapshot = json.loads(json.dumps(disc, ensure_ascii=False))
        # Клики и клавиши снимает настольное приложение и присылает их в accept_actions.
        # ignore_exe применяется там: действия в самом окне Constructor в журнал не попадают.
        _ = ignore_exe
        observer = ActionLog()
        live.observer = observer
        known = self.interviewer.knowledge(snapshot)
        live.reviewing = bool(known)
        self._live[session_id] = live
        self._ensure_watchdog()
        threading.Thread(target=self.interviewer.loop, args=(live,), name=f"interviewer-{session_id}", daemon=True).start()
        if known:
            threading.Thread(
                target=self.interviewer.review_pool, args=(project_id, process_id, live), name=f"review-{session_id}", daemon=True
            ).start()
        if find_gaps:
            threading.Thread(target=self._gaps_in_background, args=(project_id, process_id), name=f"gaps-{session_id}", daemon=True).start()
        self.pipeline._log(project_id, f"Наблюдение начато: {process['code']} {process['name']}")
        self._publish(project_id)
        key = config.gemini_key()
        settings = config.load()
        pool = [q for q in snapshot["questions"] if q["status"] in POOL]
        return {
            "sessionId": session_id,
            "projectId": project_id,
            "processId": process_id,
            "process": {"code": process["code"], "name": process["name"]},
            "author": author,
            "video": str(folder / "screen.webm"),
            "frames": str(folder / "frames"),
            "observer": {"available": observer.available, "uia": observer.uia_available},
            "gaps": [gap for gap in snapshot["gaps"] if gap["status"] not in {"answered", "closed"}],
            "gapsRunning": snapshot["gaps_status"] == "running",
            "pool": len(pool),
            "reasoning": bool(key),
            "live": _live_client(key, settings, process, snapshot, author, remote=remote, known=known, library=live.library),
        }

    def _gaps_in_background(self, project_id: str, process_id: str) -> None:
        try:
            self.find_gaps(project_id, process_id)
        except Exception as exc:  # noqa: BLE001
            with self._edit(project_id, process_id) as (_, disc):
                # Failed before the agent run started, so find_gaps did not reset the status itself.
                stuck = disc["gaps_status"] == "running" and (project_id, process_id) not in self._tasks
                if stuck:
                    disc["gaps_status"] = "error"
                    disc["gaps_error"] = str(exc)
            if stuck:
                self.pipeline._log(project_id, f"Не удалось найти пробелы: {exc}", "error")
                self._push_gaps(project_id, process_id, None, str(exc))
                self._publish(project_id)

    def recording_started(self, session_id: str, started_ms: int) -> dict[str, Any]:
        live = self._session(session_id)
        live.video_started_ms = int(started_ms or _ms())
        with self._edit(live.project_id, live.process_id) as (_, disc):
            for item in disc["sessions"]:
                if item["id"] == session_id:
                    item["video_started_ms"] = live.video_started_ms
                    item["observer"] = "ui" if live.observer and live.observer.uia_available else (
                        "window" if live.observer and live.observer.available else "off"
                    )
        return {"ok": True}

    def screen(self, session_id: str, frame: str = "", changed_ms: int = 0) -> dict[str, Any]:
        """Последний кадр и время последнего изменения экрана — для оценки этапа и удобства момента."""
        live = self._session(session_id)
        if frame:
            live.frame = frame
            live.frame_ms = _ms()
        if changed_ms:
            live.screen_changed_ms = int(changed_ms)
        return {"ok": True}

    def accept_actions(
        self,
        session_id: str,
        *,
        sent_at: int = 0,
        events: list[Any] | None = None,
        last_action_ms: int = 0,
        last_key_ms: int = 0,
        available: bool = False,
        uia: bool = False,
    ) -> dict[str, Any]:
        """Пакет кликов и клавиш с компьютера сотрудника. Часы клиента переводятся на часы сервера."""
        live = self._session(session_id)
        log = live.observer or ActionLog()
        live.observer = log
        batch = log.apply(
            sent_at=sent_at,
            events=list(events or []),
            last_action_ms=last_action_ms,
            last_key_ms=last_key_ms,
            available=available,
            uia=uia,
            now=_ms(),
        )
        if batch:
            self._on_events(live, batch)
            self._append_journal(live, batch)
        mode = log.changed_mode()
        if mode:
            with self._edit(live.project_id, live.process_id) as (_, disc):
                for item in disc["sessions"]:
                    if item["id"] == session_id and item.get("status") == "recording":
                        item["observer"] = mode
            self._publish(live.project_id)
        return {"ok": True, "accepted": len(batch), "observer": log.mode()}

    def finish_session(self, session_id: str) -> dict[str, Any]:
        """Сотрудник нажал «стоп». Если остались вопросы — дозадаём их (запись продолжается);
        если вопросов нет — можно завершать и собирать инструкцию."""
        live = self._session(session_id)
        if live.finishing:
            return {"done": live.finalized, "remaining": 0}
        with self._edit(live.project_id, live.process_id) as (_, disc):
            pool = self.interviewer.finish_pool(disc["questions"])
            open_now = [q for q in disc["questions"] if q["status"] in OPEN and q.get("session") == session_id]
            known = bool(self.interviewer.knowledge(disc))
        remaining = len(pool) + len(open_now)
        live.finish_left = remaining
        live.finishing = True
        live.finalized = remaining == 0
        self._emit({"event": "finishing", "sessionId": session_id, "remaining": remaining})
        if remaining:
            self.pipeline._log(live.project_id, f"Завершение наблюдения: осталось дозадать вопросов — {remaining}")
            if pool and known and not live.reviewing:
                live.reviewing = True
                threading.Thread(
                    target=self.interviewer.review_pool,
                    args=(live.project_id, live.process_id, live),
                    name=f"review-finish-{session_id}",
                    daemon=True,
                ).start()
        return {"done": remaining == 0, "remaining": remaining}

    def stop_session(self, session_id: str, video_bytes: int = 0) -> dict[str, Any]:
        live = self._live.pop(session_id, None)
        if live is None:
            return {"ok": True}
        finishing = live.finishing
        live.stop.set()
        if live.observer is not None:
            live.observer.stop()
        ended = _ms()
        with self._edit(live.project_id, live.process_id) as (process, disc):
            for item in disc["sessions"]:
                if item["id"] == session_id:
                    item["status"] = "done"
                    item["ended"] = now_iso()
                    item["events"] = live.events_count
                    item["dialog_turns"] = len(live.dialog)
                    started = live.video_started_ms or ended
                    item["duration_s"] = max(0, (ended - started) // 1000)
                    if not video_bytes:
                        item["video"] = ""
            for question in disc["questions"]:
                if question.get("session") == session_id and question["status"] in {*OPEN, "queued"}:
                    # A question about logic stays in the pool for the next session; the moment for the rest has passed.
                    self.interviewer.shelve(question, ended)
            label = f"{process['code']} {process['name']}"
            asked = sum(1 for q in disc["questions"] if q.get("session") == session_id and q.get("asked"))
            answered = sum(1 for q in disc["questions"] if q.get("session") == session_id and q.get("answer"))
            waiting = sum(1 for q in disc["questions"] if q["status"] in POOL)
        self.pipeline._log(
            live.project_id,
            f"Наблюдение завершено: {label}. Действий: {live.events_count}, вопросов задано: {asked}, с ответом: {answered}, "
            f"в очереди на следующие сеансы: {waiting}",
        )
        self._publish(live.project_id)
        if finishing:
            threading.Thread(
                target=self._build_instruction,
                args=(live.project_id, live.process_id),
                name=f"instruction-{session_id}",
                daemon=True,
            ).start()
        try:
            from .webm import ensure_duration

            ensure_duration(live.folder / "screen.webm")
        except OSError:
            pass
        return {"ok": True}

    def stop_all(self) -> None:
        for session_id in list(self._live):
            self.stop_session(session_id, 1)

    def _append_journal(self, live: LiveSession, batch: list[dict[str, Any]]) -> None:
        """Семантический журнал: событие экрана, таймкод сеанса и этап, к которому оно отнесено."""
        stage = live.stage if isinstance(live.stage, dict) else {}
        step = str(stage.get("step") or stage.get("stage") or "")
        started = live.video_started_ms or live.started_ms
        rows = [
            journal_row(event, session_id=live.id, started_ms=started, step=step, text=describe_event(event))
            for event in batch
            if event.get("action") != "type" or event.get("chars")
        ]
        if not rows:
            return
        with self._edit(live.project_id, live.process_id) as (_, disc):
            journal = disc.setdefault("journal", [])
            journal.extend(rows)
            del journal[:-400]

    def _on_events(self, live: LiveSession, batch: list[dict[str, Any]]) -> None:
        with live.events_lock:
            with open(live.folder / "events.jsonl", "a", encoding="utf-8") as handle:
                for event in batch:
                    handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            live.events_count += len(batch)
        self.interviewer.on_events(live, batch)
        self._emit(
            {
                "event": "observer",
                "sessionId": live.id,
                "events": [{**event, "text": describe_event(event)} for event in batch],
            }
        )

    def _evidence(self, live: LiveSession, *, since_ms: int | None = None, until_ms: int | None = None, frame: str = "") -> dict[str, Any]:
        now = until_ms or _ms()
        start = since_ms if since_ms else now - STEP_EVIDENCE_MS
        events = live.observer.events_since(start) if live.observer else []
        events = [event for event in events if event["ts"] <= now]
        evidence: dict[str, Any] = {
            "session": live.id,
            "time": now_iso(),
            "events": [event["id"] for event in events][-40:],
        }
        if live.video_started_ms:
            evidence["video_from_ms"] = max(0, start - live.video_started_ms)
            evidence["video_to_ms"] = max(0, now - live.video_started_ms)
        if frame:
            evidence["frame"] = frame
        return evidence

    def _add_item(self, disc: dict[str, Any], category: str, text: str, **extra: Any) -> dict[str, Any]:
        item = {
            "id": self._next_id(disc, "I"),
            "category": category,
            "text": text.strip(),
            "status": "active",
            "time": now_iso(),
            **{key: value for key, value in extra.items() if value not in (None, "", [], {}, False)},
        }
        disc["items"].append(item)
        return item

    @staticmethod
    def _ignore(disc: dict[str, Any], action: str, reason: str, application: str = "", evidence: dict[str, Any] | None = None) -> None:
        disc["ignored"].append(
            {
                "time": now_iso(),
                "action": action,
                "application": application,
                "reason": reason,
                **({"evidence": evidence} if evidence else {}),
            }
        )
        del disc["ignored"][:-IGNORED_MAX]

    # ----- answers by buttons: yes / no / skip -----

    def _question(self, disc: dict[str, Any], question_id: str) -> dict[str, Any]:
        question = next((q for q in disc["questions"] if q["id"] == question_id), None)
        if question is None:
            raise PipelineError("Вопрос не найден")
        return question

    def _apply_choice(self, live: LiveSession, disc: dict[str, Any], question: dict[str, Any], verdict: str, text: str, author: str) -> dict[str, Any] | None:
        """«Да / нет / уточнение» на подтверждение понятого или на вопрос, относится ли действие к процессу."""
        item = next((i for i in disc["items"] if i["id"] == question.get("item_id")), None)
        relevance = question["kind"] == "relevance"
        if item is not None and relevance:
            if verdict == "yes":
                item["relevance"] = "confirmed"
            elif verdict == "no":
                item["relevance"] = "unrelated"
                item["status"] = "rejected"
                item["rejected_by"] = author
                self._ignore(disc, item["text"], "Сотрудник: не относится к процессу", item.get("application", ""), item.get("evidence"))
            else:
                item["relevance"] = "partial"
        elif item is not None:
            if verdict == "yes":
                item["category"] = "rule"
                item["status"] = "confirmed"
                item["confirmed_by"] = author
                item["confirmed"] = now_iso()
            else:
                item["status"] = "rejected"
                item["rejected_by"] = author
        correction = None
        if text.strip():
            correction = self._add_item(
                disc,
                "explanation",
                text,
                author=author,
                via="text",
                question_id=question["id"],
                gap_id=question.get("gap_id", ""),
                evidence=self._evidence(live, since_ms=question.get("asked_ms")),
            )
        labels = {"yes": "Относится к процессу", "no": "Не относится к процессу", "fix": "Уточнение"} if relevance else {
            "yes": "Да, верно",
            "no": "Нет, неверно",
            "fix": "Уточнение",
        }
        question["status"] = CONFIRMED
        question["answer"] = {
            "text": f"{labels.get(verdict, verdict)}. {text.strip()}".strip(" ."),
            "via": "confirm",
            "verdict": verdict,
            "author": author,
            "time": now_iso(),
        }
        question.setdefault("answers", []).append(question["answer"])
        if verdict == "yes" and question.get("gap_id"):
            for gap in disc["gaps"]:
                if gap["id"] == question["gap_id"] and gap["status"] in {"open", "partial"}:
                    gap["status"] = "answered"
        return correction

    def confirm(self, session_id: str, question_id: str, verdict: str, text: str = "") -> dict[str, Any]:
        live = self._session(session_id)
        author = self.store.author(live.project_id)
        with self._edit(live.project_id, live.process_id) as (_, disc):
            question = self._question(disc, question_id)
            correction = self._apply_choice(live, disc, question, verdict, text, author)
            payload = {"question": dict(question), "correction": correction}
        self.interviewer.dialog(live, "me", question["answer"]["text"], question_id=question_id)
        live.last_turn_ms = _ms()
        self._publish(live.project_id)
        return payload

    def skip(self, session_id: str, question_id: str, reason: str = "") -> dict[str, Any]:
        live = self._session(session_id)
        with self._edit(live.project_id, live.process_id) as (_, disc):
            question = self._question(disc, question_id)
            question["status"] = SKIPPED
            question["skip_reason"] = reason.strip() or "Сотрудник пропустил вопрос"
            if question.get("item_id"):
                for item in disc["items"]:
                    if item["id"] == question["item_id"] and item["status"] == "active":
                        item["note"] = "Сотрудник не подтвердил и не опроверг"
        self.interviewer.dialog(live, "me", "Пропустить", question_id=question_id)
        live.last_turn_ms = _ms()
        self._publish(live.project_id)
        return {"ok": True}

    # ----- demonstration: «Сейчас покажу» -----

    def demo_start(self, session_id: str, question_id: str = "", frame: str = "", text: str = "") -> dict[str, Any]:
        live = self._session(session_id)
        now = _ms()
        with self._edit(live.project_id, live.process_id) as (_, disc):
            if question_id:
                question = self._question(disc, question_id)
            else:
                # The employee offered to show something without a question.
                question = self.interviewer.add(
                    disc,
                    live,
                    text=text.strip() or "Сотрудник сам показывает, как выполняет шаг",
                    origin="dialog",
                    reason="Сотрудник предложил показать",
                    status=READY,
                    dedupe=False,
                )
                question["asked"] = now_iso()
                question["asked_ms"] = now
                question["session"] = live.id
            question["status"] = DEMO
            question["demo"] = {"start_ms": now, "end_ms": 0, "events": [], "frames": [frame] if frame else []}
            if live.video_started_ms:
                question["demo"]["video_from_ms"] = now - live.video_started_ms
            payload = {"ok": True, "questionId": question["id"], "question": question.get("asked_text") or question["text"]}
        live.demo = {"question_id": payload["questionId"], "start_ms": now}
        self.interviewer.dialog(live, "me", "Сейчас покажу", question_id=payload["questionId"])
        self._publish(live.project_id)
        return payload

    def demo_end(self, session_id: str, frame: str = "", speech: str = "") -> dict[str, Any]:
        live = self._session(session_id)
        demo = live.demo
        if demo is None:
            raise PipelineError("Демонстрация не идёт")
        live.demo = None
        now = _ms()
        events = live.observer.events_since(demo["start_ms"]) if live.observer else []
        lines = [describe_event(event) for event in events if event["ts"] <= now]
        with self._edit(live.project_id, live.process_id) as (_, disc):
            question = self._question(disc, demo["question_id"])
            record = question.get("demo") or {}
            record["end_ms"] = now
            record["events"] = [event["id"] for event in events][-200:]
            record["events_text"] = lines[-80:]
            if frame:
                record.setdefault("frames", []).append(frame)
            if live.video_started_ms:
                record["video_to_ms"] = now - live.video_started_ms
            question["demo"] = record
            frames = [record["frames"][0], record["frames"][-1]] if len(record.get("frames") or []) > 1 else list(record.get("frames") or [])
        seconds = (now - demo["start_ms"]) // 1000
        result = self.interviewer.demo_turn(live, demo["question_id"], seconds, "\n".join(lines[-60:]), speech.strip(), frames)
        return {"questionId": demo["question_id"], "seconds": seconds, **result}

    # ----- Gemini Live function calls -----

    def tool(self, session_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        live = self._session(session_id)
        args = args or {}
        if name in {"note_question", "ask_question"}:
            return self._note_question(live, args)
        ask: dict[str, Any] | None = None
        with self._edit(live.project_id, live.process_id) as (process, disc):
            gap_id = _text(args.get("gap_id"))
            if gap_id and not any(g["id"] == gap_id for g in disc["gaps"]):
                gap_id = ""
            if name == "record_step":
                action = _text(args.get("action"))
                if not action:
                    return {"status": "rejected", "reason": "Пустое действие"}
                relevance = _text(args.get("relevance")).lower()
                relevance = relevance if relevance in RELEVANCE else "process"
                relevance_reason = _text(args.get("relevance_reason"))
                application = _text(args.get("application"))
                if relevance == "unrelated":
                    self._ignore(disc, action, relevance_reason or "Не относится к процессу", application, self._evidence(live))
                    return {"status": "ignored", "reason": "Действие отброшено как не относящееся к процессу"}
                fact = self._add_item(
                    disc,
                    "fact",
                    action,
                    source="gemini",
                    confidence="visual",
                    application=application,
                    inputs=_text(args.get("inputs")),
                    result=_text(args.get("result")),
                    gap_id=gap_id,
                    evidence=self._evidence(live),
                    relevance="unsure" if relevance == "unsure" else "",
                    relevance_reason=relevance_reason if relevance == "unsure" else "",
                )
                guess = _text(args.get("guess"))
                hypothesis = None
                if guess:
                    hypothesis = self._add_item(
                        disc, "hypothesis", guess, source="gemini", based_on=f"Наблюдение {fact['id']}", gap_id=gap_id, links=[fact["id"]]
                    )
                result = {"status": "saved", "id": fact["id"], **({"hypothesis_id": hypothesis["id"]} if hypothesis else {})}
                if relevance == "unsure":
                    where = f" ({application})" if application else ""
                    ask = self.interviewer.add(
                        disc,
                        live,
                        text=f"Относится ли к процессу «{process['name']}» действие: {action}{where}?",
                        origin="observer",
                        kind="relevance",
                        reason=relevance_reason or "Не уверен, часть ли это процесса или посторонняя работа",
                        item_id=fact["id"],
                        importance=3,
                        urgency=0.5,
                        status=READY,
                        dedupe=False,
                    )
            elif name == "record_hypothesis":
                statement = _text(args.get("statement"))
                if not statement:
                    return {"status": "rejected", "reason": "Пустое предположение"}
                if any(similar(statement, i["text"]) for i in disc["items"] if i["category"] in {"hypothesis", "rule"}):
                    return {"status": "duplicate", "reason": "Такое предположение уже есть"}
                item = self._add_item(
                    disc,
                    "hypothesis",
                    statement,
                    source="gemini",
                    based_on=_text(args.get("based_on")),
                    gap_id=gap_id,
                    evidence=self._evidence(live),
                )
                result = {"status": "saved", "id": item["id"]}
            else:
                return {"status": "error", "reason": f"Неизвестная функция {name}"}
        if ask is not None:
            live.scores[ask["id"]] = (1.0, 1.0, _ms())
            result["relevance_question"] = ask["id"]
        self._publish(live.project_id)
        return result

    def _note_question(self, live: LiveSession, args: dict[str, Any]) -> dict[str, Any]:
        """Неясность, замеченная Gemini Live, попадает в очередь; когда и как спросить — решает система."""
        text = _text(args.get("question"))
        if not text:
            return {"status": "rejected", "reason": "Пустой вопрос"}
        verdict = self.interviewer.triage(self._process(live.project_id, live.process_id)["discovery"], [text])[0]
        if verdict["verdict"] == "answered":
            note = f": {verdict['note']}" if verdict["note"] else ""
            return {"status": "rejected", "reason": f"Сотрудник уже ответил на это ({verdict['id'] or 'прежние ответы'}){note}"}
        if verdict["verdict"] == "duplicate":
            with self._edit(live.project_id, live.process_id) as (_, disc):
                same = next((q for q in disc["questions"] if q["id"] == verdict["id"]), None)
                if same is not None and same["status"] in POOL:
                    live.scores[same["id"]] = (0.9, 0.7, _ms())
                    return {"status": "queued", "question_id": same["id"], "note": "Такой вопрос уже в очереди — отмечен как актуальный сейчас"}
            return {"status": "duplicate", "reason": f"Такой вопрос уже задавали ({verdict['id']})"}
        with self._edit(live.project_id, live.process_id) as (_, disc):
            gap_id = _text(args.get("gap_id"))
            gap = next((g for g in disc["gaps"] if g["id"] == gap_id), None)
            if gap is not None and gap["status"] in {"answered", "closed"}:
                return {"status": "rejected", "reason": f"По пробелу {gap_id} уже есть ответ"}
            if gap is not None:
                pooled = next((q for q in disc["questions"] if q.get("gap_id") == gap_id and q["status"] in POOL), None)
                if pooled is not None:
                    live.scores[pooled["id"]] = (0.9, 0.7, _ms())
                    return {"status": "queued", "question_id": pooled["id"], "note": "Этот пробел уже в очереди — отмечен как актуальный сейчас"}
            question = self.interviewer.add(
                disc,
                live,
                text=text,
                origin="observer",
                reason=_text(args.get("reason")),
                gap_id=gap["id"] if gap else "",
                trigger=_text(args.get("trigger")),
                ask_when=_text(args.get("ask_when")),
                importance=int(args.get("importance") or 3),
                status=READY,
            )
        if question is None:
            return {"status": "duplicate", "reason": "Похожий вопрос уже в очереди или задан"}
        live.scores[question["id"]] = (0.8, 0.6, _ms())
        self._publish(live.project_id)
        return {"status": "queued", "question_id": question["id"]}

    # ----- manual review in the main window -----

    def review_item(self, project_id: str, process_id: str, item_id: str, action: str) -> dict[str, Any]:
        author = self.store.author(project_id)
        with self._edit(project_id, process_id) as (_, disc):
            item = next((i for i in disc["items"] if i["id"] == item_id), None)
            if item is None:
                raise PipelineError("Запись не найдена")
            if action == "confirm":
                item["category"] = "rule"
                item["status"] = "confirmed"
                item["confirmed_by"] = author
                item["confirmed"] = now_iso()
            elif action == "reject":
                item["status"] = "rejected"
                item["rejected_by"] = author
            elif action == "restore":
                item["status"] = "active"
            else:
                raise PipelineError(f"Неизвестное действие {action}")
        return self.pipeline.snapshot(project_id)

    def set_gap_status(self, project_id: str, process_id: str, gap_id: str, status: str) -> dict[str, Any]:
        with self._edit(project_id, process_id) as (_, disc):
            for gap in disc["gaps"]:
                if gap["id"] == gap_id:
                    gap["status"] = status if status in {"open", "answered", "closed", "partial"} else gap["status"]
                    if gap["status"] in {"answered", "closed"}:
                        for question in disc["questions"]:
                            if question.get("gap_id") == gap_id and question["status"] in POOL:
                                question["status"] = DROPPED
                                question["skip_reason"] = "Пробел закрыт вручную"
        return self.pipeline.snapshot(project_id)

    # ----- step 3: process model (Cursor agent) -----

    def synthesize(self, project_id: str, process_id: str) -> dict[str, Any]:
        process = self._process(project_id, process_id)
        disc = process["discovery"]
        if not any(i["status"] != "rejected" for i in disc["items"]) and not any(q.get("answer") for q in disc["questions"]):
            raise PipelineError("Пока нечего собирать: проведите наблюдение и ответьте на вопросы")
        stop = self._begin_task(project_id, process_id, local_sdk=False)
        label = f"{process['code']} {process['name']}"
        try:
            with self._edit(project_id, process_id) as (_, current):
                current["model_status"] = "running"
                current["model_error"] = ""
            self._publish(project_id)
            self.pipeline._activity(project_id, "Отбираю кадры записи экрана…", process_id)
            data_file = self._write_observations(project_id, process)
            images = self._screen_images(project_id, process)
            sessions = sum(1 for s in disc["sessions"] if s["status"] != "recording")
            self.pipeline._log(project_id, f"Собираю модель процесса по наблюдениям: {label} (кадров экрана: {len(images)})")
            self.pipeline._activity(project_id, "Агент собирает модель процесса…", process_id)
            self.store.write_index(project_id)
            data = self.pipeline._ask_json(
                project_id,
                synthesis_prompt(process, data_file, sessions=sessions, screens=len(images)),
                lambda obj: isinstance(obj.get("steps"), list),
                'Формат: {"summary", "steps": [...], "gateways": [...], "exceptions": [...], "gaps": [...], "untested_scenarios": [...], "passport_updates": [...]}',
                stop,
                process_id,
                images=images,
                title=f"Модель процесса: {label}",
                local_sdk=False,
            )
            model = _normalize_model(data)
            with self._edit(project_id, process_id) as (process, current):
                if not model["discrepancies"]:
                    baseline = str(current.get("regulation_stages") or "").strip() or stages_text(process.get("passport"))
                    model["discrepancies"] = infer_discrepancies(documented_steps(baseline), model)
                current["model"] = model
                current["model_status"] = "done"
                current["model_updated"] = now_iso()
                current["model_applied"] = ""
                by_gap = {row["gap_id"]: row["kind"] for row in model["discrepancies"] if row.get("gap_id")}
                verdicts = {row["gap_id"]: row for row in model["gaps"]}
                open_gap = False
                for gap in current["gaps"]:
                    if gap["id"] in by_gap:
                        gap["discrepancy"] = by_gap[gap["id"]]
                    row = verdicts.get(gap["id"])
                    if row and row["status"] in {"open", "partial", "closed"}:
                        gap["status"] = row["status"] if row["status"] != "open" or gap["status"] != "answered" else "answered"
                        gap["resolution"] = row["resolution"]
                    if gap.get("status") in {"open", "partial"}:
                        open_gap = True
                sync_layers(process)
                current["card_status"] = "gaps_found" if open_gap or model["discrepancies"] else "reconstructed"
            self.pipeline._log(
                project_id,
                f"{label}: модель процесса — шагов {len(model['steps'])}, развилок {len(model['gateways'])}, "
                f"непроверенных сценариев {len(model['untested_scenarios'])}",
            )
        except RunCancelled:
            self._set_model_status(project_id, process_id, "")
            self.pipeline._log(project_id, "Сборка модели остановлена", "warn")
        except (CursorRunError, PipelineError) as exc:
            self._set_model_status(project_id, process_id, "error", str(exc))
            self.pipeline._log(project_id, f"{label}: не удалось собрать модель: {exc}", "error")
            raise
        finally:
            self._end_task(project_id, process_id)
        return self.pipeline.snapshot(project_id)

    def _set_model_status(self, project_id: str, process_id: str, status: str, error: str = "") -> None:
        with self._edit(project_id, process_id) as (_, disc):
            disc["model_status"] = "done" if not status and disc["model"] else status
            disc["model_error"] = error

    def _write_observations(self, project_id: str, process: dict[str, Any]) -> str:
        disc = process["discovery"]
        demo_events: list[dict[str, Any]] = []
        questions = []
        for question in disc["questions"]:
            if question["status"] in {DROPPED, "rejected"} or not (question.get("asked") or question.get("answer")):
                continue
            row = {
                key: question.get(key)
                for key in ("id", "kind", "origin", "gap_id", "parent_id", "text", "asked_text", "reason", "status", "answers", "skip_reason")
                if question.get(key)
            }
            demo = question.get("demo") or {}
            if demo.get("events_text"):
                row["demo"] = {"seconds": max(0, (demo.get("end_ms", 0) - demo.get("start_ms", 0)) // 1000)}
                demo_events.append({"question_id": question["id"], "actions": demo["events_text"]})
            questions.append(row)
        payload = {
            "process": {key: process.get(key) for key in ("code", "name", "category", "summary", "trigger", "result", "regulation_sections", "related_docs")},
            "passport": {
                key: {"value": field.get("value"), "basis": field.get("basis"), "source": field.get("source")}
                for key, field in (process["passport"]["fields"] or {}).items()
            },
            "expected_steps": disc["steps"],
            "gaps": disc["gaps"],
            "questions": questions,
            "unasked_questions": [q["text"] for q in disc["questions"] if q["status"] in POOL and not q.get("asked")],
            "items": [
                {key: value for key, value in item.items() if key != "evidence"}
                | {"evidence_events": len((item.get("evidence") or {}).get("events") or [])}
                for item in disc["items"]
                if item["status"] != "rejected"
            ],
            "rejected_items": [item["text"] for item in disc["items"] if item["status"] == "rejected"],
            "ignored_as_unrelated": [
                {key: row.get(key) for key in ("action", "application", "reason")} for row in disc["ignored"]
            ],
            "sessions": [
                {key: s.get(key) for key in ("id", "started", "ended", "author", "duration_s", "events", "observer")}
                | self._session_record(project_id, disc, s)
                for s in disc["sessions"]
            ],
            "events": demo_events,
        }
        folder = self.store.workspace_dir(project_id) / "observations"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{re.sub(r'[^0-9A-Za-zА-Яа-я_-]+', '_', process['code'])}_{process['id']}.json"
        (folder / name).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return f"observations/{name}"

    def _session_files(self, project_id: str, session: dict[str, Any]) -> tuple[Path, list[dict[str, Any]]]:
        folder = self.store.recordings_dir(project_id) / session["id"]
        events_file = Path(session.get("events_file") or folder / "events.jsonl")
        events: list[dict[str, Any]] = []
        try:
            for line in events_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    events.append(json.loads(line))
        except (OSError, ValueError):
            pass
        return Path(session.get("video") or folder / "screen.webm").parent, events

    def _screens(self, project_id: str, disc: dict[str, Any], session: dict[str, Any]) -> list[dict[str, Any]]:
        """Ключевые кадры записи сеанса; file — путь от корня рабочей папки агента."""
        if session.get("status") == "recording":
            return []
        recording, events = self._session_files(project_id, session)
        notes = [
            {"video_ms": evidence["video_to_ms"], "text": item["text"]}
            for item in disc["items"]
            if item["status"] != "rejected"
            for evidence in [item.get("evidence") or {}]
            if evidence.get("session") == session["id"] and evidence.get("video_to_ms") is not None
        ]
        relative = f"observations/screens/{session['id']}"
        try:
            screens = keyframes.session_screens(
                session,
                recording,
                self.store.workspace_dir(project_id) / relative,
                events=events,
                notes=notes,
                describe=describe_event,
            )
        except Exception:  # noqa: BLE001
            return []
        return [screen | {"file": f"{relative}/{screen['file']}"} for screen in screens]

    def _session_record(self, project_id: str, disc: dict[str, Any], session: dict[str, Any]) -> dict[str, Any]:
        """Для файла наблюдений: полный журнал действий сеанса и снимки экранов с подписями."""
        _, events = self._session_files(project_id, session)
        timeline = [describe_event(event) for event in events]
        if len(timeline) > TIMELINE_MAX:
            timeline = timeline[: TIMELINE_MAX // 2] + ["…"] + timeline[-TIMELINE_MAX // 2 :]
        return {"actions": timeline, "screens": self._screens(project_id, disc, session)}

    def _screen_images(self, project_id: str, process: dict[str, Any]) -> list[str]:
        """Снимки экранов всех сеансов для агента — равномерно по времени, не больше AGENT_SCREENS."""
        disc = process["discovery"]
        files = [screen["file"] for session in disc["sessions"] for screen in self._screens(project_id, disc, session)]
        if len(files) > AGENT_SCREENS:
            step = len(files) / AGENT_SCREENS
            files = [files[int(i * step)] for i in range(AGENT_SCREENS)]
        workspace = self.store.workspace_dir(project_id)
        return [str(workspace / name) for name in files if (workspace / name).is_file()]

    def apply_model(self, project_id: str, process_id: str) -> dict[str, Any]:
        if not self._apply_passport_updates(project_id, process_id):
            raise PipelineError("Модель не предлагает изменений паспорта")
        return self.pipeline.snapshot(project_id)

    def _apply_passport_updates(self, project_id: str, process_id: str) -> int:
        """Переносит подтверждённые правки модели в паспорт. 0 — правок нет, паспорт не трогаем."""
        with self._edit(project_id, process_id) as (process, disc):
            model = disc.get("model") or {}
            updates = [row for row in model.get("passport_updates") or [] if row.get("key") in FIELD_KEYS and row.get("value")]
            if not updates:
                return 0
            fields = process["passport"]["fields"]
            for row in updates:
                fields[row["key"]] = {"value": row["value"], "basis": "observed", "source": f"Наблюдение: {row.get('source', '')}".strip(": ")}
            process["passport"]["status"] = "done"
            process["passport"]["updated"] = now_iso()
            disc["model_applied"] = now_iso()
            _sync_process_meta(process)
            label = f"{process['code']} {process['name']}"
        self.pipeline._log(project_id, f"Паспорт {label}: по наблюдениям обновлено полей {len(updates)}")
        return len(updates)

    def _review_passport(self, project_id: str, process_id: str, instruction: str) -> None:
        """Инструкция создана или дописана — агент сверяет с ней паспорт и дописывает нужные поля."""
        process = self._process(project_id, process_id)
        label = f"{process['code']} {process['name']}"
        data_file = self._write_observations(project_id, process)
        images = self._screen_images(project_id, process)
        stop = self._begin_task(project_id, process_id, local_sdk=False)
        self.pipeline._set_passport(project_id, process_id, status="running")
        try:
            self.pipeline._activity(project_id, "Агент сверяет паспорт с инструкцией…", process_id)
            data = self.pipeline._ask_json(
                project_id,
                passport_review_prompt(process, data_file, process["discovery"].get("model"), instruction, screens=len(images)),
                lambda obj: isinstance(obj.get("fields"), dict),
                'Формат: {"summary": "...", "fields": {"<key>": {"value": "...", "basis": "observed|doc|inferred", "source": "..."}}}',
                stop,
                process_id,
                images=images,
                title=f"Паспорт по инструкции: {label}",
                local_sdk=False,
            )
        except RunCancelled:
            self.pipeline._set_passport(project_id, process_id, status="done" if process["passport"]["fields"] else "empty")
            self.pipeline._log(project_id, "Сверка паспорта остановлена", "warn")
            return
        except (CursorRunError, PipelineError) as exc:
            self.pipeline._set_passport(project_id, process_id, status="done" if process["passport"]["fields"] else "empty")
            self.pipeline._log(project_id, f"{label}: инструкция сохранена, паспорт не сверен: {exc}", "warn")
            return
        finally:
            self._end_task(project_id, process_id)
        changed = self._merge_passport(project_id, process_id, data["fields"])
        summary = _text(data.get("summary"))
        if changed:
            self.pipeline._log(project_id, f"Паспорт {label}: агент обновил поля — {', '.join(changed)}. {summary}".strip())
        else:
            self.pipeline._log(project_id, f"Паспорт {label}: соответствует инструкции, правок нет.")

    def _merge_passport(self, project_id: str, process_id: str, raw: dict[str, Any]) -> list[str]:
        """Поля от агента поверх паспорта. Ручные правки сотрудника не перезаписываются."""
        changed: list[str] = []
        with self._edit(project_id, process_id) as (process, disc):
            passport = process["passport"]
            fields = passport["fields"]
            for key, item in (raw or {}).items():
                if key not in FIELD_KEYS or not isinstance(item, dict):
                    continue
                value = _text(item.get("value"))
                old = fields.get(key) or {}
                if not value or value == MISSING_VALUE or old.get("basis") == "manual" or value == _text(old.get("value")):
                    continue
                basis = _text(item.get("basis")).casefold()
                fields[key] = {
                    "value": value,
                    "basis": basis if basis in {"observed", "doc", "inferred"} else "observed",
                    "source": _text(item.get("source")),
                }
                changed.append(key)
            passport["status"] = "done" if fields else "empty"
            passport["error"] = ""
            if changed:
                passport["updated"] = now_iso()
                disc["model_applied"] = passport["updated"]
                _sync_process_meta(process)
        self._publish(project_id)
        return changed

    # ----- step 4: work instruction / regulation (Cursor agent) -----

    def _existing_instruction(self, project: dict[str, Any], process: dict[str, Any]) -> str:
        """Текст, который нужно дописать: ранее собранная инструкция или прикреплённый документ-инструкция."""
        prior = (process.get("discovery", {}).get("instruction") or {}).get("markdown")
        if prior and prior.strip():
            return prior
        workspace = self.store.workspace_dir(project["id"])
        for doc in project.get("documents") or []:
            if doc.get("type") == "instruction" and doc.get("status") in {"extracted", "analyzing", "ready"}:
                path = workspace / (doc.get("text_file") or "")
                if path.is_file():
                    try:
                        return path.read_text(encoding="utf-8")
                    except OSError:
                        continue
        return ""

    def _save_instruction(self, project_id: str, process_id: str, title: str, markdown: str) -> dict[str, Any]:
        from .export import export_instruction_docx

        process = self._process(project_id, process_id)
        code = re.sub(r"[^0-9A-Za-zА-Яа-я_-]+", "_", process.get("code") or process_id)
        output = self.store.output_dir(project_id)
        md_path = output / f"Инструкция_{code}.md"
        docx_path = output / f"Инструкция_{code}.docx"
        md_path.write_text(f"{markdown}\n", encoding="utf-8")
        try:
            export_instruction_docx(title, markdown, docx_path)
            docx = str(docx_path)
        except Exception as exc:  # noqa: BLE001
            docx = ""
            self.pipeline._log(project_id, f"Инструкцию сохранил в Markdown, но .docx не получился: {exc}", "warn")
        info = {
            "title": title,
            "markdown": markdown,
            "chars": len(markdown),
            "updated": now_iso(),
            "md": str(md_path),
            "docx": docx,
            "approved": True,
        }
        with self._edit(project_id, process_id) as (_, disc):
            disc["instruction"] = info
            disc["instruction_status"] = "done"
            disc["instruction_updated"] = info["updated"]
            disc["instruction_error"] = ""
        return info

    # ----- step 5: AI agent from the instruction (agent platform) -----

    def agent_task(self, project_id: str, process_id: str) -> dict[str, Any]:
        """Задача и вложения для создания ИИ-агента по процессу — как если бы её написали в «+».

        Хватает заполненного паспорта; инструкция и снимки экрана добавляются, когда есть запись.
        """
        if (project_id, process_id) in self._tasks:
            raise PipelineError("Агент ещё работает над процессом — дождитесь окончания")
        process = self._process(project_id, process_id)
        markdown = _text((process["discovery"].get("instruction") or {}).get("markdown"))
        if not markdown and not passport_text(process):
            raise PipelineError("Сначала заполните паспорт процесса")
        images = self._screen_images(project_id, process)
        if len(images) > AGENT_TASK_SCREENS:
            step = len(images) / AGENT_TASK_SCREENS
            images = [images[int(i * step)] for i in range(AGENT_TASK_SCREENS)]
        position = str(self.store.snapshot(project_id).get("position") or "")
        attachments = [
            {"name": Path(path).name, "mime": "image/jpeg", "data": base64.b64encode(Path(path).read_bytes()).decode("ascii")}
            for path in images
        ]
        return {
            "title": _text(process.get("name"))[:60],
            "prompt": agent_task_prompt(process, markdown, position=position, screens=len(attachments)),
            "attachments": attachments,
        }

    def link_agent(self, project_id: str, process_id: str, session_id: str, agent_id: str) -> None:
        """Запоминает агента, созданного по процессу: «Далее» потом открывает его, а не создаёт второго."""
        with self._edit(project_id, process_id) as (_, disc):
            disc["agent"] = {"session_id": session_id, "agent_id": agent_id, "created": now_iso()}
        self._publish(project_id)

    def _set_instruction_status(self, project_id: str, process_id: str, status: str, error: str = "") -> None:
        with self._edit(project_id, process_id) as (_, disc):
            disc["instruction_status"] = status
            disc["instruction_error"] = error

    def build_instruction(self, project_id: str, process_id: str) -> dict[str, Any]:
        """Ручной запуск сборки инструкции (та же процедура, что и после завершения наблюдения)."""
        if (project_id, process_id) in self._tasks:
            raise PipelineError("Агент уже работает над этим процессом — дождитесь окончания или остановите")
        threading.Thread(
            target=self._build_instruction,
            args=(project_id, process_id),
            name=f"instruction-{process_id}",
            daemon=True,
        ).start()
        return self.pipeline.snapshot(project_id)

    def _build_instruction(self, project_id: str, process_id: str) -> None:
        """После наблюдения: модель, затем порядок регламента по тому, что показали на записи."""
        try:
            process = self._process(project_id, process_id)
        except PipelineError:
            return
        label = f"{process['code']} {process['name']}"
        self.pipeline._log(project_id, f"Наблюдение завершено — сверяю факт с регламентом: {label}")
        with self._edit(project_id, process_id) as (_, disc):
            if disc.get("card_status") == "observing":
                disc["card_status"] = "checking"
        self._set_instruction_status(project_id, process_id, "running")
        self._publish(project_id)
        try:
            self.synthesize(project_id, process_id)
        except RunCancelled:
            self._set_instruction_status(project_id, process_id, "")
            self.pipeline._log(project_id, "Сборка предложений остановлена", "warn")
            self._publish(project_id)
            return
        except (CursorRunError, PipelineError) as exc:
            self.pipeline._log(project_id, f"{label}: модель не собрана ({exc}) — предложения по уже известным расхождениям", "warn")
        try:
            self._publish_proposals(project_id, process_id)
        except (CursorRunError, PipelineError) as exc:
            self._set_instruction_status(project_id, process_id, "error", str(exc))
            self.pipeline._log(project_id, f"{label}: не удалось собрать предложения: {exc}", "error")
        self._publish(project_id)

    def _review_standing(self, draft: str, model: dict[str, Any] | None) -> str:
        """Разовый пример этой записи заменяется ролью значения. Без ответа модели остаётся черновик."""
        if not draft or not gemini_text.available():
            return ""
        notes = []
        for step in (model or {}).get("steps") or []:
            if not isinstance(step, dict):
                continue
            title = str(step.get("title") or "").strip()
            note = str(step.get("note") or "").strip()
            place = str(step.get("action") or "").strip()
            if len(place) > 500:
                place = place[:500].rsplit(" ", 1)[0]
            if title:
                line = f"{step.get('id') or ''} {title}"
                if place:
                    line += f". Где: {place}"
                if note:
                    line += f". Пометка: {note}"
                notes.append(line)
        try:
            out = gemini_text.ask_json(STANDING_SYSTEM, standing_prompt(draft, "\n".join(notes)), temperature=0.1)
        except gemini_text.GeminiError:
            return ""
        return accept_standing(draft, _text(out.get("stages")))

    def _publish_proposals(self, project_id: str, process_id: str) -> None:
        """Показанный порядок становится бизнес-процессом регламента. Вопросы задаются во время записи."""
        snapshot = self._process(project_id, process_id)
        model = (snapshot.get("discovery") or {}).get("model")
        draft = stages_from_model(model)
        reviewed = self._review_standing(draft, model if isinstance(model, dict) else None)
        write: tuple[str, str] | None = None
        with self._edit(project_id, process_id) as (process, disc):
            sync_layers(process)
            kept = [row for row in disc.get("proposals") or [] if row.get("status") in {"approved", "rejected", "applied"}]
            start = 1 + max((_proposal_seq(row) for row in kept), default=0)
            fresh = proposals_from_discrepancies(process.get("name") or "", (disc.get("model") or {}).get("discrepancies"), start=start)
            known = {(str(row.get("current") or ""), str(row.get("proposed") or "")) for row in kept}
            fresh = [row for row in fresh if (row["current"], row["proposed"]) not in known]
            disc["proposals"] = kept + fresh
            stages = reviewed or stages_from_model(disc.get("model"))
            label = f"{process['code']} {process['name']}"
            if stages:
                remember_regulation(process)
                disc["proposed_stages"] = stages
                passport = process.setdefault("passport", {})
                fields = passport.setdefault("fields", {})
                if not isinstance(fields, dict):
                    fields = passport["fields"] = {}
                fields["stages"] = {"value": stages, "basis": "observed", "source": "Запись экрана"}
                passport["status"] = "done"
                passport["updated"] = now_iso()
                _sync_process_meta(process)
                for row in disc["proposals"]:
                    if row.get("status") == "pending":
                        row["status"] = "applied"
                        row["decided"] = now_iso()
                sync_layers(process)
                write = regulation_markdown(process, stages)
                disc["card_status"] = "updated"
                disc["instruction_status"] = "done"
                disc["instruction_error"] = ""
            else:
                disc["card_status"] = "awaiting_approval" if fresh else "checking"
                disc["instruction_status"] = "done"
                disc["instruction_error"] = ""
                sync_layers(process)
        if write:
            self._save_instruction(project_id, process_id, write[0], write[1])
            self.pipeline._log(project_id, f"{label}: бизнес-процесс в регламенте переписан по показанному порядку.")
        else:
            self.pipeline._log(project_id, f"{label}: в записи нет шагов, которые можно перенести в регламент.")

    def decide_proposal(self, project_id: str, process_id: str, proposal_id: str, action: str) -> dict[str, Any]:
        """Утвердить, вернуть на доработку или отклонить одно предложение. Живой регламент меняется только при утверждении."""
        if action not in {"approve", "rework", "reject"}:
            raise PipelineError("Неизвестное решение")
        author = self.store.author(project_id)
        with self._edit(project_id, process_id) as (process, disc):
            proposal = next((row for row in disc.get("proposals") or [] if row.get("id") == proposal_id), None)
            if proposal is None:
                raise PipelineError("Предложение не найдено")
            if action == "approve":
                proposal["status"] = "approved"
                proposal["decided"] = now_iso()
                proposal["decided_by"] = author
                text = str(proposal.get("proposed") or proposal.get("current") or "").strip()
                if text:
                    self._add_item(
                        disc,
                        "rule",
                        text,
                        status="confirmed",
                        confirmed_by=author,
                        confirmed=now_iso(),
                        source=f"Утверждено: {proposal_id}",
                    )
            elif action == "rework":
                proposal["status"] = "rework"
                proposal["decided"] = now_iso()
                proposal["decided_by"] = author
                disc["card_status"] = "interview"
            else:
                proposal["status"] = "rejected"
                proposal["decided"] = now_iso()
                proposal["decided_by"] = author
                current = proposal.get("current") or "действующий порядок"
                disc.setdefault("compliance", []).append(
                    {
                        "time": now_iso(),
                        "proposal_id": proposal_id,
                        "text": (
                            f"Действия сотрудника привести к действующему регламенту: {current}. "
                            f"Предложение не принято."
                        ),
                    }
                )
            pending = [row for row in disc["proposals"] if row.get("status") in {"pending", "rework"}]
            approved = [row for row in disc["proposals"] if row.get("status") == "approved"]
            if action != "rework" and not pending and approved:
                sync_layers(process)
                title, markdown = compose_regulation(process, disc.get("proposed") or [], disc["proposals"])
                write = (title, markdown)
                disc["card_status"] = "updated"
            elif action != "rework" and not pending:
                disc["card_status"] = "rejected"
                write = None
            else:
                sync_layers(process)
                write = None
            label = f"{process['code']} {process['name']}"
        if write:
            self._save_instruction(project_id, process_id, write[0], write[1])
            self.pipeline._log(project_id, f"{label}: владелец утвердил изменения, записана новая версия регламента.")
        elif action == "reject":
            self.pipeline._log(project_id, f"{label}: предложение {proposal_id} отклонено, регламент без изменений.")
        elif action == "rework":
            self.pipeline._log(project_id, f"{label}: предложение {proposal_id} возвращено на доработку.")
        else:
            self.pipeline._log(project_id, f"{label}: предложение {proposal_id} утверждено.")
        self._publish(project_id)
        return self.pipeline.snapshot(project_id)


def _normalize_gap(item: Any, index: int) -> dict[str, Any]:
    item = item if isinstance(item, dict) else {"question": _text(item)}
    kind = _text(item.get("kind")).casefold()
    priority = _text(item.get("priority")).casefold()
    return {
        "id": f"G{index}",
        "kind": kind if kind in GAP_KINDS else "condition",
        "priority": priority if priority in {"high", "medium", "low"} else "medium",
        "step": _text(item.get("step")),
        "quote": _text(item.get("quote")),
        "source": _text(item.get("source")),
        "problem": _text(item.get("problem")),
        "question": _text(item.get("question")),
        "observe": _text(item.get("observe")),
        "status": "open",
        "resolution": "",
    }


def _normalize_step(item: Any, index: int) -> dict[str, Any]:
    item = item if isinstance(item, dict) else {"title": _text(item)}
    return {
        "n": _text(item.get("n")) or str(index),
        "title": _text(item.get("title")),
        "actor": _text(item.get("actor")),
        "system": _text(item.get("system")),
        "source": _text(item.get("source")),
    }


def _evidence_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [part for part in re.split(r"[;,]\s*", value) if part.strip()]
    return [_text(entry) for entry in value or [] if _text(entry)]


def _status(value: Any) -> str:
    status = _text(value).casefold()
    return status if status in {"documented", "confirmed", "observed", "hypothesis", "untested"} else "hypothesis"


def _normalize_model(data: dict[str, Any]) -> dict[str, Any]:
    steps = []
    for index, row in enumerate(data.get("steps") or [], start=1):
        if not isinstance(row, dict) or not _text(row.get("title")):
            continue
        steps.append(
            {
                "id": _text(row.get("id")) or f"S{index}",
                "title": _text(row.get("title")),
                "actor": _text(row.get("actor")),
                "action": _text(row.get("action")),
                "reason": _text(row.get("reason")),
                "inputs": _text(row.get("inputs")),
                "outputs": _text(row.get("outputs")),
                "conditions": _text(row.get("conditions")),
                "status": _status(row.get("status")),
                "evidence": _evidence_list(row.get("evidence")),
                "note": _text(row.get("note")),
            }
        )
    gateways = []
    for index, row in enumerate(data.get("gateways") or [], start=1):
        if not isinstance(row, dict):
            continue
        branches = [
            {
                "condition": _text(branch.get("condition")),
                "to": _text(branch.get("to")),
                "outcome": _text(branch.get("outcome")),
                "status": _status(branch.get("status")),
                "evidence": _evidence_list(branch.get("evidence")),
            }
            for branch in row.get("branches") or []
            if isinstance(branch, dict) and (_text(branch.get("condition")) or _text(branch.get("outcome")))
        ]
        if branches:
            gateways.append(
                {
                    "id": _text(row.get("id")) or f"X{index}",
                    "after": _text(row.get("after")),
                    "question": _text(row.get("question")),
                    "decision_maker": _text(row.get("decision_maker")),
                    "branches": branches,
                }
            )
    exceptions = [
        {
            "title": _text(row.get("title")),
            "handling": _text(row.get("handling")),
            "status": _status(row.get("status")),
            "evidence": _evidence_list(row.get("evidence")),
        }
        for row in data.get("exceptions") or []
        if isinstance(row, dict) and _text(row.get("title"))
    ]
    gaps = [
        {
            "gap_id": _text(row.get("gap_id")),
            "status": _text(row.get("status")).casefold(),
            "resolution": _text(row.get("resolution")),
            "evidence": _evidence_list(row.get("evidence")),
        }
        for row in data.get("gaps") or []
        if isinstance(row, dict) and _text(row.get("gap_id"))
    ]
    updates = [
        {"key": _text(row.get("key")), "value": _text(row.get("value")), "source": _text(row.get("source"))}
        for row in data.get("passport_updates") or []
        if isinstance(row, dict) and _text(row.get("key")) in FIELD_KEYS and _text(row.get("value"))
    ]
    return {
        "summary": _text(data.get("summary")),
        "steps": steps,
        "gateways": gateways,
        "exceptions": exceptions,
        "gaps": gaps,
        "untested_scenarios": [_text(row) for row in data.get("untested_scenarios") or [] if _text(row)],
        "passport_updates": updates,
        "discrepancies": [
            row
            for index, item in enumerate(data.get("discrepancies") or [], start=1)
            if (row := normalize_discrepancy(item, index)) is not None
        ],
    }
