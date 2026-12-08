"""Инструмент агента описания документа-источника: source-save пишет описание или вопрос человеку.

Агент вызывает его из рабочего каталога запуска через tool.cmd. Записывать можно только в документ
этого запуска и только пока он разбирается.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session

from app.services import salary_sources
from app.services.salary_motivation import MotivationError
from app.services.server_agents import sources

COMMANDS = {"source-save"}
WORKSPACE_ENV = "SALARY_SOURCE_AGENT_WORKSPACE"
RUN_FILE = "source.json"
MIN_DESCRIPTION = 40


class ToolRefused(RuntimeError):
    pass


class SaveIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    description: str = ""
    question: str = ""


def _workspace() -> Path:
    raw = os.environ.get(WORKSPACE_ENV, "").strip()
    if not raw:
        raise ToolRefused("Инструмент запускается только из рабочего каталога агента")
    return Path(raw)


def _run(workspace: Path) -> tuple[int, str]:
    try:
        data = json.loads((workspace / RUN_FILE).read_text(encoding="utf-8"))
        return int(data["source_id"]), str(data["run_id"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ToolRefused(f"Нет {RUN_FILE} запуска") from exc


def _payload(raw: str, workspace: Path) -> dict[str, Any]:
    path = Path(raw.strip().strip('"'))
    if not path.is_absolute():
        path = workspace / path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ToolRefused(f"Не прочитан JSON {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolRefused("JSON должен быть объектом с полем description или question")
    return data


def save(db: Session, workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        request = SaveIn.model_validate(payload)
    except ValidationError as exc:
        raise ToolRefused(f"JSON не подходит: {exc.errors()[0].get('msg', '')}") from exc
    description = request.description.strip()
    question = request.question.strip()
    if bool(description) == bool(question):
        raise ToolRefused("Передай одно из двух: description — описание документа, или question — вопрос человеку")
    if description and len(description) < MIN_DESCRIPTION:
        raise ToolRefused("Описание слишком короткое: напиши, что это за документ и какие данные в нём хранятся")
    source_id, run_id = _run(workspace)
    status = salary_sources.save_description(db, source_id, run_id, description=description, question=question)
    return {"ok": True, "status": status, "next_step": "Записано. Закончи работу коротким ответом."}


def main(argv: list[str]) -> int:
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        workspace = _workspace()
        sources._emit(save(db, workspace, _payload(" ".join(argv[1:]), workspace)))
        return 0
    except (ToolRefused, MotivationError) as exc:
        sources._emit({"ok": False, "refused": True, "error": str(exc)})
        return 1
    except Exception as exc:  # noqa: BLE001 — агент видит причину, а не трассировку с адресом базы
        sources._emit({"ok": False, "error": str(exc) or exc.__class__.__name__})
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
