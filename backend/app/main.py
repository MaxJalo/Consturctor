from __future__ import annotations

import asyncio
import logging
import sys
import time
from contextlib import asynccontextmanager

# Happ publishes socks4://127.0.0.1:10808. httpx rejects that scheme while
# building any client, so login dies before the request. The value also lives
# in the Windows proxy registry, which urllib reads after the env vars are gone.
from app.net_proxy import install as _install_net_proxy

_install_net_proxy()

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.config import BACKEND_ROOT, settings
from app.core.console import configure_logging

_LOG_FILE = BACKEND_ROOT / "logs" / "backend.log"


def _configure_console_encoding() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
            except Exception:
                pass


def _configure_logging(*, to_file: bool = False) -> None:
    """Keep Cursor/httpx/app logs visible; the running server also writes backend/logs/backend.log.

    Uvicorn may already attach handlers, so basicConfig is a no-op and httpx
    stays at WARNING — that's why the terminal looks empty during a run.
    """
    configure_logging(_LOG_FILE if to_file else None)
    for name in (
        "httpx",
        "httpcore",
        "httpcore.http11",
        "app",
        "app.clients.cursor",
        "app.services.workflows",
        "app.services.workflows.service",
        "app.services.workflows.cursor_tools",
        "uvicorn.access",
    ):
        log = logging.getLogger(name)
        log.setLevel(logging.INFO)
        log.propagate = True


_configure_console_encoding()
_configure_logging()
from app.services.upstream_error_log import install_httpx_capture

install_httpx_capture()
logger = logging.getLogger(__name__)
http_logger = logging.getLogger("app.http")


