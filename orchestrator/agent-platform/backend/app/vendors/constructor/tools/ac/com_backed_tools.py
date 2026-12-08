"""Classic Outlook/email tool names as LOCAL wrappers over Exchange EWS.

Имена playbook/sidecar (`outlook.read_calendar`, `outlook.create_event`, …)
сохраняются. Outlook COM worker больше не используется.
"""

from __future__ import annotations

from typing import Callable

from app.vendors.constructor.tools.ac.base import BaseTool
from app.vendors.constructor.tools.ac.registry import ToolRegistry
from app.vendors.constructor.tools.ac.tooling import (
    ToolCallResult,
    ToolDefinition,
    ToolExecutionMode,
    ToolSideEffectLevel,
)
from app.vendors.constructor.tools.ac.workers.base import BaseWorker
from app.vendors.constructor.tools.ac.workers.outlook_ews_user import (
    MAX_RANGE_DAYS,
    OutlookEwsUserError,
    create_user_event,
    delete_user_event,
    fetch_user_message,
    mark_user_message,
    read_user_calendar,
    read_user_tasks,
    save_user_attachment,
    save_user_message,
    search_user_mail,
    send_outgoing_letter,
    update_user_event,
)

# Календарь/почта через EWS на больших окнах всё ещё могут упираться в минуты —
# sidecar и sdk_agent ждут не меньше прежнего COM-таймаута.
OUTLOOK_EWS_TIMEOUT_SECONDS = 180
AI_AGENT_SUBJECT_PREFIX = "[ИИ-агент] "
AI_AGENT_BODY_FOOTER = "Создано ИИ-агентом Constructor."
SEND_DISABLED_MESSAGE = "Отправка писем через email.send отключена в безопасном режиме"
DRAFT_DISABLED_MESSAGE = "Создание черновиков через email.create_draft пока отключено"
DISPLAY_DISABLED_MESSAGE = (
    "outlook.display_message открывает окно Outlook и без COM недоступен"
)


class EwsBackedTool(BaseTool):
    """Инструмент с classic-именем, выполняющий EWS-действие локально."""

    def __init__(
        self,
        definition: ToolDefinition,
        action: Callable[[dict], dict],
        *,
        prepare: Callable[[dict], dict] | None = None,
    ) -> None:
        super().__init__(definition)
        self._action = action
        self._prepare = prepare

    def execute(self, input_data: dict) -> ToolCallResult:
        raw = input_data if isinstance(input_data, dict) else {}
        try:
            prepared = self._prepare(raw) if self._prepare else raw
            output = self._action(prepared if isinstance(prepared, dict) else {})
        except OutlookEwsUserError as exc:
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="OUTLOOK_EWS_USER_ERROR",
                error_message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="OUTLOOK_EWS_USER_ERROR",
                error_message=str(exc),
            )
        return ToolCallResult(ok=True, tool_name=self.definition.name, output_data=output)


class StubTool(BaseTool):
    """LOCAL-заглушка без COM и без сетевого вызова."""

    def __init__(
        self,
        definition: ToolDefinition,
        *,
        error_type: str,
        error_message: str,
        ok: bool = False,
        output_data: dict | None = None,
    ) -> None:
        super().__init__(definition)
        self._error_type = error_type
        self._error_message = error_message
        self._ok = ok
        self._output_data = output_data or {}

    def execute(self, input_data: dict) -> ToolCallResult:
        del input_data
        if self._ok:
            return ToolCallResult(
                ok=True,
                tool_name=self.definition.name,
                output_data=self._output_data,
            )
        return ToolCallResult(
            ok=False,
            tool_name=self.definition.name,
            error_type=self._error_type,
            error_message=self._error_message,
        )


# Совместимость со старыми импортами/тестами.
ComBackedTool = EwsBackedTool


def _outlook_mail_entry_schema() -> dict:
    return {
        "type": "object",
        "properties": {
            "entry_id": {
                "type": "string",
                "description": "item_id Exchange (раньше EntryID Outlook)",
            },
            "item_id": {"type": "string"},
        },
        "required": ["entry_id"],
    }


def _prepare_calendar(raw: dict) -> dict:
    payload = dict(raw)
    has_date = bool(
        str(payload.get("date") or "").strip()
        or str(payload.get("date_from") or "").strip()
        or str(payload.get("date_to") or "").strip()
    )
    if not has_date and "days_forward" not in payload:
        payload["days_forward"] = MAX_RANGE_DAYS
    elif not has_date:
        try:
            days = int(payload.get("days_forward") or MAX_RANGE_DAYS)
        except (TypeError, ValueError):
            days = MAX_RANGE_DAYS
        payload["days_forward"] = max(1, min(days, MAX_RANGE_DAYS))
    return payload


