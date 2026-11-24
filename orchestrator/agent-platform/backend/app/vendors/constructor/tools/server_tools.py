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
        "onec.erp_tasks_odata",
        (
            "Текущие задачи erp_pm через OData Task_ЗадачаИсполнителя (исполнитель + ФИО в теме). "
            "По умолчанию дополняет SQL, если OData пуст или неполон (fallback_sql=true). Сервер."
        ),
        _schema(
            {
                "limit": _prop("integer", "Максимум задач", default=50),
                "fallback_sql": _prop(
                    "boolean", "Добавить задачи из ERP SQL при пустом/неполном OData", default=True
                ),
                "fio": _prop("string", "Необязательно: ФИО. Пусто - из сессии."),
                "user_id": _prop("string", "Необязательно: id пользователя 1С."),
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
            "due, report, reported. Журнал шапок не читать. "
            "psd_mark=true без tasks_due — только номер с «ПСД», все статусы включая закрытые, "
            "выборка листается целиком, max_results её не обрезает."
        ),
        _schema(
            {
                "meeting_kind": _prop("string", "rk, sd или any (все протоколы за период, для календаря)"),
                "ref_key": _prop("string", "Ref_Key протокола: вернуть форму одного документа (шапка + разделы)"),
                "tasks_due": _prop(
                    "string",
                    "Задачи протоколов ПСД со сроком на этот день (YYYY-MM-DD, сегодня или завтра). "
                    "Ответ — tasks[]: protocol, point, text, executor, due, report, reported. "
                    "reported=false — исполнитель не отчитался. Не шапки протоколов",
                ),
                "date": _prop("string", "Один день YYYY-MM-DD"),
                "date_from": _prop("string", "Начало периода YYYY-MM-DD"),
                "date_to": _prop("string", "Конец периода YYYY-MM-DD"),
                "number": _prop("string", "Точный номер протокола"),
                "review_only": _prop("boolean", "Только на проверку", default=True),
                "psd_mark": _prop(
                    "boolean",
                    "Только протоколы с пометкой ПСД (номер начинается с ПСД), все статусы",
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
            "ФИО передавай как в 1С — сервер сам найдёт ссылки. Требует подтверждения человека. Сервер."
        ),
        _schema(
            {
                "action": _prop("string", "create | update | probe", default="create"),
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
            ["date"],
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
            "speaker («Голос N»), fio, user_id если есть. Неизвестный голос записывается в базу. Сервер."
        ),
        _schema(
            {
                "transcript_id": _prop("string", "transcript_id из ответа audio.transcribe"),
                "voices": _prop("array", "Список {speaker, fio, user_id} на каждый голос"),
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
    "onec.download_artifact": 300,
    # Journal list + files: 1C OData, not a quick catalog ping.
    "onec.erp_assignments": 180,
    "onec.meeting_protocols": 300,
    # faster-whisper small на CPU: ~8 минут на 25 минут аудио, берём запас.
    "audio.transcribe": 3600,
}


def canonical_server_tool_name(name: str) -> str:
    from app.vendors.constructor.tools.tool_names import resolve_tool_name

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
