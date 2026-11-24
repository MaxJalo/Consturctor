"""Published agents from all users — catalog cards and adoption (clone)."""

from __future__ import annotations

import copy
import logging
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.trigger import AgentTrigger
from app.models.user import AppUser
from app.models.workflow import Workflow, WorkflowFile
from app.services.triggers.service import sync_recurring_triggers_from_draft, workflow_is_deleted
from app.services.workflows.board import _agent_description
from app.services.workflows.kpi_launch_playbook import (
    KPI_DAILY_CLOCK,
    KPI_LAUNCH_PLATFORM_ID,
    is_kpi_launch_agent,
    kpi_launch_schedule_draft,
)

logger = logging.getLogger(__name__)

PERSONAL_AGENT_PREFIX = "personal-agent:"


class AgentLibraryError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _is_published_row(row: Workflow) -> bool:
    local = row.local_run if isinstance(row.local_run, dict) else {}
    status = str(local.get("status") or "").strip().casefold()
    if local.get("published") is True:
        return True
    if status in {"published", "active", "ready"}:
        return True
    return (row.phase or "").strip().casefold() == "done"


def _is_catalog_workflow(row: Workflow) -> bool:
    if (row.id or "").startswith(PERSONAL_AGENT_PREFIX):
        return False
    if workflow_is_deleted(row):
        return False
    if (row.phase or "").strip().casefold() == "deleted":
        return False
    local = row.local_run if isinstance(row.local_run, dict) else {}
    # Personal copies from «Библиотека» must not re-enter the shared catalog —
    # otherwise adopt republishes under the adopter and the source author sees
    # a look-alike card (and the adopter gets a duplicate in «Мои агенты»).
    if str(local.get("library_source_id") or "").strip():
        return False
    if local.get("unformed"):
        return False
    if local.get("kind") == "draft":
        return False
    return _is_published_row(row)


def _tools_from_row(row: Workflow) -> list[str]:
    local = row.local_run if isinstance(row.local_run, dict) else {}
    raw = local.get("tools")
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()][:12]
    plan = row.plan_json if isinstance(row.plan_json, dict) else {}
    runtime = plan.get("runtime") if isinstance(plan.get("runtime"), dict) else {}
    rt_tools = runtime.get("tools")
    if isinstance(rt_tools, list):
        return [str(item).strip() for item in rt_tools if str(item).strip()][:12]
    return []


def _goal_from_row(row: Workflow) -> str:
    plan = row.plan_json if isinstance(row.plan_json, dict) else {}
    return str(plan.get("goal") or "").strip()


def _library_source_id(row: Workflow) -> str:
    local = row.local_run if isinstance(row.local_run, dict) else {}
    return str(local.get("library_source_id") or "").strip()


def _purpose_from_row(row: Workflow) -> str:
    local = row.local_run if isinstance(row.local_run, dict) else {}
    raw = str(local.get("purpose") or local.get("agent_purpose") or "").strip().casefold()
    if raw in {"positional", "position", "role", "долностной", "positionally"}:
        return "positional"
    if (row.id or "").startswith(PERSONAL_AGENT_PREFIX):
        return "positional"
    return "functional"


def _card_from_row(
    row: Workflow, *, owner_id: str = "", owner_fio: str = "", author: str | None = None
) -> dict:
    local = row.local_run if isinstance(row.local_run, dict) else {}
    return {
        "type": "agent_card",
        "workflow_id": row.id,
        "title": (row.title or "ИИ-агент").strip(),
        "description": _agent_description(row),
        "goal": _goal_from_row(row),
        "trigger_summary": str(local.get("trigger_summary") or "").strip(),
        "trigger_kind": str(local.get("trigger_kind") or "").strip(),
        "status": str(local.get("status") or "published"),
        "phase": row.phase or "done",
        "tools": _tools_from_row(row),
        "owner_id": owner_id,
        "owner_fio": owner_fio,
        "author": author,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "purpose": _purpose_from_row(row),
    }


def _owner_map(db: Session, user_ids: list[str]) -> dict[str, AppUser]:
    unique = [item for item in dict.fromkeys(user_ids) if item]
    if not unique:
        return {}
    rows = db.query(AppUser).filter(AppUser.id.in_(unique)).all()
    return {row.id: row for row in rows}


