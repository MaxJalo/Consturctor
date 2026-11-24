"""Общие экземпляры конвейера и наблюдения и события для клиента.

Конвейер и наблюдение сообщают о ходе работы событиями. Клиент получает их
опросом: страницы — версию данных и текущее действие агента, окно наблюдения —
вопросы интервьюера и состояние очереди по своему сеансу.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

from .discovery import Discovery
from .pipeline import Pipeline
from .store import Store

EVENTS_KEPT = 400
# Окну наблюдения нужны только эти события; журнал агента (trace) не копим.
SESSION_EVENTS = {"question", "question_closed", "pool", "stage", "finishing", "finalize", "gaps", "observer"}


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._events: dict[str, deque[tuple[int, dict[str, Any]]]] = {}
        self._version: dict[str, int] = {}
        self._activity: dict[str, dict[str, str]] = {}

    def push(self, user_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._seq += 1
            self._events.setdefault(user_id, deque(maxlen=EVENTS_KEPT)).append((self._seq, payload))

    def bump(self, user_id: str) -> None:
        with self._lock:
            self._seq += 1
            self._version[user_id] = self._seq

    def set_activity(self, user_id: str, process_id: str, text: str) -> None:
        with self._lock:
            self._activity.setdefault(user_id, {})[process_id or ""] = text

    def version(self, user_id: str) -> int:
        with self._lock:
            return self._version.get(user_id, 0)

    def activity(self, user_id: str) -> dict[str, str]:
        with self._lock:
            return dict(self._activity.get(user_id) or {})

    def since(self, user_id: str, seq: int, session_id: str = "") -> tuple[int, list[dict[str, Any]]]:
        with self._lock:
            rows = list(self._events.get(user_id) or [])
            last = self._seq
        out = [
            {"seq": number, **payload}
            for number, payload in rows
            if number > seq and (not session_id or payload.get("sessionId") == session_id)
        ]
        return last, out


bus = EventBus()
store = Store()
_discovery: Discovery | None = None


def _emit(payload: dict[str, Any]) -> None:
    kind = str(payload.get("event") or "")
    user_id = str(payload.get("projectId") or (payload.get("project") or {}).get("id") or "")
    if not user_id and payload.get("sessionId") and _discovery is not None:
        user_id = _discovery.session_owner(str(payload["sessionId"]))
    if not user_id:
        return
    if kind == "project":
        bus.bump(user_id)
    elif kind == "activity":
        bus.set_activity(user_id, str(payload.get("processId") or ""), str(payload.get("text") or ""))
    elif kind == "log":
        bus.bump(user_id)
    elif kind in SESSION_EVENTS:
        bus.push(user_id, payload)


pipeline = Pipeline(store, _emit)
discovery = Discovery(pipeline)
_discovery = discovery
