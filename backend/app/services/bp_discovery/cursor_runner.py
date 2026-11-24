"""Запуск агента Cursor SDK (desktop/sdk-agent/src/bp_runner.ts).

Для запроса пользователя процесс стартует в окне Constructor на его компьютере.
Локальный subprocess остаётся только для проверки без пользователя (тесты и CLI).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import config

SDK_ROOT = config.SDK_ROOT
RUNNER = SDK_ROOT / "src" / "bp_runner.ts"
TSX_CLI = SDK_ROOT / "node_modules" / "tsx" / "dist" / "cli.mjs"

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class CursorRunError(RuntimeError):
    pass


class RunCancelled(CursorRunError):
    pass


def check_ready(user_id: str = "") -> None:
    if user_id:
        from .desktop_sdk import desktop_sdk

        desktop_sdk.require_online(user_id)
        return
    if not config.api_key():
        raise CursorRunError("CURSOR_API_KEY не настроен в backend/.env")
    if not TSX_CLI.is_file() or not (SDK_ROOT / "node_modules" / "@cursor" / "sdk").is_dir():
        raise CursorRunError("Зависимости Cursor SDK не установлены: выполните npm install в desktop/sdk-agent")
    if not _node():
        raise CursorRunError("Node.js не найден (нужен 22.13 или новее)")


def agent_cwd(path: Path) -> Path:
    """Короткий путь к рабочей папке агента.

    SDK хранит состояние в ~/.cursor/projects/<весь путь cwd>/sdk-agent-store/<md5>/…;
    при глубокой папке это больше 260 символов Windows, и запись падает с
    «unable to open database file». Поэтому агенту отдаётся junction в %LOCALAPPDATA%\\bpw.
    """
    if sys.platform != "win32":
        return path
    target = path.resolve()
    root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "bpw"
    link = root / hashlib.md5(str(target).casefold().encode("utf-8")).hexdigest()[:12]
    try:
        if os.path.lexists(link):
            if link.exists() and link.resolve() == target:
                return link
            os.rmdir(link)
        root.mkdir(parents=True, exist_ok=True)
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return link
    except OSError:
        return path


def _node() -> str:
    return os.environ.get("BP_NODE") or shutil.which("node") or ""


class AgentSession:
    """Один агент на несколько сообщений: следующее задание продолжает ту же беседу."""

    def __init__(
        self,
        cwd: Path,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        timeout: float = 1800.0,
        user_id: str = "",
    ) -> None:
        self.cwd = cwd
        self.on_event = on_event
        self.should_stop = should_stop
        self.timeout = timeout
        self.user_id = user_id
        self._sdk_id = ""
        self._process: subprocess.Popen | None = None
        self._inbox: list[dict[str, Any]] = []
        self._cv = threading.Condition()
        self._stderr: list[str] = []
        self._dead = False
        self._closed = False
        self._write_lock = threading.Lock()
        self._turn_id = ""
        self._accept: Callable[[str], bool] | None = None
        self._early: str | None = None

    def open(self) -> None:
        if self.user_id:
            from .desktop_sdk import desktop_sdk

            self._sdk_id = desktop_sdk.open_session(
                user_id=self.user_id,
                cwd=self.cwd,
                on_event=self.on_event,
                should_stop=self.should_stop,
            )
            return
        check_ready()
        settings = config.load()
        env = dict(os.environ)
        env["CURSOR_API_KEY"] = config.api_key()
        env.setdefault("NODE_NO_WARNINGS", "1")
        self._process = subprocess.Popen(
            [_node(), str(TSX_CLI), str(RUNNER)],
            cwd=str(SDK_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=_NO_WINDOW,
        )
        threading.Thread(target=_drain, args=(self._process.stderr, self._stderr), daemon=True).start()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        self._write(
            {
                "type": "session",
                "model": settings["model"],
                "modelParams": config.model_params(),
                "cwd": str(agent_cwd(self.cwd)),
                "readFiles": True,
            }
        )
        ready = self._wait(lambda event: event.get("type") == "session", 120)
        if ready.get("status") != "ok":
            self.close()
            raise CursorRunError(str(ready.get("answer") or "Не удалось запустить агента"))

    def send(self, prompt: str, accept: Callable[[str], bool] | None = None, turn_id: str = "") -> str:
        """Отправляет задание. Если accept признал готовый ответ, ход останавливается сразу:
        модель иначе продолжает рассуждать и переписывает уже готовый ответ."""
        if self.user_id:
            from .desktop_sdk import desktop_sdk

            return desktop_sdk.send_turn(
                user_id=self.user_id,
                session_id=self._sdk_id,
                cwd=self.cwd,
                prompt=prompt,
                accept=accept,
                turn_id=turn_id or str(uuid.uuid4()),
                on_event=self.on_event,
                should_stop=self.should_stop,
                timeout=self.timeout,
            )
        if self._closed or self._process is None:
            raise CursorRunError("Сессия агента закрыта")
        turn_id = turn_id or str(uuid.uuid4())
        self._turn_id = turn_id
        self._accept = accept
        self._early = None
        try:
            self._write({"type": "send", "id": turn_id, "prompt": prompt})
            done = self._wait(lambda event: event.get("type") == "done" and event.get("id") == turn_id, self.timeout)
        finally:
            self._accept = None
            self._turn_id = ""
        if self._early is not None:
            return self._early
        answer = str(done.get("answer") or "")
        status = str(done.get("status") or "")
        if status in {"ok", "cancelled"}:
            return answer
        if accept is not None and answer and accept(answer):
            return answer
        detail = str(done.get("error") or "").strip() or answer[:300]
        raise CursorRunError(f"Cursor завершил ход со статусом «{status}»: {detail}" if detail else f"Cursor завершил ход со статусом «{status}»")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.user_id:
            from .desktop_sdk import desktop_sdk

            desktop_sdk.close_session(self.user_id, self._sdk_id)
            return
        process = self._process
        if process is None or process.poll() is not None:
            return
        try:
            self._write({"type": "close"})
        except OSError:
            _kill_tree(process)
            return
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill_tree(process)

    def _write(self, payload: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise CursorRunError("Сессия агента закрыта")
        with self._write_lock:
            process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            process.stdin.flush()

    def _check_segment(self, event: dict[str, Any]) -> None:
        accept = self._accept
        if accept is None or self._early is not None or event.get("id") != self._turn_id:
            return
        text = str(event.get("text") or "")
        try:
            ok = accept(text)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return
        self._early = text
        try:
            self._write({"type": "cancel", "id": self._turn_id})
        except (OSError, CursorRunError):
            pass
        if self.on_event is not None:
            self.on_event({"type": "accepted", "id": event.get("id")})

    def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        for line in process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or event.get("type") == "ready":
                continue
            if event.get("type") in {"done", "session"}:
                with self._cv:
                    self._inbox.append(event)
                    self._cv.notify_all()
                continue
            if event.get("type") == "segment_end":
                self._check_segment(event)
                continue
            if self.on_event is not None:
                try:
                    self.on_event(event)
                except Exception:  # noqa: BLE001
                    pass
        with self._cv:
            self._dead = True
            self._cv.notify_all()

    def _wait(self, predicate: Callable[[dict[str, Any]], bool], timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        process: subprocess.Popen | None = None
        reason = ""
        with self._cv:
            while True:
                for index, event in enumerate(self._inbox):
                    if predicate(event):
                        return self._inbox.pop(index)
                if self._dead:
                    tail = "\n".join(line for line in self._stderr[-15:] if line.strip())
                    raise CursorRunError(f"Cursor SDK завершился без результата. {tail}".strip())
                if self.should_stop and self.should_stop():
                    process = self._process
                    reason = "cancel"
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    process = self._process
                    reason = "timeout"
                    break
                self._cv.wait(timeout=min(0.5, remaining))
        if process is not None:
            _kill_tree(process)
        if reason == "cancel":
            raise RunCancelled("Остановлено пользователем")
        raise CursorRunError(f"Агент не ответил за {int(timeout // 60)} мин")


_TRANSIENT = ("unable to open database file", "database is locked", "sqlite_busy", "sqlite_cantopen")


def is_transient(exc: Exception) -> bool:
    text = str(exc).casefold()
    return any(marker in text for marker in _TRANSIENT)


def run_agent(prompt: str, **kwargs: Any) -> str:
    """Один запуск агента; сбой локальной базы Cursor SDK повторяется один раз."""
    try:
        return _run_agent_once(prompt, **kwargs)
    except RunCancelled:
        raise
    except CursorRunError as exc:
        should_stop = kwargs.get("should_stop")
        if not is_transient(exc) or (should_stop is not None and should_stop()):
            raise
        return _run_agent_once(prompt, **kwargs)


def _run_agent_once(
    prompt: str,
    *,
    cwd: Path,
    read_files: bool = True,
    images: list[str] | None = None,
    model: str = "",
    on_event: Callable[[dict[str, Any]], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    timeout: float = 1800.0,
    turn_id: str = "",
    accept: Callable[[str], bool] | None = None,
    model_params: list[dict[str, str]] | None = None,
    user_id: str = "",
) -> str:
    """Один запуск агента. Возвращает финальный текст ответа."""
    if user_id:
        from .desktop_sdk import desktop_sdk

        return desktop_sdk.run_once(
            prompt,
            user_id=user_id,
            cwd=cwd,
            read_files=read_files,
            images=images,
            model=model,
            on_event=on_event,
            should_stop=should_stop,
            timeout=timeout,
            turn_id=turn_id,
            accept=accept,
            model_params=model_params,
        )
    check_ready()
    settings = config.load()
    env = dict(os.environ)
    env["CURSOR_API_KEY"] = config.api_key()
    env.setdefault("NODE_NO_WARNINGS", "1")
    if model_params is not None:
        params = model_params
    elif model:
        params = []
    else:
        params = config.model_params()
    command = {
        "type": "run",
        "id": turn_id or str(uuid.uuid4()),
        "prompt": prompt,
        "model": model or settings["model"],
        "modelParams": params,
        "cwd": str(agent_cwd(cwd)),
        "readFiles": read_files,
        "images": [{"path": path} for path in images or []],
    }
    process = subprocess.Popen(
        [_node(), str(TSX_CLI), str(RUNNER)],
        cwd=str(SDK_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=_NO_WINDOW,
    )
    stderr_lines: list[str] = []
    threading.Thread(target=_drain, args=(process.stderr, stderr_lines), daemon=True).start()

    stopped = threading.Event()

    def watchdog() -> None:
        started = time.monotonic()
        while process.poll() is None:
            if (should_stop and should_stop()) or time.monotonic() - started > timeout:
                stopped.set()
                _kill_tree(process)
                return
            time.sleep(0.5)

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(command, ensure_ascii=False) + "\n")
        process.stdin.close()
        done: dict[str, Any] | None = None
        early: str | None = None
        for line in process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "segment_end" and accept is not None and early is None:
                text = str(event.get("text") or "")
                try:
                    ready = accept(text)
                except Exception:  # noqa: BLE001
                    ready = False
                if ready:
                    early = text
                    if on_event is not None:
                        on_event({"type": "accepted", "id": event.get("id")})
                    _kill_tree(process)
                    break
                continue
            if event.get("type") == "done":
                done = event
                break
            if on_event is not None:
                try:
                    on_event(event)
                except Exception:  # noqa: BLE001
                    pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
    finally:
        if process.poll() is None:
            _kill_tree(process)

    if stopped.is_set():
        if should_stop and should_stop():
            raise RunCancelled("Остановлено пользователем")
        raise CursorRunError(f"Агент не ответил за {int(timeout // 60)} мин")
    if early is not None:
        return early
    if done is None:
        tail = "\n".join(line for line in stderr_lines[-15:] if line.strip())
        raise CursorRunError(f"Cursor SDK завершился без результата. {tail}".strip())
    answer = str(done.get("answer") or "")
    status = str(done.get("status") or "")
    if status not in {"ok", "cancelled"}:
        detail = str(done.get("error") or "").strip() or answer[:300]
        raise CursorRunError(f"Cursor завершил ход со статусом «{status}»: {detail}" if detail else f"Cursor завершил ход со статусом «{status}»")
    return answer


def _drain(stream, lines: list[str]) -> None:
    if stream is None:
        return
    for line in stream:
        lines.append(line.rstrip())
        del lines[:-200]


def _kill_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
            creationflags=_NO_WINDOW,
        )
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
