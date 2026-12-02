"""Инструмент агента разбора положения о премировании: motivation-save пишет должности и их KPI в базу.

Агент вызывает его из рабочего каталога запуска через tool.cmd. Записывать можно только в загрузку
этого запуска и только пока она разбирается.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.services import salary_motivation as motivation
from app.services.server_agents import sources

COMMANDS = {"motivation-save"}
WORKSPACE_ENV = "MOTIVATION_AGENT_WORKSPACE"
RUN_FILE = "upload.json"
MAX_BATCH = 40
WEIGHT_TOLERANCE = 0.01
NEXT_STEP = (
    "Запиши оставшиеся должности. Когда записаны все — закончи коротким ответом: список станет "
    "действующим, прежний уйдёт в архив."
)


class ToolRefused(RuntimeError):
    pass


class KpiIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    no: int | None = Field(default=None, ge=1)
    name: str
    weight_pct: float = Field(ge=0, le=100)
    formula: str = ""
    source: str = ""


class PositionIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    card_no: int | None = Field(default=None, ge=1)
    code: str = ""
    position: str
    department: str = ""
    service: str = ""
    group: str = ""
    unit: str = ""
    kpis: list[KpiIn] = Field(min_length=1)


class SaveIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    positions: list[PositionIn] = Field(default_factory=list, max_length=MAX_BATCH)
    calculation_rule: str = ""
    document_title: str = ""
    replace: bool = False


def position(item: PositionIn) -> motivation.Position:
    title = motivation.clean(item.position)
    if not title:
        raise ToolRefused("У должности пустое название")
    numbers = [kpi.no for kpi in item.kpis]
    numbered = all(numbers) and len(set(numbers)) == len(numbers)
    kpis: list[motivation.Kpi] = []
    for index, kpi in enumerate(item.kpis, start=1):
        name = motivation.clean(kpi.name)
        if not name:
            raise ToolRefused(f"«{title}»: у KPI №{index} пустое название")
        kpis.append(
            motivation.Kpi(
                no=kpi.no if numbered and kpi.no else index,
                name=name,
                weight_pct=round(kpi.weight_pct, 2),
                formula=motivation.clean(kpi.formula),
                source=motivation.clean(kpi.source),
            )
        )
    result = motivation.Position(
        position=title,
        kpis=sorted(kpis, key=lambda kpi: kpi.no),
        card_no=item.card_no,
        code=motivation.clean(item.code),
        department=motivation.clean(item.department),
        service=motivation.clean(item.service),
        group=motivation.clean(item.group),
        unit=motivation.clean(item.unit),
    )
    total = round(sum(kpi.weight_pct for kpi in kpis), 2)
    if abs(total - 100) > WEIGHT_TOLERANCE:
        result.warnings.append(f"«{title}»: веса KPI дают {total:g}% — сверь с документом")
    return result


def _workspace() -> Path:
    raw = os.environ.get(WORKSPACE_ENV, "").strip()
    if not raw:
        raise ToolRefused("Инструмент запускается только из рабочего каталога агента")
    return Path(raw)


def _run(workspace: Path) -> tuple[int, str]:
    try:
        data = json.loads((workspace / RUN_FILE).read_text(encoding="utf-8"))
        return int(data["upload_id"]), str(data["run_id"])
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
        raise ToolRefused("JSON должен быть объектом с полем positions")
    return data


def _problems(exc: ValidationError) -> str:
    rows = []
    for error in exc.errors()[:8]:
        where = ".".join(str(part) for part in error.get("loc", ()))
        rows.append(f"{where}: {error.get('msg', '')}")
    return "; ".join(rows)


def save(db: Session, workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        request = SaveIn.model_validate(payload)
    except ValidationError as exc:
        raise ToolRefused(f"JSON не подходит: {_problems(exc)}") from exc
    if not request.positions and not (request.calculation_rule or request.document_title or request.replace):
        raise ToolRefused("Нечего записывать: передай positions")
    upload_id, run_id = _run(workspace)
    result = motivation.save_positions(
        db,
        upload_id,
        run_id,
        [position(item) for item in request.positions],
        calculation_rule=motivation.clean(request.calculation_rule),
        document_title=motivation.clean(request.document_title),
        replace=request.replace,
    )
    return {"ok": True, **result, "next_step": NEXT_STEP}


def main(argv: list[str]) -> int:
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        workspace = _workspace()
        sources._emit(save(db, workspace, _payload(" ".join(argv[1:]), workspace)))
        return 0
    except (ToolRefused, motivation.MotivationError) as exc:
        sources._emit({"ok": False, "refused": True, "error": str(exc)})
        return 1
    except Exception as exc:  # noqa: BLE001 — агент видит причину, а не трассировку с адресом базы
        sources._emit({"ok": False, "error": str(exc) or exc.__class__.__name__})
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
