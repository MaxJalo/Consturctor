"""Human-in-the-loop: запись — только после подтверждения на странице агента."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEventLoop, QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.ui.theme import COLOR_CONTENT_MUTED, MAIN_TEXT, app_font

logger = logging.getLogger(__name__)

AUTONOMY_LEVEL = 1
HUMAN_REJECTED = "отклонено человеком"

_NEVER_CONFIRM = frozenset(
    {
        "notify.send",
        "notify",
        "chat.send_direct",
        "code.write_python",
        "code.run_python",
        "report.export_document",
        "report.closure_check",
        "office.format_document",
    }
)

_READ_EXACT = frozenset(
    {
        "get_current_date",
        "kpi.read_methodology",
        "web_search",
        "site_browser",
        "browser.search_web",
        "browser.open_page",
        "browser.list_installed_browsers",
        "browser.screenshot",
        "browser.get_page_html",
        "outlook.search_mail",
        "outlook.read_calendar",
        "outlook.ews_user_calendar",
        "outlook.ews_user_search_mail",
        "outlook.ews_user_fetch_message",
        "outlook.ews_user_mark_read",
        "outlook.ews_user_save_attachment",
        "calendar.show_meetings",
        "excel.list_files",
        "excel.read_workbook",
        "office.read_file",
        "onec.odata_catalog",
        "onec.odata_get",
        "onec.sql_query",
        "onec.erp_assignments",
        "onec.download_artifact",
        "onec.erp_write_probe",
        "onec.erp_tasks_current",
        "onec.erp_tasks_period",
        "onec.erp_subordinate_tasks",
        "onec.docflow_tasks",
        "onec.open_form",
        "onec.meeting_service_notes",
        "meetings.memo_requests",
        "outlook.ews_availability",
        "onec.meeting_protocols",
        "agent.wait",
        "turboproject",
        "users.list",
        "audio.transcribe",
        "audio.transcript",
        "audio.speakers",
        "audio.bind_speakers",
        "audio.propose_speakers",
        "audio.transcript_docx",
        "users.current",
        "users.subordinates",
        "agent.schedule",
        "agent.schedule.cancel",
    }
)
_READ_PREFIXES = ("onec.search_", "onec.get_", "imap.", "turboproject.")

_host: "_ConfirmHost | None" = None
_away_notify: Callable[[str, str, str], None] | None = None
_inline_hosts: dict[int, tuple[QWidget, str]] = {}
_pending: list["_PendingConfirm"] = []

_CARD_QSS = """
QFrame#HitlCard {
    background: #E8F3FB;
    border: 1px solid #B7D4E8;
    border-radius: 16px;
}
"""
_RESOLVED_QSS = """
QFrame#HitlCard {
    background: #F4F7F6;
    border: 1px solid rgba(16,24,23,0.10);
    border-radius: 10px;
}
"""
_ACCEPT_QSS = """
QPushButton {
    background: #08745F; color: #FFFFFF; border: none;
    border-radius: 12px; padding: 8px 16px;
}
QPushButton:hover { background: #0A8670; }
QPushButton:disabled { background: #A8C8BF; color: #EAF7F3; }
"""
_REJECT_QSS = """
QPushButton {
    background: #FFFFFF; color: #9B1C1C;
    border: 1px solid rgba(155,28,28,0.35);
    border-radius: 12px; padding: 8px 16px;
}
QPushButton:hover { background: #FFF4F4; }
QPushButton:disabled { background: #F4F7F6; color: #9DB3AD; border-color: rgba(16,24,23,0.10); }
"""


def never_confirm(name: str) -> bool:
    return (name or "").strip() in _NEVER_CONFIRM


def is_read_tool(name: str) -> bool:
    from app.tools.tool_names import matches_known_tool, resolve_tool_name

    tool = resolve_tool_name((name or "").strip(), _READ_EXACT | _NEVER_CONFIRM)
    if tool in _NEVER_CONFIRM or tool in _READ_EXACT:
        return True
    if matches_known_tool(tool, _READ_EXACT | _NEVER_CONFIRM):
        return True
    return any(tool.startswith(prefix) for prefix in _READ_PREFIXES)


def needs_confirmation(name: str) -> bool:
    if never_confirm(name):
        return False
    return not is_read_tool(name)


def workflow_id_from_arguments(arguments: dict | None) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    ctx = args.get("runtime_context") if isinstance(args.get("runtime_context"), dict) else {}
    return str(
        args.get("workflow_id")
        or args.get("agent_id")
        or ctx.get("workflow_id")
        or ctx.get("agent_id")
        or ""
    ).strip()


_TOOL_EXPLAIN: dict[str, tuple[str, str]] = {
    "onec.odata_post": (
        "Запись в 1С",
        "Создаёт новый документ или элемент справочника в 1С. Это изменение базы, не чтение.",
    ),
    "onec.odata_patch": (
        "Изменение в 1С",
        "Меняет уже существующий объект в 1С. Указанные поля будут перезаписаны.",
    ),
    "onec.attach_file": (
        "Файл в 1С",
        "Прикрепляет файл из папки агента к документу в 1С.",
    ),
    "onec.erp_assignments": (
        "Поручения в 1С",
        "Откроет журнал поручений АСТ00.",
    ),
    "onec.erp_assignments_write": (
        "Изменение поручения",
        "Создаёт или меняет карточку журнала АСТ00, либо пишет комментарий исполнителю.",
    ),
    "onec.meeting_protocol_write": (
        "Протокол в 1С",
        "Создаёт или обновляет черновик протокола совещания (ТД_Протокол) с участниками, "
        "повесткой, решениями и поставленными задачами. При обновлении разделы черновика "
        "перезаписываются целиком. Документ не проводится — его проверит секретарь. "
        "В проведённый протокол дописывает задачи в регистр задач протоколов "
        "и отмечает там выполненные задачи.",
    ),
    "onec.incoming_correspondence_write": (
        "Входящая в 1С",
        "Создаёт документ входящей корреспонденции через OData и прикрепляет .msg письма.",
    ),
    "outlook.send_mail": (
        "Отправка письма",
        "Отправляет письмо через Outlook. Получатели его увидят сразу.",
    ),
    "email.send": (
        "Отправка письма",
        "Отправляет письмо через Outlook. Получатели его увидят сразу.",
    ),
    "email.create_draft": (
        "Черновик письма",
        "Создаёт черновик в Outlook. Письмо ещё не уйдёт, пока его не отправят.",
    ),
    "excel.create_workbook": (
        "Создание Excel",
        "Создаёт новую книгу Excel в папке агента.",
    ),
    "outlook.ews_user_create_event": (
        "Встреча в Exchange",
        "Создаёт встречу в календаре Exchange от имени текущего пользователя. "
        "Приглашения уходят только если это явно указано.",
    ),
    "outlook.ews_user_update_event": (
        "Изменение встречи Exchange",
        "Меняет уже существующую встречу в календаре Exchange.",
    ),
    "outlook.ews_user_delete_event": (
        "Удаление встречи Exchange",
        "Убирает встречу из календаря Exchange. Отмена участникам уходит только если это явно указано.",
    ),
    "outlook.create_event": (
        "Встреча в Outlook",
        "Создаёт событие в календаре Outlook. Можно указать участников и организатора. "
        "В теме и тексте будет пометка, что это ИИ-агент.",
    ),
    "outlook.ews_create_meeting": (
        "Совещание в календаре «Совещания»",
        "Создаёт совещание в общем календаре «Совещания» и сразу рассылает приглашения "
        "участникам и Амуралю И.Б.",
    ),
    "report.export_document": (
        "Отчёт в файл",
        "Сохраняет оформленный отчёт файлом (Word или Markdown) в папке агента.",
    ),
    "office.format_document": (
        "Оформление Excel/Word",
        "Создаёт или переоформляет Excel и Word корпоративным шаблоном.",
    ),
    "excel.edit_workbook": (
        "Изменение Excel",
        "Правит существующую книгу Excel в папке агента.",
    ),
    "excel.write_action_tracker": (
        "Запись Action Tracker",
        "Записывает в Action Tracker все поручения и все протоколы ПСД из последних выборок 1С.",
    ),
    "code.write_python": (
        "Запись кода",
        "Сохраняет Python-файл в папке агента.",
    ),
    "code.run_python": (
        "Запуск кода",
        "Запускает Python-скрипт на этом компьютере.",
    ),
    "workspace.powershell_run": (
        "Команда PowerShell",
        "Выполняет команду PowerShell в папке агента.",
    ),
    "browser.click": (
        "Клик в браузере",
        "Нажимает элемент на открытой странице.",
    ),
    "browser.type_text": (
        "Ввод в браузере",
        "Вводит текст в поле на открытой странице.",
    ),
    "browser.navigate": (
        "Переход в браузере",
        "Открывает указанный адрес в браузере агента.",
    ),
    "plan_export": (
        "Выгрузка с ЭТП",
        "Ищет закупки по ключам и сохраняет Excel на рабочий стол.",
    ),
}

_ENTITY_KINDS = (
    ("Document_", "документ"),
    ("Catalog_", "справочник"),
    ("InformationRegister_", "регистр сведений"),
    ("AccumulationRegister_", "регистр накопления"),
    ("ChartOfCharacteristicTypes_", "план видов характеристик"),
    ("Enum_", "перечисление"),
)


def _human_entity(entity: str) -> str:
    raw = str(entity or "").strip()
    if not raw:
        return ""
    kind = "объект 1С"
    name = raw
    for prefix, label in _ENTITY_KINDS:
        if raw.startswith(prefix):
            kind = label
            name = raw[len(prefix) :]
            break
    name = name.replace("_", " ").strip()
    if name:
        return f"{kind} «{name}»"
    return kind


def _clip(text: str, max_len: int = 180) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= max_len:
        return value
    return value[: max_len - 1].rstrip() + "…"


def _assignment_facts(args: dict) -> list[str]:
    facts: list[str] = []
    number = str(args.get("number") or "").strip()
    if number:
        facts.append(f"поручение {number}")
    customer = str(args.get("customer") or "").strip()
    if customer:
        facts.append(f"заказчик {customer}")
    topic = str(args.get("topic") or "").strip()
    if topic:
        facts.append(f"о чём: {_clip(topic, 120)}")
    status = str(args.get("status") or "").strip()
    if status:
        facts.append(f"статус {status}")
    due = str(args.get("due") or "").strip()
    if due:
        facts.append(f"срок {due}")
    comment = str(args.get("comment") or "").strip()
    if comment:
        facts.append(f"комментарий: {_clip(comment, 140)}")
    query = str(args.get("query") or "").strip()
    if query:
        facts.append(f"ищет «{_clip(query, 80)}»")
    performer = str(args.get("performer") or "").strip()
    if performer:
        facts.append(f"исполнитель {performer}")
    limit = args.get("limit")
    if isinstance(limit, int) and limit > 0:
        facts.append(f"не больше {limit} записей")
    if args.get("include_last_day") is True or (
        args.get("include_last_day") is None and str(args.get("action") or "list").lower() == "list"
    ):
        if str(args.get("action") or "list").lower() == "list" and args.get("only_open") is not True:
            facts.append("открытые и за сегодня")
    if args.get("only_open") is True:
        facts.append("только открытые")
    return facts


def _explain_assignments(tool: str, args: dict) -> tuple[str, str]:
    action = str(args.get("action") or ("list" if tool == "onec.erp_assignments" else "update")).strip().lower()
    number = str(args.get("number") or "").strip()
    facts = _assignment_facts(args)
    extra = ". ".join(item[0].upper() + item[1:] if item else item for item in facts)
    extra = f"{extra}." if extra else ""
    if tool == "onec.erp_assignments":
        titles = {
            "get": (
                "Карточка поручения",
                f"Откроет карточку поручения{(' ' + number) if number else ''} в 1С.",
            ),
            "files": ("Файлы поручения", "Покажет файлы поручения в 1С."),
            "download": ("Файл поручения", "Скачает файл из поручения 1С."),
            "tasks": ("Задачи по поручениям", "Покажет задачи исполнителей по поручениям."),
            "protocols": ("Протоколы поручений", "Покажет протоколы, связанные с поручениями."),
        }
        title, base = titles.get(
            action,
            ("Поручения в 1С", "Откроет журнал поручений АСТ00."),
        )
        return title, " ".join(part for part in (base, extra) if part).strip()
    if action == "create":
        return "Новое поручение", " ".join(
            part for part in ("Создаст новую карточку в журнале поручений 1С.", extra) if part
        ).strip()
    if action == "comment_task":
        return "Комментарий исполнителю", " ".join(
            part
            for part in ("Напишет комментарий в задачу исполнителя поручения.", extra)
            if part
        ).strip()
    return "Изменение поручения", " ".join(
        part
        for part in (
            f"Изменит{(' поручение ' + number) if number else ' поручение'} в журнале 1С.",
            extra,
        )
        if part
    ).strip()


def _body_facts(body: object) -> list[str]:
    if not isinstance(body, dict):
        return []
    facts: list[str] = []
    number = str(body.get("Number") or body.get("Номер") or "").strip()
    if number:
        facts.append(f"номер {number}")
    date = str(body.get("Date") or body.get("Дата") or "").strip()
    if date:
        facts.append(f"дата {date}")
    posted = body.get("Posted")
    if posted is False:
        facts.append("черновик, без проведения")
    elif posted is True:
        facts.append("с проведением")
    comment = str(body.get("Comment") or body.get("Комментарий") or "").strip()
    if comment:
        clipped = comment if len(comment) <= 220 else comment[:217].rstrip() + "…"
        facts.append(f"комментарий: {clipped}")
    return facts


def explain_tool(name: str, arguments: dict | None = None) -> tuple[str, str]:
    """Человеческое название и что сделает этот вызов."""
    tool = (name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    title, base = _TOOL_EXPLAIN.get(
        tool,
        (tool or "инструмент", "Выполнит действие во внешней системе. Без подтверждения операция не пройдёт."),
    )
    extra: list[str] = []
    if tool in {"onec.erp_assignments", "onec.erp_assignments_write"}:
        return _explain_assignments(tool, args)
    if tool in {"onec.odata_post", "onec.odata_patch"}:
        entity = _human_entity(str(args.get("entity") or args.get("entitySet") or ""))
        if entity:
            verb = "создать" if tool == "onec.odata_post" else "изменить"
            extra.append(f"Сейчас агент хочет {verb} {entity}.")
        extra.extend(_body_facts(args.get("body")))
        ref_key = str(args.get("ref_key") or args.get("Ref_Key") or "").strip()
        if tool == "onec.odata_patch" and ref_key:
            extra.append(f"объект {ref_key}")
    elif tool == "onec.attach_file":
        filename = str(args.get("filename") or "").strip()
        if filename:
            extra.append(f"Файл: {filename}.")
    elif tool in {
        "excel.create_workbook",
        "excel.edit_workbook",
        "excel.write_action_tracker",
        "office.format_document",
        "report.export_document",
    }:
        filename = str(args.get("filename") or args.get("path") or "").strip()
        if filename:
            extra.append(f"Файл: {filename}.")
    elif tool == "outlook.ews_create_meeting":
        subject = str(args.get("subject") or "").strip()
        start = str(args.get("start") or "").strip().replace("T", " ")
        location = str(args.get("location") or "").strip()
        attendees = args.get("attendees")
        if subject:
            extra.append(f"Тема: {subject}.")
        if start:
            extra.append(f"Начало: {start}.")
        if location:
            extra.append(f"Место: {location}.")
        if isinstance(attendees, list) and attendees:
            extra.append(f"Участники: {', '.join(str(item) for item in attendees)}.")
    elif tool == "outlook.create_event":
        subject = str(args.get("subject") or args.get("title") or "").strip()
        start = str(args.get("start") or args.get("start_at") or "").strip()
        batch = args.get("events")
        if isinstance(batch, list) and batch:
            extra.append(f"Встреч: {len(batch)}.")
        if subject:
            extra.append(f"Тема: {subject}.")
        if start:
            extra.append(f"Начало: {start}.")
        organizer = str(args.get("organizer") or args.get("organizer_fio") or "").strip()
        if organizer:
            extra.append(f"Организатор: {organizer}.")
        attendees = args.get("attendees") or args.get("people") or args.get("required_attendees")
        if attendees:
            extra.append(f"Участники: {attendees}.")
    elif tool in {"outlook.send_mail", "email.send", "email.create_draft"}:
        to = args.get("to") or args.get("recipients") or args.get("email")
        subject = str(args.get("subject") or args.get("тема") or "").strip()
        if to:
            extra.append(f"Кому: {to}.")
        if subject:
            extra.append(f"Тема: {subject}.")
    parts = [base]
    if extra:
        parts.append(" ".join(extra))
    return title, " ".join(part for part in parts if part).strip()


def host_is_eligible(*, wanted: str, host_workflow_id: str, visible: bool) -> bool:
    """Синий блок только на видимой formation/run. Чужой агент не перехватывает."""
    if not visible:
        return False
    if wanted and host_workflow_id and host_workflow_id != wanted:
        return False
    return True


def page_is_in_view(host: QWidget) -> bool:
    if host is None or not host.isVisible():
        return False
    window = host.window()
    if window is None or not window.isVisible() or bool(window.isMinimized()):
        return False
    return True


def install_confirm_host(parent: QObject | None = None) -> None:
    global _host
    if _host is None:
        _host = _ConfirmHost(parent)


def set_reveal_callback(callback: Callable[[], None] | None) -> None:
    """Сохранено для совместимости. Окно больше не поднимаем сами."""
    _ = callback


def set_away_notify_callback(callback: Callable[[str, str, str], None] | None) -> None:
    global _away_notify
    _away_notify = callback


def register_inline_host(host: QWidget, workflow_id: str = "") -> None:
    _inline_hosts[id(host)] = (host, str(workflow_id or "").strip())


def set_host_workflow_id(host: QWidget, workflow_id: str) -> None:
    wid = str(workflow_id or "").strip()
    _inline_hosts[id(host)] = (host, wid)
    if wid:
        attach_pending_for(wid)


def unregister_inline_host(host: QWidget) -> None:
    _inline_hosts.pop(id(host), None)


def has_pending_for(workflow_id: str) -> bool:
    wanted = str(workflow_id or "").strip()
    return any(item.workflow_id == wanted and not item.answered for item in _pending)


def notification_opens_live(workflow_id: str) -> bool:
    """Клик по уведомлению: живой агент, если ждём подтверждение."""
    return has_pending_for(workflow_id)


def attach_feed_widget(widget: QWidget, workflow_id: str = "") -> bool:
    """Повесить виджет в ленту видимой formation/run страницы."""
    host = _active_inline_host(str(workflow_id or "").strip())
    attach = getattr(host, "attach_hitl_card", None) if host is not None else None
    if not callable(attach):
        return False
    attach(widget)
    return True


def attach_pending_for(workflow_id: str) -> None:
    wanted = str(workflow_id or "").strip()
    if not wanted:
        return
    host = _active_inline_host(wanted)
    if host is None:
        return
    attach = getattr(host, "attach_hitl_card", None)
    if not callable(attach):
        return
    for item in _pending:
        if item.workflow_id != wanted or item.attached:
            continue
        attach(item.card)
        item.attached = True
    from app.ui.widgets.result_file_card import flush_pending_result_files

    flush_pending_result_files()


def _active_inline_host(workflow_id: str = "") -> QWidget | None:
    wanted = str(workflow_id or "").strip()
    unbound: QWidget | None = None
    for host, wid in reversed(list(_inline_hosts.values())):
        if not hasattr(host, "attach_hitl_card"):
            continue
        visible = page_is_in_view(host)
        if not host_is_eligible(wanted=wanted, host_workflow_id=wid, visible=visible):
            continue
        if wanted and wid == wanted:
            return host
        if wanted and not wid:
            unbound = host
            continue
        if not wanted:
            return host
    return unbound


@dataclass
class _PendingConfirm:
    workflow_id: str
    card: QWidget
    attached: bool = False
    answered: bool = False


class HitlConfirmCard(QFrame):
    accepted = Signal()
    rejected = Signal()

    def __init__(
        self,
        tool: str,
        preview: str,
        parent: QWidget | None = None,
        arguments: dict | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("HitlCard")
        self.setStyleSheet(_CARD_QSS)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._human_title, explanation = explain_tool(tool, arguments)
        self._title = QLabel(f"Агент хочет: {self._human_title}")
        self._title.setFont(app_font(13, QFont.Weight.DemiBold))
        self._title.setWordWrap(True)
        self._title.setStyleSheet(f"color: {MAIN_TEXT.name()}; background: transparent;")
        self._tech = QLabel(f"Инструмент «{tool}».")
        self._tech.setFont(app_font(11))
        self._tech.setWordWrap(True)
        self._tech.setStyleSheet("color: #5B6B74; background: transparent;")
        self._what = QLabel(explanation)
        self._what.setFont(app_font(12))
        self._what.setWordWrap(True)
        self._what.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._what.setStyleSheet(f"color: {MAIN_TEXT.name()}; background: transparent;")
        self._body = QLabel(preview or "")
        self._body.setFont(app_font(11))
        self._body.setWordWrap(True)
        self._body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._body.setStyleSheet(f"color: {COLOR_CONTENT_MUTED.name()}; background: transparent;")
        self._params = QLabel("Параметры запроса")
        self._params.setFont(app_font(11, QFont.Weight.DemiBold))
        self._params.setStyleSheet("color: #5B6B74; background: transparent;")
        self._hint = QLabel("Разрешить выполнение? Без подтверждения операция будет отклонена.")
        self._hint.setFont(app_font(11))
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet("color: #5B6B74; background: transparent;")
        self._params.hide()
        self._body.hide()
        self._hint.hide()
        self._status = QLabel("")
        self._status.setFont(app_font(12, QFont.Weight.Medium))
        self._status.setStyleSheet(f"color: {COLOR_CONTENT_MUTED.name()}; background: transparent;")
        self._status.hide()
        self._reject = QPushButton("не принимать")
        self._reject.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reject.setFixedHeight(34)
        self._reject.setFont(app_font(12, QFont.Weight.DemiBold))
        self._reject.setStyleSheet(_REJECT_QSS)
        self._accept = QPushButton("принять")
        self._accept.setCursor(Qt.CursorShape.PointingHandCursor)
        self._accept.setFixedHeight(34)
        self._accept.setMinimumWidth(110)
        self._accept.setFont(app_font(12, QFont.Weight.DemiBold))
        self._accept.setStyleSheet(_ACCEPT_QSS)
        self._reject.clicked.connect(self.rejected.emit)
        self._accept.clicked.connect(self.accepted.emit)
        self._buttons = QWidget()
        self._buttons.setStyleSheet("background: transparent;")
        buttons = QHBoxLayout(self._buttons)
        buttons.setContentsMargins(0, 4, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self._reject, 0)
        buttons.addStretch(1)
        buttons.addWidget(self._accept, 0)
        self._detail = [
            self._title,
            self._tech,
            self._what,
            self._params,
            self._body,
            self._hint,
            self._buttons,
        ]
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 10, 12, 10)
        self._layout.setSpacing(6)
        self._layout.addWidget(self._title)
        self._layout.addWidget(self._tech)
        self._layout.addWidget(self._what)
        self._layout.addWidget(self._status)
        self._layout.addWidget(self._buttons)

    def set_resolved(self, accepted: bool) -> None:
        for widget in self._detail:
            widget.hide()
        self.setStyleSheet(_RESOLVED_QSS)
        self._layout.setContentsMargins(12, 8, 12, 8)
        self._layout.setSpacing(0)
        verb = "подтвердили" if accepted else "отклонили"
        self._status.setText(f"Вы {verb}: {self._human_title}")
        self._status.setStyleSheet(f"color: {COLOR_CONTENT_MUTED.name()}; background: transparent;")
        self._status.show()

    def resolved_text(self) -> str:
        return self._status.text()


def confirm_level1_tool(tool: str, arguments: dict | None = None) -> bool:
    """True — можно вызывать инструмент."""
    if not needs_confirmation(tool):
        return True
    if QApplication.instance() is None:
        return False
    return _bridge().confirm(tool, arguments or {})


class _ConfirmHost(QObject):
    asked = Signal(str, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._ok = False
        self.asked.connect(self._on_ask, Qt.ConnectionType.BlockingQueuedConnection)

    def confirm(self, tool: str, arguments: dict) -> bool:
        preview = _preview_arguments(arguments)
        workflow_id = workflow_id_from_arguments(arguments)
        app = QApplication.instance()
        if app is not None and QThread.currentThread() is app.thread():
            return self._show(tool, preview, workflow_id, arguments)
        self.asked.emit(tool, (preview, workflow_id, arguments))
        return self._ok

    @Slot(str, object)
    def _on_ask(self, tool: str, payload: object) -> None:
        preview, workflow_id, arguments = "", "", {}
        if isinstance(payload, tuple) and len(payload) >= 2:
            preview = str(payload[0] or "")
            workflow_id = str(payload[1] or "")
            if len(payload) >= 3 and isinstance(payload[2], dict):
                arguments = payload[2]
        else:
            preview = str(payload or "")
        self._ok = self._show(tool, preview, workflow_id, arguments)

    def _show(self, tool: str, preview: str, workflow_id: str, arguments: dict | None = None) -> bool:
        loop = QEventLoop(self)
        answered = False
        accepted = False
        card = HitlConfirmCard(tool, preview, arguments=arguments)
        item = _PendingConfirm(workflow_id=workflow_id, card=card, attached=False)
        _pending.append(item)

        def _accept() -> None:
            nonlocal answered, accepted
            answered = True
            accepted = True
            item.answered = True
            card.set_resolved(True)
            loop.quit()

        def _reject() -> None:
            nonlocal answered, accepted
            answered = True
            accepted = False
            item.answered = True
            card.set_resolved(False)
            loop.quit()

        card.accepted.connect(_accept)
        card.rejected.connect(_reject)

        host = _active_inline_host(workflow_id)
        if host is not None:
            attach = getattr(host, "attach_hitl_card", None)
            if callable(attach):
                attach(card)
                item.attached = True
        _notify_away(workflow_id, tool, preview, arguments)

        while not answered:
            loop.exec()
        if item in _pending:
            _pending.remove(item)
        return accepted


def _notify_away(
    workflow_id: str,
    tool: str,
    preview: str,
    arguments: dict | None = None,
) -> None:
    if _away_notify is None:
        return
    title, explanation = explain_tool(tool, arguments)
    body = f"{title}. {explanation}".strip()
    _ = preview
    try:
        _away_notify(workflow_id, tool, body)
    except Exception:  # noqa: BLE001
        logger.warning("HITL Windows notify failed tool=%s", tool, exc_info=True)


def _bridge() -> _ConfirmHost:
    global _host
    app = QApplication.instance()
    if _host is None:
        _host = _ConfirmHost()
        if app is not None and _host.thread() is not app.thread():
            _host.moveToThread(app.thread())
    return _host


def _preview_arguments(arguments: dict) -> str:
    if not arguments:
        return ""
    skip = {"runtime_context", "workflow_id", "agent_id"}
    shown = {key: value for key, value in arguments.items() if key not in skip}
    if not shown:
        return ""
    try:
        text = json.dumps(shown, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        text = str(shown)
    if len(text) > 4000:
        return text[:4000].rstrip() + "…"
    return text
