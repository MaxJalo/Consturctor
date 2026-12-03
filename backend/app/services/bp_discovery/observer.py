"""Журнал действий сотрудника на сервере.

Перехват мыши и клавиатуры идёт в настольном приложении (pybridge/screen_observer.py):
бэкенд стоит не на том компьютере, где работает сотрудник. Клиент присылает уже
готовые события, а здесь они приводятся к часам сервера и отдаются диспетчеру.
Набранный текст не хранится: только поле и число символов.
"""

from __future__ import annotations

from collections import deque
from typing import Any

_ACTIONS = {"click", "double_click", "right_click", "type", "key", "switch_window", "window_title", "active_window"}
_TEXT = {
    "time": 16,
    "app": 120,
    "window": 200,
    "element": 120,
    "near": 120,
    "control": 40,
    "automation_id": 80,
    "key": 40,
    "confidence": 16,
}
_MAX_EVENTS = 40
_MAX_AGE_MS = 120_000
_MAX_SKEW_MS = 86_400_000


def _clean_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    action = str(raw.get("action") or "")
    if action not in _ACTIONS:
        return None
    try:
        ts = int(raw.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    event: dict[str, Any] = {"ts": ts, "action": action}
    try:
        event_id = int(raw.get("id") or 0)
    except (TypeError, ValueError):
        event_id = 0
    if event_id > 0:
        event["id"] = event_id
    for key, limit in _TEXT.items():
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            event[key] = value.strip()[:limit]
    for key in ("x", "y", "chars"):
        if key not in raw:
            continue
        try:
            event[key] = int(raw[key])
        except (TypeError, ValueError):
            continue
    return event


class ActionLog:
    """События с компьютера сотрудника: те же поля, что читает диспетчер вопросов."""

    def __init__(self) -> None:
        self.available = False
        self.uia_available = False
        self.last_action_ms = 0
        self.last_key_ms = 0
        self.recent: deque[dict[str, Any]] = deque(maxlen=300)
        self._seq = 0
        self._reported = ""

    def stop(self) -> None:
        return None

    def events_since(self, since_ms: int) -> list[dict[str, Any]]:
        return [event for event in list(self.recent) if int(event.get("ts") or 0) >= since_ms]

    def mode(self) -> str:
        if self.uia_available:
            return "ui"
        if self.available:
            return "window"
        return "off"

    def apply(
        self,
        *,
        sent_at: int,
        events: list[Any],
        last_action_ms: int,
        last_key_ms: int,
        available: bool,
        uia: bool,
        now: int,
    ) -> list[dict[str, Any]]:
        """Переносит клиентские метки на часы сервера и возвращает принятые события."""
        if available:
            self.available = True
        if uia:
            self.uia_available = True
        sent = int(sent_at or 0)
        skew = now - sent if sent else 0
        skew = max(-_MAX_SKEW_MS, min(_MAX_SKEW_MS, skew))
        if last_action_ms and sent:
            age = max(0, sent - int(last_action_ms))
            self.last_action_ms = now - min(age, _MAX_SKEW_MS)
        if last_key_ms and sent:
            age = max(0, sent - int(last_key_ms))
            self.last_key_ms = now - min(age, _MAX_SKEW_MS)
        accepted: list[dict[str, Any]] = []
        for raw in list(events or [])[:_MAX_EVENTS]:
            event = _clean_event(raw)
            if event is None:
                continue
            mapped = int(event["ts"]) + skew
            if mapped > now + 2_000:
                mapped = now
            if now - mapped > _MAX_AGE_MS:
                continue
            event["ts"] = mapped
            if not event.get("id"):
                self._seq += 1
                event["id"] = self._seq
            accepted.append(event)
            self.recent.append(event)
        return accepted

    def changed_mode(self) -> str:
        mode = self.mode()
        if mode == self._reported:
            return ""
        self._reported = mode
        return mode


def describe_event(event: dict[str, Any]) -> str:
    """Одна строка о действии — для Gemini и для отчёта."""
    action = event.get("action")
    app = event.get("app") or ""
    window = event.get("window") or ""
    element = event.get("element") or event.get("near") or ""
    control = event.get("control") or ""
    target = f"«{element}»" + (f" ({control})" if control else "") if element else "элемент не распознан"
    place = f"{app} «{window}»" if window else app
    if action in {"click", "double_click", "right_click"}:
        verb = {"click": "щелчок", "double_click": "двойной щелчок", "right_click": "правый щелчок"}[action]
        text = f"{verb} {target}"
        if not element:
            text += f" в точке {event.get('x')},{event.get('y')}"
    elif action == "type":
        text = f"ввод текста, {event.get('chars', 0)} симв., поле {target}"
    elif action == "key":
        text = f"клавиша {event.get('key')}" + (f", фокус {target}" if element else "")
    elif action == "switch_window":
        text = "переход в окно"
    elif action == "window_title":
        text = "окно сменило заголовок"
    elif action == "active_window":
        text = "активное окно к началу фрагмента"
    else:
        text = str(action)
    low = " [низкая достоверность]" if event.get("confidence") == "window" else ""
    return f"{event.get('time', '')} {place} — {text}{low}"
