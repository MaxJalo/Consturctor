from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import or_, select

from app.config import settings
from app.db.session import SessionLocal
from app.models.user import AppUser
from app.schemas.auth import UserOut
from app.services.admin_access import get_admin_access
from app.services.profile_overrides import apply_profile_overrides, lookup_profile_overrides

logger = logging.getLogger(__name__)

DEPARTMENT_CHANGE_COOLDOWN = timedelta(days=14)


def _avatar_version(user: AppUser) -> str:
    stamp = getattr(user, "updated_at", None)
    if stamp is None:
        return ""
    try:
        return f"?v={int(stamp.timestamp())}"
    except (OSError, ValueError, OverflowError, TypeError):
        return ""


def avatar_url_for(user: AppUser | None) -> str | None:
    if user is None or not user.avatar_path:
        return None
    try:
        path = Path(user.avatar_path)
        if not path.is_absolute():
            path = settings.avatar_storage_dir / path
        if not path.is_file():
            return None
    except OSError:
        return None
    return f"/api/v1/auth/users/{user.id}/avatar{_avatar_version(user)}"


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def department_change_state(user: AppUser) -> tuple[bool, datetime | None]:
    changed = _as_utc(user.department_changed_at)
    if changed is None:
        return True, None
    available = changed + DEPARTMENT_CHANGE_COOLDOWN
    now = datetime.now(timezone.utc)
    if now >= available:
        return True, None
    return False, available


def to_user_out(user: AppUser) -> UserOut:
    can_change, available_at = department_change_state(user)
    admin_access = get_admin_access(user.id)
    is_admin = admin_access is not None
    department, position = apply_profile_overrides(
        user.fio, user.department or "", user.position or ""
    )
    return UserOut(
        id=user.id,
        fio=user.fio,
        department=department,
        position=position,
        role="admin" if is_admin else "user",
        is_admin=is_admin,
        admin_panel=admin_access.panel_key if admin_access else None,
        admin_pages=list(admin_access.pages) if admin_access else [],
        avatar_url=avatar_url_for(user),
        can_change_department=can_change,
        department_change_available_at=available_at,
        activity_status=getattr(user, "activity_status", None) or "online",
        is_support=bool(getattr(user, "is_support", False)),
    )


def upsert_app_user(
    *,
    user_id: str,
    fio: str,
    department: str,
    position: str = "",
) -> AppUser:
    forced_department, forced_position = lookup_profile_overrides(fio)
    department = forced_department or department
    position = forced_position or position
    with SessionLocal() as db:
        user = db.get(AppUser, user_id)
        if user is None:
            user = AppUser(
                id=user_id,
                fio=fio,
                department=department or "",
                position=position or "",
            )
            db.add(user)
            logger.info("Created app user id=%s", user_id)
        else:
            changed = (user.fio or "") != fio
            user.fio = fio
            forced_department, forced_position = lookup_profile_overrides(fio)
            # Keep app department and position as source of truth after first login,
            # unless a local FIO override must win.
            next_department = forced_department or department
            next_position = forced_position or position
            if forced_department or not (user.department or "").strip():
                if next_department and (user.department or "") != next_department:
                    user.department = next_department
                    changed = True
            if forced_position or not (user.position or "").strip():
                if next_position and (user.position or "") != next_position:
                    user.position = next_position
                    changed = True
            if not changed:
                # /auth/me runs on every app open; skip the write when nothing moved.
                db.expunge(user)
                return user
            logger.info("Updated app user id=%s", user_id)
        db.commit()
        db.refresh(user)
        db.expunge(user)
        return user


def get_app_user(user_id: str) -> AppUser | None:
    with SessionLocal() as db:
        user = db.get(AppUser, user_id)
        if user is None:
            return None
        db.expunge(user)
        return user


