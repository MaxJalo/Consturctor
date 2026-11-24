from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.jwt import AuthContext
from app.db.session import get_db
from app.services import instruction_library as library

router = APIRouter(prefix="/instruction-library", tags=["instruction-library"])


class InstructionBody(BaseModel):
    title: str = ""
    description: str = ""


class EnabledBody(BaseModel):
    enabled: bool


def _fail(exc: library.InstructionLibraryError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("")
def list_instructions(
    q: str = Query(""),
    field: str = Query("all"),
    scope: str = Query("all"),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    items = library.list_instructions(db, user_id=auth.user_id, query=q, field=field, scope=scope)
    return {"items": items, "enabledCount": len(library.enabled_for(db, auth.user_id))}


@router.post("")
def create_instruction(
    body: InstructionBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return library.create_instruction(
            db, user_id=auth.user_id, fio=auth.fio, title=body.title, description=body.description
        )
    except library.InstructionLibraryError as exc:
        raise _fail(exc) from exc


@router.get("/{instruction_id}")
def get_instruction(
    instruction_id: str,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return library.get_instruction(db, user_id=auth.user_id, instruction_id=instruction_id)
    except library.InstructionLibraryError as exc:
        raise _fail(exc) from exc


@router.put("/{instruction_id}")
def update_instruction(
    instruction_id: str,
    body: InstructionBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return library.update_instruction(
            db,
            user_id=auth.user_id,
            instruction_id=instruction_id,
            title=body.title,
            description=body.description,
        )
    except library.InstructionLibraryError as exc:
        raise _fail(exc) from exc


@router.delete("/{instruction_id}")
def delete_instruction(
    instruction_id: str,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        library.delete_instruction(db, user_id=auth.user_id, instruction_id=instruction_id)
    except library.InstructionLibraryError as exc:
        raise _fail(exc) from exc
    return {"ok": True}


@router.put("/{instruction_id}/enabled")
def set_enabled(
    instruction_id: str,
    body: EnabledBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return library.set_enabled(
            db, user_id=auth.user_id, instruction_id=instruction_id, enabled=body.enabled
        )
    except library.InstructionLibraryError as exc:
        raise _fail(exc) from exc
