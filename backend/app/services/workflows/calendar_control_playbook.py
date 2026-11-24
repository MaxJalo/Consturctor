"""Playbook for «Подготовка ПСД к рабочему дню и контроль календаря»."""

from __future__ import annotations

from typing import Any

PSD_CHAIRMAN_FIO = "Амураль Игорь Борисович"
PSD_MEETINGS_FOLDER = "Совещания"

_TITLE_HINTS = (
    "подготовка псд",
    "контроль календаря",
    "календаря псд",
    "рабочему дню и контроль",
)


def is_calendar_control_agent(*parts: str) -> bool:
    blob = " ".join(str(part or "") for part in parts).casefold()
    from app.services.workflows.artifact_close_playbook import is_artifact_close_agent
    from app.services.workflows.rk_meeting_playbook import is_rk_meeting_agent
    from app.services.workflows.sd_meeting_playbook import is_sd_meeting_agent

    from app.services.workflows.daily_assignment_playbook import is_daily_assignment_agent

    if (
        is_artifact_close_agent(blob)
        or is_rk_meeting_agent(blob)
        or is_sd_meeting_agent(blob)
        or is_daily_assignment_agent(blob)
    ):
        return False
    return any(hint in blob for hint in _TITLE_HINTS)


def calendar_control_runtime_tools() -> list[str]:
    return [
        "users.current",
        "outlook.read_calendar",
        "outlook.search_mail",
        "calendar.show_meetings",
        "outlook.create_event",
        "users.list",
        "notify.send",
        "onec.erp_assignments",
        "onec.meeting_protocols",
        "onec.odata_get",
        "report.export_document",
    ]


def calendar_control_schedule_draft() -> dict[str, Any]:
    return {
        "name": "Подготовка ПСД к рабочему дню и контроль календаря",
        "goal": calendar_control_playbook_draft()["goal"],
        "triggers": [
            {
                "kind": "interval",
                "message": (
                    "Утро: календарь ПСД на сегодня, поручения и задачи протоколов "
                    "со сроком сегодня, отчёт Word."
                ),
                "interval_value": 1.0,
                "interval_unit": "days",
                "once": False,
                "weekdays": [0, 1, 2, 3, 4],
                "window_start": "08:30",
                "window_end": "09:00",
            },
            {
                "kind": "interval",
                "message": (
                    "16:00: вечерний прогон, всё на завтра — совещания, поручения "
                    "и задачи протоколов ПСД. Сдвиг только после разрешения."
                ),
                "interval_value": 1.0,
                "interval_unit": "days",
                "once": False,
                "weekdays": [0, 1, 2, 3, 4],
                "window_start": "16:00",
                "window_end": "16:30",
            },
        ],
    }


