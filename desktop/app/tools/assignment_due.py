"""Отбор поручений по сроку строки после ответа сервера.

Сервер мог ещё не знать аргумент due. Агент всё равно передаёт due=сегодня,
и наружу уходит уже узкий список — второй поиск в 1С не нужен.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

_MOSCOW = ZoneInfo("Europe/Moscow")


def assignment_due_day(raw: str) -> str:
    text = (raw or "").strip()
    folded = text.casefold().replace("ё", "е")
    today = datetime.now(_MOSCOW).date()
    if folded in {"сегодня", "today"}:
        return today.isoformat()
    if folded in {"завтра", "tomorrow"}:
        return (today + timedelta(days=1)).isoformat()
    if "T" in text:
        text = text.split("T", 1)[0]
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    raise ValueError("due: YYYY-MM-DD, сегодня или завтра")


def _due_prefix(value: Any) -> str:
    text = str(value or "").strip()
    if text.startswith("0001"):
        return ""
    return text[:10] if len(text) >= 10 and text[4] == "-" else ""


def narrow_assignments_due(payload: dict[str, Any], due_raw: str) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("error"):
        return payload
    items = payload.get("assignments")
    if not isinstance(items, list):
        return payload
    day = assignment_due_day(due_raw)
    kept: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        lines = [line for line in (item.get("lines") or []) if isinstance(line, dict)]
        matched = [line for line in lines if _due_prefix(line.get("due")) == day]
        if lines:
            if not matched:
                continue
            chosen = matched
        elif _due_prefix(item.get("due")) == day:
            chosen = []
        else:
            continue
        copy = dict(item)
        copy["lines"] = [
            {**line, "report": str(line.get("report") or "").strip()} for line in chosen
        ]
        copy["due"] = day
        kept.append(copy)
    out = dict(payload)
    out["assignments"] = kept
    out["count"] = len(kept)
    out["due"] = day
    out["summary"] = f"Поручения со сроком {day}: {len(kept)}"
    if not kept:
        out["hint"] = f"Поручений со сроком {day} нет. Другой запрос в 1С не нужен."
    return out
