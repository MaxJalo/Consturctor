"""Инструменты планирования запуска агента."""

from __future__ import annotations

from app.vendors.constructor.tools.ac.base import BaseTool
from app.vendors.constructor.tools.ac.registry import ToolRegistry
from app.vendors.constructor.tools.ac.tooling import (
    ToolCallResult,
    ToolDefinition,
    ToolExecutionMode,
    ToolSideEffectLevel,
)
from app.vendors.constructor.tools.runtime_api import request


def _current_workflow_id(input_data: dict) -> str:
    return str(
        input_data.get("workflow_id")
        or (input_data.get("runtime_context") or {}).get("workflow_id")
        or (input_data.get("runtime_context") or {}).get("agent_id")
        or input_data.get("agent_id")
        or ""
    ).strip()


class AgentScheduleTool(BaseTool):
    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="agent.schedule",
                title="Запланировать агента",
                description=(
                    "Ставит запуск агента на время, через N секунд или по свободному условию. "
                    "condition — любой текст: «когда изменится файл X», «когда придёт письмо от Ивана». "
                    "Пустой workflow_id — запустить текущего агента. "
                    "once=false — повторять после срабатывания с паузой."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.EXTERNAL_API,
                requires_human_approval=False,
                timeout_seconds=30,
                input_schema={
                    "type": "object",
                    "properties": {
                        "workflow_id": {
                            "type": "string",
                            "description": "id агента; пусто = текущий",
                        },
                        "message": {"type": "string", "description": "Задача при старте"},
                        "at": {"type": "string", "description": "ISO-время запуска"},
                        "after_seconds": {"type": "number", "description": "Задержка в секундах"},
                        "condition": {
                            "type": "string",
                            "description": "Свободное условие срабатывания",
                        },
                        "once": {"type": "boolean"},
                    },
                },
                output_schema={"type": "object", "properties": {"id": {"type": "string"}}},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        workflow_id = _current_workflow_id(input_data)
        created_by = str(
            (input_data.get("runtime_context") or {}).get("workflow_id")
            or (input_data.get("runtime_context") or {}).get("agent_id")
            or input_data.get("agent_id")
            or workflow_id
        ).strip()
        at = str(input_data.get("at") or input_data.get("send_at") or "").strip() or None
        after_raw = input_data.get("after_seconds")
        if after_raw is None:
            after_raw = input_data.get("after")
        condition = str(input_data.get("condition") or "").strip()
        if not workflow_id:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="INVALID_INPUT",
                error_message="Нужен workflow_id агента.",
            )
        if not at and after_raw is None and not condition:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="INVALID_INPUT",
                error_message="Укажи at, after_seconds или condition.",
            )
        payload: dict = {
            "workflow_id": workflow_id,
            "created_by_workflow_id": created_by,
            "message": str(input_data.get("message") or ""),
            "condition": condition,
            "once": bool(input_data["once"]) if "once" in input_data else True,
        }
        if at:
            payload["at"] = at
        if after_raw is not None and str(after_raw).strip() != "":
            payload["after_seconds"] = after_raw
        try:
            data = request("POST", "/api/v1/triggers", json=payload)
        except Exception as exc:  # noqa: BLE001
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="SCHEDULE_FAILED",
                error_message=str(exc),
            )
        return ToolCallResult(
            ok=True,
            tool_name=self.definition.name,
            output_data=data if isinstance(data, dict) else {"ok": True},
        )


class AgentScheduleCancelTool(BaseTool):
    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="agent.schedule.cancel",
                title="Отменить триггер агента",
                description="Отменяет триггер, созданный через agent.schedule. Нужен trigger_id из ответа schedule.",
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.EXTERNAL_API,
                requires_human_approval=False,
                timeout_seconds=30,
                input_schema={
                    "type": "object",
                    "properties": {
                        "trigger_id": {"type": "string"},
                    },
                    "required": ["trigger_id"],
                },
                output_schema={"type": "object", "properties": {"id": {"type": "string"}}},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        trigger_id = str(input_data.get("trigger_id") or input_data.get("id") or "").strip()
        if not trigger_id:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="INVALID_INPUT",
                error_message="Нужен trigger_id.",
            )
        try:
            data = request("POST", f"/api/v1/triggers/{trigger_id}/cancel")
        except Exception as exc:  # noqa: BLE001
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="CANCEL_FAILED",
                error_message=str(exc),
            )
        return ToolCallResult(
            ok=True,
            tool_name=self.definition.name,
            output_data=data if isinstance(data, dict) else {"ok": True},
        )


