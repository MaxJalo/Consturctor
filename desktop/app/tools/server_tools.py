"""Server-executed tools exposed to the local Cursor SDK agent.

These tools do not run on the desktop. They are proxied to the Constructor
backend via POST /api/v1/tools/{name}/invoke (see host.py). The schemas mirror
backend/app/services/local_mcp.py so the agent gets the same rich argument
contract it would get on the server runtime.

Routing rule (host.py): a tool runs on the desktop by default; only names in
SERVER_TOOL_NAMES are proxied to the server. Keep this list in sync with the
backend endpoint gate (_SERVER_TOOLS in backend/app/api/v1/tools.py).
"""

from __future__ import annotations

from typing import Any


def _prop(typ: str, description: str, **extra: Any) -> dict[str, Any]:
    field: dict[str, Any] = {"type": typ, "description": description}
    field.update(extra)
    return field


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


_SERVER_TOOL_DEFS: list[tuple[str, str, dict[str, Any]]] = [
    (
        "imap.list_unread",
        "Список непрочитанных писем (сервер, IMAP).",
        _schema(
            {
                "limit": _prop("integer", "Сколько писем вернуть", default=20),
                "user": _prop("string", "Ящик. Пусто - ящик сессии"),
                "query": _prop("string", "Подстрока в теме или отправителе, не свободное ТЗ"),
            }
        ),
    ),
    (
        "imap.search",
        "Поиск писем по критериям (сервер, IMAP).",
        _schema(
            {
                "query": _prop("string", "Текст поиска в теме или отправителе"),
                "user": _prop("string", "Ящик. Пусто - ящик сессии"),
                "limit": _prop("integer", "Сколько писем вернуть", default=50),
            }
        ),
    ),
    (
        "imap.fetch_message",
        "Загрузить письмо по uid (сервер, IMAP).",
        _schema(
            {
                "uid": _prop("integer", "uid письма из imap.list_unread или imap.search"),
                "message_id": _prop("integer", "Альтернатива uid: внутренний id письма"),
                "user": _prop("string", "Ящик. Пусто - ящик сессии"),
            }
        ),
    ),
    (
        "imap.fetch_attachments",
        "Список вложений письма по uid (сервер, IMAP).",
        _schema(
            {
                "uid": _prop("integer", "uid письма из imap.list_unread или imap.search"),
                "message_id": _prop("integer", "Альтернатива uid: внутренний id письма"),
                "user": _prop("string", "Ящик. Пусто - ящик сессии"),
            }
        ),
    ),
    (
        "onec.odata_catalog",
        (
            "Каталог сущностей 1С OData. Сначала локальный снимок метаданных ERP "
            "(имена и структура полей/ТЧ), без живой 1С. "
            "Затем onec.odata_get с entity из ответа. "
            "Живая 1С только если сущности нет в снимке или refresh=true. "
            "Исполняется на сервере."
        ),
        _schema(
            {
                "kind": _prop("string", "Фильтр: document / catalog / register / other"),
                "search": _prop(
                    "string",
                    "Имя или смысл сущности: поручение, служебная записка, Document_ТД_Протокол",
                ),
                "entity": _prop("string", "Точное или почти точное имя EntitySet, вернёт и структуру"),
                "include_structure": _prop(
                    "boolean",
                    "Вернуть поля и табличные части. По умолчанию да, если задан search/entity",
                    default=True,
                ),
                "limit": _prop("integer", "Максимум сущностей в списке", default=400),
                "refresh": _prop(
                    "boolean",
                    "Пропустить снимок и прочитать живую 1С ($metadata)",
                    default=False,
                ),
            }
        ),
    ),
    (
        "onec.odata_get",
        (
            "Чтение сущности/пути 1С OData (сервер). entity бери из onec.odata_catalog. "
            "Для карточки документа передай ref_key или path с guid - вернутся все реквизиты. "
            "Не выдумывай имена EntitySet."
        ),
        _schema(
            {
                "entity": _prop("string", "Имя EntitySet из onec.odata_catalog, например Document_Проект"),
                "path": _prop("string", "Путь OData, включая ключ: Document_Имя(guid'...')"),
                "ref_key": _prop("string", "GUID документа: читает карточку целиком, не список"),
                "number": _prop("string", "Номер документа. Свежие сначала, с темой и табличными частями."),
                "filter": _prop("string", "OData $filter, например Number eq '000000001'"),
                "top": _prop("integer", "OData $top - сколько записей вернуть", default=3),
                "skip": _prop("integer", "OData $skip - смещение", default=0),
            }
        ),
    ),
    (
        "onec.position_holders",
        (
            "Кто сейчас занимает должность в подразделении по кадровой истории 1С erp_pm. "
            "position — должность, department — подразделение. "
            "Вернёт ФИО, код, дату назначения и число ставок. "
            "Не включает уволенных, архивных, переведённых и отпуск по уходу за ребёнком. "
            "Только чтение, сервер."
        ),
        _schema(
            {
                "position": _prop("string", "Должность как в 1С"),
                "department": _prop("string", "Подразделение как в 1С"),
                "as_of": _prop("string", "Дата среза YYYY-MM-DD. Пусто — сегодня по Москве"),
            },
            ["position", "department"],
        ),
    ),
    (
        "kpi.publish_position_result",
        (
            "Выгрузить на сервер Constructor итог расчёта KPI одной должности за сегодня: "
            "по каждому сотруднику вывод каждого модуля (кэш KPI — это этот вызов, не Documents/kpi/cache) "
            "и отчёт ИЦПП (report_path — локальный xlsx, desktop сам передаст файл). "
            "Один вызов на должность, после модулей и отчёта. "
            "status=failed с error, если должность посчитать не удалось. "
            "Пишет только в кэш KPI Constructor, не в 1С. Подтверждение не нужно. Сервер."
        ),
        _schema(
            {
                "profile_id": _prop("string", "id методики должности из задачи"),
                "month": _prop("string", "Месяц расчёта YYYY-MM"),
                "status": _prop("string", "done или failed"),
                "error": _prop("string", "Причина, если status=failed"),
                "people": _prop(
                    "array",
                    "Сотрудники: {fio, status ok|failed|ambiguous, error, report_path, "
                    "metrics: [{metric_code, output (JSON вывода модуля)}]}",
                ),
            },
            ["profile_id", "status"],
        ),
    ),
    (
        "onec.sql_query",
        "Только SELECT к ERP SQL (allowlist таблиц, сервер).",
        _schema(
            {
                "sql": _prop("string", "Один SELECT. Таблицы только из allowlist, без INSERT/UPDATE"),
            },
            ["sql"],
        ),
    ),
    (
        "onec.erp_tasks_current",
        (
            "Текущие (открытые) задачи пользователя из базы 1С erp_pm. "
            "Не журнал АСТ00 и не поиск «Проверить поручение». "
            "ФИО берётся из сессии Constructor; fio/user_id не обязательны. Сервер."
        ),
        _schema(
            {
                "limit": _prop("integer", "Максимум задач", default=50),
                "fio": _prop("string", "Необязательно: чужое ФИО. Пусто - пользователь сессии."),
                "user_id": _prop("string", "Необязательно: id пользователя 1С. Пусто - из сессии."),
            }
        ),
    ),
    (
        "onec.erp_tasks_period",
        "Задачи пользователя из erp_pm за период (дата создания). ФИО из сессии. Сервер.",
        _schema(
            {
                "date_from": _prop("string", "Начало периода YYYY-MM-DD"),
                "date_to": _prop("string", "Конец периода YYYY-MM-DD"),
                "include_done": _prop("boolean", "Включать выполненные задачи", default=True),
                "limit": _prop("integer", "Максимум задач", default=100),
                "fio": _prop("string", "Чужое ФИО. Пусто - пользователь сессии"),
                "user_id": _prop("string", "id пользователя 1С. Пусто - из сессии"),
            },
            ["date_from", "date_to"],
        ),
    ),
    (
        "onec.erp_subordinate_tasks",
        (
            "Дерево задач подчинённых из erp_pm и 1С:Документооборот за период. "
            "Только действующие назначения. Человек из сессии. Сервер."
        ),
        _schema(
            {
                "access_token": _prop("string", "JWT Constructor. Пусто - токен сессии."),
                "date_from": _prop("string", "Начало периода YYYY-MM-DD. Пусто - 30 дней назад."),
                "date_to": _prop("string", "Конец периода YYYY-MM-DD. Пусто - сегодня."),
                "only_open": _prop("boolean", "Только открытые задачи", default=False),
                "include_done": _prop("boolean", "Включать выполненные задачи за период", default=True),
                "limit_per_person": _prop("integer", "Максимум задач на одного человека", default=30),
                "include_self": _prop("boolean", "Включить руководителя (себя) отдельной строкой", default=True),
            }
        ),
    ),
    (
        "onec.erp_assignments",
        (
            "Журнал поручений 1С ERP (Document_ТД_Поручения, серия АСТ00). "
            "Проверка поручений = action=list, задачи «Проверить поручение» в 1С нет. "
            "Заказчик = реквизит Руководитель. action=list/get/files/download/tasks/protocols. "
            "include_all=true или only_open=false — весь журнал заказчика, любые статусы, "
            "не только открытые и не только за сегодня. "
            "action=protocols + psd_mark=true — все протоколы с номером ПСД*, включая закрытые. "
            "Содержимое файла: onec.download_artifact с file_id из action=files. "
            "Номер кириллический АСТ, не латиница ACT. Сервер."
        ),
        _schema(
            {
                "action": _prop("string", "list | get | files | download | tasks | protocols", default="list"),
                "customer": _prop("string", "ФИО заказчика (Руководитель)"),
                "number": _prop("string", "Номер АСТ00-..."),
                "ref_key": _prop("string", "GUID документа"),
                "query": _prop("string", "Подстрока в ОЧем или задаче"),
                "date_from": _prop("string", "YYYY-MM-DD"),
                "date_to": _prop("string", "YYYY-MM-DD"),
                "only_open": _prop("boolean", "Только Создано/ВРаботе. false — весь журнал"),
                "include_all": _prop(
                    "boolean",
                    "Все поручения заказчика, любые статусы, без окна «открытые/сегодня»",
                ),
                "include_last_day": _prop("boolean", "Открытые плюс все за сегодня", default=True),
                "due": _prop(
                    "string",
                    "Для action=list: оставить строки со сроком в этот день "
                    "(YYYY-MM-DD, сегодня или завтра). Другой поиск не нужен",
                ),
                "psd_mark": _prop(
                    "boolean",
                    "Для action=protocols: все номера ПСД*, включая закрытые",
                ),
                "include_files": _prop("boolean", "Сразу вернуть файлы", default=False),
                "file_id": _prop("string", "GUID вложения для action=download"),
                "limit": _prop("integer", "Максимум записей", default=40),
                "performer": _prop("string", "ФИО исполнителя для action=tasks"),
            }
        ),
    ),
    (
        "onec.docflow_assignment_card",
        (
            "Карточка одного поручения АСТ00, как на экране реестра. "
            "ref_key из onec.erp_assignments action=list. "
            "В tasks у каждой задачи уже есть исполнитель, постановка (title), стадия (state), "
            "ответ (result) и только её файлы. Файл другого исполнителя на эту задачу не переносить. "
            "files — вложения поручения, которые к задаче не относятся. "
            "Пароль сеанса не передавай. Сервер, только чтение."
        ),
        _schema(
            {
                "ref_key": _prop("string", "GUID поручения из журнала"),
            },
            ["ref_key"],
        ),
    ),
    (
        "onec.download_artifact",
        (
            "Скачать приложенный файл 1С по GUID вкладки «Файлы». "
            "file_id из onec.erp_assignments action=files. "
            "Только HTTP hs/dtw/files, без OData. Сервер, только чтение. "
            "Дальше: Word/PDF/картинки — office.read_file, Excel — excel.read_workbook. "
            "Встроенный Read по saved_path не вызывай."
        ),
        _schema(
            {
                "file_id": _prop("string", "GUID вложения 1С (Ref_Key файла)"),
                "file_ref_key": _prop("string", "То же, что file_id"),
                "entity": _prop(
                    "string",
                    "Необязательно: Catalog_ТД_ПорученияПрисоединенныеФайлы или Catalog_ТД_ПротоколПрисоединенныеФайлы",
                ),
            },
            ["file_id"],
        ),
    ),
    (
        "onec.incoming_correspondence",
        (
            "Справочник подразделений для ручной регистрации входящей (как agent-pochta). "
            "action=departments."
        ),
        _schema({"action": _prop("string", "departments | list_departments", default="departments")}),
    ),
    (
        "onec.incoming_correspondence_write",
        (
            "Создание Document_ТД_ВходящаяКорреспонденция через OData POST. "
            "Требует подтверждения. action=create, department_id, theme, msg_base64 или staged_path."
        ),
        _schema(
            {
                "action": _prop("string", "create", default="create"),
                "department_id": _prop("string", "Код подразделения 00-000066"),
                "department_name": _prop("string", "Название подразделения"),
                "theme": _prop("string", "ТемаСлужебнойЗаписки"),
                "partner": _prop("string", "Партнер"),
                "organization": _prop("string", "Код организации НП/АЛ/…"),
                "email_sender": _prop("string", "Email отправителя письма"),
                "email_recipient": _prop("string", "Email получателя письма"),
                "content": _prop("string", "Содержание"),
                "msg_base64": _prop("string", "Файл .msg Base64"),
                "staged_path": _prop("string", "Путь к .msg на сервере"),
                "attach_msg": _prop("boolean", "Прикрепить .msg после POST", default=True),
            },
            ["department_id", "theme"],
        ),
    ),
    (
        "onec.erp_assignments_write",
        (
            "Запись в журнал поручений 1С. Требует подтверждения человека. "
            "create / update / comment_task."
        ),
        _schema(
            {
                "action": _prop("string", "create | update | comment_task", default="update"),
                "number": _prop("string", "Номер АСТ00-..."),
                "ref_key": _prop("string", "GUID документа"),
                "topic": _prop("string", "ОЧем"),
                "basis": _prop("string", "Основание"),
                "customer": _prop("string", "ФИО заказчика"),
                "status": _prop("string", "Создано | ВРаботе | Принято"),
                "due": _prop("string", "Срок YYYY-MM-DD"),
                "lines": _prop("array", "Строки text/due/executor/priority"),
                "comment": _prop("string", "Комментарий возврата"),
                "task_ref_key": _prop("string", "GUID задачи исполнителя"),
            }
        ),
    ),
    (
        "onec.erp_write_probe",
        (
            "Проба записи конструктора: тестовый объект CONSTRUCTOR_PROBE "
            "нужной сущности 1С, проверка изменения, удаление. Не для боевых карточек."
        ),
        _schema(
            {
                "customer": _prop("string", "ФИО для теста. Пусто — сессия"),
                "workflow_id": _prop("string", "id черновика"),
                "intents": _prop("array", "Какие сущности и поля проверить"),
            }
        ),
    ),
    (
        "onec.docflow_tasks",
        "Задачи пользователя из 1С:Документооборот. ФИО из сессии. Сервер.",
        _schema(
            {
                "date_from": _prop("string", "Начало периода YYYY-MM-DD. Пусто - без нижней границы."),
                "date_to": _prop("string", "Конец периода YYYY-MM-DD. Пусто - без верхней границы."),
                "only_open": _prop("boolean", "Только открытые задачи", default=True),
                "include_done": _prop("boolean", "Включать выполненные задачи"),
                "limit": _prop("integer", "Максимум задач", default=200),
            }
        ),
    ),
    (
        "onec.meeting_protocols",
        (
            "Протоколы Document_ТД_Протокол через OData (desktop, фильтр локально). "
            "meeting_kind rk - РК (номер «РК*»), sd - СД («ПСД*», также «СПГ*»/«СД*»). "
            "По умолчанию черновики на проверку. date или date_from/date_to. "
            "ref_key - карточка одного протокола (шапка и табличные части с ФИО) для редактирования. "
            "tasks_due=сегодня — задачи ПСД с этим сроком: protocol, point, text, executor, "
            "due, report, reported. Каталог не нужен. "
            "psd_mark=true — только номер с «ПСД», все статусы включая закрытые, "
            "выборка листается целиком, max_results её не обрезает. "
            "pair=true (sd) — протоколы текущего и прошлого заседания «Совет директоров по ГК» "
            "с построчной сверкой поручений («Решения»), «Поставленных задач» и повестки "
            "(reconciliation: строка + ошибки) и списком пробелов."
        ),
        _schema(
            {
                "meeting_kind": _prop("string", "rk, sd или any (все протоколы за период, для календаря)"),
                "ref_key": _prop("string", "Ref_Key протокола: вернуть форму одного документа (шапка + разделы)"),
                "pair": _prop(
                    "boolean",
                    "Текущий + прошлый протокол заседания по теме (по умолчанию «Совет директоров по ГК») "
                    "и проверка задач. date — день текущего заседания; без date — последний черновик",
                ),
                "topic": _prop("string", "Точное название темы совещания, например «Совет директоров по ГК»"),
                "date": _prop("string", "Один день YYYY-MM-DD"),
                "date_from": _prop("string", "Начало периода YYYY-MM-DD"),
                "date_to": _prop("string", "Конец периода YYYY-MM-DD"),
                "number": _prop("string", "Точный номер протокола"),
                "review_only": _prop("boolean", "Только на проверку", default=True),
                "psd_mark": _prop(
                    "boolean",
                    "Только протоколы с пометкой ПСД (номер начинается с ПСД), все статусы",
                ),
                "tasks_due": _prop(
                    "string",
                    "Задачи протоколов ПСД со сроком на этот день (YYYY-MM-DD, сегодня или завтра). "
                    "Ответ — tasks[]: protocol, point, text, executor, due, report, reported. "
                    "reported=false — исполнитель не отчитался. Не шапки протоколов",
                ),
                "include_closed": _prop(
                    "boolean",
                    "Включать закрытые. Для psd_mark по умолчанию true",
                ),
                "max_results": _prop("integer", "Максимум протоколов. Для psd_mark не обрезает серию"),
            },
            ["meeting_kind"],
        ),
    ),
    (
        "onec.meeting_protocol_write",
        (
            "Создать протокол совещания Document_ТД_Протокол в 1С (черновик «Подготовлен», "
            "не проведён). Заполняет шапку (тема, руководитель, проверяющий, подготовил, "
            "подразделение, проект, кабинет, вид совещания, время), «Присутствующие», "
            "«Повестка совещания», «Решения» и «Поставленные задачи» (задача, исполнитель, срок). "
            "action=update с ref_key перезаписывает черновик «Подготовлен» (проведённый не трогает). "
            "action=next с source_ref_key — протокол следующего совещания на основе прошлого: шапка, "
            "присутствующие и повестка копируются, задачи переносятся на контроль исполнения, дата — "
            "date или «Дата следующего совещания» прошлого протокола; явные поля перекрывают копию. "
            "ФИО передавай как в 1С — сервер сам найдёт ссылки. Требует подтверждения человека. Сервер."
        ),
        _schema(
            {
                "action": _prop("string", "create | update | next | probe", default="create"),
                "source_ref_key": _prop("string", "Ref_Key прошлого протокола (только для action=next)"),
                "ref_key": _prop("string", "Ref_Key существующего протокола (только для action=update)"),
                "topic": _prop("string", "Тема совещания как в справочнике «Темы совещаний» 1С"),
                "date": _prop("string", "Дата совещания YYYY-MM-DD"),
                "time_start": _prop("string", "Время начала HH:MM"),
                "time_end": _prop("string", "Время окончания HH:MM"),
                "leader": _prop("string", "ФИО руководителя совещания (пользователь 1С). Пусто — из темы или сессии"),
                "responsible": _prop("string", "ФИО проверяющего. Пусто — из темы или руководитель"),
                "prepared_by": _prop("string", "ФИО подготовившего. Пусто — текущий пользователь"),
                "department": _prop("string", "Подразделение. Пусто — из темы или руководителя"),
                "project": _prop("string", "Проект. Пусто — из темы"),
                "room": _prop("string", "Кабинет / место проведения"),
                "meeting_type": _prop("string", "Вид совещания, по умолчанию «Отчетное»"),
                "next_meeting_date": _prop("string", "Дата следующего совещания YYYY-MM-DD"),
                "participants": _prop("array", "ФИО присутствующих"),
                "agenda": _prop("array", "Вопросы повестки: строка или {question, responsible}"),
                "decisions": _prop(
                    "array",
                    "Решения: строка или {text, since, due}. since — дата начала YYYY-MM-DD, "
                    "её пишет форма; due — дата окончания, только если названа отдельно",
                ),
                "tasks": _prop(
                    "array",
                    "Поставленные задачи: {text, executor (ФИО), due YYYY-MM-DD, priority, note}",
                ),
                "comment": _prop("string", "Комментарий к протоколу"),
            },
            ["action"],
        ),
    ),
    (
        "users.current",
        (
            "Текущий пользователь сессии Constructor: id, ФИО, должность, подразделение. "
            "Если регламент говорит «текущий пользователь» или «мои данные» - вызови этот tool, "
            "не спрашивай человека. Сервер."
        ),
        _schema({}),
    ),
    (
        "users.list",
        (
            "Список пользователей Constructor: id, ФИО, должность, подразделение. "
            "Вызови перед notify.send, чтобы выбрать получателя. Сервер."
        ),
        _schema(
            {
                "query": _prop("string", "ФИО, email или id - не роль и не «все» / «получатели»"),
            }
        ),
    ),
    (
        "users.subordinates",
        (
            "Подчинённые руководителя из оргструктуры erp_pm: ФИО, должность, подразделение. "
            "Пустой fio - текущий пользователь сессии. Сервер."
        ),
        _schema(
            {
                "fio": _prop("string", "ФИО руководителя. Пусто - текущий пользователь"),
                "user_id": _prop("string", "id из сессии или 1С. Пусто - текущий пользователь"),
            }
        ),
    ),
    (
        "audio.transcribe",
        (
            "Расшифровка аудио-вложения запуска на видеокарте сервера: голоса (Nemotron), "
            "одновременная речь (SepFormer), текст (Whisper large-v3). Один раз на файл: "
            "реплики с таймкодами и меткой «Голос N» пишутся во временный файл, в ответе "
            "transcript_path, segment_count, parts и duration_sec. Текст забирай через audio.transcript: "
            "без part — цельный текст, с part — фрагмент. Повторный вызов тот же файл не распознаёт заново. "
            "file_id бери из блока «Вложения запуска». names — ФИО из Outlook. "
            "Только чтение, подтверждение не нужно. Сервер."
        ),
        _schema(
            {
                "file_id": _prop("string", "id аудио-вложения запуска из блока «Вложения запуска»"),
                "names": _prop(
                    "array",
                    "ФИО участников из Outlook, по одному. Пусто — распознавание без подсказки имён",
                ),
            },
            ["file_id"],
        ),
    ),
    (
        "audio.transcript",
        (
            "Текст расшифровки audio.transcribe. Один вызов без part — цельный текст. "
            "Если ответ длинный, придёт result_file: прочитай этот локальный файл один раз "
            "встроенным Read, поле text внутри уже полное. part не передавай. "
            "transcript_path на сервере не открывай. Только чтение, подтверждение не нужно. Сервер."
        ),
        _schema(
            {
                "transcript_path": _prop("string", "transcript_path из ответа audio.transcribe"),
                "part": _prop("integer", "Номер фрагмента от 1 до parts. Пусто — вернуть цельный текст"),
            },
            ["transcript_path"],
        ),
    ),
    (
        "audio.speakers",
        (
            "Голоса сохранённой расшифровки. known=true — человек уже узнан по отпечатку голоса, "
            "его не переназначай. У остальных в lines ключевые реплики. "
            "transcript_id бери из ответа audio.transcribe. Только чтение. Сервер."
        ),
        _schema(
            {
                "transcript_id": _prop("string", "transcript_id из ответа audio.transcribe"),
            },
            ["transcript_id"],
        ),
    ),
    (
        "audio.bind_speakers",
        (
            "Подтверждённое сопоставление голосов с людьми. voices — по одному объекту на каждый голос: "
            "speaker («Голос N»), fio (как назвал человек или как в списке сотрудников), user_id если есть. "
            "Неизвестный голос записывается в базу и в следующий раз узнаётся сам. "
            "В ответ — кто что сказал, и расшифровка с ФИО вместо «Голос N». Сервер."
        ),
        _schema(
            {
                "transcript_id": _prop("string", "transcript_id из ответа audio.transcribe"),
                "voices": _prop(
                    "array",
                    "Список {speaker, fio, user_id} на каждый голос, без пропусков",
                ),
            },
            ["transcript_id", "voices"],
        ),
    ),
    (
        "audio.propose_speakers",
        (
            "Предложить, кому принадлежит каждый голос. Не спрашивай человека и не вызывай "
            "audio.bind_speakers: список правит автор на карточке совещания. "
            "voices — все голоса: {speaker, fio, user_id, source}. "
            "source=voice, если голос уже узнан; source=context, если ФИО явно следует из реплик "
            "и есть в списке участников совещания. Неуверенное сопоставление — fio пустое. Сервер."
        ),
        _schema(
            {
                "transcript_id": _prop("string", "transcript_id из ответа audio.transcribe"),
                "voices": _prop("array", "Список {speaker, fio, user_id, source} на каждый голос"),
            },
            ["transcript_id", "voices"],
        ),
    ),
    (
        "audio.transcript_docx",
        (
            "Файл Word с текстом расшифровки. Кладётся в файлы агента протокола. Сервер."
        ),
        _schema(
            {
                "transcript_id": _prop("string", "transcript_id расшифровки"),
                "workflow_id": _prop("string", "id агента протокола, куда сохранить файл"),
            },
            ["transcript_id", "workflow_id"],
        ),
    ),
    (
        "notify.send",
        (
            "Отправить уведомление получателю (Windows-тост + inbox). user_id бери из users.list - "
            "не выдумывай id. Подтверждение человека не нужно: вызывай сразу. Сервер."
        ),
        _schema(
            {
                "user_id": _prop("string", "id получателя из users.list, не ФИО"),
                "title": _prop("string", "Заголовок уведомления"),
                "body": _prop("string", "Текст уведомления"),
                "send_at": _prop("string", "Когда отправить, ISO. Пусто - сразу"),
                "workflow_id": _prop("string", "id агента. Пусто - текущий"),
            },
            ["user_id", "title"],
        ),
    ),
    (
        "news.publish",
        (
            "Новость-карточка на вкладке «Сегодня» у выбранных сотрудников. Видна до show_until, "
            "потом пропадает сама. Получатели — ФИО или отделы; всем сразу — только администратор. Сервер."
        ),
        _schema(
            {
                "title": _prop("string", "Заголовок карточки"),
                "body": _prop("string", "Текст новости, до 4000 символов"),
                "show_until": _prop("string", "До какой даты и времени показывать, ISO 8601"),
                "recipients": _prop("array", "ФИО получателей", items={"type": "string"}),
                "departments": _prop("array", "Отделы целиком, как в оргструктуре", items={"type": "string"}),
                "everyone": _prop("boolean", "Показать всем сотрудникам"),
                "image": _prop("string", "Фото карточки: ссылка http(s) или путь \\\\сервер\\... Пусто — карточка без фото"),
            },
            ["title", "show_until"],
        ),
    ),
    (
        "platform.create_task",
        (
            "Поставить задачу сотруднику в платформе Оркестратора (не в 1С). Можно сделать периодической "
            "и указать основание: документ, приказ, протокол. Руководителям задачи ставить нельзя. Сервер."
        ),
        _schema(
            {
                "assignee_fio": _prop("string", "ФИО исполнителя из оргструктуры"),
                "description": _prop("string", "Что сделать и какой результат нужен"),
                "due_at": _prop("string", "Срок первой задачи, ISO 8601"),
                "priority": _prop("string", "high | normal | low"),
                "basis": _prop("string", "Основание задачи"),
                "recurrence": _prop("string", "Пусто — разовая; daily | weekly | monthly | quarterly | yearly"),
                "recurrence_until": _prop("string", "До какой даты повторять, ISO 8601. Пусто — без конца"),
            },
            ["assignee_fio", "description", "due_at"],
        ),
    ),
    (
        "meetings.memo_requests",
        (
            "Служебные записки 1С на тему «Организация совещаний (регл.)» — по регламенту они идут "
            "помощнику ПСД (Ильченко). По умолчанию только актуальные: не согласованы и дата проведения "
            "не назначена, за последние 60 дней. На каждую записку: number, date, topic, purpose, agenda, "
            "desired_date, start_time/end_time, duration_minutes, place, leader, author, participants (ФИО), "
            "psd_level, planned (совещание уже создано агентом в календаре «Совещания» — второй раз не ставь). "
            "numbers — конкретные номера (тогда без фильтра актуальности). Только чтение. Сервер."
        ),
        _schema(
            {
                "numbers": _prop(
                    "array",
                    "Номера записок, например [\"000016146\"]. Пусто — все актуальные",
                    items={"type": "string"},
                ),
                "date_from": _prop("string", "С какой даты записки, YYYY-MM-DD. Пусто — 60 дней назад"),
                "date_to": _prop("string", "По какую дату, YYYY-MM-DD. Пусто — сегодня"),
                "only_open": _prop("boolean", "false — вместе с согласованными", default=True),
                "max_results": _prop("integer", "Сколько записок вернуть", default=50),
            }
        ),
    ),
    (
        "outlook.ews_availability",
        (
            "Занятость по Exchange: всегда проверяет Амураля И.Б. (шеф), плюс people — участники. "
            "start (+duration_minutes или end) — проверить конкретное время: requested.boss_free, "
            "boss_conflicts (с темами совещаний), place_conflicts (место занято другим совещанием "
            "календаря «Совещания»), participants_busy. suggestions — ближайшие окна, где шеф и место "
            "свободны, раньше те, где свободны и все участники; boss_free_windows — свободные окна шефа "
            "(пн–пт 08:00–18:00). unresolved — ФИО, которых нет в адресной книге. Только чтение. Сервер."
        ),
        _schema(
            {
                "start": _prop("string", "Проверяемое начало, YYYY-MM-DDTHH:MM (местное время)"),
                "end": _prop("string", "Окончание, YYYY-MM-DDTHH:MM. Пусто — start + duration_minutes"),
                "duration_minutes": _prop("integer", "Длительность, минут", default=60),
                "people": _prop(
                    "array", "ФИО или e-mail участников из служебной записки", items={"type": "string"}
                ),
                "place": _prop("string", "Место из служебной записки — проверить, не занято ли"),
                "date_from": _prop("string", "Искать окна с даты, YYYY-MM-DD. Пусто — дата start или сегодня"),
                "date_to": _prop("string", "Искать окна по дату, YYYY-MM-DD. Пусто — +days"),
                "days": _prop("integer", "Сколько дней смотреть вперёд, если нет date_to", default=5),
                "max_suggestions": _prop("integer", "Сколько вариантов времени вернуть", default=8),
            }
        ),
    ),
    (
        "outlook.ews_create_meeting",
        (
            "Создать совещание в общем календаре «Совещания» (calendar@turbo-don.ru) и разослать "
            "приглашения участникам. Амураль И.Б. добавляется в участники всегда. Сначала проверяет, "
            "свободен ли шеф: если занят — не создаёт и возвращает boss_busy + conflicts (force=true "
            "только если человек сам велел ставить поверх). Если по memo_number совещание уже создано — "
            "возвращает duplicate, второе не создаёт. Запись: нужно подтверждение человека. Сервер."
        ),
        _schema(
            {
                "subject": _prop("string", "Тема — тема совещания из служебной записки"),
                "start": _prop("string", "Начало, YYYY-MM-DDTHH:MM (местное время)"),
                "end": _prop("string", "Окончание, YYYY-MM-DDTHH:MM. Пусто — start + duration_minutes"),
                "duration_minutes": _prop("integer", "Длительность, минут", default=60),
                "location": _prop(
                    "string", "Место, как в календаре: «руководитель <ФИО>, <место из записки>»"
                ),
                "attendees": _prop(
                    "array", "ФИО или e-mail всех участников из записки и руководителя", items={"type": "string"}
                ),
                "leader": _prop("string", "Руководитель совещания (ФИО)"),
                "purpose": _prop("string", "Цель совещания из записки"),
                "agenda": _prop("array", "Пункты плана совещания из записки", items={"type": "string"}),
                "body": _prop("string", "Дополнительный текст приглашения"),
                "memo_number": _prop("string", "Номер служебной записки — защита от дубля"),
                "memo_date": _prop("string", "Дата служебной записки, ДД.ММ.ГГГГ"),
                "force": _prop("boolean", "Создать, даже если шеф занят (только по явному указанию)"),
            },
            ["subject", "start", "attendees"],
        ),
    ),
    (
        "chat.send_direct",
        (
            "Личное сообщение в чат Constructor от имени владельца агента (с пометкой «[ИИ-агент]»). "
            "Получатель — user_id из users.list или ФИО как в 1С/протоколе. Если ФИО не найдено или "
            "неоднозначно, сообщение не уходит, в ответе note — зафиксируй пробел. "
            "Подтверждение не нужно. Сервер."
        ),
        _schema(
            {
                "user_id": _prop("string", "id получателя из users.list"),
                "fio": _prop("string", "ФИО получателя, если id нет"),
                "text": _prop("string", "Текст сообщения"),
            },
            ["text"],
        ),
    ),
]


