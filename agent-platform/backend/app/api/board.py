"""Лист ИИ-агентов для окна Оркестратора: чтение с ожиданием изменений, страницы областей, данные сервисов.

Менять плитки и области можно только инструментами board.* из запуска агента; здесь — чтение и то,
что приходит от самих областей: данные от сервиса агента, его вызовы инструментов чтения и ошибки
скрипта из фрейма.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.board import frame
from app.board.core import BoardError
from app.board.live import board, supervisor
from app.board.repo import BoardUnavailable
from app.board.services import TOOL_CALLS_PER_MINUTE, service_may_call
from app.tools.invoke import ToolCallResult, invoke_tool
from app.tools.registry import get_tool

router = APIRouter(prefix="/board")

WAIT_LIMIT_S = 30.0
POLL_S = 0.4


class AreaData(BaseModel):
    data: Any = None


class FrameError(BaseModel):
    message: str = ""


class ServiceToolCall(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, BoardError):
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    return HTTPException(status_code=503, detail=str(exc))


@router.get("")
async def get_board(rev: int = 0, wait: float = 0) -> dict[str, Any]:
    """Лист целиком. rev и wait — ждать до wait секунд, пока лист не изменится."""
    deadline = asyncio.get_running_loop().time() + min(max(wait, 0.0), WAIT_LIMIT_S)
    while rev and board.rev == rev and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(POLL_S)
    try:
        return await run_in_threadpool(board.view)
    except (BoardError, BoardUnavailable) as exc:
        raise _http(exc) from exc


@router.get("/areas/{area_id}/frame", response_class=HTMLResponse)
async def get_frame(area_id: str) -> HTMLResponse:
    try:
        area = await run_in_threadpool(board.area_by_id, area_id)
    except (BoardError, BoardUnavailable) as exc:
        raise _http(exc) from exc
    port = frame.service_port(supervisor.state(area))
    return HTMLResponse(
        frame.page(area, port),
        headers={"Content-Security-Policy": frame.policy(port), "Cache-Control": "no-store"},
    )


@router.post("/areas/{area_id}/data")
async def post_area_data(area_id: str, body: AreaData, x_board_token: str = Header(default="")) -> dict[str, Any]:
    """Сервис агента пишет данные своей области: токен — из его окружения BOARD_TOKEN."""
    if not supervisor.check_token(area_id, x_board_token):
        raise HTTPException(status_code=403, detail="Данные области пишет только её сервис: нужен X-Board-Token")
    try:
        return await run_in_threadpool(board.set_data, area_id, body.data)
    except (BoardError, BoardUnavailable) as exc:
        raise _http(exc) from exc


@router.post("/areas/{area_id}/tools/{name}")
async def post_service_tool(
    area_id: str, name: str, body: ServiceToolCall, x_board_token: str = Header(default="")
) -> ToolCallResult:
    """Сервис агента читает 1С, почту и другие источники сам, без запуска агента: токен — его BOARD_TOKEN."""
    if not supervisor.check_token(area_id, x_board_token):
        raise HTTPException(status_code=403, detail="Инструменты вызывает только сервис области: нужен X-Board-Token")
    spec = get_tool(name)
    if spec is None or not service_may_call(spec):
        raise HTTPException(
            status_code=403,
            detail=f"Сервису области доступны только инструменты чтения 1С, почты и других источников: {name} не из них",
        )
    if not supervisor.allow_tool_call(area_id):
        raise HTTPException(status_code=429, detail=f"Не чаще {TOOL_CALLS_PER_MINUTE} вызовов в минуту")
    return await invoke_tool(name, body.arguments)


@router.post("/areas/{area_id}/errors")
async def post_frame_error(area_id: str, body: FrameError) -> dict[str, bool]:
    try:
        await run_in_threadpool(board.note_frame_error, area_id, body.message)
    except (BoardError, BoardUnavailable) as exc:
        raise _http(exc) from exc
    return {"ok": True}
