"""Достаёт JSON-объект из ответа модели (блок ```json или первый сбалансированный объект)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


_REFUSAL = re.compile(
    r"не\s+удал|не\s+могу\s+распозн|не\s+вижу\s+изображ|unable to|can(?:not|'t)\s+read",
    re.IGNORECASE,
)


def parse_vision_pages(answer: str, ids: list[str], *, final: bool = True) -> dict[str, str]:
    """Текст страниц из ответа распознавания.

    Основной формат — блоки [[[page:id]]] ... [[[end:id]]]: кавычки и таблицы
    внутри страницы его не ломают. Дополнительно принимается JSON. Незакрытый
    блок и обычный текст одной страницы берутся только из законченного ответа,
    чтобы не оборвать страницу, которую агент ещё пишет.
    """
    text = answer or ""
    found: dict[str, str] = {}
    for page_id in ids:
        token = re.escape(page_id)
        closed = re.search(rf"\[\[\[page:{token}\]\]\](.*?)\[\[\[end:{token}\]\]\]", text, re.DOTALL)
        if closed:
            found[page_id] = closed.group(1).strip()
    missing = [page_id for page_id in ids if page_id not in found]
    if missing:
        for page_id, body in _vision_json_items(text).items():
            if page_id in missing:
                found[page_id] = body
    if not final:
        return found
    for page_id in ids:
        if page_id in found:
            continue
        token = re.escape(page_id)
        opened = re.search(rf"\[\[\[page:{token}\]\]\](.*)\Z", text, re.DOTALL)
        body = opened.group(1).strip() if opened else ""
        if body and "[[[page:" not in body:
            found[page_id] = body
    if len(ids) == 1 and ids[0] not in found:
        raw = _raw_vision_page(text)
        if raw is not None:
            found[ids[0]] = raw
    return found


def _vision_json_items(text: str) -> dict[str, str]:
    data = find_json(text, lambda obj: isinstance(obj.get("items"), list))
    if data is None:
        return {}
    found: dict[str, str] = {}
    for row in data["items"]:
        if not isinstance(row, dict) or not str(row.get("id") or "").strip():
            continue
        found[str(row["id"])] = _plain(row.get("text"))
    return found


def _raw_vision_page(answer: str) -> str | None:
    text = (answer or "").strip()
    fenced = re.fullmatch(r"```(?:markdown|md|text)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    if "[[[page:" in text or len(text) < 40:
        return None
    if len(text) < 400 and _REFUSAL.search(text):
        return None
    return text


def _plain(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(part for item in value if (part := _plain(item)))
    return str(value).strip()


def find_json(text: str, accept: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
    candidates: list[str] = [match.group(1) for match in _FENCE.finditer(text or "")]
    candidates.append(text or "")
    found: dict[str, Any] | None = None
    for blob in candidates:
        for obj in _objects(blob):
            if accept(obj):
                found = obj  # the last acceptable object is the final answer
        if found is not None:
            return found
    return None


def _objects(text: str):
    start = text.find("{")
    while start >= 0:
        end = _balanced_end(text, start)
        if end < 0:
            return
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(data, dict):
            yield data
        start = text.find("{", end + 1)


def _balanced_end(text: str, start: int) -> int:
    depth = 0
    in_str = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_str:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_str = False
            continue
        if char == '"':
            in_str = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1
