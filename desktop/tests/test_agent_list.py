import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.agent_list import open_agent_list

AGENTS = [{"id": "a1", "title": "Сводка входящих"}, {"id": "a2", "title": "Поручения"}]


@pytest.fixture
def api():
    """Локальный API: путь → (код ответа, тело). Запоминает пришедшие запросы."""
    routes = {}
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            seen.append({"path": self.path, "authorization": self.headers.get("Authorization")})
            status, payload = routes.get(self.path, (404, {"detail": "Not Found"}))
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {
        "url": f"http://127.0.0.1:{server.server_address[1]}",
        "routes": routes,
        "seen": seen,
    }
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_list_response_is_returned_as_is(api):
    api["routes"]["/api/v1/workflows"] = (200, AGENTS)
    assert open_agent_list(api["url"], "token") == AGENTS


@pytest.mark.parametrize("key", ["items", "workflows", "agents"])
def test_wrapped_list_is_unwrapped(api, key):
    api["routes"]["/api/v1/workflows"] = (200, {key: AGENTS, "total": 2})
    assert open_agent_list(api["url"], "token") == AGENTS


def test_token_is_sent_as_bearer(api):
    api["routes"]["/api/v1/workflows"] = (200, [])
    open_agent_list(api["url"], "secret-token")
    assert api["seen"][-1]["authorization"] == "Bearer secret-token"


def test_empty_token_sends_no_authorization(api):
    api["routes"]["/api/v1/workflows"] = (200, [])
    open_agent_list(api["url"], "")
    assert api["seen"][-1]["authorization"] is None


def test_trailing_slash_in_backend_url(api):
    api["routes"]["/api/v1/workflows"] = (200, AGENTS)
    assert open_agent_list(api["url"] + "/", "token") == AGENTS
    assert api["seen"][-1]["path"] == "/api/v1/workflows"


def test_unknown_payload_is_refused(api):
    api["routes"]["/api/v1/workflows"] = (200, {"detail": "что-то другое"})
    with pytest.raises(ValueError, match="Список агентов не распознан"):
        open_agent_list(api["url"], "token")


def test_rejected_token_raises_http_error(api):
    api["routes"]["/api/v1/workflows"] = (401, {"detail": "Not authenticated"})
    with pytest.raises(urllib.error.HTTPError) as error:
        open_agent_list(api["url"], "expired")
    assert error.value.code == 401
