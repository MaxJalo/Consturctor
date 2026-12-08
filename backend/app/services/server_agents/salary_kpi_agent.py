"""Серверные агенты расчёта KPI на вкладке «Зарплата»: разбор должности и расчёт KPI по сотрудникам.

Оба — ход конфигурации 2 без человека. Разбор ищет в 1С ИТЦ, а если нет — в описанных документах-источниках
компании, откуда брать план и факт для каждого KPI должности, и пишет инструкцию (kpi-source-save). Расчёт по этой инструкции находит сотрудников должности,
оценивает уверенность совпадения и считает каждому процент с объяснением (employees-save, kpi-result-save).
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from app.db.session import SessionLocal
from app.models.salary_motivation import (
    MotivationUpload,
    SalaryAnalysis,
    SalaryKpiCalc,
    SalaryKpiSource,
)
from app.services import itc_onec
from app.services import salary_kpi as kpi_service
from app.services import salary_motivation as motivation
from app.services import salary_sources
from app.services.server_agents import access_advisor, headless, motivation_agent, salary_tools, source_agent

logger = logging.getLogger(__name__)

TURN_TIMEOUT_S = 40 * 60
WORK_ROOT = headless.WORK_ROOT / "salary-kpi"
ANALYSIS = ("server-salary-kpi-analysis", "Разбор должности: откуда считать KPI")
CALC = ("server-salary-kpi-calc", "Расчёт KPI по сотрудникам")

_COMMANDS = {
    "onec-entities": "Ищет таблицы в 1С ИТЦ",
    "onec-fields": "Смотрит поля таблицы 1С",
    "onec-query": "Читает данные 1С",
    "staff": "Смотрит сотрудников в 1С",
    "kpi-source-save": "Записывает вывод по KPI",
    "employees-save": "Записывает сотрудников должности",
    "kpi-result-save": "Записывает проценты сотрудников",
}


def activity(item: dict[str, Any]) -> str:
    return headless.tool_activity(item, _COMMANDS, {"write": "Готовит запрос", "edit": "Правит запрос"})


def launch_problem() -> str:
    """Почему агента сейчас не запустить. Пусто — можно."""
    problem = access_advisor.runner_problem()
    if problem:
        return f"Агент не запускается на сервере: {problem}"
    problem = itc_onec.ping()
    if problem:
        return f"1С ИТЦ недоступна с сервера: {problem}"
    return ""


def start_analysis(analysis_id: int, run_id: str) -> None:
    threading.Thread(
        target=_run, args=("analysis", analysis_id, run_id), name=f"salary-analysis-{analysis_id}", daemon=True
    ).start()


def start_calc(calc_id: int, run_id: str) -> None:
    threading.Thread(target=_run, args=("calc", calc_id, run_id), name=f"salary-calc-{calc_id}", daemon=True).start()


def _beat(model: type, row_id: int):
    def beat(activity_text: str) -> bool:
        db = SessionLocal()
        try:
            return kpi_service.beat(db, model, row_id, activity_text)
        finally:
            db.close()

    return beat


def _run(kind: str, row_id: int, run_id: str) -> None:
    model = SalaryAnalysis if kind == "analysis" else SalaryKpiCalc
    agent_id, title = ANALYSIS if kind == "analysis" else CALC
    workspace = WORK_ROOT / run_id
    prompt = ""
    try:
        headless.sweep(WORK_ROOT)
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "queries").mkdir(exist_ok=True)
        (workspace / salary_tools.RUN_FILE).write_text(
            json.dumps({"kind": kind, "id": row_id, "run_id": run_id}), encoding="utf-8"
        )
        tool = headless.write_launcher(workspace, salary_tools.WORKSPACE_ENV)
        db = SessionLocal()
        try:
            prompt = _analysis_task(db, row_id, workspace, tool) if kind == "analysis" else _calc_task(
                db, row_id, workspace, tool
            )
        finally:
            db.close()
        turn = headless.run_turn(
            workspace,
            headless.request(run_id=run_id, prompt=prompt, title=title, workspace=workspace),
            beat=_beat(model, row_id),
            activity=activity,
            timeout_s=TURN_TIMEOUT_S,
            cancelled_text="Остановлено",
        )
    except Exception as exc:
        logger.exception("salary %s run %s failed", kind, run_id)
        turn = headless.Turn("error", (str(exc) or exc.__class__.__name__)[:2000])
    db = SessionLocal()
    try:
        finish = kpi_service.finish_analysis if kind == "analysis" else kpi_service.finish_calc
        status = finish(db, row_id, turn.outcome, turn.error, turn.summary)
    except Exception:
        logger.exception("salary %s %s was not closed", kind, row_id)
        status = None
    finally:
        db.close()
    headless.remember(run_id=run_id, prompt=prompt, turn=turn, agent_id=agent_id, title=title)
    logger.info("salary %s run %s: id=%s outcome=%s status=%s", kind, run_id, row_id, turn.outcome, status)


def _position(db, upload_id: int, card_no: int) -> dict[str, Any]:
    upload = db.get(MotivationUpload, upload_id)
    cards = motivation.positions(db, upload_id, card_no)
    if upload is None or not cards:
        raise RuntimeError("Должность пропала из положения")
    return {
        "company": upload.company,
        "document_title": upload.document_title,
        "calculation_rule": upload.calculation_rule,
        "position": cards[0],
    }


def _write(workspace: Path, name: str, data: Any) -> Path:
    path = workspace / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _documents(db, company: str, workspace: Path, evidence: bool = False) -> str:
    """Описанные документы-источники компании — копией в рабочий каталог и абзацем задания. Нет — пусто."""
    rows = salary_sources.ready_sources(db, company)
    if not rows:
        return ""
    folder = workspace / "documents"
    folder.mkdir(exist_ok=True)
    listed: list[dict[str, str]] = []
    for row in rows:
        stored = salary_sources.file_path(row)
        try:
            data = stored.read_bytes()
        except OSError:
            logger.warning("salary source %s has no file %s", row.id, stored)
            continue
        original = folder / f"{row.id}-{row.file_name}"
        original.write_bytes(data)
        item = {"name": row.file_name, "description": row.description, "file": str(original), "text": ""}
        text = motivation_agent.document_text(row.file_name, data)
        if text.strip():
            text_path = folder / f"{row.id}.txt"
            text_path.write_text(text[: source_agent.TEXT_PREVIEW_CHARS], encoding="utf-8")
            item["text"] = str(text_path)
        listed.append(item)
    if not listed:
        return ""
    path = _write(workspace, "documents.json", listed)
    where = (
        "В evidence таких чисел entity — «Документ: <name>», filter — лист, раздел или строки."
        if evidence
        else "В sources такого KPI entity — «Документ: <name>», fields — лист, раздел или колонки."
    )
    return f"""
