from fastapi import APIRouter

from app.api.v1 import (
    admin,
    admin_finance,
    agents,
    assignment_reviews,
    bp_discovery,
    external_orders,
    auth,
    calendar,
    explorer,
    health,
    instruction_library,
    llm,
    notifications,
    orchestrator,
    platform_tasks,
    position_kpi,
    position_kpi_builds,
    regulation_creation,
    regulations,
    salary,
    screen_watch,
    sed,
    today_news,
    tools,
    triggers,
    user_ui,
    workflows,
    workplace,
)
from app.modules.chat.api import router as chat_router

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router, prefix="/api/v1")
api_router.include_router(sed.router, prefix="/api/v1")
api_router.include_router(admin.router, prefix="/api/v1")
api_router.include_router(admin_finance.router, prefix="/api/v1")
api_router.include_router(llm.router, prefix="/api/v1")
api_router.include_router(regulations.router, prefix="/api/v1")
api_router.include_router(bp_discovery.router, prefix="/api/v1")
api_router.include_router(screen_watch.router, prefix="/api/v1")
api_router.include_router(instruction_library.router, prefix="/api/v1")
api_router.include_router(agents.router, prefix="/api/v1")
api_router.include_router(assignment_reviews.router, prefix="/api/v1")
api_router.include_router(external_orders.router, prefix="/api/v1")
api_router.include_router(regulation_creation.router, prefix="/api/v1")
api_router.include_router(workflows.router, prefix="/api/v1")
api_router.include_router(tools.router, prefix="/api/v1")
api_router.include_router(notifications.router, prefix="/api/v1")
api_router.include_router(calendar.router, prefix="/api/v1")
api_router.include_router(triggers.router, prefix="/api/v1")
api_router.include_router(orchestrator.router, prefix="/api/v1")
api_router.include_router(position_kpi.router, prefix="/api/v1")
api_router.include_router(position_kpi_builds.router, prefix="/api/v1")
api_router.include_router(workplace.router, prefix="/api/v1")
api_router.include_router(user_ui.router, prefix="/api/v1")
api_router.include_router(platform_tasks.router, prefix="/api/v1")
api_router.include_router(explorer.router, prefix="/api/v1")
api_router.include_router(today_news.router, prefix="/api/v1")
api_router.include_router(salary.router, prefix="/api/v1")
api_router.include_router(chat_router, prefix="/api/v1")
