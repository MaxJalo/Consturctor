"""«Видео экрана»: наблюдение без вопросов — запись, расшифровка, бизнес-процессы.

Страница работает от имени вошедшего сотрудника. Записывающее приложение присылает
фрагменты с ключом наблюдения (X-Screen-Watch-Key): запись продолжается после перезагрузки
компьютера, даже пока сотрудник ещё не вошёл в Конструктор.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.jwt import AuthContext
from app.db.session import get_db
from app.services.screen_watch import analyst, campaigns, documents, transcribe
from app.services.server_agents import access_advisor

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/screen-watch", tags=["screen-watch"])


class StartBody(BaseModel):
    days: int = 0
    # «Прочее»: последний день записи, YYYY-MM-DD. Тогда days не нужен.
    until: str = ""


class DayBody(BaseModel):
    day: str


class RestBody(BaseModel):
    resting: bool
    # День по часам компьютера сотрудника.
    day: str = ""


class PauseBody(BaseModel):
    paused: bool
    # Когда нажали — по часам компьютера (мс). Без связи нажатие доходит позже.
    at: int | None = None
    day: str = ""
    time: str = ""
    # Куда отлучается. Можно не заполнять.
    comment: str = ""


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, campaigns.WatchError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc).strip("'\""))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=401, detail=str(exc))
    logger.exception("screen watch failed")
    return HTTPException(status_code=500, detail="Не удалось выполнить действие наблюдения")


def _readiness() -> dict[str, Any]:
    return {"gemini": transcribe.available(), "agent": access_advisor.runner_problem() or ""}


def _out(db: Session, row: Any) -> dict[str, Any]:
    return {**campaigns.state_out(db, row), "documents": documents.state_out(db, row)}


@router.get("")
def get_state(auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    row = campaigns.latest_for(db, auth.user_id)
    if row is not None:
        documents.settle(db, row)
    return {"campaign": _out(db, row) if row else None, "ready": _readiness()}


@router.post("/campaigns")
def start_campaign(
    body: StartBody, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        row, key = campaigns.create(db, auth, body.days, body.until)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row), "key": key, "ready": _readiness()}


@router.post("/campaigns/{campaign_id}/key")
def recorder_key(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Новый ключ — включить запись на этом компьютере. Прежний ключ перестаёт действовать."""
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        key = campaigns.reissue_key(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row), "key": key}


@router.post("/campaigns/{campaign_id}/stop")
def stop_campaign(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        campaigns.stop(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row)}


@router.post("/campaigns/{campaign_id}/finish")
def finish_campaign(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """«Создать регламент сейчас»: запись завершается, ИИ разбирает бизнес-процессы."""
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        campaigns.finish(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    analyst.analyze_soon(campaign_id)
    return {"campaign": _out(db, row)}


@router.post("/campaigns/{campaign_id}/rest")
def rest_campaign(
    campaign_id: str,
    body: RestBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Остановить запись до завтра со страницы, когда запись идёт на другом компьютере."""
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        campaigns.set_rest(db, row, body.resting, body.day)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row)}


@router.post("/campaigns/{campaign_id}/pause")
def pause_campaign(
    campaign_id: str,
    body: PauseBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Пауза со страницы, когда запись идёт на другом компьютере: тот подхватит её при следующей сверке."""
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        campaigns.set_paused(
            db, row, body.paused, source="page", day=body.day, local_time=body.time, comment=body.comment
        )
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row)}


@router.post("/campaigns/{campaign_id}/analyze")
def analyze_campaign(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """«Разобрать сейчас» — новые фрагменты. Если новых нет — «Разобрать заново»: все расшифровки с нуля.

    После разбора инструкции и регламент собираются заново сами — и посреди наблюдения, по тому, что уже записано.
    """
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
    except Exception as exc:
        raise _fail(exc) from None
    problem = access_advisor.runner_problem()
    if problem:
        raise HTTPException(status_code=400, detail=f"Агент процессов недоступен: {problem}")
    fresh = not analyst.has_news(db, campaign_id)
    try:
        if fresh:
            analyst.rebuild(db, row)
        else:
            documents.discard(db, row)
            db.commit()
    except Exception as exc:
        raise _fail(exc) from None
    analyst.analyze_soon(campaign_id, fresh=fresh)
    return {"ok": True, "fresh": fresh}


@router.post("/campaigns/{campaign_id}/documents")
def build_documents(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """«Далее»: инструкции по процессам и регламент. Только после всего выбранного периода."""
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        documents.start(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row)}


_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/campaigns/{campaign_id}/documents/{document_id}.docx")
def document_docx(
    campaign_id: str,
    document_id: str,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        path = documents.document_file(db, row, document_id)
    except Exception as exc:
        raise _fail(exc) from None
    return FileResponse(path, media_type=_DOCX, filename=path.name)


@router.post("/recorder/day")
def recorder_day(
    body: DayBody,
    key: str = Header(default="", alias="X-Screen-Watch-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        row = campaigns.by_key(db, key)
        return campaigns.start_day(db, row, body.day)
    except Exception as exc:
        raise _fail(exc) from None


@router.post("/recorder/pause")
def recorder_pause(
    body: PauseBody,
    key: str = Header(default="", alias="X-Screen-Watch-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        row = campaigns.by_key(db, key)
        return campaigns.set_paused(
            db,
            row,
            body.paused,
            source="recorder",
            at_ms=body.at,
            day=body.day,
            local_time=body.time,
            comment=body.comment,
        )
    except Exception as exc:
        raise _fail(exc) from None


@router.post("/recorder/stop")
def recorder_stop(
    key: str = Header(default="", alias="X-Screen-Watch-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Остановить наблюдение из трея — без входа в Конструктор."""
    try:
        row = campaigns.by_key(db, key)
        campaigns.stop(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    return {"finished": True}


@router.post("/recorder/finish")
def recorder_finish(
    key: str = Header(default="", alias="X-Screen-Watch-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """«Создать регламент сейчас» из трея или плашки — без входа в Конструктор."""
    try:
        row = campaigns.by_key(db, key)
        campaigns.finish(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    analyst.analyze_soon(row.id)
    return {"finished": True}


@router.post("/recorder/rest")
def recorder_rest(
    body: RestBody,
    key: str = Header(default="", alias="X-Screen-Watch-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        row = campaigns.by_key(db, key)
        return campaigns.set_rest(db, row, body.resting, body.day)
    except Exception as exc:
        raise _fail(exc) from None


@router.post("/recorder/fragments")
async def recorder_fragment(
    video: UploadFile = File(...),
    meta: str = Form(...),
    key: str = Header(default="", alias="X-Screen-Watch-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        info = json.loads(meta)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Неверные сведения о фрагменте") from None
    if not isinstance(info, dict):
        raise HTTPException(status_code=400, detail="Неверные сведения о фрагменте")
    data = await video.read(campaigns.MAX_FRAGMENT_BYTES + 1)

    def save() -> dict[str, Any]:
        row = campaigns.by_key(db, key)
        return campaigns.accept_fragment(
            db,
            row,
            day=str(info.get("day") or ""),
            local_time=str(info.get("time") or ""),
            started_ms=int(info.get("startedAt") or 0),
            duration_ms=int(info.get("durationMs") or 0),
            mime=str(info.get("mime") or video.content_type or "video/webm"),
            data=data,
            events=info.get("events"),
        )

    try:
        return await run_in_threadpool(save)
    except Exception as exc:
        raise _fail(exc) from None
