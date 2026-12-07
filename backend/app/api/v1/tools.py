from __future__ import annotations

import asyncio
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.config import settings
from app.core.jwt import AuthContext
from app.schemas.workflow import WebSearchRequest, WebSearchResponse, WebSearchResultItem
from app.services.imap_tools import ImapToolError, imap_configured, invoke_imap
from app.services.meeting_planner import (
    MEETING_PLANNER_TOOLS,
    MEETING_PLANNER_WRITE_TOOLS,
    invoke_meeting_planner,
)
from app.services.onec_artifacts import ArtifactError, load_artifact_file
from app.services.onec_tools import ONEC_TOOLS, OnecToolError, invoke_onec, odata_configured
from app.services.tool_names import resolve_tool_name
from app.services.gateway_proxy import (
    gateway_proxy_enabled,
    proxy_tool_invoke,
    tool_should_proxy,
)
from app.services.turboproject import (
    TURBOPROJECT_TOOLS,
    TurboProjectError,
    invoke_turboproject,
    turboproject_configured,
)
from app.clients.erp_sql import ErpSqlError, ping as erp_ping

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tools", tags=["tools"])

_TOOLS_WEBSEARCH = (
    Path(__file__).resolve().parents[4] / "tools" / "web_search_tool"
)

_IMAP_TOOLS = frozenset(
    {
        "imap.list_unread",
        "imap.search",
        "imap.fetch_message",
        "imap.fetch_attachments",
    }
)

_TURBOPROJECT_TOOLS = TURBOPROJECT_TOOLS
_USERS_TOOLS = frozenset(
    {
        "users.current",
        "users.subordinates",
        "users.list",
        "notify.send",
        "chat.send_direct",
    }
)
_AUDIO_TOOLS = frozenset(
    {
        "audio.transcribe",
        "audio.transcript",
        "audio.speakers",
        "audio.bind_speakers",
        "audio.propose_speakers",
        "audio.transcript_docx",
    }
)
_KPI_TOOLS = frozenset({"kpi.publish_position_result"})
_PLATFORM_TOOLS = frozenset({"news.publish", "platform.create_task"})
_SERVER_TOOLS = (
    _IMAP_TOOLS
    | ONEC_TOOLS
    | _TURBOPROJECT_TOOLS
    | _USERS_TOOLS
    | _AUDIO_TOOLS
    | _KPI_TOOLS
    | MEETING_PLANNER_TOOLS
    | frozenset({"external_order.case"})
    | _PLATFORM_TOOLS
)


