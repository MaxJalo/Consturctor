"""Клиент сводки СЭД для сценария. Ходит в живой API Конструктора."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class SedTodayError(Exception):
    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def open_sed_today(base_url: str, token: str) -> dict:
    request = urllib.request.Request(f"{base_url.rstrip('/')}/api/v1/sed/today", method="GET")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise SedTodayError("СЭД не ответила", error.code) from error
    if not isinstance(payload, dict):
        raise SedTodayError("СЭД вернула не объект", 502)
    return payload


def today_tile_numbers(today: dict) -> tuple[int, int]:
    """Числа плиток «СЭД мне» и «СЭД на контроле» на экране «Сегодня»."""
    summary = today.get("summary") if isinstance(today, dict) else None
    if not isinstance(summary, dict):
        return 0, 0
    return int(summary.get("total_to_me") or 0), int(summary.get("on_control") or 0)


def document_to_open(today: dict, task_id: str) -> str:
    for task in today.get("tasks") or []:
        if str(task.get("id") or "") == task_id:
            document_id = str(task.get("document_id") or "")
            if document_id:
                return document_id
    raise SedTodayError("Задача не найдена", 404)


def search_sed_documents(base_url: str, token: str, query: str) -> list[dict]:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/v1/sed/documents?q={urllib.parse.quote(query)}",
        method="GET",
    )
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise SedTodayError("Поиск СЭД не ответил", error.code) from error
    items = payload.get("items") if isinstance(payload, dict) else None
    return items if isinstance(items, list) else []