ASSIGNMENT_AGENT_TITLE = "Поручения АСТ00 по аудиозаписи совещания"


class AgentRunTool(BaseTool):
    """Запуск другого опубликованного агента того же владельца отдельной сессией."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="agent.run",
                title="Вызвать агента",
                description=(
                    "Запускает другого опубликованного агента этого же владельца и сразу возвращает "
                    "сессию. title — название агента. message — его задача. Пустой title — агент "
                    "«Поручения АСТ00 по аудиозаписи совещания». Сам текущий агент не ждёт окончания: "
                    "подтверждение записи человек даёт уже в карточке вызванного агента."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.EXTERNAL_API,
                requires_human_approval=False,
                timeout_seconds=60,
                input_schema={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "Название агента владельца"},
                        "message": {"type": "string", "description": "Задача, с которой его запустить"},
                        "workflow_id": {
                            "type": "string",
                            "description": "id агента, если название не нужно искать",
                        },
                    },
                    "required": ["message"],
                },
                output_schema={
                    "type": "object",
                    "properties": {
                        "session_id": {"type": "string"},
                        "workflow_id": {"type": "string"},
                        "title": {"type": "string"},
                    },
                },
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        title = str(input_data.get("title") or input_data.get("agent") or ASSIGNMENT_AGENT_TITLE).strip()
        message = str(input_data.get("message") or "").strip()
        if not message:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="INVALID_INPUT",
                error_message="Нужен message — задача для следующего агента.",
            )
        session_id = str(input_data.get("agent_id") or "").strip()
        from app.platform.sessions import store

        session = store.get(session_id) if session_id else None
        caller_id = str(getattr(session, "agent_id", "") or "").strip()
        target = str(input_data.get("workflow_id") or "").strip()
        if not target:
            if not caller_id:
                return ToolCallResult(
                    ok=False,
                    tool_name=self.definition.name,
                    error_type="NO_CALLER",
                    error_message="Не вижу текущий запуск, поэтому не могу выбрать агента владельца.",
                )
            from app.constructor.db import find_sibling_agent

            target = find_sibling_agent(caller_id, title)
        if not target:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="AGENT_NOT_FOUND",
                error_message=f"У этого владельца нет агента «{title}».",
            )
        if target == caller_id:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="INVALID_INPUT",
                error_message="Агент не может вызвать сам себя.",
            )
        from fastapi import HTTPException

        from app.api.platform import AgentRun, _constructor_brief, _run_constructor_agent

        try:
            brief = _constructor_brief(target)
        except HTTPException as exc:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="AGENT_NOT_FOUND",
                error_message=str(exc.detail),
            )
        if brief is None:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="AGENT_NOT_FOUND",
                error_message=f"Агент «{title}» не найден.",
            )
        try:
            summary = _run_constructor_agent(brief, AgentRun(prompt=message))
        except HTTPException as exc:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="RUN_FAILED",
                error_message=str(exc.detail),
            )
        started = str((summary or {}).get("id") or "")
        return ToolCallResult(
            ok=True,
            tool_name=self.definition.name,
            output_data={
                "session_id": started,
                "workflow_id": target,
                "title": brief.title,
                "note": "Следующий агент запущен. Подтверждение записи в 1С человек даёт в его карточке.",
            },
        )


def register_schedule_tools(registry: ToolRegistry, *, skip_existing: bool = False) -> None:
    for tool in (AgentScheduleTool(), AgentScheduleCancelTool(), AgentRunTool()):
        if skip_existing and registry.has_tool(tool.definition.name):
            continue
        registry.register(tool)
