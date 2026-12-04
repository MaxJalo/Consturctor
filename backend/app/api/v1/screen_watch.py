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
from app.services.screen_watch import analyst, campaigns, documents, screen_agent, transcribe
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


class AnswersBody(BaseModel):
    message: str = ""
    # «Сформировать агента»: агент пишет инструкцию по тому, что уже есть.
    enough: bool = False


class LinkBody(BaseModel):
    sessionId: str = ""
    agentId: str = ""
    # Платформа агентов не создала сессию — инструкцию можно отправить снова.
    error: str = ""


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
    if row.purpose == campaigns.AGENT:
        return {**campaigns.state_out(db, row), "agent": screen_agent.state_out(row)}
    return {**campaigns.state_out(db, row), "documents": documents.state_out(db, row)}


def _after_finish(row: Any) -> None:
    if row.purpose == campaigns.AGENT:
        screen_agent.kick(row.id)
    else:
        # Сотрудник сам остановил запись — разбор, остановленный неудачами, пробуем снова.
        analyst.analyze_soon(row.id, manual=True)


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
    """«Создать регламент сейчас»: запись завершается, ИИ разбирает бизнес-процессы.

    Запись для ИИ-агента: ИИ разбирает показанный процесс и задаёт вопросы.
    """
    try:
        row = campaigns.owned(db, auth.user_id, campaign_id)
        campaigns.finish(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    _after_finish(row)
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
    analyst.analyze_soon(campaign_id, fresh=fresh, manual=True)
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


@router.get("/agent")
def agent_state(auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    """«Создать ИИ-агента» → «Видео экрана»: последняя запись процесса для агента."""
    row = campaigns.latest_for(db, auth.user_id, campaigns.AGENT)
    if row is not None:
        screen_agent.settle(db, row)
    running = campaigns.active_for(db, auth.user_id)
    blocked = campaigns.BUSY_FOR_AGENT if running is not None and running.purpose != campaigns.AGENT else ""
    return {"campaign": _out(db, row) if row else None, "blocked": blocked, "ready": _readiness()}


@router.post("/agent")
def agent_start(auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Начать запись процесса для ИИ-агента. Пока идёт другая запись экрана, не начинается."""
    try:
        row, key = campaigns.create_for_agent(db, auth)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row), "key": key, "ready": _readiness()}


@router.post("/agent/{campaign_id}/answers")
def agent_answers(
    campaign_id: str,
    body: AnswersBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        row = screen_agent.owned(db, auth.user_id, campaign_id)
        screen_agent.answer(db, row, body.message, enough=body.enough)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row)}


@router.post("/agent/{campaign_id}/retry")
def agent_retry(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        row = screen_agent.owned(db, auth.user_id, campaign_id)
        screen_agent.retry(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    return {"campaign": _out(db, row)}


@router.post("/agent/{campaign_id}/claim")
def agent_claim(
    campaign_id: str, auth: AuthContext = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Инструкция для «Создать ИИ-агента»: страница отправляет её вместо текста задачи."""
    try:
        row = screen_agent.owned(db, auth.user_id, campaign_id)
        return screen_agent.claim(db, row)
    except Exception as exc:
        raise _fail(exc) from None


@router.post("/agent/{campaign_id}/link")
def agent_link(
    campaign_id: str,
    body: LinkBody,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        row = screen_agent.owned(db, auth.user_id, campaign_id)
        screen_agent.link(db, row, session_id=body.sessionId, agent_id=body.agentId, error=body.error)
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
    """«Создать регламент сейчас» (или «Остановить и создать агента») из трея или плашки — без входа в Конструктор."""
    try:
        row = campaigns.by_key(db, key)
        campaigns.finish(db, row)
    except Exception as exc:
        raise _fail(exc) from None
    _after_finish(row)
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
