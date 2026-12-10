import pytest

from app.services import auth_service
from app.services.auth_service import AuthError


def test_dev_auth_is_off_by_default(monkeypatch) -> None:
    monkeypatch.setattr(auth_service.settings, "orch_dev_auth", False)
    assert auth_service.try_dev_login("Анна Де Армас", "anna", "orchestrator") is None


def test_dev_auth_issues_token_for_stub(monkeypatch) -> None:
    monkeypatch.setattr(auth_service.settings, "orch_dev_auth", True)
    assert auth_service.try_dev_login("Другой Пользователь", "anna", "orchestrator") is None
    result = auth_service.try_dev_login("Анна Де Армас", "anna", "orchestrator")
    assert result is not None
    assert result.access_token
    assert result.user.id == "A11ADEA24A5000000000000000000001"
    assert result.user.position == "Администратор документооборота"
    assert result.user.is_admin is False
    petr = auth_service.try_dev_login("Пётр Соколов", "petr", "orchestrator")
    assert petr is not None
    assert petr.user.id == "A11ADEA24A5000000000000000000002"
    assert petr.user.fio == "Соколов Пётр"
    assert petr.user.department == "Продажи"
    assert petr.user.position == "Менеджер"
    by_company_order = auth_service.try_dev_login("Соколов Пётр", "petr", "orchestrator")
    assert by_company_order is not None
    assert by_company_order.user.id == petr.user.id


def test_dev_auth_rejects_wrong_password(monkeypatch) -> None:
    monkeypatch.setattr(auth_service.settings, "orch_dev_auth", True)
    with pytest.raises(AuthError) as caught:
        auth_service.try_dev_login("Анна Де Армас", "other", "orchestrator")
    assert caught.value.status_code == 401
