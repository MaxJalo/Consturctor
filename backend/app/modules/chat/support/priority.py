"""Автоматический приоритет заявки.

Сначала должность автора: директор — высокий, руководитель или начальник — средний,
остальные — низкий. Ошибка, которая ещё не закрыта, со временем поднимается:
в день поступления остаётся как есть, на 1–3-й день на ступень выше,
с 4-го дня — высокий. Пожелание по сроку не растёт.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.modules.chat.support.admins import fio_key

_MSK = ZoneInfo("Europe/Moscow")
_RANK = {"low": 0, "medium": 1, "high": 2}
_NAME = {0: "low", 1: "medium", 2: "high"}
_CLOSED = {"done", "closed", "confirmed", "rejected"}


def position_priority(position: str) -> str:
    text = fio_key(position)
    if "директор" in text:
        return "high"
    if "руководител" in text or "начальник" in text:
        return "medium"
    return "low"


def support_priority(
    *,
    position: str,
    category: str,
    status: str,
    queued_at: datetime | None,
    closed_at: datetime | None,
    now: datetime | None = None,
) -> str:
    base = position_priority(position)
    if (category or "") != "bug" or queued_at is None:
        return base
    moment = now or datetime.now(timezone.utc)
    end = closed_at if status in _CLOSED and closed_at is not None else moment
    days = _calendar_days(queued_at, end)
    if days <= 0:
        return base
    if days <= 3:
        return _NAME[min(2, _RANK[base] + 1)]
    return "high"


def _calendar_days(start: datetime, end: datetime) -> int:
    return (_local_date(end) - _local_date(start)).days


def _local_date(value: datetime):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_MSK).date()
