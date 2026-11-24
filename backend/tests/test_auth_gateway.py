import asyncio
import time
from types import SimpleNamespace

import pytest

from app.core.jwt import validate_token
from app.services import auth_service


def test_login_uses_postgres_users_without_erp(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", False)
    monkeypatch.setattr(
        auth_service.settings,
        "auth_erp_gateway_url",
        "http://192.168.1.157:7812",
    )

    def boom(*_args, **_kwargs):
        raise AssertionError("erp_pm must not be queried for login")

    monkeypatch.setattr(auth_service, "_login_via_erp_gateway", boom)
    monkeypatch.setattr(auth_service, "_local_erp_reachable_quick", boom)

    called: dict[str, str] = {}

    def local(fio: str, client: str = auth_service.DEFAULT_CLIENT, password: str = ""):
        called["fio"] = fio
        called["password"] = password
        called["client"] = client
        return auth_service.LoginResponse(
            access_token="local-jwt",
            user=auth_service.UserOut(id="U1", fio=fio, department="D", position="P"),
        )

    monkeypatch.setattr(auth_service, "_login_via_local_directory", local)

    result = asyncio.run(auth_service.login("Иванов Иван", "secret", "orchestrator"))
    assert called == {"fio": "Иванов Иван", "password": "secret", "client": "orchestrator"}
    assert result.access_token == "local-jwt"
    assert result.user.fio == "Иванов Иван"


def test_erp_auth_unavailable_message_mentions_gateway():
    msg = auth_service._erp_auth_unavailable_message()
    assert "192.168.1.157" in msg or "BACKEND_URL" in msg


def test_login_does_not_wait_on_the_shared_thread_pool(monkeypatch):
    """Инструменты занимают общий пул asyncio.to_thread на минуты. Вход идёт своим пулом."""
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", False)

    def local(fio: str, client: str = auth_service.DEFAULT_CLIENT, password: str = ""):
        return auth_service.LoginResponse(
            access_token="tok",
            user=auth_service.UserOut(id="ABC", fio=fio),
        )

    monkeypatch.setattr(auth_service, "_login_via_local_directory", local)

    submitted: list[object] = []
    real_submit = auth_service._AUTH_EXECUTOR.submit

    def spy_submit(fn, *args, **kwargs):
        submitted.append(fn)
        return real_submit(fn, *args, **kwargs)

    monkeypatch.setattr(auth_service._AUTH_EXECUTOR, "submit", spy_submit)

    async def shared_pool_is_blocked(*_args, **_kwargs):
        raise AssertionError("login must not use asyncio.to_thread")

    monkeypatch.setattr(asyncio, "to_thread", shared_pool_is_blocked)

    result = asyncio.run(auth_service.login("Ильченко Екатерина Александровна", "secret", "orchestrator"))
    assert result.access_token == "tok"
    assert submitted == [local]


def test_login_does_not_wait_on_erp(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", False)

    def boom(*_args, **_kwargs):
        raise AssertionError("erp_pm must not be queried for login")

    monkeypatch.setattr(auth_service, "_local_erp_reachable_quick", boom)
    monkeypatch.setattr(auth_service, "_login_via_erp_gateway", boom)

    def local(fio: str, client: str = auth_service.DEFAULT_CLIENT, password: str = ""):
        return auth_service.LoginResponse(
            access_token="tok",
            user=auth_service.UserOut(id="ABC", fio=fio),
        )

    monkeypatch.setattr(auth_service, "_login_via_local_directory", local)
    started = time.perf_counter()
    result = asyncio.run(auth_service.login("Ильченко Екатерина Александровна", "secret"))
    assert time.perf_counter() - started < 1.0
    assert result.access_token == "tok"


def test_login_issues_jwt_when_erp_down_even_if_password_is_wrong(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", False)
    monkeypatch.setattr(auth_service.settings, "auth_erp_gateway_url", "")

    async def erp_down() -> bool:
        return False

    monkeypatch.setattr(auth_service, "_local_erp_reachable_quick", erp_down)

    called: dict[str, str] = {}

    def local(fio: str, client: str = auth_service.DEFAULT_CLIENT, password: str = ""):
        called["fio"] = fio
        called["client"] = client
        called["password"] = password
        return auth_service.LoginResponse(
            access_token="local-jwt",
            user=auth_service.UserOut(id="U1", fio=fio),
        )

    monkeypatch.setattr(auth_service, "_login_via_local_directory", local)
    result = asyncio.run(auth_service.login("Иванов Иван", "wrong-password", "orchestrator"))
    assert result.access_token == "local-jwt"
    assert called["fio"] == "Иванов Иван"
    assert called["client"] == "orchestrator"
    assert called["password"] == "wrong-password"


def test_local_directory_rejects_wrong_stored_password(monkeypatch):
    from app.services.local_passwords import hash_password

    monkeypatch.setattr(auth_service, "replace_session", lambda *_args, **_kwargs: None)
    stored = hash_password("right-pass", iterations=1_000)
    monkeypatch.setattr(
        auth_service.app_users,
        "find_app_user_by_fio",
        lambda _fio: SimpleNamespace(
            id="USER-1",
            fio="Иванов Иван",
            department="Отдел",
            position="Инженер",
            password_hash=stored,
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "_to_user_out",
        lambda **kwargs: auth_service.UserOut(
            id=kwargs["user_id"],
            fio=kwargs["fio"],
            department=kwargs.get("department") or "",
            position=kwargs.get("position") or "",
        ),
    )
    with pytest.raises(auth_service.AuthError) as exc:
        auth_service._login_via_local_directory("Иванов Иван", "constructor", "wrong-password")
    assert exc.value.status_code == 401
    ok = auth_service._login_via_local_directory("Иванов Иван", "orchestrator", "right-pass")
    assert ok.user.id == "USER-1"
    assert validate_token(ok.access_token).client == "orchestrator"


def test_local_directory_login_issues_orchestrator_jwt(monkeypatch):
    monkeypatch.setattr(auth_service, "replace_session", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        auth_service.app_users,
        "find_app_user_by_fio",
        lambda _fio: SimpleNamespace(
            id="USER-1",
            fio="Ильченко Екатерина Александровна",
            department="Отдел",
            position="Должность",
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "_to_user_out",
        lambda **kwargs: auth_service.UserOut(
            id=kwargs["user_id"],
            fio=kwargs["fio"],
            department=kwargs.get("department") or "",
            position=kwargs.get("position") or "",
            name_mail=kwargs.get("name_mail") or "",
        ),
    )
    result = auth_service._login_via_local_directory(
        "Ильченко Екатерина Александровна",
        "orchestrator",
    )
    assert result.user.id == "USER-1"
    assert result.access_token
    assert validate_token(result.access_token).client == "orchestrator"


def test_local_directory_login_rejects_unknown_fio(monkeypatch):
    monkeypatch.setattr(auth_service.app_users, "find_app_user_by_fio", lambda _fio: None)
    with pytest.raises(auth_service.AuthError) as exc:
        auth_service._login_via_local_directory("Неизвестный Сотрудник")
    assert exc.value.status_code == 401


def test_list_fios_uses_local_directory_when_erp_down(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", False)
    monkeypatch.setattr(auth_service.settings, "auth_erp_gateway_url", "")
    auth_service._fio_list_cache.clear()

    async def erp_down() -> bool:
        return False

    monkeypatch.setattr(auth_service, "_local_erp_reachable_quick", erp_down)
    monkeypatch.setattr(
        auth_service.app_users,
        "search_app_users",
        lambda search=None, limit=200: [
            SimpleNamespace(id="U1", fio="Иванов Иван", department="Отдел", position="Инженер")
        ],
    )
    items = asyncio.run(auth_service.list_user_fios("Ива"))
    assert items == ["Иванов Иван"]
