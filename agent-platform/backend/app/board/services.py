"""Сервисы областей листа: процесс, который агент написал для своей области.

Что запускать, лежит в базе вместе с областью (service: runtime, script, args, файлы, rev и компьютер).
Держит сервисы только платформа Оркестратора (settings.board_run_services): раз в RECONCILE_S она сверяет
базу со своими процессами — поднимает новые, перезапускает изменённые, гасит удалённые — и пишет в
service_state, что с ними. Так сервис, который агент запустил при создании в Конструкторе, поднимет
Оркестратор этого компьютера, а агент увидит его состояние и журнал в board.view.

Код сервиса Оркестратор кладёт в папку агента (PLATFORM_DATA_DIR/board/<агент>/service) и запускает на
127.0.0.1 с PORT; скрипт области ходит только на этот адрес. Сервис может записать данные области (POST
BOARD_DATA_URL с заголовком X-Board-Token) — они сохранятся в базе и будут видны, даже когда сервис не
запущен. Ключей и паролей платформы в окружении сервиса нет: данные 1С, почты и других систем он берёт
инструментами чтения каталога через BOARD_TOOLS_URL с тем же токеном (service_may_call), не чаще
TOOL_CALLS_PER_MINUTE. Упал — перезапуск, после RESTARTS падений подряд — ошибка в board.view.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from app.board.core import Agent, Board, BoardError

logger = logging.getLogger(__name__)

RUNTIMES = ("python", "node")
MAX_FILES = 40
# Файлы сервиса хранятся в базе вместе с областью.
MAX_SERVICE_BYTES = 1_000_000
MAX_ARGS = 10
LOG_BYTES = 1_000_000
LOG_TAIL_CHARS = 4_000
RESTARTS = 3
RESTART_WINDOW_S = 120.0
RESTART_DELAY_S = 3.0
START_GRACE_S = 1.5
RECONCILE_S = 10.0
# Журнал, который только дописывается, в базу — не чаще.
REPORT_LOG_S = 30.0
TOOL_CALLS_PER_MINUTE = 30
# Источники данных, которые сервис читает сам. Пометке side_effect="read" верим не везде: регистрация
# входящего и открытие формы 1С помечены чтением, а меняют данные или открывают окна у человека.
SERVICE_SOURCES = ("onec.", "outlook.", "imap.", "users.", "turboproject.", "excel.", "office.")
SERVICE_DENIED = frozenset({"onec.register_incoming_from_mail", "onec.open_form"})
WAITING = (
    "Сервис запустит Оркестратор этого компьютера: если он открыт — в течение "
    f"{int(RECONCILE_S)} секунд, если закрыт — при его запуске"
)
_SAFE_KEY = re.compile(r"[^a-zA-Z0-9_-]+")
# Системные переменные, без которых процесс на Windows не откроет сокет и не найдёт временную папку.
_PASSED_ENV = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
               "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
               "PYTHONNOUSERSITE")


@dataclass
class _Run:
    area_id: str
    agent_key: str
    folder: Path
    command: list[str]
    port: int
    rev: str = ""
    token: str = ""
    process: subprocess.Popen[bytes] | None = None
    crashes: list[float] = field(default_factory=list)
    error: str = ""
    stopping: bool = False


def _free_port(preferred: int = 0) -> int:
    for port in ([preferred] if preferred else []) + [0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return probe.getsockname()[1]
    raise BoardError("Нет свободного порта для сервиса", 503)


def _relative(name: str) -> PurePosixPath:
    path = PurePosixPath(name.replace("\\", "/"))
    if not name.strip() or path.is_absolute() or ":" in name or ".." in path.parts:
        raise BoardError(f"Файл сервиса {name!r}: нужен путь внутри папки сервиса, без «..» и диска")
    return path


def _merged_files(saved: Any, given: Any) -> dict[str, str]:
    """Новый вызов добавляет и заменяет файлы сервиса, остальные остаются."""
    if not isinstance(given, dict):
        raise BoardError("files — объект {\"путь\": \"содержимое\"}")
    files = dict(saved) if isinstance(saved, dict) else {}
    for name, content in given.items():
        files[_relative(str(name)).as_posix()] = str(content)
    if len(files) > MAX_FILES:
        raise BoardError(f"У сервиса не больше {MAX_FILES} файлов")
    if sum(len(body.encode("utf-8")) for body in files.values()) > MAX_SERVICE_BYTES:
        raise BoardError(f"Файлы сервиса вместе больше {MAX_SERVICE_BYTES // 1_000_000} МБ")
    return files


def service_may_call(spec: Any) -> bool:
    """Инструмент каталога, который сервис области вызывает сам: только чтение источников данных."""
    name = str(spec.name)
    return (
        bool(spec.available)
        and spec.side_effect == "read"
        and not spec.requires_approval
        and name.startswith(SERVICE_SOURCES)
        and name not in SERVICE_DENIED
    )


def _kill(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


class Supervisor:
    def __init__(
        self,
        board: Board,
        root: Callable[[], Path],
        api_url: Callable[[], str],
        run_services: bool = True,
    ) -> None:
        self._board = board
        self._root = root
        self._api_url = api_url
        self._run_services = run_services
        self._runs: dict[str, _Run] = {}
        self._calls: dict[str, deque[float]] = {}
        self._reported: dict[str, tuple[tuple[Any, ...], str, float]] = {}
        self._lock = threading.RLock()
        # Запуск и остановку по просьбе агента сверка с базой не разрывает.
        self._sync = threading.Lock()
        self._stopped = threading.Event()
        board.set_service_state(self.state)

    def folder(self, agent_key: str) -> Path:
        path = self._root() / "board" / _SAFE_KEY.sub("_", agent_key) / "service"
        path.mkdir(parents=True, exist_ok=True)
        return path

    # -- состояние -----------------------------------------------------------
    def state(self, area: dict[str, Any]) -> dict[str, Any]:
        spec = area.get("service")
        if not spec:
            return {"state": "none", "url": "", "port": 0, "error": ""}
        if spec.get("host") and spec["host"] != socket.gethostname():
            return {"state": "stopped", "url": "", "port": 0, "error": f"Сервис запускали на компьютере {spec['host']}"}
        if not self._run_services:
            return self._reported_state(area, spec)
        with self._lock:
            run = self._runs.get(area["id"])
        if run is None:
            return {"state": "stopped", "url": "", "port": 0, "error": ""}
        alive = run.process is not None and run.process.poll() is None
        return {
            "state": "running" if alive else "error" if run.error else "starting",
            "url": f"http://127.0.0.1:{run.port}" if alive else "",
            "port": run.port,
            "error": run.error,
        }

    def _reported_state(self, area: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        """Копия в Конструкторе: о сервисе знает Оркестратор, который его держит."""
        reported = area.get("service_state") or {}
        if not reported or reported.get("rev") != spec.get("rev"):
            return {"state": "waiting", "url": "", "port": 0, "error": "", "note": WAITING}
        return {
            "state": str(reported.get("state") or "stopped"),
            "url": "",
            "port": int(reported.get("port") or 0),
            "error": str(reported.get("error") or ""),
            "reported_at": str(reported.get("at") or ""),
        }

    def log_tail(self, agent_key: str) -> str:
        log = self.folder(agent_key) / "service.log"
        if not log.is_file():
            return ""
        with log.open("rb") as handle:
            handle.seek(max(0, log.stat().st_size - LOG_TAIL_CHARS))
            return handle.read().decode("utf-8", errors="replace")

    def log(self, agent_key: str, area: dict[str, Any] | None) -> str:
        """Хвост журнала сервиса: свой файл, а в Конструкторе — то, что прислал Оркестратор."""
        if self._run_services:
            return self.log_tail(agent_key)
        return str(((area or {}).get("service_state") or {}).get("log") or "")

    def check_token(self, area_id: str, token: str) -> bool:
        with self._lock:
            run = self._runs.get(area_id)
        return bool(run and run.token and token and secrets.compare_digest(run.token, token))

    def allow_tool_call(self, area_id: str) -> bool:
        """Сервис не дёргает 1С и почту чаще TOOL_CALLS_PER_MINUTE раз в минуту."""
        now = time.monotonic()
        with self._lock:
            calls = self._calls.setdefault(area_id, deque())
            while calls and now - calls[0] >= 60.0:
                calls.popleft()
            if len(calls) >= TOOL_CALLS_PER_MINUTE:
                return False
            calls.append(now)
            return True

    # -- агент -------------------------------------------------------------------
    def start(self, agent: Agent, args: dict[str, Any]) -> dict[str, Any]:
        with self._sync:
            area = self._board.own_area(agent)
            if area is None:
                raise BoardError("Сначала создайте свою область: board.area_save, потом подключайте к ней сервис", 409)
            runtime = str(args.get("runtime") or "").strip()
            if runtime not in RUNTIMES:
                raise BoardError("runtime: python или node")
            saved = area.get("service") or {}
            files = _merged_files(saved.get("files"), args.get("files") or {})
            script = _relative(str(args.get("script") or "")).as_posix()
            if script not in files:
                raise BoardError(f"Среди файлов сервиса нет {script}: передайте его в files")
            spec = {
                "runtime": runtime,
                "script": script,
                "args": [str(item) for item in args.get("args") or []][:MAX_ARGS],
                "host": socket.gethostname(),
                "port": saved.get("port") or 0,
                "rev": uuid.uuid4().hex,
                "files": files,
            }
            self._command(spec)
            if not self._run_services:
                self._board.set_service(agent, spec)
                return {**self.state({**area, "service": spec}), "log": ""}
            self.stop_area(area["id"])
            run = self._launch(area["id"], agent.key, spec)
            spec["port"] = run.port
            self._board.set_service(agent, spec)
        time.sleep(START_GRACE_S)
        self._report(area["id"], agent.key, spec)
        return {**self.state({"id": area["id"], "service": spec}), "log": self.log_tail(agent.key)}

    def stop(self, agent: Agent) -> dict[str, Any]:
        with self._sync:
            area = self._board.own_area(agent)
            if area is None or not area.get("service"):
                raise BoardError("У области агента нет сервиса", 404)
            self.stop_area(area["id"])
            self._board.set_service(agent, None)
        return {"state": "none"}

    def remove(self, agent: Agent) -> dict[str, Any]:
        """Удалить область агента вместе с её сервисом."""
        with self._sync:
            area = self._board.own_area(agent)
            if area is not None:
                self.stop_area(area["id"])
            return self._board.delete_area(agent)

    # -- процессы ----------------------------------------------------------------
    def _write_files(self, folder: Path, files: dict[str, Any]) -> None:
        for name, content in files.items():
            target = folder / _relative(str(name))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(str(content).encode("utf-8"))

    def _command(self, spec: dict[str, Any]) -> list[str]:
        if spec["runtime"] == "python":
            return [sys.executable, "-u", spec["script"], *spec["args"]]
        node = shutil.which("node")
        if not node:
            raise BoardError("На этом компьютере нет Node.js — напишите сервис на Python", 409)
        return [node, spec["script"], *spec["args"]]

    def _launch(self, area_id: str, agent_key: str, spec: dict[str, Any]) -> _Run:
        folder = self.folder(agent_key)
        if isinstance(spec.get("files"), dict):
            self._write_files(folder, spec["files"])
        run = _Run(
            area_id=area_id,
            agent_key=agent_key,
            folder=folder,
            command=self._command(spec),
            port=_free_port(int(spec.get("port") or 0)),
            rev=str(spec.get("rev") or ""),
        )
        with self._lock:
            self._runs[area_id] = run
        self._spawn(run)
        return run

    def _environment(self, run: _Run) -> dict[str, str]:
        env = {key: os.environ[key] for key in _PASSED_ENV if key in os.environ}
        env.update(
            PATH=os.environ.get("PATH", ""),
            PYTHONIOENCODING="utf-8",
            PYTHONUTF8="1",
            PORT=str(run.port),
            BOARD_AREA_ID=run.area_id,
            BOARD_DATA_URL=f"{self._api_url()}/api/v1/board/areas/{run.area_id}/data",
            BOARD_TOOLS_URL=f"{self._api_url()}/api/v1/board/areas/{run.area_id}/tools",
            BOARD_TOKEN=run.token,
        )
        return env

    def _spawn(self, run: _Run) -> None:
        run.token = secrets.token_urlsafe(24)
        log = run.folder / "service.log"
        if log.is_file() and log.stat().st_size > LOG_BYTES:
            log.unlink()
        handle = log.open("ab")
        try:
            run.process = subprocess.Popen(
                run.command,
                cwd=run.folder,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                env=self._environment(run),
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except OSError as exc:
            run.error = f"Сервис не запустился: {exc}"
            return
        finally:
            handle.close()
        run.error = ""
        threading.Thread(target=self._watch, args=(run,), daemon=True, name=f"board-service-{run.area_id}").start()

    def _watch(self, run: _Run) -> None:
        process = run.process
        assert process is not None
        code = process.wait()
        if run.stopping:
            return
        now = time.monotonic()
        run.crashes = [stamp for stamp in run.crashes if now - stamp < RESTART_WINDOW_S] + [now]
        if len(run.crashes) >= RESTARTS:
            run.error = f"Сервис падал {RESTARTS} раза подряд (последний код {code}) — смотрите журнал в board.view"
            self._board.bump()
            return
        time.sleep(RESTART_DELAY_S)
        if not run.stopping:
            self._spawn(run)
            self._board.bump()

    def stop_area(self, area_id: str) -> None:
        with self._lock:
            run = self._runs.pop(area_id, None)
        if run is None:
            return
        run.stopping = True
        if run.process is not None:
            _kill(run.process)

    # -- сверка с базой (Оркестратор) -------------------------------------------------
    def start_sync(self) -> None:
        """Старт платформы Оркестратора: поднять сервисы этого компьютера и дальше сверять их с базой."""
        if self._run_services:
            threading.Thread(target=self._sync_forever, daemon=True, name="board-services").start()

    def _sync_forever(self) -> None:
        while not self._stopped.is_set():
            try:
                self.reconcile()
            except Exception:  # noqa: BLE001
                logger.exception("board: сервисы не сверены с базой")
            self._stopped.wait(RECONCILE_S)

    def reconcile(self) -> None:
        """Сервисы вошедшего человека на этом компьютере — как записано в базе: их мог запустить,
        перезапустить или остановить агент в Конструкторе."""
        host = socket.gethostname()
        with self._sync:
            try:
                areas = self._board.service_areas()
            except BoardError:
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("board: сервисы не сверены с базой: %s", exc)
                return
            wanted = {area["id"]: area for area in areas if area["service"].get("host") == host}
            with self._lock:
                current = {area_id: run.rev for area_id, run in self._runs.items()}
            changed = False
            for area_id, rev in current.items():
                area = wanted.get(area_id)
                if area is None or str(area["service"].get("rev") or "") != rev:
                    self.stop_area(area_id)
                    changed = True
            for area_id, area in wanted.items():
                with self._lock:
                    if area_id in self._runs:
                        continue
                try:
                    self._launch(area_id, area["agent_key"], area["service"])
                except Exception as exc:  # noqa: BLE001
                    logger.warning("board: сервис области %s не запущен: %s", area_id, exc)
                    self._failed(area, exc)
                changed = True
        for area in wanted.values():
            self._report(area["id"], area["agent_key"], area["service"])
        if changed:
            self._board.bump()

    def _failed(self, area: dict[str, Any], exc: Exception) -> None:
        """Не запустился — ошибка в board.view, а не новая попытка каждые RECONCILE_S, пока агент не поправит."""
        run = _Run(
            area_id=area["id"],
            agent_key=area["agent_key"],
            folder=self.folder(area["agent_key"]),
            command=[],
            port=0,
            rev=str(area["service"].get("rev") or ""),
            error=f"Сервис не запустился: {exc}",
        )
        with self._lock:
            self._runs[area["id"]] = run

    def _report(self, area_id: str, agent_key: str, spec: dict[str, Any]) -> None:
        """Что с сервисом — в базу: это видит агент, которого запустили в Конструкторе."""
        if not self._run_services:
            return
        state = self.state({"id": area_id, "service": spec})
        log = self.log_tail(agent_key)
        key = (spec.get("rev"), state["state"], state["error"], state["port"])
        now = time.monotonic()
        last = self._reported.get(area_id)
        if last and last[0] == key and (last[1] == log or now - last[2] < REPORT_LOG_S):
            return
        report = {
            "rev": str(spec.get("rev") or ""),
            "state": state["state"],
            "error": state["error"],
            "port": state["port"],
            "log": log,
            "at": datetime.now(UTC).isoformat(),
        }
        try:
            self._board.report_service(area_id, report)
        except Exception as exc:  # noqa: BLE001
            logger.warning("board: состояние сервиса области %s не записано: %s", area_id, exc)
            return
        self._reported[area_id] = (key, log, now)

    def shutdown(self) -> None:
        self._stopped.set()
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            self.stop_area(run.area_id)
            if not self._run_services or not run.rev or run.process is None:
                continue
            try:
                self._board.report_service(
                    run.area_id,
                    {
                        "rev": run.rev,
                        "state": "stopped",
                        "error": "Оркестратор закрыт — сервис поднимется при его запуске",
                        "port": 0,
                        "log": self.log_tail(run.agent_key),
                        "at": datetime.now(UTC).isoformat(),
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("board: состояние сервиса области %s не записано: %s", run.area_id, exc)