# Tools with server-like schemas that run locally (e.g. when backend is not redeployed yet).
LOCAL_BACKEND_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "onec.meeting_protocols",
        "onec.meeting_service_notes",
        "onec.search_documents",
        "onec.get_document_card",
    }
)

SERVER_TOOL_NAMES: frozenset[str] = frozenset(
    name for name, _desc, _schema_ in _SERVER_TOOL_DEFS if name not in LOCAL_BACKEND_TOOL_NAMES
)
SERVER_TOOL_TIMEOUTS: dict[str, int] = {
    "onec.position_holders": 180,
    "kpi.publish_position_result": 120,
    "onec.download_artifact": 300,
    # Journal list + files: 1C OData, not a quick catalog ping.
    "onec.erp_assignments": 180,
    "onec.docflow_assignment_card": 90,
    "onec.meeting_protocols": 300,
    # faster-whisper на CPU, beam 5: small ~7 минут на 25 минут аудио, large-v3-turbo — в разы дольше.
    "audio.transcribe": 7200,
    # 1C OData + справочники участников; Exchange free/busy по всем участникам.
    "meetings.memo_requests": 180,
    "outlook.ews_availability": 180,
    "outlook.ews_create_meeting": 180,
}


def canonical_server_tool_name(name: str) -> str:
    from app.tools.tool_names import resolve_tool_name

    return resolve_tool_name(name, SERVER_TOOL_NAMES)


def server_tool_timeout_seconds(name: str) -> int:
    official = canonical_server_tool_name(name)
    return int(SERVER_TOOL_TIMEOUTS.get(official) or 0)


def list_server_tools() -> list[dict[str, Any]]:
    """Server tool specs for the SDK catalog (execution=server)."""
    tools: list[dict[str, Any]] = []
    for name, description, schema in _SERVER_TOOL_DEFS:
        execution = "desktop" if name in LOCAL_BACKEND_TOOL_NAMES else "server"
        item: dict[str, Any] = {
            "name": name,
            "description": description,
            "inputSchema": schema,
            "execution": execution,
        }
        timeout = SERVER_TOOL_TIMEOUTS.get(name)
        if timeout:
            item["timeoutSeconds"] = timeout
        tools.append(item)
    return tools