def _adopted_index(db: Session, *, user_id: str) -> dict[str, Workflow]:
    rows = (
        db.query(Workflow)
        .filter(Workflow.user_id == user_id, Workflow.phase == "done")
        .order_by(Workflow.updated_at.desc())
        .all()
    )
    out: dict[str, Workflow] = {}
    for row in rows:
        if workflow_is_deleted(row):
            continue
        source = _library_source_id(row)
        if source and source not in out:
            out[source] = row
    return out


def list_agent_library(db: Session, *, user_id: str) -> dict:
    rows = (
        db.query(Workflow)
        .filter(Workflow.phase != "deleted")
        .order_by(Workflow.updated_at.desc())
        .limit(1200)
        .all()
    )
    catalog_rows = [row for row in rows if _is_catalog_workflow(row)]
    owners = _owner_map(db, [row.user_id for row in catalog_rows])
    adopted_by_source = _adopted_index(db, user_id=user_id)

    catalog: list[dict] = []
    for row in catalog_rows:
        owner = owners.get(row.user_id)
        owner_fio = (owner.fio if owner else "").strip()
        adopted = adopted_by_source.get(row.id)
        already_added = adopted is not None or row.user_id == user_id
        if already_added:
            continue
        card = _card_from_row(row, owner_id=row.user_id, owner_fio=owner_fio, author=owner_fio or None)
        catalog.append(
            {
                **card,
                "already_added": False,
                "adopted_workflow_id": "",
            }
        )

    adopted: list[dict] = []
    shown_ids: set[str] = set()
    for source_id, row in adopted_by_source.items():
        src = db.get(Workflow, source_id)
        owner = owners.get(src.user_id) if src else None
        owner_fio = (owner.fio if owner else "").strip()
        card = _card_from_row(row, owner_id=user_id, owner_fio=owner_fio, author=owner_fio or None)
        if src:
            card["description"] = card["description"] or _agent_description(src)
            card["goal"] = card["goal"] or _goal_from_row(src)
        adopted.append({**card, "already_added": True, "adopted_workflow_id": row.id})
        shown_ids.add(row.id)

    own_published = [row for row in catalog_rows if row.user_id == user_id]
    for row in own_published:
        if row.id in shown_ids or row.id in adopted_by_source:
            continue
        own_fio = ((owners.get(user_id).fio if owners.get(user_id) else "") or "").strip()
        card = _card_from_row(row, owner_id=user_id, owner_fio=own_fio, author=own_fio or None)
        adopted.append({**card, "already_added": True, "adopted_workflow_id": row.id})
        shown_ids.add(row.id)

    return {"catalog": catalog, "adopted": adopted}


def _copy_files(db: Session, *, src_id: str, dst_id: str) -> int:
    count = 0
    existing = {
        (filename, scope or "")
        for filename, scope in db.query(WorkflowFile.filename, WorkflowFile.scope)
        .filter(WorkflowFile.workflow_id == dst_id)
        .all()
    }
    sources = (
        db.query(WorkflowFile.id, WorkflowFile.filename, WorkflowFile.scope)
        .filter(WorkflowFile.workflow_id == src_id)
        .all()
    )
    for file_id, filename, scope in sources:
        if (filename, scope or "") in existing:
            continue
        # One row at a time: loading every blob in one result can exhaust libpq memory.
        item = db.get(WorkflowFile, file_id)
        if item is None:
            continue
        db.add(
            WorkflowFile(
                id=str(uuid4()),
                workflow_id=dst_id,
                run_id=item.run_id or "",
                source=item.source or "user",
                scope=item.scope or "knowledge",
                origin=item.origin or "",
                filename=item.filename,
                mime_type=item.mime_type or "",
                kind=item.kind or "text",
                size=item.size or 0,
                sha256=item.sha256 or "",
                content=item.content,
                extracted_text=item.extracted_text or "",
                summary=item.summary or "",
                file_metadata=copy.deepcopy(item.file_metadata or {}),
            )
        )
        count += 1
    return count