Кроме 1С ИТЦ у компании есть документы-источники — `{path}`: у каждого name, description — что это за документ
и какие данные в нём хранятся, file — оригинал, text — его текст с таблицами построчно (пусто — читай оригинал).
Сначала смотри description. Если документ даёт план, факт или норму для KPI, а в 1С этих данных нет или они
неполные, бери их из документа. {where}
Документ — не положение: должностей и ФИО в нём может не быть. Строки могут относиться к производственному
участку, площадке, цеху, заказу или изделию. Сопоставь участок или площадку документа с подразделением 1С
(по номеру, адресу, названию площадки) — строки относятся к сотруднику, который в этом подразделении работает
или им руководит. Такая привязка годится: в employee_link напиши, какая площадка документа какому
подразделению 1С соответствует. Документ ничего не даёт для этих KPI — просто не используй его.
"""


_COMMON_TOOLS = """\
- `{tool} onec-entities <слово>` — известные таблицы с этим словом и сколько в них строк. Это не весь список:
  1С ИТЦ не отдаёт каталог. Другие объекты ERP 2 проверяй через onec-fields: 404 — такой таблицы нет.
- `{tool} onec-fields <таблица>` — поля таблицы по её строке: тип, пример значения, колонки табличных частей.
- `{tool} onec-query queries/q1.json` — выборка. Файл: {{"path":"Document_ЭтапПроизводства2_2",
  "filter":"Date ge datetime'2026-10-01T00:00:00' and Posted eq true","select":"Number,Date,Подразделение_Key",
  "orderby":"Date desc","top":20}}; "count":true — только число строк. path бывает виртуальной таблицей:
  InformationRegister_…/SliceLast(Period=datetime'…'), AccumulationRegister_…/Turnovers(StartPeriod=datetime'…',
  EndPeriod=datetime'…'). Ссылку …_Key раскрывай запросом к справочнику:
  {{"path":"Catalog_Должности(guid'…')","select":"Description"}}. Отбор по ссылке — Поле_Key eq guid'…'.
