"""Библиотека инструкций: общие записи сотрудников и выбор, какие из них получает анализ регламентов."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.models.instruction_library import LibraryInstruction, LibraryInstructionUse
from app.models.user import AppUser

TITLE_MAX = 300
DESCRIPTION_MAX = 20_000
LIST_LIMIT = 500
SEARCH_FIELDS = {"all", "title", "author"}
SCOPES = {"all", "enabled", "mine"}


class InstructionLibraryError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _clean_title(value: Any) -> str:
    title = " ".join(str(value or "").split())
    if not title:
        raise InstructionLibraryError("Укажите заголовок")
    if len(title) > TITLE_MAX:
        raise InstructionLibraryError(f"Заголовок длиннее {TITLE_MAX} символов")
    return title


def _clean_description(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").strip()
    if not text:
        raise InstructionLibraryError("Заполните описание")
    if len(text) > DESCRIPTION_MAX:
        raise InstructionLibraryError(f"Описание длиннее {DESCRIPTION_MAX} символов")
    return text


def _iso(value: datetime | None) -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _view(row: LibraryInstruction, *, user_id: str, enabled: bool, users: int) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "description": row.description,
        "authorId": row.author_id,
        "authorFio": row.author_fio,
        "createdAt": _iso(row.created_at),
        "updatedAt": _iso(row.updated_at),
        "mine": row.author_id == user_id,
        "enabled": enabled,
        "users": users,
    }


def _author_fio(db: Session, user_id: str, fio: str | None) -> str:
    name = " ".join(str(fio or "").split())
    if name:
        return name[:512]
    user = db.get(AppUser, user_id)
    return (user.fio if user else "")[:512] or "Сотрудник"


def _own(db: Session, user_id: str, instruction_id: str) -> LibraryInstruction:
    row = db.get(LibraryInstruction, instruction_id)
    if row is None:
        raise InstructionLibraryError("Инструкция не найдена", 404)
    if row.author_id != user_id:
        raise InstructionLibraryError("Изменять инструкцию может только её автор", 403)
    return row


def _usage(db: Session, user_id: str, ids: list[str]) -> tuple[set[str], dict[str, int]]:
    if not ids:
        return set(), {}
    mine = set(
        db.scalars(
            select(LibraryInstructionUse.instruction_id).where(
                LibraryInstructionUse.user_id == user_id,
                LibraryInstructionUse.instruction_id.in_(ids),
            )
        ).all()
    )
    counts = dict(
        db.execute(
            select(LibraryInstructionUse.instruction_id, func.count())
            .where(LibraryInstructionUse.instruction_id.in_(ids))
            .group_by(LibraryInstructionUse.instruction_id)
        ).all()
    )
    return mine, {key: int(value) for key, value in counts.items()}


def list_instructions(
    db: Session,
    *,
    user_id: str,
    query: str = "",
    field: str = "all",
    scope: str = "all",
) -> list[dict[str, Any]]:
    field = field if field in SEARCH_FIELDS else "all"
    scope = scope if scope in SCOPES else "all"
    stmt = select(LibraryInstruction)
    if scope == "mine":
        stmt = stmt.where(LibraryInstruction.author_id == user_id)
    elif scope == "enabled":
        stmt = stmt.join(
            LibraryInstructionUse,
            (LibraryInstructionUse.instruction_id == LibraryInstruction.id)
            & (LibraryInstructionUse.user_id == user_id),
        )
    needle = " ".join(str(query or "").split())
    if needle:
        pattern = f"%{needle}%"
        by_title = LibraryInstruction.title.ilike(pattern)
        by_author = LibraryInstruction.author_fio.ilike(pattern)
        stmt = stmt.where(by_title if field == "title" else by_author if field == "author" else or_(by_title, by_author))
    rows = db.scalars(stmt.order_by(LibraryInstruction.updated_at.desc()).limit(LIST_LIMIT)).all()
    enabled, counts = _usage(db, user_id, [row.id for row in rows])
    return [_view(row, user_id=user_id, enabled=row.id in enabled, users=counts.get(row.id, 0)) for row in rows]


def get_instruction(db: Session, *, user_id: str, instruction_id: str) -> dict[str, Any]:
    row = db.get(LibraryInstruction, instruction_id)
    if row is None:
        raise InstructionLibraryError("Инструкция не найдена", 404)
    enabled, counts = _usage(db, user_id, [row.id])
    return _view(row, user_id=user_id, enabled=row.id in enabled, users=counts.get(row.id, 0))


def create_instruction(
    db: Session,
    *,
    user_id: str,
    fio: str | None,
    title: Any,
    description: Any,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    row = LibraryInstruction(
        id=uuid.uuid4().hex,
        author_id=user_id,
        author_fio=_author_fio(db, user_id, fio),
        title=_clean_title(title),
        description=_clean_description(description),
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.commit()
    return get_instruction(db, user_id=user_id, instruction_id=row.id)


def update_instruction(
    db: Session,
    *,
    user_id: str,
    instruction_id: str,
    title: Any,
    description: Any,
) -> dict[str, Any]:
    row = _own(db, user_id, instruction_id)
    new_title = _clean_title(title)
    new_description = _clean_description(description)
    if (new_title, new_description) != (row.title, row.description):
        row.title = new_title
        row.description = new_description
        row.updated_at = datetime.now(timezone.utc)
        db.commit()
    return get_instruction(db, user_id=user_id, instruction_id=instruction_id)


def delete_instruction(db: Session, *, user_id: str, instruction_id: str) -> None:
    row = _own(db, user_id, instruction_id)
    db.execute(delete(LibraryInstructionUse).where(LibraryInstructionUse.instruction_id == row.id))
    db.delete(row)
    db.commit()


def set_enabled(db: Session, *, user_id: str, instruction_id: str, enabled: bool) -> dict[str, Any]:
    if db.get(LibraryInstruction, instruction_id) is None:
        raise InstructionLibraryError("Инструкция не найдена", 404)
    current = db.get(LibraryInstructionUse, {"user_id": user_id, "instruction_id": instruction_id})
    if enabled and current is None:
        db.add(
            LibraryInstructionUse(
                user_id=user_id,
                instruction_id=instruction_id,
                created_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
    elif not enabled and current is not None:
        db.delete(current)
        db.commit()
    return get_instruction(db, user_id=user_id, instruction_id=instruction_id)


def enabled_for(db: Session, user_id: str) -> list[dict[str, Any]]:
    """Записи, которые сотрудник включил для себя, — в порядке включения."""
    rows = db.execute(
        select(LibraryInstruction)
        .join(LibraryInstructionUse, LibraryInstructionUse.instruction_id == LibraryInstruction.id)
        .where(LibraryInstructionUse.user_id == user_id)
        .order_by(LibraryInstructionUse.created_at, LibraryInstruction.id)
    ).scalars().all()
    return [
        {
            "id": row.id,
            "title": row.title,
            "description": row.description,
            "author": row.author_fio,
            "updated": _iso(row.updated_at),
        }
        for row in rows
    ]