def adopt_library_agent(db: Session, *, user_id: str, source_workflow_id: str) -> dict:
    source_id = (source_workflow_id or "").strip()
    if not source_id:
        raise AgentLibraryError("Не указан агент", status_code=400)

    src = db.get(Workflow, source_id)
    if src is None or not _is_catalog_workflow(src):
        raise AgentLibraryError("Агент не найден в библиотеке", status_code=404)

    if src.user_id == user_id:
        owners = _owner_map(db, [user_id])
        owner_fio = (owners.get(user_id).fio if owners.get(user_id) else "").strip()
        card = _card_from_row(src, owner_id=user_id, owner_fio=owner_fio, author=owner_fio or None)
        return {"ok": True, "workflow_id": src.id, "title": card["title"], "card": card}

    adopted = _adopted_index(db, user_id=user_id)
    if source_id in adopted:
        row = adopted[source_id]
        card = _card_from_row(row, owner_id=user_id, owner_fio="")
        return {"ok": True, "workflow_id": row.id, "title": card["title"], "card": card}

    title = (src.title or "ИИ-агент").strip()
    hit = (
        db.query(Workflow)
        .filter(Workflow.user_id == user_id, Workflow.title == title, Workflow.phase == "done")
        .order_by(Workflow.updated_at.desc())
        .first()
    )
    if hit is not None and not workflow_is_deleted(hit) and _library_source_id(hit) == source_id:
        card = _card_from_row(hit, owner_id=user_id, owner_fio="")
        return {"ok": True, "workflow_id": hit.id, "title": card["title"], "card": card}

    workflow_id = str(uuid4())
    local = copy.deepcopy(src.local_run or {})
    if not isinstance(local, dict):
        local = {}
    local["library_source_id"] = source_id
    local["library_adopted_at"] = local.get("library_adopted_at") or ""
    local["published"] = True
    local["status"] = local.get("status") or "published"
    local["phase"] = "done"

    row = Workflow(
        id=workflow_id,
        user_id=user_id,
        title=title,
        phase="done",
        notes=src.notes or "",
        document_name=src.document_name or "",
        document_text=src.document_text or "",
        plan_json=copy.deepcopy(src.plan_json or {}),
        attachments_meta=copy.deepcopy(src.attachments_meta or []),
        local_run=local,
        last_result=src.last_result or "",
    )
    db.add(row)
    db.flush()
    _copy_files(db, src_id=src.id, dst_id=workflow_id)
    try:
        sync_recurring_triggers_from_draft(db, user_id=user_id, workflow=row)
    except Exception:  # noqa: BLE001
        logger.exception("library adopt: trigger sync failed wf=%s", workflow_id)
    flag_modified(row, "local_run")
    db.commit()
    db.refresh(row)
    card = _card_from_row(row, owner_id=user_id, owner_fio="")
    logger.info("Agent library adopt user=%s source=%s -> %s", user_id, source_id, workflow_id)
    return {"ok": True, "workflow_id": workflow_id, "title": card["title"], "card": card}


def _launch_blob(row: Workflow) -> str:
    return f"{row.title or ''}\n{row.notes or ''}"


def _canonical_kpi_launch(db: Session) -> Workflow | None:
    """Опубликованный оригинал «Запуск модулей KPI», с которого снимаются копии."""
    rows = (
        db.query(Workflow)
        .filter(
            Workflow.phase == "done",
            Workflow.notes.contains(KPI_LAUNCH_PLATFORM_ID),
        )
        .order_by(Workflow.created_at.asc())
        .all()
    )
    alive = [row for row in rows if is_kpi_launch_agent(_launch_blob(row)) and not workflow_is_deleted(row)]
    if not alive:
        return None
    original = next((row for row in alive if not _library_source_id(row)), None)
    return original or alive[0]


def _connected_kpi_launch(db: Session, user_id: str) -> Workflow | None:
    rows = (
        db.query(Workflow)
        .filter(Workflow.user_id == user_id, Workflow.phase != "deleted")
        .order_by(Workflow.created_at.asc())
        .all()
    )
    matches = [
        row for row in rows if is_kpi_launch_agent(_launch_blob(row)) and not workflow_is_deleted(row)
    ]
    if not matches:
        return None
    done = next((row for row in matches if row.phase == "done"), None)
    return done or matches[0]


