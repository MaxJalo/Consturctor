"""Поддельная копия API Конструктора для сценария «открыть список агентов».

Отвечает так же, как настоящий backend на запрос десктопа:
GET /api/v1/workflows с заголовком Authorization: Bearer <токен> — список агентов.
Без токена — 401. Поднимается в том же процессе на свободном порту, сеть и база не нужны.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "orchestrator-scenario-token"
AGENTS = [
    {
        "id": "00000000-0000-4000-8000-0000000000a1",
        "title": "Сводка входящих писем отдела",
        "phase": "published",
        "updated_at": "2026-01-01T09:00:00+03:00",
    },
    {
        "id": "00000000-0000-4000-8000-0000000000a2",
        "title": "Проверка поручений к закрытию",
        "phase": "draft",
        "updated_at": "2026-01-02T09:00:00+03:00",
    },
]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, status: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"status": "ok"})
            return
        if self.path != "/api/v1/workflows":
            self._send(404, {"detail": "Not Found"})
            return
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self._send(401, {"detail": "Not authenticated"})
            return
        self._send(200, AGENTS)


class FakeApi:
    def __init__(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> "FakeApi":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
