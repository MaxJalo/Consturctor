"""Поддельная сводка СЭД: у каждого токена свои задачи."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

EMPLOYEE = "employee-token"
ADMIN = "admin-token"

TASKS = {
    EMPLOYEE: [
        {
            "id": "task-petr",
            "document_id": "doc-petr",
            "title": "Согласовать договор поставки",
            "tone": "overdue",
            "tab": "to_me",
        }
    ],
    ADMIN: [
        {
            "id": "task-anna",
            "document_id": "doc-anna",
            "title": "Контроль заявки",
            "tone": "normal",
            "tab": "on_control",
        }
    ],
}

# Плитки «Сегодня» берут числа из сводки, а не из длины списка задач.
SUMMARIES = {
    EMPLOYEE: {"total_to_me": 3, "overdue_count": 2, "on_control": 1},
    ADMIN: {"total_to_me": 1, "overdue_count": 0, "on_control": 3},
}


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

    def _token(self) -> str:
        header = self.headers.get("Authorization") or ""
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def do_GET(self):
        token = self._token()
        if not token:
            self._send(401, {"detail": "Not authenticated"})
            return
        if self.path.startswith("/api/v1/sed/today"):
            tasks = TASKS.get(token, [])
            self._send(
                200,
                {
                    "ok": True,
                    "detail": "",
                    "summary": SUMMARIES.get(token, {"total_to_me": 0, "overdue_count": 0, "on_control": 0}),
                    "tasks": tasks,
                    "notifications": [],
                },
            )
            return
        if self.path.startswith("/api/v1/sed/documents"):
            self._send(200, {"ok": True, "items": [{"id": "doc-petr", "title": "Договор поставки", "reg_number": "Д-1"}]})
            return
        self._send(404, {"detail": "Not Found"})


class SedFake:
    def __init__(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> "SedFake":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