def find_app_user_by_fio(fio: str) -> AppUser | None:
    needle = " ".join((fio or "").split())
    if not needle:
        return None
    with SessionLocal() as db:
        exact_matches = db.execute(
            select(AppUser).where(AppUser.fio == needle).order_by(AppUser.updated_at.desc()).limit(2)
        ).scalars().all()
        user = exact_matches[0] if len(exact_matches) == 1 else None
        if len(exact_matches) > 1:
            logger.warning("Multiple app users with exact FIO %r; using latest", needle)
            user = exact_matches[0]
        if user is None:
            login_matches = db.execute(
                select(AppUser).where(AppUser.onec_login == needle).order_by(AppUser.updated_at.desc()).limit(2)
            ).scalars().all()
            user = login_matches[0] if login_matches else None
        if user is None:
            matches = db.execute(
                select(AppUser).where(AppUser.fio.ilike(f"%{needle}%")).limit(3)
            ).scalars().all()
            if len(matches) == 1:
                user = matches[0]
            else:
                key = needle.casefold()
                user = next(
                    (item for item in matches if (item.fio or "").casefold().startswith(key)),
                    None,
                )
        if user is None:
            return None
        db.expunge(user)
        return user


def list_app_departments() -> list[str]:
    with SessionLocal() as db:
        rows = db.execute(
            select(AppUser.department)
            .where(AppUser.department != "")
            .distinct()
            .order_by(AppUser.department.asc())
        ).all()
    names: list[str] = []
    seen: set[str] = set()
    for row in rows:
        name = " ".join(str(row[0] or "").split())
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def search_app_users(search: str | None = None, *, limit: int = 200) -> list[AppUser]:
    """Local directory used while erp_pm SQL is unreachable."""
    cap = max(1, min(int(limit or 200), 20000))
    needle = " ".join((search or "").split())
    with SessionLocal() as db:
        stmt = select(AppUser).order_by(AppUser.fio.asc(), AppUser.updated_at.desc())
        if needle:
            stmt = stmt.where(
                or_(AppUser.fio.ilike(f"%{needle}%"), AppUser.onec_login.ilike(f"%{needle}%"))
            )
        users = list(db.execute(stmt.limit(cap)).scalars().all())
        for user in users:
            db.expunge(user)
        return users


_ALLOWED_AVATAR_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def resolve_avatar_file(user_id: str) -> Path | None:
    if not user_id:
        return None
    storage = settings.avatar_storage_dir
    if storage.is_dir():
        for path in storage.glob(f"{user_id}.*"):
            if path.suffix.lower() in _ALLOWED_AVATAR_EXT and path.is_file():
                return path
    user = get_app_user(user_id)
    if user is None or not user.avatar_path:
        return None
    path = Path(user.avatar_path)
    if not path.is_absolute():
        path = storage / path
    return path if path.is_file() else None


class AvatarError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class DepartmentError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def save_user_avatar(*, user_id: str, data: bytes, filename: str) -> AppUser:
    if not data:
        raise AvatarError("Пустой файл")
    if len(data) > 5 * 1024 * 1024:
        raise AvatarError("Файл больше 5 МБ")

    ext = Path(filename or "").suffix.lower()
    if ext not in _ALLOWED_AVATAR_EXT:
        raise AvatarError("Допустимы JPG, PNG, WEBP или GIF")

    settings.avatar_storage_dir.mkdir(parents=True, exist_ok=True)
    dest = settings.avatar_storage_dir / f"{user_id}{ext}"
    for old in settings.avatar_storage_dir.glob(f"{user_id}.*"):
        if old.resolve() != dest.resolve():
            old.unlink(missing_ok=True)
    dest.write_bytes(data)

    with SessionLocal() as db:
        user = db.get(AppUser, user_id)
        if user is None:
            raise AvatarError("Пользователь не найден")
        user.avatar_path = str(dest)
        db.commit()
        db.refresh(user)
        db.expunge(user)
        logger.info("Saved avatar for user id=%s path=%s", user_id, dest)
        return user


def update_user_department(*, user_id: str, department: str) -> AppUser:
    dept = department.strip()
    if not dept:
        raise DepartmentError("Укажите отдел")

    with SessionLocal() as db:
        user = db.get(AppUser, user_id)
        if user is None:
            raise DepartmentError("Пользователь не найден", status_code=404)

        can_change, available_at = department_change_state(user)
        if not can_change and available_at is not None:
            local = available_at.astimezone().strftime("%d.%m.%Y")
            raise DepartmentError(
                f"Отдел можно менять раз в 2 недели. Следующая смена с {local}",
                status_code=429,
            )

        if user.department.strip() == dept:
            db.expunge(user)
            return user

        user.department = dept
        user.department_changed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(user)
        db.expunge(user)
        logger.info("Updated department for user id=%s -> %s", user_id, dept)
        return user
