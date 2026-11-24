"""Паспорт ИИ-агента в формате Constructor и иконка агента в стиле иконок TurboTester."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any, Literal

from pydantic import BaseModel, Field

# Порядок и подписи — как в паспорте Constructor (backend/app/services/agent_passport).
PASSPORT_LABELS = {
    "name": "ИИ-агент",
    "goal": "Цель",
    "trigger": "Триггер",
    "receives": "Получает",
    "checks": "Проверяет",
    "decisions": "Принимает решения",
    "can_autonomous": "Может самостоятельно",
    "needs_human_approval": "Требует подтверждения человека",
    "forbidden": "Не может",
    "result": "Результат",
}
FIELD_CHARS = 1_200


class AgentPassport(BaseModel):
    name: str = ""
    goal: str = ""
    trigger: str = ""
    receives: str = ""
    checks: str = ""
    decisions: str = ""
    can_autonomous: str = ""
    needs_human_approval: str = ""
    forbidden: str = ""
    result: str = ""

    @classmethod
    def from_payload(cls, payload: Any) -> AgentPassport:
        data = payload if isinstance(payload, dict) else {}
        values = {}
        for key in PASSPORT_LABELS:
            value = data.get(key)
            if isinstance(value, list):
                value = "; ".join(str(item).strip() for item in value if str(item).strip())
            values[key] = " ".join(str(value or "").split())[:FIELD_CHARS]
        return cls(**values)

    def missing(self) -> list[str]:
        return [key for key in PASSPORT_LABELS if not getattr(self, key).strip()]


ScheduleKind = Literal["time", "interval", "manual"]
IntervalUnit = Literal["minutes", "hours", "days"]

MIN_INTERVAL_MINUTES = 5
MAX_TIMES = 6
REASON_CHARS = 400
_CLOCK = re.compile(r"^\s*([01]?\d|2[0-3])[:.]([0-5]\d)\s*$")
_WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_UNIT_WORDS = {
    "minutes": ("минуту", "минуты", "минут"),
    "hours": ("час", "часа", "часов"),
    "days": ("день", "дня", "дней"),
}


def _clock(value: Any) -> str:
    match = _CLOCK.match(str(value or ""))
    return f"{int(match.group(1)):02d}:{match.group(2)}" if match else ""


def _plural(count: int, forms: tuple[str, str, str]) -> str:
    mod10, mod100 = count % 10, count % 100
    if mod10 == 1 and mod100 != 11:
        return forms[0]
    if 2 <= mod10 <= 4 and not 12 <= mod100 <= 14:
        return forms[1]
    return forms[2]


def _days_label(days: list[int]) -> str:
    if not days or len(days) == 7:
        return "Каждый день"
    if days == [0, 1, 2, 3, 4]:
        return "По будням"
    if days == [5, 6]:
        return "По выходным"
    return ", ".join(_WEEKDAYS[day] for day in days).capitalize()


class AgentSchedule(BaseModel):
    """Когда запускать агента. Время московское; weekdays: 0 — понедельник, пусто — каждый день.

    time — в заданное время суток, interval — через равные промежутки (в окне window_start–window_end),
    manual — только по запросу человека. confirmed — пользователь подтвердил, что агент понял верно.
    """

    kind: ScheduleKind = "manual"
    times: list[str] = Field(default_factory=list)
    every: int = 0
    unit: IntervalUnit = "hours"
    weekdays: list[int] = Field(default_factory=list)
    window_start: str = ""
    window_end: str = ""
    reason: str = ""
    confirmed: bool = False

    @classmethod
    def from_payload(cls, payload: Any, *, confirmed: bool = False) -> AgentSchedule:
        data = payload if isinstance(payload, dict) else {}
        kind = str(data.get("kind") or "").strip().casefold()
        unit = str(data.get("unit") or "").strip().casefold()
        unit = unit if unit in _UNIT_WORDS else "hours"
        raw_times = data.get("times")
        times = sorted({_clock(item) for item in (raw_times if isinstance(raw_times, list) else [])} - {""})
        days: set[int] = set()
        raw_days = data.get("weekdays")
        for item in raw_days if isinstance(raw_days, list) else []:
            try:
                day = int(item)
            except (TypeError, ValueError):
                continue
            if 0 <= day <= 6:
                days.add(day)
        try:
            every = max(0, int(float(data.get("every") or 0)))
        except (TypeError, ValueError):
            every = 0
        if unit == "minutes" and 0 < every < MIN_INTERVAL_MINUTES:
            every = MIN_INTERVAL_MINUTES
        start, end = _clock(data.get("window_start")), _clock(data.get("window_end"))
        if not (start and end and start <= end) or unit == "days":
            start = end = ""
        schedule = cls(
            kind="manual",
            weekdays=sorted(days) if len(days) < 7 else [],
            reason=" ".join(str(data.get("reason") or "").split())[:REASON_CHARS],
            confirmed=confirmed,
        )
        if kind == "time" and times:
            schedule.kind, schedule.times = "time", times[:MAX_TIMES]
        elif kind == "interval" and every > 0:
            schedule.kind, schedule.every, schedule.unit = "interval", every, unit  # type: ignore[assignment]
            schedule.window_start, schedule.window_end = start, end
        else:
            schedule.weekdays = []
        return schedule

    def summary(self) -> str:
        if self.kind == "time":
            return f"{_days_label(self.weekdays)} в {', '.join(self.times)}"
        if self.kind == "interval":
            forms = _UNIT_WORDS[self.unit]
            head = (
                f"Каждый {forms[0]}" if self.every == 1 and self.unit != "minutes"
                else "Каждую минуту" if self.every == 1
                else f"Каждые {self.every} {_plural(self.every, forms)}"
            )
            parts = [head]
            if self.window_start:
                parts.append(f"с {self.window_start} до {self.window_end}")
            if self.weekdays:
                parts.append(_days_label(self.weekdays).lower())
            return ", ".join(parts)
        return "Вручную — когда запустит пользователь"

    def triggers(self) -> list[dict[str, Any]]:
        """Триггеры для schedule_draft Constructor (ScheduleTriggerSpec)."""
        base = {"kind": "interval", "message": "", "condition": "", "at": "", "once": False, "weekdays": self.weekdays}
        if self.kind == "time":
            # Сутки с окном «09:00–09:00»: ровно один запуск в это время и только в выбранные дни.
            return [
                {**base, "interval_value": 1, "interval_unit": "days", "window_start": clock, "window_end": clock}
                for clock in self.times
            ]
        if self.kind == "interval":
            return [
                {
                    **base,
                    "interval_value": self.every,
                    "interval_unit": self.unit,
                    "window_start": self.window_start,
                    "window_end": self.window_end,
                }
            ]
        return []


def parse_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


# -- иконка -----------------------------------------------------------------
# Те же атрибуты корня, что у компонента Svg в desktop-electron/src/renderer/src/components/Icons.tsx:
# контур 24×24, цвет берётся из темы через currentColor.
ICON_ROOT = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
)
ICON_TAGS = {
    "path": ("d",),
    "circle": ("cx", "cy", "r"),
    "ellipse": ("cx", "cy", "rx", "ry"),
    "rect": ("x", "y", "width", "height", "rx", "ry"),
    "line": ("x1", "y1", "x2", "y2"),
    "polyline": ("points",),
    "polygon": ("points",),
}
ICON_SHAPES = 12
_VALUE = re.compile(r"^[0-9eE.,\s+\-MmLlHhVvCcSsQqTtAaZz]{1,1500}$")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def clean_icon(raw: Any) -> str:
    """Оставить из SVG только контурные фигуры с геометрией; иначе пустая строка."""
    text = str(raw or "")
    match = re.search(r"<svg\b.*?</svg>", text, re.DOTALL | re.IGNORECASE)
    if not match or "<!" in match.group(0):
        return ""
    try:
        root = ET.fromstring(match.group(0))
    except ET.ParseError:
        return ""
    shapes: list[str] = []
    for node in root.iter():
        allowed = ICON_TAGS.get(_local(node.tag))
        if allowed is None:
            continue
        attrs = {name: node.attrib[name].strip() for name in allowed if name in node.attrib}
        if not attrs or not all(_VALUE.match(value) for value in attrs.values()):
            continue
        rendered = " ".join(f'{name}="{value}"' for name, value in attrs.items())
        shapes.append(f"<{_local(node.tag)} {rendered}/>")
        if len(shapes) >= ICON_SHAPES:
            break
    return f"{ICON_ROOT}{''.join(shapes)}</svg>" if shapes else ""
