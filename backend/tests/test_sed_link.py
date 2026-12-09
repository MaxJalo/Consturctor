import httpx

from app.clients.sed import SedClient, SedError
from app.schemas.auth import UserDirectoryItem, UserOut
from app.services.sed_principal import apply_directory, apply_user


def test_profile_for_sed_keeps_orchestrator_fields() -> None:
    user = apply_user(UserOut(id="u1", fio="Иванов Иван", department="КБ", is_admin=True))
    assert user.id == "u1"
    assert user.fio == "Иванов Иван"
    assert user.user_id == "u1"
    assert user.full_name == "Иванов Иван"
    assert user.organization_code == "ORG-01"
    assert user.department_name == "КБ"
    assert user.is_admin is True
    assert user.roles == ["read"]


def test_docflow_admin_gets_sed_rights_without_orchestrator_panel() -> None:
    user = apply_user(
        UserOut(
            id="docflow-admin",
            fio="Администратор документооборота",
            position="Администратор документооборота",
            is_admin=False,
        )
    )
    assert user.is_admin is False
    assert user.admin_pages == []
    assert "admin" in user.roles
    assert "clerk" in user.roles


def test_directory_item_for_sed() -> None:
    item = apply_directory(UserDirectoryItem(id="u2", fio="Петров Пётр", department="АХО"))
    assert item.user_id == "u2"
    assert item.full_name == "Петров Пётр"
    assert item.organization_code == "ORG-01"
    assert item.roles == ["read"]


def test_sed_client_sends_bearer_and_returns_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer abc"
        assert request.url.path == "/v1/tasks"
        return httpx.Response(200, json={"items": [{"id": "t1"}]})

    client = SedClient("http://sed.test", timeout=1, transport=httpx.MockTransport(handler))
    data = client.request("GET", "/v1/tasks", "abc")
    assert data["items"][0]["id"] == "t1"


def test_sed_client_reports_russian_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "нет права"})

    client = SedClient("http://sed.test", timeout=1, transport=httpx.MockTransport(handler))
    try:
        client.request("GET", "/v1/documents/1", "abc")
    except SedError as exc:
        assert exc.status_code == 403
        assert exc.message == "нет права"
    else:
        raise AssertionError("ожидалась ошибка СЭД")


def test_sed_client_without_address() -> None:
    client = SedClient("", timeout=1)
    try:
        client.request("GET", "/healthz", "")
    except SedError as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("ожидалась ошибка настройки")
