"""Десктопный клиент: открыть список агентов через API бэкенда."""

import json
import urllib.error
import urllib.request


def open_agent_list(base_url):
    url = base_url.rstrip("/") + "/api/agents"
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            status = response.status
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"не удалось открыть список агентов: HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"не удалось открыть список агентов: {error.reason}") from error
    if status != 200:
        raise RuntimeError(f"не удалось открыть список агентов: HTTP {status}")
    if not isinstance(payload, dict) or not isinstance(payload.get("agents"), list):
        raise RuntimeError("ответ API не содержит список агентов")
    return payload["agents"]
