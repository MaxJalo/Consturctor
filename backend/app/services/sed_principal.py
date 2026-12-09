"""Поля профиля, которые СЭД читает из /api/v1/auth/me и /api/v1/auth/directory."""

from __future__ import annotations

from app.config import settings
from app.schemas.auth import UserDirectoryItem, UserOut

# Обычный сотрудник читает свои задачи и создаёт только заявления.
# write/author/manager остаются у администратора: иначе форма открывает все виды документов.
_EMPLOYEE_ROLES = ["read"]
_STAFF_ROLES = ["read", "write", "author", "manager"]
DOCFLOW_ADMIN_ID = "docflow-admin"
DOCFLOW_ADMIN_POSITION = "Администратор документооборота"


def organization_code() -> str:
    return (settings.sed_organization_code or "ORG-01").strip() or "ORG-01"


def is_docflow_admin(*, user_id: str = "", position: str = "") -> bool:
    """Администратор документооборота: права СЭД без панели администратора Оркестратора."""
    if (user_id or "").strip() == DOCFLOW_ADMIN_ID:
        return True
    return (position or "").strip().casefold() == DOCFLOW_ADMIN_POSITION.casefold()


def roles_for(*, is_admin: bool, user_id: str = "", position: str = "") -> list[str]:
    # is_admin — панель Оркестратора. Создание документов в СЭД от неё не зависит.
    _ = is_admin
    if is_docflow_admin(user_id=user_id, position=position):
        return [*_STAFF_ROLES, "admin", "clerk"]
    return list(_EMPLOYEE_ROLES)


def apply_user(user: UserOut) -> UserOut:
    return user.model_copy(
        update={
            "user_id": user.id,
            "full_name": user.fio,
            "organization_code": organization_code(),
            "department_code": user.department,
            "department_name": user.department,
            "roles": roles_for(is_admin=user.is_admin, user_id=user.id, position=user.position),
        }
    )


def apply_directory(item: UserDirectoryItem) -> UserDirectoryItem:
    user_id = item.user_id or item.id
    return item.model_copy(
        update={
            "user_id": user_id,
            "full_name": item.full_name or item.fio,
            "organization_code": item.organization_code or organization_code(),
            "department_code": item.department_code or item.department,
            "department_name": item.department_name or item.department,
            "roles": item.roles
            or roles_for(is_admin=False, user_id=user_id, position=item.position),
        }
    )
