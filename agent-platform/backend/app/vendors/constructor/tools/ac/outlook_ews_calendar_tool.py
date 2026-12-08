"""Чтение календаря Exchange по EWS от имени вошедшего Windows-пользователя."""

from __future__ import annotations

from app.vendors.constructor.tools.ac.base import BaseTool
from app.vendors.constructor.tools.ac.registry import ToolRegistry
from app.vendors.constructor.tools.ac.tooling import (
    ToolCallResult,
    ToolDefinition,
    ToolExecutionMode,
    ToolSideEffectLevel,
)
from app.vendors.constructor.tools.ac.workers.outlook_ews_user import (
    OutlookEwsUserError,
    create_user_event,
    delete_user_event,
    fetch_user_message,
    mark_user_message,
    read_user_calendar,
    save_user_attachment,
    search_user_mail,
    update_user_event,
)

TOOL_NAME = "outlook.ews_user_calendar"


class OutlookEwsUserCalendarTool(BaseTool):
    """Календарь текущего пользователя через EWS, без Outlook COM."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name=TOOL_NAME,
                title="Календарь Exchange",
                description=(
                    "Читает календарь Exchange по EWS от имени текущего Windows-пользователя. "
                    "Outlook и COM не нужны. Без mailbox — свой календарь. "
                    "mailbox=Совещания — общий календарь «Совещания» (calendar@turbo-don.ru). "
                    "Можно передать SMTP или ФИО ящика, если он открыт этому пользователю. "
                    "date=сегодня или YYYY-MM-DD; date_from и date_to — период до 62 дней. "
                    "В ответе events: subject, start, end, location, organizer, required_attendees."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "date": {
                            "type": "string",
                            "description": "Один день: YYYY-MM-DD, сегодня или завтра",
                        },
                        "date_from": {
                            "type": "string",
                            "description": "Начало периода YYYY-MM-DD",
                        },
                        "date_to": {
                            "type": "string",
                            "description": "Конец периода YYYY-MM-DD, день включительно",
                        },
                        "mailbox": {
                            "type": "string",
                            "description": (
                                "Пусто — свой календарь. Совещания — общий календарь. "
                                "Иначе SMTP или ФИО"
                            ),
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Сколько встреч вернуть, до 200",
                        },
                    },
                },
                output_schema={
                    "type": "object",
                    "properties": {
                        "count": {"type": "integer"},
                        "events": {"type": "array"},
                        "mailbox": {"type": "string"},
                        "calendar": {"type": "string"},
                    },
                },
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        try:
            output = read_user_calendar(input_data if isinstance(input_data, dict) else {})
        except OutlookEwsUserError as exc:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="OUTLOOK_EWS_USER_ERROR",
                error_message=str(exc),
            )
        return ToolCallResult(ok=True, tool_name=self.definition.name, output_data=output)


class OutlookEwsUserCreateEventTool(BaseTool):
    """Встреча в календаре Exchange текущего пользователя."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_create_event",
                title="Встреча в Exchange",
                description=(
                    "Создаёт встречу в календаре Exchange от имени текущего Windows-пользователя, "
                    "без Outlook COM. item_id в ответе — идентификатор Exchange "
                    "(тот же, что entry_id у classic-обёрток). Без attendees приглашения не рассылаются. "
                    "send_invites=true рассылает их. mailbox=Совещания — общий календарь, "
                    "если у пользователя есть право записи. Нужно подтверждение человека."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "subject": {"type": "string", "description": "Тема встречи"},
                        "start": {"type": "string", "description": "Начало, YYYY-MM-DDTHH:MM, местное время"},
                        "end": {"type": "string", "description": "Окончание, YYYY-MM-DDTHH:MM"},
                        "duration_minutes": {"type": "integer", "description": "Длительность, если end нет"},
                        "location": {"type": "string"},
                        "body": {"type": "string"},
                        "mailbox": {"type": "string", "description": "Пусто — свой календарь. Совещания — общий"},
                        "attendees": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "ФИО или SMTP участников",
                        },
                        "send_invites": {
                            "type": "boolean",
                            "description": "Разослать приглашения. По умолчанию нет",
                        },
                    },
                    "required": ["subject", "start"],
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, create_user_event, input_data)


