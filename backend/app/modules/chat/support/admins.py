"""Администраторы технической поддержки конструктора.

Вкладка «Поддержка» и очередь заявок доступны только этим сотрудникам.
Фамилия Мангсарян в справочнике встречается в двух написаниях.
"""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.user import AppUser

_CATEGORIES = {
    "wish": "wish",
    "suggestion": "wish",
    "пожелание": "wish",
    "пожелания": "wish",
    "bug": "bug",
    "error": "bug",
    "ошибка": "bug",
    "ошибки": "bug",
}


def fio_key(value: str) -> str:
    text = (value or "").replace("ё", "е").replace("Ё", "Е")
    return " ".join(text.casefold().split())


def is_named_support_admin(fio: str) -> bool:
    parts = set(fio_key(fio).split())
    if "давид" in parts and ({"мангсарян", "мангасарян"} & parts):
        return True
    if "анастасия" in parts and "карташова" in parts:
        return True
    if "максим" in parts and "жалыбин" in parts:
        return True
    return False


def is_default_assignee(fio: str) -> bool:
    parts = set(fio_key(fio).split())
    return "давид" in parts and bool({"мангсарян", "мангасарян"} & parts)


def is_kartashova(fio: str) -> bool:
    parts = set(fio_key(fio).split())
    return "анастасия" in parts and "карташова" in parts


def is_zhalybin(fio: str) -> bool:
    parts = set(fio_key(fio).split())
    return "максим" in parts and "жалыбин" in parts


_ASSIGNEE_ROLES = {
    "default": "mangasaryan",
    "mangasaryan": "mangasaryan",
    "мангсарян": "mangasaryan",
    "мангасарян": "mangasaryan",
    "kartashova": "kartashova",
    "карташова": "kartashova",
    "zhalybin": "zhalybin",
    "жалыбин": "zhalybin",
}


def resolve_support_assignee(db: Session, token: str) -> str | None:
    """Имя роли или фамилия → id администратора. Чужой id пользователя не резолвит."""
    role = _ASSIGNEE_ROLES.get(fio_key(token), "")
    if not role:
        return None
    rows = db.execute(
        select(AppUser).where(
            or_(
                AppUser.fio.ilike("%Мангсарян%"),
                AppUser.fio.ilike("%Мангасарян%"),
                AppUser.fio.ilike("%Карташова%"),
                AppUser.fio.ilike("%Жалыбин%"),
            )
        )
    ).scalars().all()
    for row in rows:
        if role == "mangasaryan" and is_default_assignee(row.fio):
            return row.id
        if role == "kartashova" and is_kartashova(row.fio):
            return row.id
        if role == "zhalybin" and is_zhalybin(row.fio):
            return row.id
    return None


def normalize_category(value: str) -> str:
    return _CATEGORIES.get((value or "").strip().lower(), "")


def support_admin_ids(db: Session) -> list[str]:
    rows = db.execute(
        select(AppUser).where(
            or_(
                AppUser.is_support.is_(True),
                AppUser.fio.ilike("%Мангсарян%"),
                AppUser.fio.ilike("%Мангасарян%"),
                AppUser.fio.ilike("%Карташова%"),
                AppUser.fio.ilike("%Жалыбин%"),
            )
        )
    ).scalars().all()
    ids: list[str] = []
    for row in rows:
        if row.is_support or is_named_support_admin(row.fio):
            if row.id not in ids:
                ids.append(row.id)
    return ids


def default_support_assignee_id(db: Session) -> str | None:
    rows = db.execute(
        select(AppUser).where(
            or_(AppUser.fio.ilike("%Мангсарян%"), AppUser.fio.ilike("%Мангасарян%"))
        )
    ).scalars().all()
    for row in rows:
        if is_default_assignee(row.fio):
            return row.id
    return None


def grant_support_admin_flags(db: Session) -> bool:
    """Отмечает трёх администраторов, если они уже есть в справочнике."""
    rows = db.execute(
        select(AppUser).where(
            or_(
                AppUser.fio.ilike("%Мангсарян%"),
                AppUser.fio.ilike("%Мангасарян%"),
                AppUser.fio.ilike("%Карташова%"),
                AppUser.fio.ilike("%Жалыбин%"),
            )
        )
    ).scalars().all()
    changed = False
    for row in rows:
        if is_named_support_admin(row.fio) and not row.is_support:
            row.is_support = True
            changed = True
    return changed