class ToolInvokeBody(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool: str = ""


_INLINE_INVOKE_BASE64_CHARS = 350_000


def _reject_unknown_tool(tool_name: str) -> None:
    raise HTTPException(
        status_code=400,
        detail=(
            f"Инструмент «{tool_name}» через этот endpoint только для "
            "imap.* / onec.* / turboproject. Desktop-tools идут через agent-runs SSE."
        ),
    )


def _artifact_invoke_view(result: dict[str, Any]) -> dict[str, Any]:
    out = dict(result)
    file_id = str(out.get("file_id") or "").strip()
    if file_id:
        out["content_url"] = f"/api/v1/tools/onec-artifacts/{file_id}"
    raw = out.get("content_base64")
    if isinstance(raw, str) and len(raw) > _INLINE_INVOKE_BASE64_CHARS:
        out.pop("content_base64", None)
        out["content_omitted"] = True
    return out


def _dispatch_server_tool(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
) -> dict[str, Any]:
    resolved = resolve_tool_name(tool_name, _SERVER_TOOLS)
    if resolved is None:
        _reject_unknown_tool(tool_name)
        return {}
    tool_name = resolved
    try:
        if tool_name in _IMAP_TOOLS:
            imap_args = dict(arguments or {})
            mail_login = str(imap_args.pop("mail_login", "") or "")
            mail_password = str(imap_args.pop("mail_password", "") or "")
            result = invoke_imap(
                tool_name,
                imap_args,
                user_login=mail_login,
                user_password=mail_password,
                personal=True,
            )
        elif tool_name in _TURBOPROJECT_TOOLS:
            result = invoke_turboproject(tool_name, arguments)
        elif tool_name in _USERS_TOOLS:
            result = _invoke_users_tool(tool_name, arguments, auth)
        elif tool_name in _AUDIO_TOOLS:
            result = _invoke_audio_tool(tool_name, arguments, auth)
        elif tool_name in _KPI_TOOLS:
            result = _invoke_kpi_tool(arguments, auth)
        elif tool_name == "external_order.case":
            from app.services.external_orders import invoke_tool as invoke_external_order

            result = invoke_external_order(arguments, fio=auth.fio or "")
        elif tool_name in _PLATFORM_TOOLS:
            result = _invoke_platform_tool(tool_name, arguments, auth)
        elif tool_name in MEETING_PLANNER_TOOLS:
            if tool_name in MEETING_PLANNER_WRITE_TOOLS:
                _require_meeting_planner_writer(auth)
            result = invoke_meeting_planner(tool_name, arguments)
        else:
            result = invoke_onec(
                tool_name,
                arguments,
                actor_user_id=auth.user_id,
                actor_fio=auth.fio or "",
            )
    except (ImapToolError, OnecToolError, TurboProjectError, ArtifactError, RuntimeError) as exc:
        logger.warning("tool %s failed: %s", tool_name, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if tool_name == "onec.download_artifact" and isinstance(result, dict):
        result = _artifact_invoke_view(result)
    return {"ok": True, "tool": tool_name, "result": result}


def _require_meeting_planner_writer(auth: AuthContext) -> None:
    """Совещания создаются от служебного ящика — только помощнику ПСД и администраторам."""
    from app.services.app_users import is_admin_user
    from app.services.orchestrator.ilchenko import is_ilchenko

    fio = auth.fio or ""
    if is_ilchenko(user_id=auth.user_id, fio=fio) or is_admin_user(fio):
        return
    raise HTTPException(
        status_code=403,
        detail="Создавать совещания в календаре «Совещания» может только помощник ПСД.",
    )


def _ensure_websearch_path() -> None:
    path = str(_TOOLS_WEBSEARCH)
    if path not in sys.path:
        sys.path.insert(0, path)


@router.get("/imap/status")
async def imap_status(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    _ = auth
    configured = bool(settings.imap_host) or imap_configured()
    return {
        "configured": configured,
        "mode": "real" if configured else "stub",
        "personal_mailbox": True,
        "tools": sorted(_IMAP_TOOLS),
    }


@router.get("/turboproject/status")
async def turboproject_status(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    _ = auth
    return {
        "configured": turboproject_configured(),
        "mode": "real" if turboproject_configured() else "stub",
        "tools": sorted(_TURBOPROJECT_TOOLS),
    }


@router.get("/onec/status")
async def onec_status(auth: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    _ = auth
    return {
        "configured": odata_configured(),
        "mode": "real" if odata_configured() else "stub",
        "tools": sorted(ONEC_TOOLS),
    }


# Журналы 1С, полная SOAP-выгрузка задач и тяжёлый odata_get не делят одну очередь.
# Иначе выгрузка на 3–4 минуты и таймаут приказа занимают оба потока, и служебные
# записки не стартуют, пока клиент уже не ждёт.
# Саму выгрузку ДО dok_soap пускает по одной; остальные потоки отдают кеш
# другим пользователям, пока она идёт.
_JOURNAL_EXECUTOR = ThreadPoolExecutor(max_workers=3, thread_name_prefix="tool-journal")
_BULK_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tool-bulk")
_SLOW_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool-slow")
# Прокси на шлюз и проверка SQL 1С длятся минутами. Общий пул asyncio.to_thread
# на этом же процессе обслуживает вход: пока он забит, «Входим…» стоит в очереди.
_GATEWAY_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool-gateway")
_SLOW_TOOLS = frozenset({"onec.docflow_tasks"})
_BULK_TOOLS = frozenset({"onec.odata_get"}) | _IMAP_TOOLS
_READ_COALESCE = _SLOW_TOOLS | _BULK_TOOLS | frozenset(
    {
        "onec.docflow_memos",
        "onec.docflow_memo_card",
        "onec.docflow_assignments",
        "onec.docflow_assignment_card",
        "onec.docflow_protocols",
        "onec.docflow_protocol_card",
        "onec.docflow_payment_requests",
        "onec.docflow_payment_request_card",
        "onec.docflow_forwarding",
        "onec.docflow_forwarding_card",
        "onec.docflow_service_requests",
        "onec.docflow_incentive_orders",
        "onec.docflow_incentive_order_card",
        "onec.docflow_target_card",
        "onec.erp_assignments",
        "onec.incoming_correspondence",
    }
)
_inflight: dict[str, asyncio.Future] = {}
_inflight_guard = asyncio.Lock()


def _bearer_token(request: Request) -> str:
    raw = request.headers.get("Authorization") or ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _executor_for(tool_name: str) -> ThreadPoolExecutor:
    if tool_name in _SLOW_TOOLS:
        return _SLOW_EXECUTOR
    if tool_name in _BULK_TOOLS:
        return _BULK_EXECUTOR
    return _JOURNAL_EXECUTOR


def _read_key(tool_name: str, arguments: dict[str, Any], auth: AuthContext) -> str:
    payload = json.dumps(arguments or {}, sort_keys=True, ensure_ascii=False, default=str)
    return f"{auth.user_id}\n{tool_name}\n{payload}"


def _retrieve_future_error(future: asyncio.Future) -> None:
    if future.cancelled() or not future.done():
        return
    future.exception()


async def _run_on_lane(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
) -> dict[str, Any]:
    return await asyncio.get_running_loop().run_in_executor(
        _executor_for(tool_name),
        _dispatch_server_tool,
        tool_name,
        arguments,
        auth,
    )


async def _run_coalesced(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
) -> dict[str, Any]:
    """Одинаковый читающий вызов одного пользователя выполняется один раз."""
    if tool_name not in _READ_COALESCE:
        return await _run_on_lane(tool_name, arguments, auth)
    key = _read_key(tool_name, arguments, auth)
    async with _inflight_guard:
        existing = _inflight.get(key)
        if existing is not None:
            shared = existing
            owner = False
        else:
            shared = asyncio.get_running_loop().create_future()
            shared.add_done_callback(_retrieve_future_error)
            _inflight[key] = shared
            owner = True
    if not owner:
        result = await asyncio.shield(shared)
        return dict(result) if isinstance(result, dict) else result
    try:
        result = await _run_on_lane(tool_name, arguments, auth)
    except Exception as exc:
        if not shared.done():
            shared.set_exception(exc)
        raise
    else:
        if not shared.done():
            shared.set_result(result)
        return result
    finally:
        async with _inflight_guard:
            if _inflight.get(key) is shared:
                _inflight.pop(key, None)


async def _local_erp_reachable() -> bool:
    try:
        from app.config import settings

        ping_timeout = max(15.0, float(settings.erp_sql_timeout or 45) + 10.0)
        return await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(_GATEWAY_EXECUTOR, erp_ping),
            timeout=ping_timeout,
        )
    except (TimeoutError, ErpSqlError, Exception):
        return False


async def _invoke_with_gateway_fallback(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
    bearer_token: str,
) -> dict[str, Any]:
    # Задачи документооборота закрываются HTTP-сервисом базы ДО на этом сервере.
    # Шлюз ERP этот вызов не выполняет и отвечает 400.
    action = str((arguments or {}).get("action") or "").strip().lower()
    skip_gateway_first = "docflow" in tool_name.lower() or action == "close"
    if skip_gateway_first:
        logger.info("tool %s stays local (docflow)", tool_name)
    proxy_first = (
        not skip_gateway_first
        and gateway_proxy_enabled()
        and tool_should_proxy(tool_name)
        and tool_name.startswith("onec.")
        and not await _local_erp_reachable()
    )
    # Шлюз отвечает до минуты и дольше: синхронный вызов в event loop остановил бы весь backend.
    # Свой пул, не asyncio.to_thread: иначе те же потоки занимает вход.
    if proxy_first and bearer_token:
        try:
            return await asyncio.get_running_loop().run_in_executor(
                _GATEWAY_EXECUTOR,
                partial(
                    proxy_tool_invoke,
                    tool_name=tool_name,
                    arguments=arguments,
                    bearer_token=bearer_token,
                ),
            )
        except HTTPException as prox_exc:
            if prox_exc.status_code not in (401, 403, 503):
                raise

    try:
        return await _run_coalesced(tool_name, arguments, auth)
    except HTTPException as exc:
        if skip_gateway_first:
            logger.warning("local tool %s failed: %s", tool_name, exc.detail)
            raise
        if (
            exc.status_code == 502
            and gateway_proxy_enabled()
            and tool_should_proxy(tool_name)
            and bearer_token
        ):
            return await asyncio.get_running_loop().run_in_executor(
                _GATEWAY_EXECUTOR,
                partial(
                    proxy_tool_invoke,
                    tool_name=tool_name,
                    arguments=arguments,
                    bearer_token=bearer_token,
                ),
            )
        raise


@router.post("/invoke")
async def invoke_named_tool(
    body: ToolInvokeBody,
    request: Request,
    auth: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    name = str(body.tool or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="tool is required")
    return await _invoke_with_gateway_fallback(
        name, body.arguments, auth, _bearer_token(request)
    )


@router.get("/onec-artifacts/{file_id}")
async def download_onec_artifact(
    file_id: str,
    entity: str = "",
    auth: AuthContext = Depends(get_current_user),
) -> Response:
    _ = auth
    try:
        artifact = load_artifact_file(file_id, entity=entity)
    except ArtifactError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    safe_name = Path(artifact.filename).name.encode("ascii", "replace").decode("ascii")
    headers = {
        "Content-Disposition": f'attachment; filename="{safe_name}"',
        "X-Constructor-Filename": safe_name,
        "X-Constructor-File-Id": artifact.file_id,
    }
    return Response(
        content=artifact.content,
        media_type=artifact.content_type or "application/octet-stream",
        headers=headers,
    )


@router.post("/{tool_name}/invoke")
async def invoke_tool(
    tool_name: str,
    body: ToolInvokeBody,
    request: Request,
    auth: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    return await _invoke_with_gateway_fallback(
        tool_name, body.arguments, auth, _bearer_token(request)
    )


def _invoke_audio_tool(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
) -> dict[str, Any]:
    """audio.transcribe для desktop SDK-прокси: user_id из JWT-сессии."""
    from app.services.workflows.cursor_tools import (
        _invoke_audio_transcribe,
        clear_tool_context,
        set_tool_context,
    )

    if tool_name == "audio.transcript":
        from app.services.audio_transcribe import read_transcript

        return read_transcript(
            str(arguments.get("transcript_path") or ""),
            arguments.get("part"),
            dictated=arguments.get("dictated") is True,
        )
    if tool_name == "audio.speakers":
        from app.services.speaker_bank import speakers_for_user

        return speakers_for_user(str(arguments.get("transcript_id") or ""), auth.user_id)
    if tool_name == "audio.bind_speakers":
        from app.services.speaker_bank import confirm_speakers

        raw = arguments.get("voices") or []
        voices = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
        return confirm_speakers(
            str(arguments.get("transcript_id") or ""),
            auth.user_id,
            voices,
            save_voices=arguments.get("save_voices") is not False,
            initials=arguments.get("initials") is True,
        )
    if tool_name == "audio.propose_speakers":
        from app.db.session import SessionLocal
        from app.services.speaker_bank import propose_speakers

        raw = arguments.get("voices") or []
        voices = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
        db = SessionLocal()
        try:
            return propose_speakers(
                db,
                transcript_id=str(arguments.get("transcript_id") or ""),
                user_id=auth.user_id,
                voices=voices,
            )
        finally:
            db.close()
    if tool_name == "audio.transcript_docx":
        from app.services.speaker_bank import export_transcript_docx

        return export_transcript_docx(
            str(arguments.get("transcript_id") or ""),
            auth.user_id,
            str(arguments.get("workflow_id") or ""),
        )
    set_tool_context(run_id="", user_id=auth.user_id)
    try:
        return _invoke_audio_transcribe(arguments)
    finally:
        clear_tool_context()


def _invoke_kpi_tool(arguments: dict[str, Any], auth: AuthContext) -> dict[str, Any]:
    """kpi.publish_position_result: итог агента «Запуск модулей KPI» в кэш Constructor."""
    from app.db.session import SessionLocal
    from app.services.position_kpi.daily_run import DailyRunError, publish

    db = SessionLocal()
    try:
        return publish(db, auth, arguments)
    except DailyRunError as exc:
        raise RuntimeError(exc.message) from exc
    finally:
        db.close()


def _invoke_platform_tool(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
) -> dict[str, Any]:
    from app.api.v1.platform_tasks import _actor_fio
    from app.api.v1.today_news import publish_as_user
    from app.db.session import SessionLocal
    from app.services import platform_tasks, today_news

    db = SessionLocal()
    try:
        if tool_name == "news.publish":
            return publish_as_user(db, auth, arguments)
        return platform_tasks.create_task(
            db,
            author_id=auth.user_id,
            author_fio=_actor_fio(db, auth),
            assignee_fio=str(arguments.get("assignee_fio") or ""),
            description=str(arguments.get("description") or ""),
            priority=str(arguments.get("priority") or "normal"),
            due_at=platform_tasks.parse_due(str(arguments.get("due_at") or "")),
            basis=str(arguments.get("basis") or ""),
            recurrence=str(arguments.get("recurrence") or ""),
            recurrence_until=platform_tasks.parse_optional_moment(str(arguments.get("recurrence_until") or "")),
        )
    except (platform_tasks.PlatformTaskError, today_news.NewsError) as exc:
        raise RuntimeError(exc.message) from exc
    finally:
        db.close()


def _invoke_users_tool(
    tool_name: str,
    arguments: dict[str, Any],
    auth: AuthContext,
) -> dict[str, Any]:
    """Serverside users.* / notify.send for the desktop SDK agent proxy.

    Sets tool context from the JWT session so users.current / notify.send
    resolve the caller without an active SSE run.
    """
    from app.services.workflows.cursor_tools import (
        _invoke_chat_send_direct,
        _invoke_notify_send,
        _invoke_users_current,
        _invoke_users_list,
        _invoke_users_subordinates,
        clear_tool_context,
        set_tool_context,
    )

    set_tool_context(run_id="", user_id=auth.user_id)
    try:
        if tool_name == "users.current":
            return _invoke_users_current()
        if tool_name == "users.subordinates":
            return _invoke_users_subordinates(arguments)
        if tool_name == "users.list":
            return _invoke_users_list(arguments)
        if tool_name == "chat.send_direct":
            return _invoke_chat_send_direct(arguments)
        return _invoke_notify_send(arguments)
    finally:
        clear_tool_context()


@router.post("/web-search", response_model=WebSearchResponse)
async def web_search(
    request: WebSearchRequest,
    auth: AuthContext = Depends(get_current_user),
) -> WebSearchResponse:
    _ = auth
    query = (request.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Пустой query")
    _ensure_websearch_path()
    try:
        from websearch.engine import search, search_and_extract  # type: ignore
    except ImportError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"web_search_tool не найден ({_TOOLS_WEBSEARCH}): {exc}",
        ) from exc

    try:
        if request.fetch_top:
            results, text = search_and_extract(query, max_results=request.max_results)
            extracted = text or ""
        else:
            results = search(query, max_results=request.max_results)
            extracted = ""
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Ошибка веб-поиска: {exc}") from exc

    return WebSearchResponse(
        query=query,
        results=[
            WebSearchResultItem(title=r.title, url=r.url, snippet=r.snippet) for r in results
        ],
        extracted_text=extracted,
    )
