"""Cursor SDK для разбора процессов запускается в окне Constructor, не в процессе backend.

Сервер хранит материалы и рассылает команду по websocket уведомлений.
Окно Constructor на компьютере пользователя скачивает рабочую папку, запускает
desktop/sdk-agent и присылает события обратно. Если окно закрыто, сервер агента не стартует.
"""

from __future__ import annotations

import json
import logging
import queue
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import config
from .cursor_runner import CursorRunError, RunCancelled

logger = logging.getLogger(__name__)

OFFLINE = (
    "Агент бизнес-процессов запускается в окне Constructor на этом компьютере. "
    "Окно Constructor должно быть открыто, и вы должны быть в нём авторизованы."
)
NOT_STARTED = "Constructor не запустил агента. Закройте окно Constructor и откройте его снова, затем повторите."

_CLIENT = "constructor"


class DesktopSdk:
    def __init__(self) -> None:
        self._queues: dict[tuple[str, str], queue.Queue[dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def online(self, user_id: str) -> bool:
        from app.services.notifications.hub import hub

        return hub.is_online(user_id, _CLIENT)

    def require_online(self, user_id: str) -> None:
        if not self.online(user_id):
            raise CursorRunError(OFFLINE)

    def open_session(
        self,
        *,
        user_id: str,
        cwd: Path,
        on_event: Callable[[dict[str, Any]], None] | None,
        should_stop: Callable[[], bool] | None,
    ) -> str:
        self.require_online(user_id)
        session_id = str(uuid.uuid4())
        box = self._register(user_id, session_id)
        settings = config.load()
        try:
            self._push(
                user_id,
                {
                    "type": "bp_sdk_open",
                    "sessionId": session_id,
                    "model": settings["model"],
                    "modelParams": config.model_params(),
                    "readFiles": True,
                },
            )
            ready = self._wait(
                user_id,
                session_id,
                box,
                lambda event: event.get("type") == "session",
                timeout=120,
                should_stop=should_stop,
                on_event=on_event,
                accept=None,
                turn_id="",
                timeout_message=NOT_STARTED,
            )
        except Exception:
            self._unregister(user_id, session_id)
            self.close_session(user_id, session_id)
            raise
        if ready.get("status") != "ok":
            self._unregister(user_id, session_id)
            self.close_session(user_id, session_id)
            raise CursorRunError(str(ready.get("answer") or "Не удалось запустить агента"))
        return session_id

    def send_turn(
        self,
        *,
        user_id: str,
        session_id: str,
        cwd: Path,
        prompt: str,
        accept: Callable[[str], bool] | None,
        turn_id: str,
        on_event: Callable[[dict[str, Any]], None] | None,
        should_stop: Callable[[], bool] | None,
        timeout: float,
        images: list[str] | None = None,
    ) -> str:
        box = self._queue(user_id, session_id)
        if box is None:
            raise CursorRunError("Сессия агента на этом компьютере уже закрыта")
        self._push(
            user_id,
            {
                "type": "bp_sdk_send",
                "sessionId": session_id,
                "turnId": turn_id,
                "prompt": prompt,
                "images": _relative_images(cwd, images or []),
            },
        )
        done = self._wait(
            user_id,
            session_id,
            box,
            lambda event: event.get("type") == "done" and (not event.get("id") or event.get("id") == turn_id),
            timeout=timeout,
            should_stop=should_stop,
            on_event=on_event,
            accept=accept,
            turn_id=turn_id,
            timeout_message=f"Агент не ответил за {int(timeout // 60)} мин",
        )
        return _answer(done, accept)

    def run_once(
        self,
        prompt: str,
        *,
        user_id: str,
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
    ) -> str:
        self.require_online(user_id)
        session_id = str(uuid.uuid4())
        turn_id = turn_id or str(uuid.uuid4())
        box = self._register(user_id, session_id)
        settings = config.load()
        if model_params is not None:
            params = model_params
        elif model:
            params = []
        else:
            params = config.model_params()
        try:
            self._push(
                user_id,
                {
                    "type": "bp_sdk_run",
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "prompt": prompt,
                    "model": model or settings["model"],
                    "modelParams": params,
                    "readFiles": read_files,
                    "images": _relative_images(cwd, images or []),
                },
            )
            done = self._wait(
                user_id,
                session_id,
                box,
                lambda event: event.get("type") == "done",
                timeout=timeout,
                should_stop=should_stop,
                on_event=on_event,
                accept=accept,
                turn_id=turn_id,
                timeout_message=f"Агент не ответил за {int(timeout // 60)} мин",
            )
        finally:
            self._unregister(user_id, session_id)
        return _answer(done, accept)

    def close_session(self, user_id: str, session_id: str) -> None:
        if not session_id:
            return
        self._unregister(user_id, session_id)
        if not self.online(user_id):
            return
        try:
            self._push(user_id, {"type": "bp_sdk_close", "sessionId": session_id})
        except CursorRunError:
            return

    def cancel(self, user_id: str, session_id: str, turn_id: str = "") -> None:
        if not self.online(user_id):
            return
        try:
            self._push(user_id, {"type": "bp_sdk_cancel", "sessionId": session_id, "turnId": turn_id})
        except CursorRunError:
            return

    def submit(self, user_id: str, session_id: str, event: dict[str, Any]) -> bool:
        box = self._queue(user_id, session_id)
        if box is not None:
            box.put(event)
            return True
        return self._redis_push(user_id, session_id, event)

    def _register(self, user_id: str, session_id: str) -> queue.Queue[dict[str, Any]]:
        box: queue.Queue[dict[str, Any]] = queue.Queue()
        with self._lock:
            self._queues[(user_id, session_id)] = box
        return box

    def _unregister(self, user_id: str, session_id: str) -> None:
        with self._lock:
            self._queues.pop((user_id, session_id), None)

    def _queue(self, user_id: str, session_id: str) -> queue.Queue[dict[str, Any]] | None:
        with self._lock:
            return self._queues.get((user_id, session_id))

    def _push(self, user_id: str, payload: dict[str, Any]) -> None:
        from app.services.notifications.hub import hub

        # Только прямой websocket. Повтор через Redis доставил бы команду второй раз
        # и открыл бы двух агентов.
        if not hub.schedule_push(user_id, payload, client=_CLIENT):
            raise CursorRunError(OFFLINE)
        logger.info("bp sdk %s user=%s session=%s", payload.get("type"), user_id, payload.get("sessionId"))

    def _wait(
        self,
        user_id: str,
        session_id: str,
        box: queue.Queue[dict[str, Any]],
        match: Callable[[dict[str, Any]], bool],
        *,
        timeout: float,
        should_stop: Callable[[], bool] | None,
        on_event: Callable[[dict[str, Any]], None] | None,
        accept: Callable[[str], bool] | None,
        turn_id: str,
        timeout_message: str,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            if should_stop is not None and should_stop():
                self.cancel(user_id, session_id, turn_id)
                raise RunCancelled("Остановлено пользователем")
            event = self._take(user_id, session_id, box, deadline)
            if event is None:
                if time.monotonic() >= deadline:
                    raise CursorRunError(timeout_message)
                continue
            kind = str(event.get("type") or "")
            if kind == "ready":
                continue
            if kind == "done" and not match(event):
                continue
            if kind == "segment_end" and accept is not None:
                text = str(event.get("text") or "")
                try:
                    ready = bool(text) and accept(text)
                except Exception:  # noqa: BLE001
                    ready = False
                if ready:
                    if on_event is not None:
                        _safe_event(on_event, {"type": "accepted", "id": event.get("id")})
                    self.cancel(user_id, session_id, str(event.get("id") or turn_id))
                    return {"type": "done", "id": event.get("id") or turn_id, "status": "ok", "answer": text}
                continue
            if match(event):
                return event
            if on_event is not None and kind not in {"segment_end", "session"}:
                _safe_event(on_event, event)

    def _take(
        self,
        user_id: str,
        session_id: str,
        box: queue.Queue[dict[str, Any]],
        deadline: float,
    ) -> dict[str, Any] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            return box.get(timeout=min(0.4, remaining))
        except queue.Empty:
            return self._redis_pop(user_id, session_id)

    def _redis_push(self, user_id: str, session_id: str, event: dict[str, Any]) -> bool:
        client = _redis()
        if client is None:
            return False
        key = _redis_key(user_id, session_id)
        try:
            client.rpush(key, json.dumps(event, ensure_ascii=False, default=str))
            client.expire(key, 3600)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("bp sdk redis push failed: %s", exc)
            return False

    def _redis_pop(self, user_id: str, session_id: str) -> dict[str, Any] | None:
        client = _redis()
        if client is None:
            return None
        try:
            raw = client.lpop(_redis_key(user_id, session_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("bp sdk redis pop failed: %s", exc)
            return None
        if not raw:
            return None
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return event if isinstance(event, dict) else None


def zip_workspace(root: Path) -> Path:
    """Архив рабочей папки: docs/, vision/ и всё, что агент читает относительно cwd."""
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    handle.close()
    path = Path(handle.name)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if root.is_dir():
            for item in root.rglob("*"):
                if not item.is_file() or item.is_symlink():
                    continue
                archive.write(item, item.relative_to(root).as_posix())
    return path


def _relative_images(cwd: Path, images: list[str]) -> list[str]:
    root = cwd.resolve()
    relative: list[str] = []
    for raw in images:
        try:
            rel = Path(raw).resolve().relative_to(root)
        except (OSError, ValueError):
            logger.warning("bp sdk image is outside the workspace: %s", raw)
            continue
        text = rel.as_posix()
        if not text or text.startswith("../"):
            continue
        relative.append(text)
    return relative


def _answer(done: dict[str, Any], accept: Callable[[str], bool] | None) -> str:
    answer = str(done.get("answer") or "")
    status = str(done.get("status") or "")
    if status in {"ok", "cancelled"}:
        return answer
    if accept is not None and answer and accept(answer):
        return answer
    detail = str(done.get("error") or "").strip() or answer[:300]
    raise CursorRunError(
        f"Cursor завершил ход со статусом «{status}»: {detail}" if detail else f"Cursor завершил ход со статусом «{status}»"
    )


def _safe_event(on_event: Callable[[dict[str, Any]], None], event: dict[str, Any]) -> None:
    try:
        on_event(event)
    except Exception:  # noqa: BLE001
        logger.debug("bp sdk event handler failed", exc_info=True)


def _redis():
    try:
        from app.services.sessions import _redis as redis_client

        return redis_client()
    except Exception:  # noqa: BLE001
        return None


def _redis_key(user_id: str, session_id: str) -> str:
    return f"bp:sdk-event:{user_id}:{session_id}"


desktop_sdk = DesktopSdk()