def calendar_control_playbook_draft() -> dict[str, Any]:
    return {
        "status": "verified",
        "title": "Подготовка ПСД к рабочему дню и контроль календаря",
        "goal": (
            "Держать календарь Председателя совета директоров "
            f"({PSD_CHAIRMAN_FIO}) в Outlook без окон в рабочее время "
            "(кроме обеда 12:00–13:00) и к рабочему дню отдавать отчёт Word: "
            "список встреч, поручения и задачи протоколов ПСД — "
            "что по ним отчитались исполнители. "
            "До 15:00 дата сегодня, с 15:00 дата завтра. "
            "При пересечении или окне — предложить сдвиг, в календарь писать только после разрешения человека."
        ),
        "result": (
            "Word-отчёт: календарь, предложение сдвига, поручения "
            "и задачи протоколов ПСД. До 15:00 дата — сегодня, с 15:00 — завтра. "
            "Сдвиг в Outlook только после HITL."
        ),
        "when_to_run": (
            "Будни 08:30 — календарь на сегодня, поручения и задачи протоколов "
            "со сроком сегодня, отчёт Word. "
            "Будни 16:00 — вечер: совещания, поручения и задачи протоколов на завтра. "
            "По кнопке — то же по текущему времени Москвы."
        ),
        "run_inputs": [],
        "steps": [
            {
                "id": "s1",
                "title": "Кто запустил и чей календарь ПСД",
                "tool": "users.current",
                "system": "constructor",
                "entity": "user",
                "operation": "read",
                "required_params": [],
                "done_when": (
                    f"Известно, совпадает ли текущий пользователь с {PSD_CHAIRMAN_FIO}."
                ),
            },
            {
                "id": "s2",
                "title": "Календарь ПСД на целевой день",
                "tool": "outlook.read_calendar",
                "system": "outlook",
                "entity": "calendar_event",
                "operation": "list",
                "required_params": ["date"],
                "done_when": (
                    f"Прочитан ящик «{PSD_MEETINGS_FOLDER}», встречи "
                    f"{PSD_CHAIRMAN_FIO} (утро=сегодня, вечер=завтра)."
                ),
            },
            {
                "id": "s3",
                "title": "Один поиск писем об отсутствии",
                "tool": "outlook.search_mail",
                "system": "outlook",
                "entity": "mail",
                "operation": "search",
                "required_params": ["query"],
                "done_when": "Один поиск query=отпуск. count=0 — отсутствий нет.",
            },
            {
                "id": "s4",
                "title": "Карточка совещаний",
                "tool": "calendar.show_meetings",
                "system": "constructor",
                "entity": "meetings_card",
                "operation": "show",
                "required_params": [],
                "done_when": "Показана карточка с полной темой и attendees[].",
            },
            {
                "id": "s5",
                "title": "Утро и вечер: список, предложение, create_event после HITL",
                "tool": "outlook.create_event",
                "system": "outlook",
                "entity": "calendar_event",
                "operation": "create",
                "required_params": [],
                "done_when": (
                    "create_event вызван только после карточки HITL или отклонён человеком. "
                    "Если пересечений и окон нет — create_event не вызывался."
                ),
            },
            {
                "id": "s6",
                "title": "Поручения АСТ00 на дату прогона",
                "tool": "onec.erp_assignments",
                "system": "onec",
                "entity": "assignment",
                "operation": "list",
                "required_params": ["customer", "due"],
                "done_when": (
                    f"Один list: customer={PSD_CHAIRMAN_FIO}, only_open=true, "
                    "include_last_day=false. Утро: due=сегодня. Вечер: due=завтра. "
                    "В отчёте номер, тема, исполнитель, срок и report. "
                    "Пустой report — отчёта в журнале нет."
                ),
            },
            {
                "id": "s7",
                "title": "Задачи протоколов ПСД на дату прогона",
                "tool": "onec.meeting_protocols",
                "system": "onec",
                "entity": "protocol_task",
                "operation": "list",
                "required_params": ["tasks_due"],
                "done_when": (
                    "Утро: tasks_due=сегодня. Вечер: tasks_due=завтра. meeting_kind=sd, psd_mark=true. "
                    "В отчёте tasks[]: протокол, пункт, задача, исполнитель, срок, report. "
                    "Каталог сущностей не открывался."
                ),
            },
            {
                "id": "s8",
                "title": "Отчёт Word",
                "tool": "report.export_document",
                "system": "constructor",
                "entity": "report",
                "operation": "export",
                "required_params": ["filename"],
                "done_when": (
                    "Файл Word содержит календарь, предложение, поручения и задачи протоколов ПСД. "
                    "Утро — дата сегодня, вечер — дата завтра."
                ),
            },
        ],
        "runtime": {
            "kind": "calendar_control",
            "tools": calendar_control_runtime_tools(),
        },
    }