class OutlookEwsUserUpdateEventTool(BaseTool):
    """Изменение встречи Exchange по item_id."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_update_event",
                title="Изменить встречу Exchange",
                description=(
                    "Меняет встречу Exchange по item_id из outlook.ews_user_calendar "
                    "или outlook.ews_user_create_event. Пустые поля не затирают встречу. "
                    "Нужно подтверждение человека."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string"},
                        "change_key": {"type": "string"},
                        "subject": {"type": "string"},
                        "start": {"type": "string"},
                        "end": {"type": "string"},
                        "location": {"type": "string"},
                        "body": {"type": "string"},
                        "send_invites": {
                            "type": "boolean",
                            "description": "Сообщить участникам об изменении",
                        },
                    },
                    "required": ["item_id"],
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, update_user_event, input_data)


class OutlookEwsUserDeleteEventTool(BaseTool):
    """Удаление встречи Exchange по item_id."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_delete_event",
                title="Удалить встречу Exchange",
                description=(
                    "Убирает встречу Exchange по item_id в удалённые. "
                    "send_cancellation=true отправляет отмену участникам. "
                    "Нужно подтверждение человека."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string"},
                        "change_key": {"type": "string"},
                        "send_cancellation": {"type": "boolean"},
                        "hard_delete": {
                            "type": "boolean",
                            "description": "Удалить сразу, не оставляя в удалённых",
                        },
                    },
                    "required": ["item_id"],
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, delete_user_event, input_data)


class OutlookEwsUserSearchMailTool(BaseTool):
    """Поиск писем Exchange текущего пользователя."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_search_mail",
                title="Поиск писем Exchange",
                description=(
                    "Ищет письма Exchange от имени текущего Windows-пользователя, без Outlook COM. "
                    "query — подстрока темы. folder: inbox, sent или drafts. "
                    "date, date_from и date_to ограничивают день получения. "
                    "В ответе messages: item_id, subject, received, has_attachments. "
                    "Текст письма — outlook.ews_user_fetch_message."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Подстрока темы"},
                        "folder": {"type": "string", "description": "inbox, sent или drafts"},
                        "date": {"type": "string", "description": "День получения: YYYY-MM-DD, сегодня или завтра"},
                        "date_from": {"type": "string"},
                        "date_to": {"type": "string"},
                        "max_results": {"type": "integer", "description": "Сколько писем, до 50"},
                    },
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, search_user_mail, input_data)


class OutlookEwsUserFetchMessageTool(BaseTool):
    """Текст письма Exchange по item_id."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_fetch_message",
                title="Письмо Exchange",
                description=(
                    "Читает письмо Exchange по item_id из outlook.ews_user_search_mail: "
                    "тема, отправитель, текст. Это не EntryID Outlook COM."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string"},
                        "entry_id": {
                            "type": "string",
                            "description": "Тот же идентификатор Exchange, если вкладка передала его как entry_id",
                        },
                        "change_key": {"type": "string"},
                    },
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, fetch_user_message, input_data)


class OutlookEwsUserMarkReadTool(BaseTool):
    """Флаг «прочитано» у письма Exchange."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_mark_read",
                title="Прочитано в Exchange",
                description=(
                    "Ставит или снимает признак прочитанного у письма Exchange по item_id. "
                    "Outlook COM не используется."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=60,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string"},
                        "entry_id": {"type": "string"},
                        "unread": {"type": "boolean"},
                    },
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, mark_user_message, input_data)


class OutlookEwsUserSaveAttachmentTool(BaseTool):
    """Файл вложения письма Exchange."""

    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name="outlook.ews_user_save_attachment",
                title="Вложение Exchange",
                description=(
                    "Сохраняет вложение письма Exchange на диск по item_id и номеру вложения. "
                    "Outlook COM не используется."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=90,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string"},
                        "entry_id": {"type": "string"},
                        "attachment_index": {"type": "integer"},
                    },
                },
                output_schema={"type": "object"},
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        return _run(self.definition.name, save_user_attachment, input_data)


def _run(tool_name: str, action, input_data: dict) -> ToolCallResult:
    try:
        output = action(input_data if isinstance(input_data, dict) else {})
    except OutlookEwsUserError as exc:
        return ToolCallResult(
            ok=False,
            tool_name=tool_name,
            error_type="OUTLOOK_EWS_USER_ERROR",
            error_message=str(exc),
        )
    return ToolCallResult(ok=True, tool_name=tool_name, output_data=output)


def register_outlook_ews_calendar_tool(registry: ToolRegistry, *, skip_existing: bool = False) -> None:
    for tool in (
        OutlookEwsUserCalendarTool(),
        OutlookEwsUserCreateEventTool(),
        OutlookEwsUserUpdateEventTool(),
        OutlookEwsUserDeleteEventTool(),
        OutlookEwsUserSearchMailTool(),
        OutlookEwsUserFetchMessageTool(),
        OutlookEwsUserMarkReadTool(),
        OutlookEwsUserSaveAttachmentTool(),
    ):
        if skip_existing and registry.has_tool(tool.definition.name):
            continue
        registry.register(tool)