- `{tool} staff [ГГГГ-ММ-ДД]` — должности всех организаций базы на дату: сколько на них людей и в каких
  подразделениях и организациях; `{tool} staff [дата] <слова>` — люди, у которых эти слова есть в должности,
  подразделении или организации: ФИО, employee_key, должность, подразделение, организация."""

_RULES = """\
- Таблицы, поля и числа — только из ответов команд. Ничего не придумывай.
- 1С только читаешь. Не читай .env и исходный код системы, пиши файлы только в `{workspace}`.
- Команда ответила refused — прочитай причину и исправь JSON."""


def _analysis_task(db, analysis_id: int, workspace: Path, tool: str) -> str:
    analysis = db.get(SalaryAnalysis, analysis_id)
    if analysis is None:
        raise RuntimeError("Разбор должности пропал")
    (workspace / "sources").mkdir(exist_ok=True)
    task = _write(workspace, "position.json", _position(db, analysis.upload_id, analysis.card_no))
    documents = _documents(db, analysis.company, workspace)
    tools = _COMMON_TOOLS.format(tool=tool)
    rules = _RULES.format(workspace=workspace)
    return f"""Ты серверный агент подготовки расчёта KPI. Человек на вкладке «Зарплата» выбрал должность и ждёт;
ответить тебе он не может. Ничего не спрашивай.

Должность и её KPI из положения о премировании — `{task}`: название, вес, формула и источник, как в положении,
и calculation_rule — общее правило расчёта премии.

Задача: для каждого KPI найти в 1С ИТЦ таблицы, по которым за месяц считаются план и факт, и записать, как их
считать. По твоей инструкции другой агент потом посчитает KPI каждому сотруднику этой должности. Поэтому
таблица годится, только если по её строкам видно, к какому сотруднику они относятся: поле сотрудника,
ответственного, автора, исполнителя, физлица — или подразделение, где сотрудник работает или которым руководит,
или участок, площадка, цех, которые сопоставляются с таким подразделением.
{documents}
Команды:
{tools}
- `{tool} kpi-source-save sources/kpi-1.json` — записать вывод по KPI.

Порядок:
1. Прочитай `{task}` и по KPI, а не по названию, пойми, чем занят человек на этой должности: что он
   планирует, выпускает или обслуживает, за что отвечает, где это происходит (служба и подразделение из положения).
2. Найди эту должность в 1С. `{tool} staff` — все должности базы, где на них работают. Название в 1С может
   не совпадать с положением: та же работа бывает названа иначе (начальник производства, начальник цеха), а
   похожее название — означать другую работу. Бери должности, у которых работа и подразделение подходят под KPI;
   людей смотри через `{tool} staff <слова>`. Похожее название с другой работой не бери, даже если слова
   совпали: «начальник участка технического сопровождения» — не «начальник участка», если KPI про выпуск
   продукции. Подразделение из положения бывает обобщённым («Производственный участок»): если в 1С такое
   подразделение пустое, это не повод остановиться — ищи, кто руководит подразделениями, где идёт эта работа
   (цеха, площадки, участки). Не ясно — проверь в 1С, есть ли по подразделениям кандидатов данные, о которых
   говорят KPI.
3. По каждому KPI подбери таблицы плана и факта. Запросами проверь, что в них есть строки за последние месяцы
   и что строки привязываются к сотрудникам выбранных должностей.
4. Запиши вывод — можно по одному KPI, тот же kpi_no заменяет прежний:
{{"position_hint":"какие должности 1С подходят, в каких подразделениях и организациях, почему по KPI это они и \
какие похожие по названию отброшены",
"kpis":[{{"kpi_no":1,"computable":true,"reason":"",
"plan":{{"instruction":"по шагам: таблица, отбор за месяц, какое поле взять и как сложить",
"sources":[{{"entity":"…","fields":"…","filter":"…","note":"…"}}]}},
"fact":{{"instruction":"…","sources":[{{"entity":"…","fields":"…","filter":"…","note":"…"}}]}},
"formula":"как из плана и факта получить процент — по положению",
"employee_link":"как строки таблиц привязать к конкретному сотруднику"}}]}}
   План бывает не таблицей, а нормой из положения («все в срок», «0 нарушений») — так и напиши в plan.instruction,
   plan.sources тогда пустой. Факт без таблицы 1С или документа-источника не считается.
   computable=false — не нашлась таблица факта, нет плана или строки нельзя привязать к сотруднику ни
   напрямую, ни через подразделение или площадку. В reason — чего именно не хватает и что искал.