def calendar_control_playbook_instructions() -> str:
    return (
        "Агент «Подготовка ПСД к рабочему дню и контроль календаря».\n"
        f"ПСД — {PSD_CHAIRMAN_FIO}. Его совещания лежат в общедоступном ящике "
        f"«{PSD_MEETINGS_FOLDER}», не в личном календаре помощника и не в "
        "календаре Жалыбина.\n"
        "\n"
        "Итог запуска — один файл-отчёт Word через report.export_document. "
        "В чат — краткое содержание и путь к файлу. Отдельный xlsx-план дня не делай.\n"
        "\n"
        "Режим по Москве:\n"
        "- до 15:00, особенно утро / планёрка → УТРО. Всё на сегодня: календарь, "
        "поручения и задачи протоколов.\n"
        "- с 15:00 → ВЕЧЕР. Всё на завтра: совещания, поручения и задачи протоколов. "
        "Запуск после 15:00 — уже вечерний, даже если расписание стоит на 16:00.\n"
        "\n"
        "Дата одна на весь прогон. Утром не подставляй завтра. Вечером не оставляй "
        "поручения и протоколы на сегодня.\n"
        "\n"
        "УТРО (эти шаги, потом стоп). users.current не вызывай, в Constructor не входи:\n"
        "1. outlook.read_calendar — только сегодня: date=сегодня, "
        f"folder={PSD_MEETINGS_FOLDER}, people=[\"{PSD_CHAIRMAN_FIO}\"]. "
        "max_results не передавай. Почту в этом же шаге не вызывай: Outlook COM один. "
        "Инструмент читает общий ящик и оставляет встречи, где ПСД в участниках "
        "или в месте («на уровне ПСД», «кабинет Амураля»). "
        "Пустой список участников встречу не отменяет. "
        "Свой календарь и GetSharedDefaultFolder по ФИО не использовать.\n"
        "2. outlook.search_mail — ровно один раз: query=отпуск, folder=Inbox, "
        "date=сегодня. count=0 = отсутствий нет. Не вызывать снова с "
        "больничный/отсутствие/списком ФИО.\n"
        "3. calendar.show_meetings — сегодняшние встречи ПСД, mark=keep, "
        "полная тема, attendees[].\n"
        "4. Если два слота пересекаются или есть окно — сначала блок «Предложение» "
        "(какую встречу, с какого времени, на какое свободное окно и почему: "
        "разовую сдвигать, регулярную оставлять; длительность та же; "
        "окно в 09:00–18:00 кроме обеда 12:00–13:00), затем "
        f"outlook.create_event (organizer={PSD_CHAIRMAN_FIO}). "
        "Разрешение спрашивает карточка HITL — askQuestion для этого не нужен. "
        "Без подтверждения в календарь не писать. Если пересечений и окон нет — "
        "create_event не вызывать.\n"
        "5. onec.erp_assignments — один вызов: action=list, "
        f"customer={PSD_CHAIRMAN_FIO}, only_open=true, include_last_day=false, "
        "due=сегодня, limit=100. Журнал АСТ00 инструмент читает сам из 1С OData, "
        "в Constructor не входить. В ответе уже поручения со сроком сегодня. "
        "По строке lines: номер поручения, тема topic, исполнитель executor, "
        "срок due и report. Пустой report — «в журнале поручений отчёта нет». "
        "docflow_note перескажи один раз в разделе, это не ошибка. "
        "Если в ответе error — раздел «Поручения не получены» с текстом ошибки, "
        "календарь сохрани. Повтор вызова — один раз. action=tasks, файлы и "
        "карточки по одной не вызывай.\n"
        "6. Задачи протоколов ПСД со сроком сегодня — один вызов "
        "onec.meeting_protocols: meeting_kind=sd, psd_mark=true, tasks_due=сегодня. "
        "Ответ — tasks[]: protocol, point, text, executor, due, report, reported. "
        "reported=false — «не отчитался». count=0 — задач на сегодня нет. "
        "Каталог сущностей не открывать. Если поля tasks в ответе нет — не повторяй "
        "вызов и не листай шапки протоколов: один onec.odata_get "
        "entity=InformationRegister_ТД_ЗадачиПротоколов, "
        "filter=СрокИсполнения ge datetime'ГГГГ-ММ-ДДT00:00:00' and "
        "СрокИсполнения le datetime'ГГГГ-ММ-ДДT23:59:59' (ГГГГ-ММ-ДД — сегодня по Москве), "
        "select=Протокол,Протокол_Type,НомерПунктаПротокола,Задача,Ответственный_Key,"
        "СрокИсполнения,Комментарий,Выполнена, top=200. "
        "Протокол_Key в select и в filter не писать: измерение составное, "
        "1С отвечает HTTP 400. Guid протокола в ответе — поле Протокол. "
        "Затем один onec.odata_get "
        "Document_ТД_Протокол по этому guid как Ref_Key, select=Ref_Key,Number, "
        "и оставь номера, которые начинаются с «ПСД». ФИО — один onec.odata_get "
        "Catalog_Пользователи по Ответственный_Key; если записей нет — "
        "Catalog_ФизическиеЛица по тому же ключу. Пустой Комментарий — «не отчитался». "
        "onec.odata_catalog и onec.sql_query не вызывать. "
        "Если чтение вернуло error — раздел с текстом ошибки, остальной отчёт сохрани.\n"
        "7. report.export_document — filename=Подготовка_ПСД_YYYY-MM-DD, format=docx, "
        "title=Подготовка ПСД к рабочему дню. sections: «Календарь» (время, тема, кто нужен), "
        "«Предложение» (сдвиг или «сдвигов нет»), «Поручения со сроком сегодня» "
        "(| Номер | Поручение | Исполнитель | Срок | Что отчитался |), "
        "«Задачи протоколов ПСД со сроком сегодня» "
        "(| Протокол | Пункт | Задача | Исполнитель | Срок | Что отчитался |). "
        "Если строк нет — в теле раздела так и напиши.\n"
        "8. ## WORK_RESULT: дата, путь к файлу, сколько встреч, сколько поручений "
        "со сроком сегодня, сколько задач протоколов ПСД со сроком сегодня, предложение. "
        "ACTIONS. TESTS: PASS.\n"
        "Нельзя утром: users.current, askQuestion, web_search, imap.*, "
        "второй search_mail, вопрос «что должен делать агент», "
        "create_event без HITL, excel.*, onec.odata_catalog, onec.sql_query.\n"
        "\n"
        "ВЕЧЕР (запуск в 15:00 и позже). Дата всего прогона — завтра по Москве. "
        "В отчёте обязательны три блока на эту дату, ни один не пропускай: "
        "совещания на завтра, поручения со сроком завтра, задачи протоколов ПСД "
        "со сроком завтра.\n"
        f"1. outlook.read_calendar — завтра: date=завтра, folder={PSD_MEETINGS_FOLDER}, "
        f"people=[\"{PSD_CHAIRMAN_FIO}\"]. Совещания на завтра: время, тема, кто нужен. "
        "max_results не передавай. Почту в этом же шаге не вызывай.\n"
        "2. outlook.search_mail — один раз: query=отпуск, folder=Inbox, date=завтра.\n"
        "3. calendar.show_meetings — встречи на завтра: keep / add-green / cancel-red, "
        "полная тема, attendees[].\n"
        "4. Окно = промежуток между встречами завтра в 09:00–18:00. Обед 12:00–13:00 "
        "и хвост после последней встречи до 18:00 окном не считать. "
        "Пересечение или окно — блок «Предложение» и "
        f"outlook.create_event (organizer={PSD_CHAIRMAN_FIO}) только после HITL. "
        "Длительности не менять, новые совещания не выдумывать. "
        "Без пересечений и окон create_event не вызывать.\n"
        "5. onec.erp_assignments — один вызов: action=list, "
        f"customer={PSD_CHAIRMAN_FIO}, only_open=true, include_last_day=false, "
        "due=завтра, limit=100. Поручения в вечерний отчёт обязательны, срок — завтра, "
        "не сегодня. Пустой report — «в журнале поручений отчёта нет».\n"
        "6. onec.meeting_protocols — один вызов: meeting_kind=sd, psd_mark=true, "
        "tasks_due=завтра. Задачи протоколов в вечерний отчёт обязательны, срок — завтра, "
        "не сегодня. reported=false — «не отчитался». Если поля tasks нет — "
        "запасной onec.odata_get регистра ТД_ЗадачиПротоколов на завтрашнюю дату "
        "с тем же select, что утром (поле Протокол, не Протокол_Key), "
        "и номера с «ПСД», каталог не открывать.\n"
        "7. report.export_document — sections: «Совещания на завтра», «Предложение», "
        "«Поручения со сроком завтра», «Задачи протоколов ПСД со сроком завтра». "
        "Пустой блок так и подпиши, не выкидывай раздел.\n"
        "8. ## WORK_RESULT: путь к файлу, сколько совещаний на завтра, сколько поручений "
        "со сроком завтра, сколько задач протоколов со сроком завтра, предложение, "
        "итог HITL. Дальше инструменты не вызывать.\n"
        "\n"
        "Если calendars[].status не meetings/own/shared/visible — напиши "
        "«нет доступа к ящику Совещания» и остановись, отчёт не собирай. "
        "Не подставляй личный календарь. status=meetings и встреч нет — "
        "у ПСД нет встреч в этот день, в отчёте так и напиши. "
        "Таймаут — это не пустой день: повтори outlook.read_calendar один раз "
        "без max_results и не одновременно с почтой. Снова нет ответа — "
        "напиши «календарь не прочитан», а не «встреч нет».\n"
        "\n"
        "Суббота, воскресенье и праздники РФ 2026 (1–8 янв, 23 фев, 8 мар, "
        "1 и 9 мая, 12 июн, 4 ноя) — сказать «нерабочий день» и остановиться. "
        "web_search не нужен.\n"
        "\n"
        "Сдвиг: вызови outlook.create_event и дождись разрешения HITL. "
        "Не пиши в календарь молча и не спрашивай то же через askQuestion.\n"
        "\n"
        "Нельзя: imap.list_unread / imap.search; писать в календарь без HITL; "
        "рассылать приглашения вручную; выдумывать встречи или отчёты исполнителей; "
        "делать xlsx-план дня; открывать каталог 1С в поиске поручений и задач "
        "протоколов; спрашивать расписание агента на рабочем прогоне."
    )