def _person_for_daily_kpi(user_id: str, fio: str) -> bool:
    """Служебные и однословные учётки по утрам не будим."""
    if (user_id or "").startswith("local-"):
        return False
    folded = " ".join((fio or "").casefold().replace("ё", "е").split())
    if folded in {"тест тестов", "автоматический rest-сервис"}:
        return False
    return len(folded.split()) >= 2


def ensure_kpi_launch_schedule(db: Session, workflow: Workflow) -> None:
    """Расписание 09:00 на компьютере владельца карточки. Повторный вызов триггер не плодит."""
    if (workflow.phase or "") != "done" or workflow_is_deleted(workflow):
        return
    user = db.get(AppUser, workflow.user_id)
    fio = (user.fio if user is not None else "") or ""
    if not _person_for_daily_kpi(workflow.user_id, fio):
        return
    local = dict(workflow.local_run or {})
    local.pop("run_on_server", None)
    draft = kpi_launch_schedule_draft(fio)
    current = local.get("schedule_draft") if isinstance(local.get("schedule_draft"), dict) else None
    if current == draft and _kpi_daily_trigger_ready(db, workflow.id, workflow.user_id, draft):
        if workflow.local_run != local:
            workflow.local_run = local
            flag_modified(workflow, "local_run")
            db.commit()
        return
    local["schedule_draft"] = draft
    workflow.local_run = local
    flag_modified(workflow, "local_run")
    try:
        sync_recurring_triggers_from_draft(db, user_id=workflow.user_id, workflow=workflow)
    except Exception:
        logger.exception("KPI daily schedule sync failed wf=%s", workflow.id)
        db.rollback()


def _kpi_daily_trigger_ready(db: Session, workflow_id: str, user_id: str, draft: dict) -> bool:
    message = ""
    triggers = draft.get("triggers") if isinstance(draft.get("triggers"), list) else []
    if triggers and isinstance(triggers[0], dict):
        message = str(triggers[0].get("message") or "")
    clock = KPI_DAILY_CLOCK
    hour, minute = (int(part) for part in clock.split(":"))
    minutes = hour * 60 + minute
    row = db.execute(
        select(AgentTrigger.id).where(
            AgentTrigger.owner_user_id == user_id,
            AgentTrigger.workflow_id == workflow_id,
            AgentTrigger.enabled.is_(True),
            AgentTrigger.interval_seconds == 86400,
            AgentTrigger.window_start_min == minutes,
            AgentTrigger.window_end_min == minutes,
            AgentTrigger.message == message,
        )
    ).scalar_one_or_none()
    return row is not None


def ensure_kpi_launch_agent(db: Session, *, user_id: str) -> Workflow | None:
    """Личная карточка «Запуск модулей KPI» уже есть у пользователя, без библиотеки.

    Агент один на всех: копия оригинала создаётся сама. Человек её не добавляет.
    """
    owner = (user_id or "").strip()
    if not owner:
        return None
    existing = _connected_kpi_launch(db, owner)
    if existing is not None:
        ensure_kpi_launch_schedule(db, existing)
        return existing
    src = _canonical_kpi_launch(db)
    if src is None or src.user_id == owner:
        return src if src is not None and src.user_id == owner else None

    local = copy.deepcopy(src.local_run or {})
    if not isinstance(local, dict):
        local = {}
    local["library_source_id"] = src.id
    local["published"] = True
    local["status"] = "published"
    local["phase"] = "done"
    row = Workflow(
        id=str(uuid4()),
        user_id=owner,
        title=(src.title or "Запуск модулей KPI").strip(),
        phase="done",
        notes=src.notes or f"platform:{KPI_LAUNCH_PLATFORM_ID}",
        document_name=src.document_name or "",
        document_text=src.document_text or "",
        plan_json=copy.deepcopy(src.plan_json or {}),
        attachments_meta=copy.deepcopy(src.attachments_meta or []),
        local_run=local,
        last_result=src.last_result or "",
    )
    db.add(row)
    db.flush()
    _copy_files(db, src_id=src.id, dst_id=row.id)
    flag_modified(row, "local_run")
    db.commit()
    db.refresh(row)
    ensure_kpi_launch_schedule(db, row)
    logger.info("KPI launch agent connected user=%s source=%s -> %s", owner, src.id, row.id)
    return row