5. В ответе команды blocked — KPI, которые посчитать нельзя, missing — ещё не разобранные.

Правила:
{rules}
- В конце коротко: какие должности 1С выбрал, какие KPI можно посчитать и чего не хватает для остальных.
"""


def _calc_task(db, calc_id: int, workspace: Path, tool: str) -> str:
    calc = db.get(SalaryKpiCalc, calc_id)
    analysis = db.get(SalaryAnalysis, calc.analysis_id) if calc else None
    if calc is None or analysis is None:
        raise RuntimeError("Расчёт KPI пропал")
    source = db.query(SalaryKpiSource).filter_by(analysis_id=analysis.id, kpi_no=calc.kpi_no).first()
    if source is None:
        raise RuntimeError("У KPI нет вывода разбора")
    position = _position(db, analysis.upload_id, analysis.card_no)
    kpi = next((item for item in position["position"]["kpis"] if item["no"] == calc.kpi_no), None)
    start, end = calc.period, kpi_service.month_end(calc.period)
    task = _write(
        workspace,
        "task.json",
        {
            **position,
            "kpi": kpi,
            "period": {"month": start.strftime("%Y-%m"), "start": start.isoformat(), "end": end.isoformat()},
            "how_to_calculate": kpi_service.source_view(source),
            "position_hint": analysis.position_hint,
        },
    )
    documents = _documents(db, position["company"], workspace, evidence=True)
    tools = _COMMON_TOOLS.format(tool=tool)
    rules = _RULES.format(workspace=workspace)
    name = kpi["name"] if kpi else f"№{calc.kpi_no}"
    return f"""Ты серверный агент расчёта KPI по сотрудникам. Человек на вкладке «Зарплата» запустил расчёт и ждёт;
ответить тебе он не может. Ничего не спрашивай.

Должность «{analysis.position_name}», KPI «{name}», период {start.isoformat()} — {end.isoformat()}.
Задание — `{task}`: должность и KPI из положения, calculation_rule — правило расчёта премии, how_to_calculate —
инструкция разбора: откуда брать план и факт, как привязать строки к сотруднику, формула; position_hint — как
должность называется в 1С.
{documents}
Команды:
{tools}
- `{tool} employees-save employees.json` — записать сотрудников должности.
- `{tool} kpi-result-save results.json` — записать процент сотрудника.

Порядок:
1. Найди всех сотрудников этой должности на {end.isoformat()}: `{tool} staff {end.isoformat()}` — должности,
   `{tool} staff {end.isoformat()} <слова>` — люди. Начни с position_hint. Название в 1С может отличаться от
   положения, поэтому сравнивай работу: подходят ли должность и подразделение под KPI из задания. Каждому
   кандидату поставь уверенность 0–100, что это та же должность, и коротко объясни. Похожее название с другой
   работой — низкая уверенность.
   Кандидатов с уверенностью ниже {kpi_service.MIN_CONFIDENCE} не записывай:
{{"employees":[{{"employee_key":"…","fio":"…","position":"как в 1С","department":"…","confidence":90,
"reason":"…"}}]}}
2. Каждому записанному с уверенностью от {kpi_service.CALC_CONFIDENCE} посчитай план и факт за период по
   инструкции, процент — по формуле KPI и calculation_rule (ограничения процента — оттуда):
{{"results":[{{"employee_key":"…","fio":"…","plan":120,"fact":96,"percent":80,"unit":"шт",
"explanation":"что взял за план, что за факт, как посчитал процент",
"evidence":[{{"entity":"…","filter":"…","value":"96","note":"что это за число"}}]}}]}}
   explanation пишется для человека, который проверяет премию. evidence — выборки 1С или места в документах,
   из которых взяты числа.
   Данных за период нет — percent null, и объясни почему.
3. Инструкция не сработала (таблица пуста за период, поля другие) — разберись через onec-fields и onec-query,
   посчитай верно и напиши в explanation, что поменял.
4. В ответе kpi-result-save not_calculated_yet — кого ещё не посчитал.

Правила:
{rules}
- В конце коротко: сколько сотрудников нашёл, у кого какой процент и что осталось неясным.
"""