def calendar_control_local_playbook(
    *, title: str, demo_text: str = "", answered_scope: str = ""
) -> dict[str, Any]:
    scope = (answered_scope or "").strip()
    scope_line = f"Объём запуска:\n{scope}\n\n" if scope else ""
    summary = (demo_text or calendar_control_playbook_instructions()).strip()
    if len(summary) > 2500:
        summary = summary[:2500] + "…"
    return {
        "instructions": f"{scope_line}{calendar_control_playbook_instructions()}",
        "example_run": summary,
        "demo_ok": True,
        "tools": calendar_control_runtime_tools(),
        "name": title or "Подготовка ПСД к рабочему дню и контроль календаря",
        "expected_result": calendar_control_playbook_draft()["result"],
        "triggers": calendar_control_schedule_draft()["triggers"],
        "when_to_run": calendar_control_playbook_draft()["when_to_run"],
        "steps": calendar_control_playbook_draft()["steps"],
    }


def _keep_stored_calendar_prompt(text: str) -> bool:
    """Промпт из базы уже про поручения и протоколы: не подменять его шаблоном сервера."""
    folded = str(text or "").casefold().replace("ё", "е")
    if "informationregister_тд_задачипротоколов" in folded:
        return True
    return "поручен" in folded and "протокол" in folded