def _http_trace(message: str) -> None:
    try:
        http_logger.info(message)
    except OSError:
        pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from app.db.session import init_db

    _configure_logging(to_file=True)
    logger.info(
        "Constructor backend starting (ERP=%s/%s, LLM=%s, DB=%s)",
        settings.erp_sql_server,
        settings.erp_sql_database,
        settings.llm_provider,
        settings.database_url.split("@")[-1] if "@" in settings.database_url else settings.database_url,
    )
    scheduler_tasks: list[asyncio.Task] = []
    try:
        db_ready = True
        db_error: Exception | None = None
        for attempt in range(1, 21):
            try:
                init_db()
                logger.info("App Postgres schema ready")
                db_error = None
                break
            except Exception as exc:
                db_error = exc
                if settings.app_db_optional:
                    db_ready = False
                    logger.warning(
                        "App Postgres unavailable — starting without it (APP_DB_OPTIONAL=1): %s",
                        settings.database_url.split("@")[-1],
                        exc_info=True,
                    )
                    break
                logger.warning(
                    "App Postgres not ready (attempt %s/20), retry in 3s",
                    attempt,
                    exc_info=attempt == 1 or attempt == 20,
                )
                time.sleep(3)
        if db_error is not None and not settings.app_db_optional:
            raise db_error
        from app.api.v1.notifications import board_live_subscriber, notification_scheduler
        from app.services.triggers.tick import tick_due_triggers
        from app.modules.chat.realtime import dispatch_event

        def _erp_warmup() -> None:
            try:
                from app.clients.erp_sql import warmup

                warmup()
                logger.info("ERP SQL warmup ok")
            except Exception:
                logger.warning("ERP SQL warmup failed", exc_info=True)

        def _chat_outbound_loop() -> None:
            try:
                from app.modules.chat.bus.outbound import consume_outbound

                consume_outbound(dispatch_event)
            except Exception as exc:
                # RabbitMQ optional on dev PC (docker compose constructor-rabbit).
                if "ConnectionRefusedError" in type(exc).__name__ or "AMQPConnectionError" in type(
                    exc
                ).__name__:
                    logger.info(
                        "Chat outbound skipped (RabbitMQ not on 127.0.0.1:5672). "
                        "Run: docker compose up -d constructor-rabbit"
                    )
                else:
                    logger.warning("chat outbound consumer not started", exc_info=True)

        import threading

        threading.Thread(target=_erp_warmup, name="erp-warmup", daemon=True).start()
        threading.Thread(target=_chat_outbound_loop, name="chat-outbound", daemon=True).start()

        def _open_task_chats() -> None:
            import time

            from app.modules.chat.peer_tasks import _push_thread, ensure_threads_for_saved_tasks

            try:
                opened = ensure_threads_for_saved_tasks()
            except Exception:
                logger.warning("task chats were not opened", exc_info=True)
                return
            pending = list(opened)
            for _ in range(15):
                if not pending:
                    return
                still: list[tuple[str, str, str]] = []
                for recipient, sender, thread_id in pending:
                    left = _push_thread(recipient, sender, thread_id)
                    right = _push_thread(sender, recipient, thread_id)
                    if not (left and right):
                        still.append((recipient, sender, thread_id))
                pending = still
                if pending:
                    time.sleep(2)

        threading.Thread(target=_open_task_chats, name="task-chats", daemon=True).start()

        async def trigger_scheduler() -> None:
            await asyncio.sleep(8)
            while True:
                try:
                    await asyncio.to_thread(tick_due_triggers)
                except Exception:
                    logger.exception("Trigger scheduler tick failed")
                await asyncio.sleep(20)

        async def kpi_scheduler() -> None:
            from app.services.workflows.kpi_calc import run_due_kpi_calculations

            await asyncio.sleep(15)
            while True:
                try:
                    await asyncio.to_thread(run_due_kpi_calculations)
                except Exception:
                    logger.exception("KPI scheduler tick failed")
                await asyncio.sleep(60)

        from app.api.v1.platform_tasks import platform_task_scheduler

        async def position_kpi_cache_scheduler() -> None:
            from app.services.position_kpi.daily import run_daily_position_kpi_cache

            await asyncio.sleep(25)
            while True:
                try:
                    await asyncio.to_thread(run_daily_position_kpi_cache)
                except Exception:
                    logger.exception("Position KPI daily cache tick failed")
                await asyncio.sleep(300)

        async def access_advisor_scheduler() -> None:
            from app.services.server_agents.access_advisor import FIRST_DELAY_S, INTERVAL_S, tick_access_advisor

            await asyncio.sleep(FIRST_DELAY_S)
            while True:
                started = asyncio.get_running_loop().time()
                try:
                    await asyncio.to_thread(tick_access_advisor)
                except Exception:
                    logger.exception("Access advisor tick failed")
                elapsed = asyncio.get_running_loop().time() - started
                await asyncio.sleep(max(5, INTERVAL_S - elapsed))

        async def process_agent_scheduler() -> None:
            from app.services.server_agents.process_agent import FIRST_DELAY_S, INTERVAL_S, tick_process_agent

            await asyncio.sleep(FIRST_DELAY_S)
            while True:
                started = asyncio.get_running_loop().time()
                try:
                    await asyncio.to_thread(tick_process_agent)
                except Exception:
                    logger.exception("Process agent tick failed")
                elapsed = asyncio.get_running_loop().time() - started
                await asyncio.sleep(max(5, INTERVAL_S - elapsed))

        async def screen_watch_transcriber() -> None:
            from app.services.screen_watch.transcribe import FIRST_DELAY_S, TICK_S, tick_transcriber

            await asyncio.sleep(FIRST_DELAY_S)
            while True:
                taken = 0
                try:
                    taken = await asyncio.to_thread(tick_transcriber)
                except Exception:
                    logger.exception("Screen watch transcriber tick failed")
                if not taken:
                    await asyncio.sleep(TICK_S)

        async def screen_watch_analyst_scheduler() -> None:
            from app.services.screen_watch.analyst import FIRST_DELAY_S, INTERVAL_S, tick_screen_watch_analyst

            await asyncio.sleep(FIRST_DELAY_S)
            while True:
                started = asyncio.get_running_loop().time()
                try:
                    await asyncio.to_thread(tick_screen_watch_analyst)
                except Exception:
                    logger.exception("Screen watch analyst tick failed")
                elapsed = asyncio.get_running_loop().time() - started
                await asyncio.sleep(max(5, INTERVAL_S - elapsed))

        async def chat_task_status_scheduler() -> None:
            from app.modules.chat.task_status import FIRST_DELAY_S, INTERVAL_S, sync_open_assignment_tasks

            await asyncio.sleep(FIRST_DELAY_S)
            while True:
                started = asyncio.get_running_loop().time()
                try:
                    await asyncio.to_thread(sync_open_assignment_tasks)
                except Exception:
                    logger.exception("Chat task status tick failed")
                elapsed = asyncio.get_running_loop().time() - started
                await asyncio.sleep(max(5, INTERVAL_S - elapsed))

        if db_ready:
            scheduler_tasks = [
                asyncio.create_task(platform_task_scheduler()),
                asyncio.create_task(notification_scheduler()),
                asyncio.create_task(board_live_subscriber()),
                asyncio.create_task(trigger_scheduler()),
                asyncio.create_task(kpi_scheduler()),
                asyncio.create_task(position_kpi_cache_scheduler()),
                asyncio.create_task(access_advisor_scheduler()),
                asyncio.create_task(process_agent_scheduler()),
                asyncio.create_task(screen_watch_transcriber()),
                asyncio.create_task(screen_watch_analyst_scheduler()),
                asyncio.create_task(chat_task_status_scheduler()),
            ]
    except Exception:
        logger.exception("Failed to initialize app Postgres")
        raise
    yield
    for task in scheduler_tasks:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Constructor Backend",
    version="0.1.0",
    lifespan=lifespan,
)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled backend exception")
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}"},
    )


@app.middleware("http")
async def _log_http_requests(request: Request, call_next):
    started = time.perf_counter()
    path = request.url.path
    query = f"?{request.url.query}" if request.url.query else ""
    client = request.client.host if request.client else "-"
    _http_trace(f"API request {request.method} {path}{query} client={client}")
    try:
        response = await call_next(request)
    except Exception:
        _http_trace(f"API error {request.method} {path}{query}")
        http_logger.exception("API error %s %s%s", request.method, path, query)
        raise
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    _http_trace(
        f"API response {request.method} {path}{query} -> {getattr(response, 'status_code', '-')}"
        f" in {elapsed_ms:.1f}ms"
    )
    return response
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(api_router)


def run() -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=False,
        log_config=None,
    )


if __name__ == "__main__":
    run()
