from types import SimpleNamespace

import pytest

from app.services import auth_service


def test_bypass_login_skips_erp_sql(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", True)
    monkeypatch.setattr(auth_service.settings, "erp_login", "Ильченко Екатерина Александровна")
    monkeypatch.setattr(auth_service.settings, "erp_password", "temp-pass")
    monkeypatch.setattr(auth_service.settings, "auth_bypass_user_id", "USER-1")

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
        auth_service.app_users,
        "upsert_app_user",
        lambda **kwargs: SimpleNamespace(
            id=kwargs["user_id"],
            fio=kwargs["fio"],
            department=kwargs["department"],
            position=kwargs["position"],
            avatar_path=None,
            updated_at=None,
            department_changed_at=None,
        ),
    )
    monkeypatch.setattr(
        auth_service.app_users,
        "to_user_out",
        lambda user: auth_service.UserOut(
            id=user.id,
            fio=user.fio,
            department=user.department,
            position=user.position,
        ),
    )

    result = auth_service._login_via_bypass(
        "Ильченко Екатерина Александровна",
        "temp-pass",
    )
    assert result.user.id == "USER-1"
    assert result.user.fio == "Ильченко Екатерина Александровна"
    assert result.access_token
    from app.core.jwt import validate_token

    auth = validate_token(result.access_token)
    assert auth.client == "constructor"

    orch = auth_service._login_via_bypass(
        "Ильченко Екатерина Александровна",
        "temp-pass",
        "orchestrator",
    )
    assert validate_token(orch.access_token).client == "orchestrator"


def test_avatar_version_ignores_windows_invalid_timestamp():
    from datetime import datetime

    from app.services import app_users

    user = SimpleNamespace(id="U1", updated_at=datetime(1, 1, 1))
    assert app_users._avatar_version(user) == ""
    user.avatar_path = "not-a-real-file.png"
    assert app_users.avatar_url_for(user) is None


def test_bypass_login_accepts_extra_account(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", True)
    monkeypatch.setattr(auth_service.settings, "erp_login", "Ильченко Екатерина Александровна")
    monkeypatch.setattr(auth_service.settings, "erp_password", "temp-pass")
    monkeypatch.setattr(auth_service.settings, "auth_bypass_user_id", "ILCH")
    monkeypatch.setattr(auth_service.settings, "my_name_mail", "ie234987")
    monkeypatch.setattr(
        auth_service.settings,
        "auth_bypass_accounts",
        "Карташова Анастасия Эдуардовна|other-pass|KARTA",
    )
    monkeypatch.setattr(auth_service.app_users, "find_app_user_by_fio", lambda _fio: None)
    monkeypatch.setattr(
        auth_service.app_users,
        "upsert_app_user",
        lambda **kwargs: SimpleNamespace(
            id=kwargs["user_id"],
            fio=kwargs["fio"],
            department=kwargs["department"],
            position=kwargs["position"],
            avatar_path=None,
            updated_at=None,
            department_changed_at=None,
        ),
    )
    monkeypatch.setattr(
        auth_service.app_users,
        "to_user_out",
        lambda user: auth_service.UserOut(
            id=user.id,
            fio=user.fio,
            department=user.department,
            position=user.position,
            name_mail=getattr(user, "name_mail", "") or "",
        ),
    )

    result = auth_service._login_via_bypass("Карташова Анастасия Эдуардовна", "other-pass")
    assert result.user.id == "KARTA"
    assert result.user.fio == "Карташова Анастасия Эдуардовна"
    assert result.user.name_mail in ("", None)


def test_bypass_login_rejects_other_user(monkeypatch):
    monkeypatch.setattr(auth_service.settings, "auth_skip_erp_sql", True)
    monkeypatch.setattr(auth_service.settings, "erp_login", "Ильченко Екатерина Александровна")
    monkeypatch.setattr(auth_service.settings, "erp_password", "temp-pass")

    with pytest.raises(auth_service.AuthError) as exc:
        auth_service._login_via_bypass("Другой Пользователь", "temp-pass")
    assert exc.value.status_code == 401
