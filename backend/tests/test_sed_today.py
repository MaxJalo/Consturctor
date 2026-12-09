import httpx

from app.clients.sed import SedClient
from app.config import settings
from app.services.sed_today import build_today, deadline_tone, search_documents


def _client(handler, monkeypatch) -> SedClient:
    monkeypatch.setattr(settings, "sed_forward_token", "")
    return SedClient("http://sed.test", timeout=1, transport=httpx.MockTransport(handler))


def test_deadline_tones() -> None:
    assert deadline_tone(None) == "normal"
    assert deadline_tone("2000-01-01T00:00:00+00:00") == "overdue"


def test_today_uses_the_caller_token(monkeypatch) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["authorization"])
        if request.url.path.endswith("/tasks/summary"):
            return httpx.Response(200, json={"total_to_me": 1, "overdue_count": 0, "on_control": 0, "from_me": 0, "pending_confirm": 0, "new_count": 1})
        if "on_control" in str(request.url):
            return httpx.Response(200, json={"items": []})
        if request.url.path.endswith("/tasks"):
            return httpx.Response(
                200,
                json={"items": [{"id": "t1", "document_id": "d1", "title": "Договор", "plan_due_at": "2099-01-01T00:00:00+00:00", "kind": "execution", "state": "назначена"}]},
            )
        return httpx.Response(200, json={"items": []})

    body = build_today(_client(handler, monkeypatch), "user-a")
    assert body["ok"] is True
    assert body["tasks"][0]["document_id"] == "d1"
    assert body["tasks"][0]["tone"] == "normal"
    assert seen
    assert set(seen) == {"Bearer user-a"}


def test_today_when_sed_is_down(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    body = build_today(_client(handler, monkeypatch), "user-a")
    assert body["ok"] is False
    assert body["tasks"] == []
    assert body["summary"]["total_to_me"] == 0


def test_today_empty(monkeypatch) -> None:
    def clean(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/summary"):
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"items": []})

    body = build_today(_client(clean, monkeypatch), "user-a")
    assert body["ok"] is True
    assert body["tasks"] == []
    assert body["notifications"] == []


def test_search_keeps_only_the_callers_documents(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer user-a"
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"user": {"user_id": "petr"}})
        if "on_control" in str(request.url):
            return httpx.Response(200, json={"items": [{"id": "t-control", "document_id": "doc-control"}]})
        if request.url.path.endswith("/tasks"):
            return httpx.Response(200, json={"items": [{"id": "t-me", "document_id": "doc-me"}]})
        return httpx.Response(
            200,
            json={
                "items": [
                    {"id": "doc-me", "title": "Мой договор", "author_user_id": "anna", "addressee_user_id": "petr"},
                    {"id": "doc-control", "title": "На контроле", "author_user_id": "anna", "addressee_user_id": "maria"},
                    {"id": "doc-other", "title": "Чужая записка", "author_user_id": "anna", "addressee_user_id": "maria"},
                ]
            },
        )

    body = search_documents(_client(handler, monkeypatch), "user-a", "договор")
    assert [item["id"] for item in body["items"]] == ["doc-me", "doc-control"]


def test_search_empty_query_does_not_call_sed(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("СЭД не должна вызываться")

    body = search_documents(_client(handler, monkeypatch), "user-a", " ")
    assert body["items"] == []
