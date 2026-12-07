"""Один ход конфигурации 2 без человека — общая часть серверных агентов вкладки «Зарплата».

Runner конфигурации 2 запускается с потоком событий. Пока он работает, агент раз в несколько секунд
отмечается в своей строке базы (beat): так страница видит, чем он занят, а человек может его остановить.
Встроенные инструменты Cursor SDK у агента остаются, свои команды он вызывает через tool.cmd.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.services.server_agents import access_advisor

logger = logging.getLogger(__name__)

MODEL = "grok-4.7"
MODEL_PARAMS = [{"id": "reasoning_effort", "value": "high"}, {"id": "fast", "value": "true"}]
BEAT_S = 3
CANCEL_GRACE_S = 20
WORK_ROOT = access_advisor.BACKEND_DIR / "var" / "server-agents"
# Ход одноразовый, его не продолжают: своё хранилище SDK, которое удаляется сразу после хода.
# В общем хранилище SDK читает и переписывает весь файл контрольных точек на каждом шаге:
# когда он дорастает до сотен МБ, runner падает с out of memory.
SDK_ROOT = WORK_ROOT / "sdk-runs"

TOOL_ACTIVITY = {
    "read": "Читает файл",
    "grep": "Ищет в файлах",
    "glob": "Ищет файлы",
    "write": "Пишет файл",
    "edit": "Правит файл",
    "shell": "Выполняет команду",
    "updatetodos": "Обновляет план работы",
    "task": "Поручил часть работы подагенту",
}


@dataclass
class Turn:
    outcome: str
    error: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return final_text(self.events)


def request(
    *,
    run_id: str,
    prompt: str,
    title: str,
    workspace: Path,
    attachments: list[dict] | None = None,
    model_params: list[dict[str, str]] | None = None,
) -> dict:
    """Ход агента без планирования: mode agent сразу работает, ход plan конфигурации 2 не запускается."""
    return {
        "type": "run",
        "sessionId": run_id,
        "mode": "agent",
        "prompt": prompt,
        "attachments": attachments or [],
        "title": title,
        "model": MODEL,
        "modelParams": model_params or MODEL_PARAMS,
        "cwd": str(workspace),
        "resumeAgentId": "",
        "python": sys.executable,
        "storeDir": str(SDK_ROOT / run_id),
    }


def tool_activity(item: dict[str, Any], commands: dict[str, str], labels: dict[str, str] | None = None) -> str:
    """Что показать на странице по событию runner. Пусто — событие ничего нового не говорит.

    commands — подпись для вызова своей команды агента: ищется в аргументах shell.
    """
    kind = item.get("type")
    if kind == "tool_call" and item.get("status") == "running":
        name = str(item.get("name") or "")
        args = str(item.get("args") or "")
        for command, label in commands.items():
            if command in args:
                return label
        known = {**TOOL_ACTIVITY, **(labels or {})}
        return known.get(name.lower(), f"Инструмент {name}" if name else "")
    if kind == "status":
        text = " ".join(str(item.get("text") or "").split())
        if text and not text.startswith("Инструменты:"):
            return text
    return ""


def final_text(events: list[dict[str, Any]]) -> str:
    """Итоговый ответ агента: result в done, иначе последнее сообщение ассистента."""
    done = next((item for item in reversed(events) if item.get("type") == "done"), {})
    result = done.get("result")
    if isinstance(result, str) and result.strip():
        return result.strip()
    for item in reversed(events):
        if item.get("type") == "assistant" and str(item.get("text") or "").strip():
            return str(item["text"]).strip()
    return ""


class _Watch:
    """Отмечает строку агента живой, передаёт ему отмену и следит за временем хода."""

    def __init__(self, proc: subprocess.Popen, beat: Callable[[str], bool], timeout_s: int) -> None:
        self.proc = proc
        self.beat = beat
        self.timeout_s = timeout_s
        self.activity = "Запускаю агента"
        self.cancelled = False
        self.timed_out = False
        self.done = threading.Event()
        self._lock = threading.Lock()

    def send(self, message: dict[str, Any]) -> None:
        with self._lock:
            try:
                assert self.proc.stdin is not None
                self.proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def loop(self) -> None:
        started = time.monotonic()
        cancel_at = 0.0
        while not self.done.wait(BEAT_S):
            keep = True
            try:
                keep = self.beat(self.activity)
            except Exception:
                logger.warning("server agent heartbeat failed", exc_info=True)
            if not keep and not self.cancelled:
                self.cancelled = True
                cancel_at = time.monotonic()
                self.send({"type": "cancel"})
            if self.cancelled and time.monotonic() - cancel_at > CANCEL_GRACE_S:
                access_advisor._kill(self.proc)
            if not self.timed_out and time.monotonic() - started > self.timeout_s:
                self.timed_out = True
                access_advisor._kill(self.proc)


def run_turn(
    workspace: Path,
    turn_request: dict[str, Any],
    *,
    beat: Callable[[str], bool],
    activity: Callable[[dict[str, Any]], str],
    timeout_s: int,
    cancelled_text: str,
) -> Turn:
    """Один ход runner. outcome: finished | cancelled | error."""
    events: list[dict[str, Any]] = []
    _sweep_stores()
    store = Path(turn_request["storeDir"])
    store.mkdir(parents=True, exist_ok=True)
    try:
        watch = _run_process(workspace, turn_request, events, beat, activity, timeout_s)
    finally:
        shutil.rmtree(store, ignore_errors=True)
    if watch.cancelled:
        return Turn("cancelled", cancelled_text, events)
    if watch.timed_out:
        return Turn("error", f"Агент не уложился в {timeout_s // 60} минут", events)
    done = next((item for item in reversed(events) if item.get("type") == "done"), {})
    status = str(done.get("status") or "")
    if status == "finished":
        return Turn("finished", "", events)
    failure = next(
        (str(item.get("text") or "") for item in reversed(events) if item.get("type") == "error" and item.get("text")),
        "",
    )
    stderr_tail = (workspace / "runner.err").read_bytes()[-1500:].decode("utf-8", errors="replace").strip()
    detail = failure or str(done.get("result") or "") or _sdk_error(events) or stderr_tail
    return Turn("error", (detail or f"Агент завершился со статусом {status or watch.proc.returncode}")[:2000], events)


def _sdk_error(events: list[dict[str, Any]]) -> str:
    """Ошибка хода из ответа SDK: runner передаёт её только в трассировке «результат хода»."""
    for item in reversed(events):
        if item.get("type") != "trace" or item.get("kind") != "результат хода":
            continue
        error = (item.get("data") or {}).get("error")
        if isinstance(error, dict):
            error = error.get("message") or json.dumps(error, ensure_ascii=False)
        if error:
            return str(error)
    return ""


def _sweep_stores() -> None:
    """Хранилище хода удаляется сразу после хода; остаётся только от хода, оборванного перезапуском сервера."""
    if not SDK_ROOT.is_dir():
        return
    stale = time.time() - 86400
    for child in SDK_ROOT.iterdir():
        try:
            if child.stat().st_mtime < stale:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


def _run_process(
    workspace: Path,
    turn_request: dict[str, Any],
    events: list[dict[str, Any]],
    beat: Callable[[str], bool],
    activity: Callable[[dict[str, Any]], str],
    timeout_s: int,
) -> _Watch:
    node = shutil.which("node") or "node"
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    with (workspace / "runner.err").open("wb") as stderr:
        proc = subprocess.Popen(
            [node, str(access_advisor.CONFIG_DIR / "runner.mjs")],
            cwd=str(access_advisor.CONFIG_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=access_advisor._env(),
            creationflags=flags,
        )
        watch = _Watch(proc, beat, timeout_s)
        watch.send(turn_request)
        watcher = threading.Thread(target=watch.loop, name=f"server-agent-watch-{workspace.name}", daemon=True)
        watcher.start()
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                try:
                    item = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    events.append(item)
                    watch.activity = activity(item) or watch.activity
            proc.wait()
        finally:
            watch.done.set()
            watcher.join(timeout=BEAT_S * 3)
            access_advisor._kill(proc)
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
    return watch


def remember(*, run_id: str, prompt: str, turn: Turn, agent_id: str, title: str) -> None:
    """Ход агента — в историю запусков (turbotest.runs), как у остальных серверных агентов."""
    access_advisor._remember_history(
        run_id=run_id,
        prompt=prompt,
        plan="",
        status=turn.outcome if turn.outcome in {"finished", "cancelled"} else "error",
        error=turn.error,
        sdk_agent_id=access_advisor._agent_id(turn.events),
        events=access_advisor._history_events(prompt, [], turn.events),
        agent_id=agent_id,
        agent_title=title,
    )


def write_launcher(workspace: Path, workspace_env: str) -> str:
    """tool.cmd (tool.sh) в рабочем каталоге: свои команды агента без пути к Python и PYTHONPATH."""
    python = sys.executable
    backend = access_advisor.BACKEND_DIR
    if sys.platform == "win32":
        path = workspace / "tool.cmd"
        path.write_text(
            "@echo off\r\n"
            f'set "PYTHONPATH={backend}"\r\n'
            f'set "{workspace_env}={workspace}"\r\n'
            "set PYTHONIOENCODING=utf-8\r\n"
            f'"{python}" -m app.services.server_agents %*\r\n',
            encoding="utf-8",
        )
        return str(path)
    path = workspace / "tool.sh"
    path.write_text(
        "#!/bin/sh\n"
        f'export PYTHONPATH="{backend}" {workspace_env}="{workspace}" PYTHONIOENCODING=utf-8\n'
        f'exec "{python}" -m app.services.server_agents "$@"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)
    return str(path)


def sweep(root: Path, days: int = 7) -> None:
    """Рабочие каталоги старше недели больше не нужны: ход агента остаётся в истории запусков."""
    if not root.is_dir():
        return
    cutoff = time.time() - days * 86400
    for child in root.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue
