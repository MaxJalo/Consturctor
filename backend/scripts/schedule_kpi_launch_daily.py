"""Ежедневный запуск «Запуск модулей KPI» в 09:00 на компьютере владельца.

Пишет schedule_draft и триггер каждой живой карточке. Плановый прогон без
названного ФИО считает только вошедшего в Оркестратор (users.current).

Запуск из backend/:
  py -3 scripts/schedule_kpi_launch_daily.py
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.db.session import SessionLocal
from app.models.workflow import Workflow
from app.services.agent_library import ensure_kpi_launch_schedule
from app.services.triggers.service import workflow_is_deleted
from app.services.workflows.kpi_launch_playbook import KPI_LAUNCH_PLATFORM_ID, is_kpi_launch_agent

OLD_WHO = (
    "Если в задаче названы должность и `profile_id` — считай только эту должность, "
    "остальные профили пропусти. Если названо ФИО — запусти только его, и только когда он есть в `people`. "
    "Если ФИО в задаче нет — каждого из `people[].fio`."
)
NEW_WHO = (
    "Если в задаче названы должности и `profile_id`, а ФИО не названо — считай только эти должности, "
    "по каждому `people[].fio`, остальные профили пропусти. Если названо ФИО — запусти только его, "
    "и только когда он есть в `people`. Если в задаче нет ни должности, ни ФИО — вызови `users.current` "
    "и посчитай только ФИО этого человека на его должности."
)


def _replace(value: object) -> tuple[object, bool]:
    if isinstance(value, str):
        updated = value.replace(OLD_WHO, NEW_WHO)
        return updated, updated != value
    if isinstance(value, dict):
        changed = False
        out: dict = {}
        for key, item in value.items():
            new_item, item_changed = _replace(item)
            out[key] = new_item
            changed = changed or item_changed
        return out, changed
    if isinstance(value, list):
        changed = False
        out_list = []
        for item in value:
            new_item, item_changed = _replace(item)
            out_list.append(new_item)
            changed = changed or item_changed
        return out_list, changed
    return value, False


def _patch_instructions(db: Session) -> int:
    updated = 0
    agent = db.execute(
        text("SELECT instruction FROM turbotest.agents WHERE id = :id"),
        {"id": KPI_LAUNCH_PLATFORM_ID},
    ).fetchone()
    if agent is not None and OLD_WHO in (agent.instruction or ""):
        db.execute(
            text("UPDATE turbotest.agents SET instruction = replace(instruction, :old, :new) WHERE id = :id"),
            {"old": OLD_WHO, "new": NEW_WHO, "id": KPI_LAUNCH_PLATFORM_ID},
        )
        updated += 1
    rows = (
        db.query(Workflow)
        .filter(Workflow.notes.contains(KPI_LAUNCH_PLATFORM_ID))
        .all()
    )
    for row in rows:
        local, local_changed = _replace(row.local_run)
        plan, plan_changed = _replace(row.plan_json)
        if local_changed:
            row.local_run = local
            flag_modified(row, "local_run")
        if plan_changed:
            row.plan_json = plan
            flag_modified(row, "plan_json")
        if local_changed or plan_changed:
            updated += 1
    db.commit()
    return updated


def _schedule(db: Session) -> list[str]:
    rows = (
        db.query(Workflow)
        .filter(Workflow.phase == "done", Workflow.notes.contains(KPI_LAUNCH_PLATFORM_ID))
        .all()
    )
    seen: set[str] = set()
    scheduled: list[str] = []
    for row in rows:
        if workflow_is_deleted(row) or not is_kpi_launch_agent(f"{row.title}\n{row.notes}"):
            continue
        if row.user_id in seen:
            continue
        seen.add(row.user_id)
        ensure_kpi_launch_schedule(db, row)
        draft = row.local_run.get("schedule_draft") if isinstance(row.local_run, dict) else None
        if isinstance(draft, dict) and draft.get("triggers"):
            scheduled.append(row.user_id)
    return scheduled


def main() -> None:
    db = SessionLocal()
    try:
        patched = _patch_instructions(db)
        owners = _schedule(db)
        print(f"instructions={patched} scheduled={len(owners)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