def apply_calendar_control_config(
    local_run: dict[str, Any] | None, *, title: str, notes: str
) -> dict[str, Any]:
    local = dict(local_run or {})
    blob = f"{title} {notes}"
    if not is_calendar_control_agent(blob):
        return local
    draft = calendar_control_playbook_draft()
    stored = local.get("playbook") if isinstance(local.get("playbook"), dict) else {}
    stored_text = str(stored.get("instructions") or "")
    # Короткий устный список сервер по-прежнему заменяет. Готовый промпт из базы,
    # где уже есть поручения и протоколы, не трогать.
    if _keep_stored_calendar_prompt(stored_text):
        playbook = dict(stored)
        tools = [
            name
            for name in (playbook.get("tools") or local.get("tools") or [])
            if name not in {"onec.odata_catalog", "onec.sql_query"}
        ]
        for name in (
            "onec.erp_assignments",
            "onec.meeting_protocols",
            "onec.odata_get",
            "report.export_document",
        ):
            if name not in tools:
                tools.append(name)
        playbook["tools"] = tools
        local["playbook"] = playbook
        local["playbook_draft"] = draft
        local["schedule_draft"] = calendar_control_schedule_draft()
        local["runtime"] = str(local.get("runtime") or "mcp")
        local["tools"] = tools
        local["ui_mode"] = "chat"
        return local
    playbook = calendar_control_local_playbook(title=title or draft["title"], demo_text=notes)
    local["playbook"] = playbook
    local["playbook_draft"] = draft
    local["schedule_draft"] = calendar_control_schedule_draft()
    local["runtime"] = str(local.get("runtime") or "mcp")
    local["tools"] = calendar_control_runtime_tools()
    local["ui_mode"] = "chat"
    return local


def apply_calendar_control_plan_runtime(
    plan_data: dict[str, Any] | None, *, title: str, notes: str
) -> dict[str, Any]:
    plan = dict(plan_data or {})
    if not is_calendar_control_agent(title, notes, plan.get("goal") or ""):
        return plan
    seed = calendar_control_playbook_draft()
    runtime = dict(plan.get("runtime") or {})
    runtime["kind"] = "calendar_control"
    runtime["tools"] = calendar_control_runtime_tools()
    plan["runtime"] = runtime
    plan["steps"] = seed["steps"]
    plan["goal"] = seed["goal"]
    plan["constraints"] = [
        "При пересечении или окне — предложить какую встречу куда перенести "
        "и вызвать outlook.create_event. Запись только после HITL.",
        "Утром не задавать askQuestion и не повторять search_mail.",
        "Поручения и задачи протоколов ПСД: до 15:00 срок сегодня, с 15:00 срок завтра. "
        "Каталог 1С для них не открывать.",
        "Итог — Word-отчёт, не xlsx-план дня.",
        "Не писать в Outlook без разрешения человека.",
    ]
    if not (plan.get("title") or "").strip():
        plan["title"] = title or seed["title"]
    return plan
