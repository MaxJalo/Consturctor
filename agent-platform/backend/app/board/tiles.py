"""Плитки листа агентов: план-факт или значение и светофор по порогам, которые задаёт агент.

План-факт: процент выполнения = факт / план × 100. bad_when говорит, что плохо: less — факт меньше
плана (выручка, выполнение), more — больше (затраты, просрочки). Пороги green и yellow — проценты плана:
при less зелёный — от green и выше, жёлтый — от yellow, ниже — красный; при more наоборот.
Значение: строка или число. У числа те же пороги, но в его единицах; у строки цвет задаётся tone.
"""

from __future__ import annotations

import math
from typing import Any

TITLE_CHARS = 32
DESCRIPTION_CHARS = 64
VALUE_CHARS = 24
UNIT_CHARS = 12
KINDS = ("plan_fact", "value")
BAD_WHEN = ("less", "more")
TONES = ("green", "yellow", "red")


class TileError(ValueError):
    """Плитку не сохранить: текст объясняет агенту, что поправить."""


def _text(raw: Any, field: str, limit: int, *, required: bool = False) -> str:
    value = " ".join(str(raw if raw is not None else "").split())
    if required and not value:
        raise TileError(f"Нужен {field}")
    if len(value) > limit:
        raise TileError(f"{field} длиннее {limit} символов — сократите, иначе не поместится в плитку")
    return value


def _number(raw: Any, field: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise TileError(f"{field} — число")
    return float(raw)


def _bad_when(raw: Any) -> str:
    value = str(raw or "").strip()
    if value not in BAD_WHEN:
        raise TileError("bad_when: less — плохо, когда меньше (факт ниже плана), more — когда больше")
    return value


def _thresholds(raw: Any, bad_when: str) -> dict[str, float]:
    if not isinstance(raw, dict):
        raise TileError("Нужны пороги светофора thresholds: {\"green\": …, \"yellow\": …}")
    green = _number(raw.get("green"), "thresholds.green")
    yellow = _number(raw.get("yellow"), "thresholds.yellow")
    if bad_when == "less" and green < yellow:
        raise TileError("Когда плохо меньше, зелёный порог не ниже жёлтого: green ≥ yellow")
    if bad_when == "more" and green > yellow:
        raise TileError("Когда плохо больше, зелёный порог не выше жёлтого: green ≤ yellow")
    return {"green": green, "yellow": yellow}


def clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Содержимое плитки от агента → то, что храним."""
    kind = str(raw.get("kind") or "").strip()
    if kind not in KINDS:
        raise TileError("kind: plan_fact — план и факт, value — одно значение")
    content: dict[str, Any] = {
        "kind": kind,
        "title": _text(raw.get("title"), "Заголовок", TITLE_CHARS, required=True),
        "description": _text(raw.get("description"), "Описание", DESCRIPTION_CHARS),
        "unit": _text(raw.get("unit"), "Единица", UNIT_CHARS),
    }
    if kind == "plan_fact":
        bad_when = _bad_when(raw.get("bad_when"))
        content.update(
            plan=_number(raw.get("plan"), "plan"),
            fact=_number(raw.get("fact"), "fact"),
            bad_when=bad_when,
            thresholds=_thresholds(raw.get("thresholds"), bad_when),
        )
        return content
    value = raw.get("value")
    if value is None or value == "":
        raise TileError("Нужно значение value: строка или число")
    content["value"] = (
        _text(value, "Значение value", VALUE_CHARS, required=True) if isinstance(value, str) else _number(value, "value")
    )
    if raw.get("thresholds") is not None or raw.get("bad_when"):
        if isinstance(content["value"], str):
            raise TileError("Пороги светофора — только у числового значения, у строки цвет задаёт tone")
        bad_when = _bad_when(raw.get("bad_when"))
        content.update(bad_when=bad_when, thresholds=_thresholds(raw.get("thresholds"), bad_when))
    elif raw.get("tone"):
        tone = str(raw["tone"]).strip()
        if tone not in TONES:
            raise TileError("tone: green, yellow или red")
        content["tone"] = tone
    return content


def percent(content: dict[str, Any]) -> float | None:
    """Выполнение плана в %; у плана 0 процента нет."""
    if content.get("kind") != "plan_fact" or not content.get("plan"):
        return None
    return round(content["fact"] / content["plan"] * 100, 1)


def _light(measure: float, bad_when: str, thresholds: dict[str, float]) -> str:
    green, yellow = thresholds["green"], thresholds["yellow"]
    if bad_when == "less":
        return "green" if measure >= green else "yellow" if measure >= yellow else "red"
    return "green" if measure <= green else "yellow" if measure <= yellow else "red"


def tone(content: dict[str, Any]) -> str:
    """Цвет плитки: green, yellow, red; пусто — без светофора."""
    if not content.get("thresholds"):
        return content.get("tone", "")
    if content["kind"] == "value":
        return _light(content["value"], content["bad_when"], content["thresholds"])
    done = percent(content)
    if done is None:
        fact = content["fact"]
        done = 100.0 if fact == 0 else math.copysign(math.inf, fact)
    return _light(done, content["bad_when"], content["thresholds"])
