"""Клиент списка агентов Оркестратора.

GET /api/v1/workflows у уже запущенного backend Конструктора.
Бэкенд в этот репозиторий не входит.
"""

from __future__ import annotations

import json
import urllib.request


def open_agent_list(base_url: str, token: str) -> list:
    url = base_url.rstrip("/") + "/api/v1/workflows"
    request = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "workflows", "agents"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise ValueError("Список агентов не распознан")
