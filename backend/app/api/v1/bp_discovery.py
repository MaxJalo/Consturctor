"""Анализ бизнес-процессов пользователя: документы → процессы → паспорт → пробелы → наблюдение."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.config import settings
from app.core.jwt import AuthContext, validate_token
from app.services.bp_discovery.cursor_runner import CursorRunError
from app.services.bp_discovery.extract import SUPPORTED_SUFFIXES
from app.services.bp_discovery.pipeline import PipelineError, source_files
from app.services.bp_discovery.schema import DOC_TYPES, PASSPORT_FIELDS, public_schema
from app.services.bp_discovery.store import readable_name
from app.services.sessions import is_current_session

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/bp", tags=["bp-discovery"])

MAX_UPLOAD = 60 * 1024 * 1024
MAX_CHUNK = 32 * 1024 * 1024
GOOGLE_LIVE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)


def _svc():
    from app.services.bp_discovery import service

    return service


def _user(auth: AuthContext) -> str:
    svc = _svc()
    project = svc.store.get(auth.user_id)
    if (auth.fio and project.get("fio") != auth.fio) or (auth.position and project.get("position") != auth.position):
        svc.store.set_profile(auth.user_id, auth.fio, auth.position)
    return auth.user_id


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, (PipelineError, CursorRunError, ValueError)):
        return HTTPException(status_code=400, detail=str(exc).strip("'\""))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc).strip("'\""))
    logger.exception("bp discovery failed")
    return HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


async def _call(func, *args, **kwargs):
    try:
        return await run_in_threadpool(func, *args, **kwargs)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


class SdkEventIn(BaseModel):
    sessionId: str = ""
    event: dict[str, Any] = Field(default_factory=dict)


@router.get("/sdk/workspace")
def sdk_workspace(
    background: BackgroundTasks,
    auth: AuthContext = Depends(get_current_user),
) -> FileResponse:
    """Рабочая папка пользователя для агента, которого Constructor запускает у себя."""
    from app.services.bp_discovery.desktop_sdk import zip_workspace

    archive = zip_workspace(_svc().store.workspace_dir(_user(auth)))
    background.add_task(archive.unlink, missing_ok=True)
    return FileResponse(archive, media_type="application/zip", filename="workspace.zip")


@router.post("/sdk/events")
def sdk_event(body: SdkEventIn, auth: AuthContext = Depends(get_current_user)) -> dict[str, bool]:
    from app.services.bp_discovery.desktop_sdk import desktop_sdk

    session_id = (body.sessionId or "").strip()
    if not session_id or not isinstance(body.event, dict) or not body.event:
        raise HTTPException(status_code=400, detail="Нет события агента")
    desktop_sdk.submit(auth.user_id, session_id, body.event)
    return {"ok": True}


# ----- payloads for the client -----


def _doc_view(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": doc["id"],
        "name": doc.get("name") or "",
        "status": doc.get("status") or "",
        "error": doc.get("error") or "",
        "type": doc.get("type") or "",
        "typeLabel": DOC_TYPES.get(doc.get("type") or "", "") if doc.get("analyzed") else "",
        "title": doc.get("title") or "",
        "number": doc.get("number") or "",
        "summary": doc.get("summary") or "",
        "chars": int(doc.get("chars") or 0),
        "pages": doc.get("pages"),
        "analyzed": bool(doc.get("analyzed")),
    }


def _process_card(
    process: dict[str, Any], busy: bool, live: str, documents: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    disc = process.get("discovery") or {}
    passport = process.get("passport") or {}
    sessions = disc.get("sessions") or []
    instruction = disc.get("instruction") or {}
    return {
        "id": process["id"],
        "code": process.get("code") or "",
        "name": process.get("name") or "",
        "category": process.get("category") or "",
        "summary": process.get("summary") or "",
        "trigger": process.get("trigger") or "",
        "result": process.get("result") or "",
        "automation": process.get("automation") or "",
        "sources": source_files(process, documents or []),
        "passportStatus": passport.get("status") or "empty",
        "hasPassport": bool(passport.get("fields")),
        "recordings": sum(1 for s in sessions if s.get("status") != "recording"),
        "gapsStatus": disc.get("gaps_status") or "",
        "gaps": len(disc.get("gaps") or []),
        "openGaps": sum(1 for g in disc.get("gaps") or [] if g.get("status") in {"open", "partial"}),
        "instructionStatus": disc.get("instruction_status") or "",
        "hasInstruction": bool(instruction.get("markdown")),
        "hasAgent": bool((disc.get("agent") or {}).get("session_id")),
        "busy": busy,
        "liveSession": live,
    }


def _state(user_id: str) -> dict[str, Any]:
    svc = _svc()
    project = svc.pipeline.snapshot(user_id)
    return {
        "version": svc.bus.version(user_id),
        "fio": project.get("fio") or "",
        "position": project.get("position") or "",
        "status": project.get("status") or "idle",
        "stage": project.get("stage") or "",
        "error": project.get("error") or "",
        "busy": project.get("busy") or "",
        "activity": svc.bus.activity(user_id).get("", ""),
        "documents": [_doc_view(doc) for doc in project["documents"]],
        "processes": [
            _process_card(
                process,
                svc.discovery.busy_task(user_id, process["id"]),
                svc.discovery.live_session(user_id, process["id"]),
                project["documents"],
            )
            for process in project["processes"]
        ],
        "log": (project.get("log") or [])[-30:],
        "hasGemini": bool(settings.gemini_api_key.strip()),
    }


def _process_view(user_id: str, process_id: str) -> dict[str, Any]:
    svc = _svc()
    project = svc.pipeline.snapshot(user_id)
    process = next((p for p in project["processes"] if p["id"] == process_id), None)
    if process is None:
        raise HTTPException(status_code=404, detail="Процесс не найден")
    disc = process.get("discovery") or {}
    instruction = dict(disc.get("instruction") or {})
    instruction.pop("md", None)
    instruction.pop("docx", None)
    if instruction:
        instruction["approved"] = bool(instruction["approved"]) if "approved" in instruction else bool(instruction.get("markdown"))
    return {
        "version": svc.bus.version(user_id),
        "card": _process_card(
            process,
            svc.discovery.busy_task(user_id, process_id),
            svc.discovery.live_session(user_id, process_id),
            project["documents"],
        ),
        "regulationSections": process.get("regulation_sections") or "",
        "relatedDocs": process.get("related_docs") or [],
        "passport": process.get("passport") or {},
        "discovery": {
            "summary": disc.get("summary") or "",
            "steps": disc.get("steps") or [],
            "gaps": disc.get("gaps") or [],
            "gapsStatus": disc.get("gaps_status") or "",
            "gapsError": disc.get("gaps_error") or "",
            "questions": disc.get("questions") or [],
            "items": disc.get("items") or [],
            "model": disc.get("model"),
            "modelStatus": disc.get("model_status") or "",
            "modelError": disc.get("model_error") or "",
            "modelApplied": disc.get("model_applied") or "",
            "instruction": instruction or None,
            "instructionStatus": disc.get("instruction_status") or "",
            "instructionError": disc.get("instruction_error") or "",
            "cardStatus": disc.get("card_status") or "from_regulation",
            "documented": disc.get("documented") or [],
            "actual": disc.get("actual") or [],
            "proposed": disc.get("proposed") or [],
            "branches": disc.get("branches") or [],
            "proposals": disc.get("proposals") or [],
            "compliance": disc.get("compliance") or [],
            "journal": (disc.get("journal") or [])[-40:],
            "agent": (
                {"sessionId": agent.get("session_id") or "", "agentId": agent.get("agent_id") or "", "created": agent.get("created") or ""}
                if (agent := disc.get("agent"))
                else None
            ),
        },
        "recordings": svc.store.recordings(user_id, process_id),
        "activity": svc.bus.activity(user_id).get(process_id, ""),
        "hasGemini": bool(settings.gemini_api_key.strip()),
    }


# ----- state and documents -----


@router.get("/schema")
def get_schema(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    return {**public_schema(), "fields": PASSPORT_FIELDS}


@router.get("/state")
async def get_state(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    return await _call(_state, user_id)


@router.get("/version")
def get_version(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    svc = _svc()
    return {"version": svc.bus.version(auth.user_id), "activity": svc.bus.activity(auth.user_id)}


@router.post("/documents")
async def upload_document(
    file: UploadFile = File(...),
    filename: str = Form(""),
    auth: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    # Electron кодирует кириллицу в имени файла multipart и обрезает его; отдельное поле приходит как есть.
    name = readable_name(filename or file.filename or "document")
    if Path(name).suffix.lower() not in SUPPORTED_SUFFIXES:
        raise HTTPException(status_code=400, detail=f"{name}: формат не поддерживается")
    folder = Path(tempfile.mkdtemp(prefix="bpup-"))
    try:
        dest = folder / name
        size = 0
        with dest.open("wb") as handle:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(status_code=413, detail=f"{name}: файл больше 60 МБ")
                handle.write(chunk)
        svc = _svc()
        if svc.pipeline.is_busy(user_id):
            raise HTTPException(status_code=409, detail="Идёт анализ — дождитесь окончания")
        await _call(svc.pipeline.add_documents, user_id, [str(dest)])
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return await _call(_state, user_id)


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    svc = _svc()
    if svc.pipeline.is_busy(user_id):
        raise HTTPException(status_code=409, detail="Идёт анализ — дождитесь окончания")
    await _call(svc.pipeline.remove_document, user_id, doc_id)
    return await _call(_state, user_id)


@router.post("/analyze")
async def analyze(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().pipeline.start_analysis, user_id, auth.position)
    return await _call(_state, user_id)


@router.post("/analyze/stop")
async def analyze_stop(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    _svc().pipeline.stop(auth.user_id)
    return await _call(_state, auth.user_id)


class MergeBody(BaseModel):
    into: str = ""
    ids: list[str] = Field(default_factory=list)


class ReshapeBody(BaseModel):
    merges: list[MergeBody] = Field(default_factory=list)
    splits: list[str] = Field(default_factory=list)


@router.post("/reshape")
async def reshape(body: ReshapeBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(
        _svc().pipeline.start_reshape,
        user_id,
        [item.model_dump() for item in body.merges],
        body.splits,
    )
    return await _call(_state, user_id)


# ----- processes -----


@router.delete("/processes/{process_id}")
async def delete_process(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().pipeline.delete_process, user_id, process_id)
    return await _call(_state, user_id)


@router.get("/processes/{process_id}")
async def get_process(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    return await _call(_process_view, user_id, process_id)


@router.post("/processes/{process_id}/open")
async def open_process(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.open_process, user_id, process_id)
    return await _call(_process_view, user_id, process_id)


def _background(func, *args) -> None:
    import threading

    def run() -> None:
        try:
            func(*args)
        except Exception:  # noqa: BLE001
            logger.warning("bp background task failed", exc_info=True)

    threading.Thread(target=run, daemon=True).start()


@router.post("/processes/{process_id}/gaps")
async def find_gaps(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    svc = _svc()
    if svc.discovery.busy_task(user_id, process_id):
        raise HTTPException(status_code=409, detail="Агент уже работает над этим процессом")
    await _call(svc.discovery._process, user_id, process_id)
    _background(svc.discovery.find_gaps, user_id, process_id)
    return await _call(_process_view, user_id, process_id)


@router.post("/processes/{process_id}/passport")
async def refill_passport(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    svc = _svc()
    if svc.discovery.busy_task(user_id, process_id):
        raise HTTPException(status_code=409, detail="Агент уже работает над этим процессом")
    svc.pipeline._set_passport(user_id, process_id, status="queued")
    _background(svc.discovery._prepare_process, user_id, process_id, True)
    return await _call(_process_view, user_id, process_id)


@router.post("/processes/{process_id}/synthesize")
async def synthesize(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    _background(_svc().discovery.synthesize, user_id, process_id)
    return await _call(_process_view, user_id, process_id)


@router.post("/processes/{process_id}/apply-model")
async def apply_model(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.apply_model, user_id, process_id)
    return await _call(_process_view, user_id, process_id)


@router.post("/processes/{process_id}/instruction")
async def build_instruction(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.build_instruction, user_id, process_id)
    return await _call(_process_view, user_id, process_id)


class ProposalDecision(BaseModel):
    action: str


@router.post("/processes/{process_id}/proposals/{proposal_id}")
async def decide_proposal(
    process_id: str, proposal_id: str, body: ProposalDecision, auth: AuthContext = Depends(get_current_user)
) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.decide_proposal, user_id, process_id, proposal_id, body.action)
    return await _call(_process_view, user_id, process_id)


@router.get("/processes/{process_id}/agent-task")
async def agent_task(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    return await _call(_svc().discovery.agent_task, user_id, process_id)


class AgentLinkBody(BaseModel):
    session_id: str
    agent_id: str = ""


@router.post("/processes/{process_id}/agent")
async def link_agent(process_id: str, body: AgentLinkBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.link_agent, user_id, process_id, body.session_id.strip(), body.agent_id.strip())
    return await _call(_process_view, user_id, process_id)


@router.post("/processes/{process_id}/stop")
async def stop_task(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    _svc().discovery.stop_task(auth.user_id, process_id)
    return await _call(_process_view, auth.user_id, process_id)


class ReviewBody(BaseModel):
    action: str


@router.post("/processes/{process_id}/items/{item_id}")
async def review_item(
    process_id: str, item_id: str, body: ReviewBody, auth: AuthContext = Depends(get_current_user)
) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.review_item, user_id, process_id, item_id, body.action)
    return await _call(_process_view, user_id, process_id)


class GapStatusBody(BaseModel):
    status: str


@router.post("/processes/{process_id}/gaps/{gap_id}")
async def set_gap_status(
    process_id: str, gap_id: str, body: GapStatusBody, auth: AuthContext = Depends(get_current_user)
) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    await _call(_svc().discovery.set_gap_status, user_id, process_id, gap_id, body.status)
    return await _call(_process_view, user_id, process_id)


def _file_name(code: str, prefix: str, ext: str) -> str:
    safe = re.sub(r"[^0-9A-Za-zА-Яа-я_-]+", "_", code or "process").strip("_") or "process"
    return f"{prefix}_{safe}.{ext}"


@router.get("/processes/{process_id}/instruction.docx")
async def instruction_docx(process_id: str, auth: AuthContext = Depends(get_current_user)) -> FileResponse:
    svc = _svc()
    process = await _call(svc.discovery._process, auth.user_id, process_id)
    info = (process.get("discovery") or {}).get("instruction") or {}
    path = Path(str(info.get("docx") or ""))
    if info.get("approved") is False or not info.get("docx") or not path.is_file():
        raise HTTPException(status_code=404, detail="Утверждённой версии регламента ещё нет")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=_file_name(process.get("code") or "", "Инструкция", "docx"),
    )


@router.get("/processes/{process_id}/passport.docx")
async def passport_docx(process_id: str, auth: AuthContext = Depends(get_current_user)) -> FileResponse:
    from app.services.bp_discovery.export import export_docx

    svc = _svc()
    project = await _call(svc.store.snapshot, auth.user_id)
    process = next((p for p in project["processes"] if p["id"] == process_id), None)
    if process is None or not (process.get("passport") or {}).get("fields"):
        raise HTTPException(status_code=404, detail="Паспорт ещё не заполнен")
    dest = svc.store.output_dir(auth.user_id) / f"passport-{uuid.uuid4().hex[:8]}.docx"
    await _call(export_docx, project, dest, [process_id])
    return FileResponse(
        dest,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=_file_name(process.get("code") or "", "Паспорт", "docx"),
    )


# ----- observation session -----


@router.post("/processes/{process_id}/sessions")
async def start_session(process_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    user_id = await _call(_user, auth)
    if not settings.gemini_api_key.strip():
        raise HTTPException(status_code=400, detail="На сервере не задан GEMINI_API_KEY — наблюдение недоступно")
    svc = _svc()
    result = await _call(svc.discovery.start_session, user_id, process_id, "", find_gaps=True, remote=True)
    result.pop("video", None)
    result.pop("frames", None)
    return result


def _session_folder(user_id: str, session_id: str) -> Path:
    svc = _svc()
    live = svc.discovery._live.get(session_id)
    if live is None or live.project_id != user_id:
        raise HTTPException(status_code=404, detail="Сеанс наблюдения уже завершён")
    live.touched_ms = int(__import__("time").time() * 1000)
    return live.folder


def _append_chunk(user_id: str, session_id: str, data: bytes) -> int:
    from sqlalchemy import update

    from app.db.session import SessionLocal
    from app.models.bp_discovery import BpRecording

    folder = _session_folder(user_id, session_id)
    video = folder / "screen.webm"
    with video.open("ab") as handle:
        handle.write(data)
    size = video.stat().st_size
    with SessionLocal() as db:
        db.execute(
            update(BpRecording)
            .where(BpRecording.id == session_id, BpRecording.user_id == user_id)
            .values(bytes=size, video_path=str(video))
        )
        db.commit()
    return size


@router.post("/sessions/{session_id}/chunk")
async def session_chunk(session_id: str, request: Request, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    data = await request.body()
    if len(data) > MAX_CHUNK:
        raise HTTPException(status_code=413, detail="Кусок видео слишком большой")
    size = await _call(_append_chunk, auth.user_id, session_id, data)
    return {"bytes": size}


def _save_frame(user_id: str, session_id: str, name: str, data: bytes) -> str:
    folder = _session_folder(user_id, session_id) / "frames"
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.-]+", "_", name or "frame")[:80] or "frame"
    (folder / f"{safe}.jpg").write_bytes(data)
    return safe


@router.post("/sessions/{session_id}/frame")
async def session_frame(
    session_id: str, request: Request, name: str = Query(""), auth: AuthContext = Depends(get_current_user)
) -> dict[str, Any]:
    data = await request.body()
    saved = await _call(_save_frame, auth.user_id, session_id, name, data)
    return {"name": saved}


def _owned(user_id: str, session_id: str) -> None:
    _session_folder(user_id, session_id)


def _frame_path(user_id: str, session_id: str, name: str) -> str:
    if not name:
        return ""
    safe = re.sub(r"[^\w.-]+", "_", name)[:80]
    path = _session_folder(user_id, session_id) / "frames" / f"{safe}.jpg"
    return str(path) if path.is_file() else ""


class RecordingBody(BaseModel):
    startedMs: int = 0


@router.post("/sessions/{session_id}/recording")
async def session_recording(session_id: str, body: RecordingBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.recording_started, session_id, body.startedMs)


class ScreenBody(BaseModel):
    frame: str = ""
    changedMs: int = 0


@router.post("/sessions/{session_id}/screen")
async def session_screen(session_id: str, body: ScreenBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.screen, session_id, body.frame, body.changedMs)


class ActionsBody(BaseModel):
    sentAt: int = 0
    events: list[dict[str, Any]] = Field(default_factory=list)
    lastActionMs: int = 0
    lastKeyMs: int = 0
    available: bool = False
    uia: bool = False


@router.post("/sessions/{session_id}/actions")
async def session_actions(session_id: str, body: ActionsBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(
        _svc().discovery.accept_actions,
        session_id,
        sent_at=body.sentAt,
        events=body.events[:40],
        last_action_ms=body.lastActionMs,
        last_key_ms=body.lastKeyMs,
        available=body.available,
        uia=body.uia,
    )


class ToolBody(BaseModel):
    name: str
    args: dict[str, Any] = {}


@router.post("/sessions/{session_id}/tool")
async def session_tool(session_id: str, body: ToolBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.tool, session_id, body.name, body.args)


class UtterBody(BaseModel):
    text: str
    via: str = "text"
    questionId: str = ""
    final: bool = False


@router.post("/sessions/{session_id}/utter")
async def session_utter(session_id: str, body: UtterBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.interviewer.utter, session_id, body.text, body.via, body.questionId, body.final)


class ConfirmBody(BaseModel):
    questionId: str
    verdict: str
    text: str = ""


@router.post("/sessions/{session_id}/confirm")
async def session_confirm(session_id: str, body: ConfirmBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.confirm, session_id, body.questionId, body.verdict, body.text)


class SkipBody(BaseModel):
    questionId: str
    reason: str = ""


@router.post("/sessions/{session_id}/skip")
async def session_skip(session_id: str, body: SkipBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.skip, session_id, body.questionId, body.reason)


class DemoStartBody(BaseModel):
    questionId: str = ""
    frame: str = ""
    text: str = ""


@router.post("/sessions/{session_id}/demo-start")
async def session_demo_start(session_id: str, body: DemoStartBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    frame = await _call(_frame_path, auth.user_id, session_id, body.frame)
    return await _call(_svc().discovery.demo_start, session_id, body.questionId, frame, body.text)


class DemoEndBody(BaseModel):
    frame: str = ""
    speech: str = ""


@router.post("/sessions/{session_id}/demo-end")
async def session_demo_end(session_id: str, body: DemoEndBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    frame = await _call(_frame_path, auth.user_id, session_id, body.frame)
    return await _call(_svc().discovery.demo_end, session_id, frame, body.speech)


@router.post("/sessions/{session_id}/ping")
async def session_ping(session_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/finish")
async def session_finish(session_id: str, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    await _call(_owned, auth.user_id, session_id)
    return await _call(_svc().discovery.finish_session, session_id)


class StopBody(BaseModel):
    videoBytes: int = 0


@router.post("/sessions/{session_id}/stop")
async def session_stop(session_id: str, body: StopBody, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    svc = _svc()
    live = svc.discovery._live.get(session_id)
    if live is not None and live.project_id != auth.user_id:
        raise HTTPException(status_code=404, detail="Сеанс не найден")
    video_bytes = body.videoBytes
    if live is not None:
        try:
            video_bytes = max(video_bytes, (live.folder / "screen.webm").stat().st_size)
        except OSError:
            pass
    return await _call(svc.discovery.stop_session, session_id, video_bytes)


@router.get("/sessions/{session_id}/events")
def session_events(session_id: str, since: int = 0, auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    svc = _svc()
    last, events = svc.bus.since(auth.user_id, since, session_id)
    return {
        "seq": last,
        "events": events,
        "alive": bool(svc.discovery._live.get(session_id)),
    }


# ----- media access with a token in the query (video tag, websocket) -----


def _auth_from_token(token: str) -> AuthContext:
    try:
        auth = validate_token(token)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Недействительный токен") from exc
    if not settings.auth_skip_session_lock and not is_current_session(auth.user_id, auth.session_id, client=auth.client):
        raise HTTPException(status_code=401, detail="Сеанс завершён на другом устройстве")
    return auth


def _ranged(path: Path, range_header: str | None, media_type: str) -> Response:
    size = path.stat().st_size
    start, end = 0, size - 1
    status = 200
    if range_header and range_header.startswith("bytes="):
        spec = range_header[6:].split(",")[0].strip()
        first, _, last = spec.partition("-")
        try:
            if first:
                start = int(first)
                end = int(last) if last else size - 1
            elif last:
                start = max(0, size - int(last))
        except ValueError:
            start, end = 0, size - 1
        end = min(end, size - 1)
        if start > end or start >= size:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206
    length = end - start + 1

    def body():
        with path.open("rb") as handle:
            handle.seek(start)
            left = length
            while left > 0:
                chunk = handle.read(min(1024 * 1024, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    headers = {"Accept-Ranges": "bytes", "Content-Length": str(length)}
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(body(), status_code=status, media_type=media_type, headers=headers)


@router.get("/recordings/{recording_id}/video")
async def recording_video(recording_id: str, request: Request, token: str = Query("")) -> Response:
    auth = _auth_from_token(token)
    svc = _svc()
    row = await run_in_threadpool(svc.store.recording, auth.user_id, recording_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    path = svc.store.recordings_dir(auth.user_id) / recording_id / "screen.webm"
    if not path.is_file() or path.stat().st_size == 0:
        raise HTTPException(status_code=404, detail="Видео записи нет")
    # Пока сеанс пишется, файл дописывается — длительность проставится при остановке.
    if svc.discovery._live.get(recording_id) is None:
        from app.services.bp_discovery.webm import ensure_duration

        await run_in_threadpool(ensure_duration, path)
    return _ranged(path, request.headers.get("range"), row.mime or "video/webm")


@router.websocket("/live")
async def live_proxy(websocket: WebSocket, token: str = "") -> None:
    try:
        _auth_from_token(token)
    except HTTPException:
        await websocket.close(code=4401)
        return
    key = settings.gemini_api_key.strip()
    if not key:
        await websocket.close(code=4400)
        return
    await websocket.accept()
    import websockets
    from websockets import exceptions as ws_errors

    rejected = tuple(
        error
        for error in (getattr(ws_errors, "InvalidStatus", None), getattr(ws_errors, "InvalidStatusCode", None))
        if error is not None
    )

    try:
        # Прямое соединение: системный socks://127.0.0.1:10808 websockets не понимает,
        # а до Google 443 с этой машины доходит. 10 с не хватает, пока сервер пишет видео.
        async with websockets.connect(
            f"{GOOGLE_LIVE}?key={key}",
            max_size=None,
            ping_interval=20,
            open_timeout=30,
            proxy=None,
        ) as upstream:

            async def client_to_google() -> None:
                while True:
                    message = await websocket.receive()
                    if message.get("type") == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        await upstream.send(message["bytes"])
                    elif message.get("text") is not None:
                        await upstream.send(message["text"])

            async def google_to_client() -> None:
                async for message in upstream:
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)

            tasks = {asyncio.create_task(client_to_google()), asyncio.create_task(google_to_client())}
            _done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Gemini объясняет отказ (неизвестная модель, неверный setup) в причине закрытия.
            if upstream.close_code and upstream.close_code != 1000:
                await _close_live(websocket, 4000 + upstream.close_code % 1000, upstream.close_reason or "")
                return
    except rejected as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) or getattr(exc, "status_code", "?")
        detail = _google_error(getattr(response, "body", b""))
        logger.warning("Gemini Live handshake rejected: HTTP %s %s", status, detail)
        await _close_live(websocket, 4502, f"Gemini отказал серверу: HTTP {status} {detail}")
        return
    except (OSError, asyncio.TimeoutError) as exc:
        logger.warning("Gemini Live unreachable from server: %s", exc)
        await _close_live(websocket, 4503, "Сервер не достучался до Gemini (сеть)")
        return
    except Exception as exc:  # noqa: BLE001
        logger.info("Gemini Live proxy closed: %s", type(exc).__name__)
    await _close_live(websocket, 1000, "")


def _google_error(body: bytes | None) -> str:
    try:
        error = json.loads(body or b"{}").get("error") or {}
    except ValueError:
        return ""
    return str(error.get("message") or error.get("status") or "")


async def _close_live(websocket: WebSocket, code: int, reason: str) -> None:
    # Причина закрытия WebSocket — не больше 123 байт.
    text = reason.encode()[:123].decode(errors="ignore")
    try:
        await websocket.close(code=code, reason=text)
    except Exception:  # noqa: BLE001
        pass