def _stamp_ai_event(spec: dict) -> dict:
    row = dict(spec)
    subject = " ".join(str(row.get("subject") or "").split())
    if subject and not subject.startswith(AI_AGENT_SUBJECT_PREFIX):
        row["subject"] = f"{AI_AGENT_SUBJECT_PREFIX}{subject}"
    body = str(row.get("body") or "").strip()
    if AI_AGENT_BODY_FOOTER.casefold() not in body.casefold():
        row["body"] = f"{body}\n\n{AI_AGENT_BODY_FOOTER}".strip()
    if row.get("organizer") and not row.get("mailbox"):
        row["mailbox"] = row.get("organizer")
    attendees = row.get("attendees")
    has_attendees = isinstance(attendees, list) and any(str(item or "").strip() for item in attendees)
    if "send_invites" not in row and has_attendees:
        row["send_invites"] = True
    return row


def _create_event_classic(raw: dict) -> dict:
    events_raw = raw.get("events")
    specs: list[dict] = []
    if isinstance(events_raw, list) and events_raw:
        for item in events_raw:
            if isinstance(item, dict):
                merged = dict(raw)
                merged.pop("events", None)
                merged.update(item)
                specs.append(_stamp_ai_event(merged))
    else:
        specs.append(_stamp_ai_event(raw))
    created: list[dict] = []
    for spec in specs:
        if not str(spec.get("subject") or "").strip() or not str(spec.get("start") or "").strip():
            raise OutlookEwsUserError("Нужны subject и start или массив events")
        created.append(create_user_event(spec))
    if len(created) == 1:
        row = dict(created[0])
        row["created_events"] = created
        row["count"] = 1
        return row
    return {
        "ok": True,
        "source": "outlook_ews_user",
        "count": len(created),
        "created_events": created,
        "events": created,
    }


class OutlookFetchMessageComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.fetch_message",
                title="Прочитать письмо Outlook",
                description="Тело письма, флаг unread и список вложений по entry_id/item_id Exchange.",
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema=_outlook_mail_entry_schema(),
                output_schema={"type": "object"},
            ),
            fetch_user_message,
        )


class OutlookMarkReadComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.mark_read",
                title="Статус прочтения Outlook",
                description="unread=true — непрочитанное, false — прочитано.",
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=60,
                input_schema={
                    "type": "object",
                    "properties": {
                        "entry_id": {"type": "string"},
                        "item_id": {"type": "string"},
                        "unread": {"type": "boolean", "description": "true = непрочитанное"},
                    },
                    "required": ["entry_id"],
                },
                output_schema={"type": "object"},
            ),
            mark_user_message,
        )


class OutlookDisplayMessageComTool(StubTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.display_message",
                title="Открыть письмо в Outlook",
                description=(
                    "Раньше открывало окно Outlook через COM. "
                    "Сейчас без COM недоступно — откройте письмо вручную."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=30,
                input_schema={
                    "type": "object",
                    "properties": {
                        "entry_id": {"type": "string"},
                        "mode": {"type": "string"},
                        "to": {"type": "string"},
                        "send": {"type": "boolean"},
                    },
                    "required": ["entry_id"],
                },
                output_schema={"type": "object"},
            ),
            error_type="OUTLOOK_DISPLAY_DISABLED",
            error_message=DISPLAY_DISABLED_MESSAGE,
        )


class OutlookSaveMessageComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.save_message",
                title="Сохранить письмо Outlook",
                description=(
                    "Сохраняет письмо Exchange как .eml (MIME). "
                    "Формат .msg без Outlook COM недоступен."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=120,
                input_schema={
                    "type": "object",
                    "properties": {
                        "entry_id": {"type": "string"},
                        "item_id": {"type": "string"},
                        "save_dir": {"type": "string"},
                        "stage_for_incoming": {"type": "boolean"},
                        "include_base64": {"type": "boolean"},
                    },
                    "required": ["entry_id"],
                },
                output_schema={"type": "object"},
            ),
            save_user_message,
        )


class OutlookSaveAttachmentComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.save_attachment",
                title="Сохранить вложение Outlook",
                description="attachment_index — номер вложения (1…N), save_dir опционален.",
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=120,
                input_schema={
                    "type": "object",
                    "properties": {
                        "entry_id": {"type": "string"},
                        "item_id": {"type": "string"},
                        "attachment_index": {"type": "integer"},
                        "index": {"type": "integer"},
                        "save_dir": {"type": "string"},
                    },
                    "required": ["entry_id", "attachment_index"],
                },
                output_schema={"type": "object"},
            ),
            save_user_attachment,
        )


class OutlookSearchMailComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.search_mail",
                title="Поиск писем Outlook",
                description=(
                    "Ищет письма Exchange по EWS. Для отсутствий один вызов: "
                    "query=отпуск, folder=Inbox, date=сегодня. "
                    "count=0 значит писем нет — не повторять с другими словами. "
                    "query — короткая подстрока темы/отправителя, не список ФИО."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema={
                    "type": "object",
                    "properties": {
                        "folder": {"type": "string", "description": "Папка, например Inbox"},
                        "date": {"type": "string", "description": "Один день YYYY-MM-DD"},
                        "date_from": {"type": "string", "description": "Начало периода YYYY-MM-DD"},
                        "date_to": {"type": "string", "description": "Конец периода YYYY-MM-DD"},
                        "query": {
                            "type": "string",
                            "description": "Подстрока в теме или отправителе, не список людей",
                        },
                        "max_results": {"type": "integer", "description": "Максимум писем"},
                    },
                },
                output_schema={"type": "object"},
            ),
            search_user_mail,
        )


class OutlookReadCalendarComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.read_calendar",
                title="Чтение календаря Outlook",
                description=(
                    "Встречи Exchange за период через EWS (без Outlook COM). "
                    f"Без дат — до {MAX_RANGE_DAYS} дней вперёд. "
                    "Утро: date=сегодня. Вечер: date=завтра. "
                    "people[] — ФИО участников: сначала общий ящик «Совещания», "
                    "затем фильтр по этим ФИО. "
                    "Контроль календаря ПСД: folder=Совещания, "
                    "people=[Амураль Игорь Борисович]. Без people — свой. "
                    "В ответе events, calendars и free_slots."
                ),
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema={
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "Один день YYYY-MM-DD"},
                        "date_from": {"type": "string", "description": "Начало периода YYYY-MM-DD"},
                        "date_to": {"type": "string", "description": "Конец периода YYYY-MM-DD"},
                        "days_forward": {
                            "type": "integer",
                            "description": (
                                f"Дней вперёд, если дат нет. По умолчанию {MAX_RANGE_DAYS}, максимум {MAX_RANGE_DAYS}"
                            ),
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Максимум событий, до 200",
                        },
                        "include_body": {
                            "type": "boolean",
                            "description": "Включить body_preview. По умолчанию false",
                        },
                        "people": {
                            "type": "array",
                            "description": (
                                "ФИО участников. Сначала читается ящик «Совещания», "
                                "потом фильтр по этим ФИО. Пусто — свой календарь"
                            ),
                            "items": {"type": "string"},
                        },
                        "folder": {
                            "type": "string",
                            "description": "Имя календаря, для ПСД — Совещания",
                        },
                    },
                },
                output_schema={"type": "object"},
            ),
            read_user_calendar,
            prepare=_prepare_calendar,
        )


class OutlookCreateEventComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.create_event",
                title="Встреча в Outlook",
                description=(
                    "Создаёт встречи в Exchange через EWS. attendees[] — кто должен прийти, "
                    "organizer — чей календарь (если есть право записи). "
                    "Тема и текст помечаются как ИИ-агент."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema={
                    "type": "object",
                    "properties": {
                        "subject": {
                            "type": "string",
                            "description": "Тема встречи без префикса ИИ-агент - его добавит инструмент",
                        },
                        "start": {
                            "type": "string",
                            "description": "Начало ISO datetime, слот должен быть свободным",
                        },
                        "end": {"type": "string", "description": "Конец ISO datetime"},
                        "duration_minutes": {
                            "type": "integer",
                            "description": "Длительность в минутах, если end нет",
                        },
                        "body": {
                            "type": "string",
                            "description": "Текст встречи; в конец добавится подпись ИИ-агента",
                        },
                        "location": {"type": "string", "description": "Место или ссылка"},
                        "attendees": {
                            "type": "array",
                            "description": "Кто должен прийти: ФИО или почта",
                            "items": {"type": "string"},
                        },
                        "organizer": {
                            "type": "string",
                            "description": "Чей календарь / от чьего имени. Пусто — текущий пользователь",
                        },
                        "send_invites": {
                            "type": "boolean",
                            "description": "Отправить приглашения участникам. По умолчанию да, если есть attendees",
                        },
                        "events": {
                            "type": "array",
                            "description": (
                                "Несколько встреч за вызов: subject, start, end или duration_minutes, "
                                "attendees, organizer"
                            ),
                            "items": {"type": "object"},
                        },
                    },
                },
                output_schema={"type": "object"},
            ),
            _create_event_classic,
        )


class OutlookUpdateEventComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.update_event",
                title="Изменить встречу в Outlook",
                description=(
                    "Изменяет встречу Exchange по entry_id/item_id: тема, время, место, текст, участники. "
                    "Поля, которых нет во входе, не меняются."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema={
                    "type": "object",
                    "properties": {
                        "entry_id": {"type": "string", "description": "item_id встречи Exchange"},
                        "item_id": {"type": "string"},
                        "store_id": {"type": "string"},
                        "subject": {"type": "string"},
                        "start": {"type": "string", "description": "Начало ISO datetime"},
                        "end": {"type": "string", "description": "Конец ISO datetime"},
                        "location": {"type": "string"},
                        "body": {"type": "string"},
                        "attendees": {"type": "array", "items": {"type": "string"}},
                        "send_invites": {"type": "boolean"},
                    },
                    "required": ["entry_id"],
                },
                output_schema={"type": "object"},
            ),
            update_user_event,
        )


class OutlookDeleteEventComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.delete_event",
                title="Удалить встречу в Outlook",
                description=(
                    "Удаляет встречу Exchange по entry_id/item_id. "
                    "Организатор может отправить участникам отмену."
                ),
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema={
                    "type": "object",
                    "properties": {
                        "entry_id": {"type": "string", "description": "item_id встречи Exchange"},
                        "item_id": {"type": "string"},
                        "store_id": {"type": "string"},
                        "start": {"type": "string"},
                        "send_cancellation": {
                            "type": "boolean",
                            "description": "Отправить отмену участникам",
                        },
                    },
                    "required": ["entry_id"],
                },
                output_schema={"type": "object"},
            ),
            delete_user_event,
        )


class OutlookReadTasksComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.read_tasks",
                title="Чтение задач Outlook",
                description="Задачи Outlook через EWS пока не подключены — возвращает пустой список.",
                side_effect_level=ToolSideEffectLevel.READ,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                timeout_seconds=OUTLOOK_EWS_TIMEOUT_SECONDS,
                input_schema={"type": "object"},
                output_schema={"type": "object"},
            ),
            read_user_tasks,
        )


class OutlookSendOutgoingLetterComTool(EwsBackedTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="outlook.send_outgoing_letter",
                title="Отправить исходящее письмо",
                description=(
                    "Отправляет письмо исходящей корреспонденции через Exchange EWS "
                    "и возвращает файл .eml для прикрепления к документу 1С."
                ),
                side_effect_level=ToolSideEffectLevel.DANGEROUS,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                timeout_seconds=120,
                input_schema={
                    "type": "object",
                    "properties": {
                        "to": {"type": "string", "description": "Email получателя"},
                        "subject": {"type": "string", "description": "Тема письма"},
                        "body": {"type": "string", "description": "Текст письма"},
                        "fio": {"type": "string", "description": "ФИО отправителя"},
                        "position": {"type": "string", "description": "Должность отправителя"},
                        "from_email": {"type": "string", "description": "Почта отправителя"},
                        "work_phone": {"type": "string", "description": "Рабочий телефон из 1С"},
                        "mobile_phone": {"type": "string", "description": "Мобильный телефон из 1С"},
                    },
                    "required": ["to", "subject"],
                },
                output_schema={"type": "object"},
            ),
            send_outgoing_letter,
        )


class EmailCreateDraftComTool(StubTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="email.create_draft",
                title="Создание черновика письма",
                description="Создание черновика отключено в безопасном режиме.",
                side_effect_level=ToolSideEffectLevel.CREATE_DRAFT,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=False,
                input_schema={"type": "object"},
                output_schema={"type": "object"},
            ),
            error_type="DRAFT_DISABLED_FOR_SAFETY",
            error_message=DRAFT_DISABLED_MESSAGE,
        )


class EmailSendComTool(StubTool):
    def __init__(self, worker: BaseWorker | None = None) -> None:
        del worker
        super().__init__(
            ToolDefinition(
                name="email.send",
                title="Отправка письма",
                description="Общая отправка писем отключена в безопасном режиме.",
                side_effect_level=ToolSideEffectLevel.DANGEROUS,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                input_schema={"type": "object"},
                output_schema={"type": "object"},
            ),
            error_type="SEND_DISABLED_FOR_SAFETY",
            error_message=SEND_DISABLED_MESSAGE,
        )


def register_outlook_com_tools(
    registry: ToolRegistry,
    read_worker: BaseWorker | None = None,
    write_worker: BaseWorker | None = None,
) -> None:
    """Зарегистрировать classic Outlook-имена как EWS-обёртки (worker игнорируется)."""
    del read_worker, write_worker
    registry.register(OutlookSearchMailComTool())
    registry.register(OutlookFetchMessageComTool())
    registry.register(OutlookSaveAttachmentComTool())
    registry.register(OutlookSaveMessageComTool())
    registry.register(OutlookReadCalendarComTool())
    registry.register(OutlookMarkReadComTool())
    registry.register(OutlookDisplayMessageComTool())
    registry.register(OutlookCreateEventComTool())
    registry.register(OutlookUpdateEventComTool())
    registry.register(OutlookDeleteEventComTool())
    registry.register(OutlookSendOutgoingLetterComTool())
    registry.register(OutlookReadTasksComTool())
    registry.register(EmailCreateDraftComTool())
    registry.register(EmailSendComTool())
