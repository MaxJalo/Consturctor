"""Инструменты листа «ИИ-агенты» на вкладке «Сегодня» (app/board).

Кто вызывает — понятно по сессии, которую передаёт MCP-сервер конфигурации (app.tools.invoke.caller),
а не по аргументам агента. Агент — это агент платформы или Конструктора этой сессии; без агента лист
не меняется. Лист открыт запуску, только если человек сам попросил вывести результат на вкладку
«Сегодня» (app.board.consent).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.board import consent
from app.board.core import Agent, BoardError
from app.board.live import board, supervisor
from app.board.services import MAX_SERVICE_BYTES, RECONCILE_S, SERVICE_SOURCES, TOOL_CALLS_PER_MINUTE
from app.tools.invoke import caller
from app.tools.providers import ImplementedTool
from app.tools.registry import Invoker, SideEffect

_SOURCE = "app/tools/providers/board.py"
_SHEET = "лист «ИИ-агенты» на вкладке «Сегодня» у человека, который запустил агента"
_ON_REQUEST = (
    "Только по просьбе человека: инструмент доступен, когда человек сам написал, что хочет видеть результат "
    "на вкладке «Сегодня». Лист дополняет обычный ответ, а не заменяет его."
)
_TODAY = (
    "«Сегодня» — главная вкладка Оркестратора у человека. Первый её лист Оркестратор собирает сам (встречи, "
    "почта, задачи), второй — «ИИ-агенты» — ведут агенты: плитки сверху и под ними по одной области на "
    "агента. «Выведи на вкладку / страницу / в окно Сегодня» значит плитки и область через board.*; файлов "
    "этой страницы на диске нет, искать её не нужно. Лист общий для Конструктора и Оркестратора: если тебя "
    "создают в Конструкторе, плитки и область сразу появятся у этого человека на «Сегодня» в Оркестраторе, "
    "а запуски агента дальше обновляют их же."
)
_FRESH = (
    "Если данные должны обновляться сами (каждые N минут, в реальном времени), выбери, что проще и "
    "дешевле. Нужны только данные из систем без рассуждений (задачи, документы, письма, остатки) — напиши "
    "сервис (board.service_start): он по таймеру читает их инструментами через BOARD_TOOLS_URL и шлёт в "
    "BOARD_DATA_URL, модель при этом не запускается. Для обновления нужно думать (сводка, выводы, решения) — "
    "предложи расписание агента: запуск не чаще раза в 5 минут, каждый раз полный прогон по плану."
)


def agent_of(session_id: Any) -> Agent:
    from app.platform.sessions import store

    session = store.get(str(session_id)) if session_id else None
    if session is None or not session.agent_id:
        raise BoardError("Лист «ИИ-агенты» меняют только ИИ-агенты: у этого запуска нет агента")
    if not consent.requested(session_id):
        raise BoardError(consent.REFUSAL, 403)
    return Agent(key=f"{session.source}:{session.agent_id}", title=session.agent_title.strip() or "ИИ-агент")


def _view(agent: Agent, _: dict[str, Any]) -> dict[str, Any]:
    view = board.agent_view(agent)
    if view["area"] and view["area"]["service"]["state"] != "none":
        view["area"]["service"]["log"] = supervisor.log(agent.key, board.own_area(agent))
    return view


def _invoker(handler: Callable[[Agent, dict[str, Any]], Any]) -> Invoker:
    async def invoke(arguments: dict[str, Any]) -> Any:
        params = {key: value for key, value in arguments.items() if key != "agent_id"}
        agent = agent_of(caller.get())
        return await run_in_threadpool(handler, agent, params)

    return invoke


_THRESHOLDS = {
    "type": "object",
    "properties": {"green": {"type": "number"}, "yellow": {"type": "number"}},
    "required": ["green", "yellow"],
    "description": "Пороги светофора: у plan_fact — в процентах выполнения плана, у числового value — в его единицах",
}
_TOOLS: list[tuple[str, str, str, dict[str, Any], Callable[[Agent, dict[str, Any]], Any], SideEffect]] = [
    (
        "board.view",
        "Лист агентов: моё",
        (
            f"Что этот агент разместил на листе — {_SHEET}: свои плитки, своя область (html, css, js, "
            "data), состояние её сервиса и хвост журнала, ошибки скрипта области (area.script_errors) и "
            "лимиты. Чужие плитки и области не показываются. Вызывай перед правкой: свою плитку обновляй "
            f"по её tile_id, а не добавляй новую. {_TODAY}"
        ),
        {"type": "object", "properties": {}},
        _view,
        "read",
    ),
    (
        "board.tile_save",
        "Лист агентов: плитка",
        (
            f"Добавить или обновить свою плитку сверху листа — {_SHEET}. У плитки только содержимое, "
            "оформление общее. kind=plan_fact: plan и fact — числа; bad_when — что плохо: less — факт меньше "
            "плана (выручка, выполнение), more — факт больше плана (затраты, просрочки); thresholds — пороги "
            "светофора в процентах выполнения плана (факт / план × 100): при less зелёный от green и выше, "
            "жёлтый от yellow, ниже — красный (например green 100, yellow 90); при more зелёный до green, "
            "жёлтый до yellow, выше — красный (например green 100, yellow 110). kind=value: value — строка до "
            "24 символов или число; у числа можно те же bad_when и thresholds в единицах самого значения, у "
            "строки цвет задаёт tone (green, yellow, red) или его нет. title — до 32 символов, description — "
            "до 64: коротко, чтобы всё поместилось в плитку. Обновить свою плитку — передать её tile_id из "
            "board.view. У агента до 6 плиток. Возвращает плитку с цветом tone и процентом выполнения."
        ),
        {
            "type": "object",
            "properties": {
                "tile_id": {"type": "string", "description": "id своей плитки, чтобы обновить её; без него — новая"},
                "kind": {"type": "string", "enum": ["plan_fact", "value"]},
                "title": {"type": "string", "description": "Заголовок, до 32 символов"},
                "description": {"type": "string", "description": "Короткое описание под заголовком, до 64 символов"},
                "unit": {"type": "string", "description": "Единица: руб., %, шт., дн. — до 12 символов"},
                "plan": {"type": "number", "description": "План, для plan_fact"},
                "fact": {"type": "number", "description": "Факт, для plan_fact"},
                "value": {"description": "Для value: строка до 24 символов или число"},
                "bad_when": {
                    "type": "string",
                    "enum": ["less", "more"],
                    "description": "less — плохо, когда меньше плана или порогов; more — когда больше",
                },
                "thresholds": _THRESHOLDS,
                "tone": {"type": "string", "enum": ["green", "yellow", "red"], "description": "Цвет строкового value"},
            },
            "required": ["kind", "title"],
        },
        lambda agent, args: board.save_tile(agent, args),
        "create_draft",
    ),
    (
        "board.tile_delete",
        "Лист агентов: убрать плитку",
        "Удалить свою плитку с листа «ИИ-агенты» по tile_id. Чужие плитки удалить нельзя.",
        {"type": "object", "properties": {"tile_id": {"type": "string"}}, "required": ["tile_id"]},
        lambda agent, args: board.delete_tile(agent, str(args.get("tile_id") or "")),
        "create_draft",
    ),
    (
        "board.area_save",
        "Лист агентов: моя область",
        (
            f"Создать или изменить свою область под плитками — {_SHEET}. У агента одна область; передавай "
            "только поля, которые меняешь. Область — изолированная страница: html — разметка внутри <body>, "
            "css — стили, js — скрипт, выполняется после разметки. Можно сделать таблицу, список, календарь, "
            "график — без CDN и внешних адресов: сеть страницы закрыта, код библиотеки вставляй в js или "
            "отдавай со своего сервиса. В js есть window.board: board.data — данные области (поле data, любой "
            "JSON до 500 КБ); board.onData(fn) — fn(data) при каждом обновлении данных, без перезагрузки; "
            "board.service — адрес твоего сервиса (http://127.0.0.1:порт) или пустая строка, если он не "
            "запущен; fetch, EventSource и WebSocket работают только на этот адрес. data хранится в базе: "
            "область покажет её при следующем открытии, даже когда агент и сервис не работают. width: half — "
            "половина листа (по умолчанию), full — вся ширина; height — наибольшая высота в пикселях от 160 "
            "до 900 (по умолчанию 360): область по высоте содержимого, что выше — прокручивается внутри. "
            "Оформление уже как у карточек вкладки «Сегодня»: шрифт, таблица (table, th, td; td.num — числа "
            "вправо), строки ul.rows > li (слева span.main с <b>заголовком</b> и <small>пояснением</small>, "
            "справа значение), метки статуса span.pill с pill-green, pill-yellow, pill-red, pill-blue, цвета "
            "текста red, yellow, green, muted, h3 — подзаголовок. Пользуйся ими; свои шрифты, цвета, фон и "
            "тени не задавай — css только для раскладки: сетки, колонки, ширины. Заголовок и имя агента окно "
            "рисует над областью само — в html их не повторяй. Ошибки скрипта видны в board.view → "
            f"area.script_errors. Новой области нужен html; title — до 60 символов. {_TODAY} {_FRESH}"
        ),
        {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Заголовок области, до 60 символов"},
                "width": {"type": "string", "enum": ["half", "full"]},
                "height": {"type": "integer", "minimum": 160, "maximum": 900},
                "html": {"type": "string", "description": "Разметка внутри <body>"},
                "css": {"type": "string"},
                "js": {"type": "string", "description": "Скрипт: window.board.data, board.onData(fn), board.service"},
                "data": {"description": "Данные области — любой JSON до 500 КБ"},
            },
        },
        lambda agent, args: board.save_area(agent, args),
        "create_draft",
    ),
    (
        "board.area_delete",
        "Лист агентов: убрать область",
        "Удалить свою область с листа «ИИ-агенты» и остановить её сервис.",
        {"type": "object", "properties": {}},
        lambda agent, args: supervisor.remove(agent),
        "create_draft",
    ),
    (
        "board.service_start",
        "Лист агентов: запустить сервис",
        (
            "Запустить свой сервис для своей области, чтобы она показывала данные в реальном времени. files — "
            "файлы сервиса {путь: текст}, пути внутри папки сервиса; хранятся вместе с областью (все вместе до "
            f"{MAX_SERVICE_BYTES // 1_000_000} МБ), повторный вызов добавляет и заменяет файлы; script — "
            "какой файл запускать; runtime — python (тот же Python, что у платформы: есть fastapi, uvicorn, "
            "httpx, websockets) или node. Если скрипт области ходит к сервису (board.service), сервис слушает "
            "127.0.0.1 на порту из переменной окружения PORT; сервису, который только шлёт данные по таймеру, "
            "порт не нужен. Сохранить данные области в базу (их будет видно, "
            "даже когда сервис остановлен): POST на BOARD_DATA_URL с заголовком X-Board-Token: <BOARD_TOKEN> "
            "и телом {\"data\": …} — область сразу получит их через board.onData. Ключей и паролей в окружении "
            "сервиса нет: данные 1С, почты, Outlook, TurboProject, Excel он берёт сам инструментами чтения — "
            "POST {BOARD_TOOLS_URL}/<имя> с тем же X-Board-Token и телом {\"arguments\": {…}}, ответ "
            "{\"ok\", \"result\", \"error\"}. Имя — как в каталоге, через точки: onec__erp_tasks_current → "
            f"onec.erp_tasks_current. Доступно только чтение {', '.join(f'{prefix}*' for prefix in SERVICE_SOURCES)}, "
            f"не чаще {TOOL_CALLS_PER_MINUTE} вызовов в минуту на область; плитки сервис не меняет — живые цифры "
            "показывай в области. Сервис держит Оркестратор этого компьютера: перезапускает при падении и "
            "поднимает при своём запуске. Если тебя запустили в Конструкторе, state будет waiting, пока "
            f"Оркестратор его не поднимет (открыт — до {int(RECONCILE_S)} секунд); проверяй board.view — там "
            "состояние, ошибка и хвост журнала. Повторный вызов перезапускает сервис с новыми файлами. "
            f"Возвращает состояние и хвост журнала. {_FRESH}"
        ),
        {
            "type": "object",
            "properties": {
                "runtime": {"type": "string", "enum": ["python", "node"]},
                "script": {"type": "string", "description": "Файл запуска внутри папки сервиса, например server.py"},
                "files": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Файлы сервиса: {\"server.py\": \"…\"}",
                },
                "args": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["runtime", "script"],
        },
        lambda agent, args: supervisor.start(agent, args),
        "write",
    ),
    (
        "board.service_stop",
        "Лист агентов: остановить сервис",
        "Остановить сервис своей области и больше не запускать его. Данные области остаются.",
        {"type": "object", "properties": {}},
        lambda agent, args: supervisor.stop(agent),
        "create_draft",
    ),
]


def discover() -> list[ImplementedTool]:
    return [
        ImplementedTool(
            name=name,
            project="TurboTester",
            description=f"{description} {_ON_REQUEST}",
            input_schema=schema,
            execution="local",
            source_path=_SOURCE,
            invoker=_invoker(handler),
            title=title,
            side_effect=side_effect,
            timeout_seconds=60,
            runtime="local",
        )
        for name, title, description, schema, handler, side_effect in _TOOLS
    ]
