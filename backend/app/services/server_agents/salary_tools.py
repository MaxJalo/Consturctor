"""Команды агентов расчёта KPI на вкладке «Зарплата».

Чтение 1С ИТЦ (только GET): onec-entities, onec-fields, onec-query, staff.
Запись в базу — только в свою строку запуска: kpi-source-save у разбора должности, employees-save и
kpi-result-save у расчёта KPI. Агент вызывает их из рабочего каталога через tool.cmd.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.services import itc_onec
from app.services import salary_kpi as kpi_service
from app.services.salary_motivation import MotivationError, clean
from app.services.server_agents import sources

READ_COMMANDS = {"onec-entities", "onec-fields", "onec-query", "staff"}
WRITE_COMMANDS = {"analysis": {"kpi-source-save"}, "calc": {"employees-save", "kpi-result-save"}}
COMMANDS = READ_COMMANDS | {command for commands in WRITE_COMMANDS.values() for command in commands}
WORKSPACE_ENV = "SALARY_AGENT_WORKSPACE"
RUN_FILE = "run.json"
STAFF_ROWS = 200
STAFF_PLACES = 8
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ToolRefused(RuntimeError):
    pass


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


class SourceRefIn(_In):
    entity: str
    fields: str = ""
    filter: str = ""
    note: str = ""


class PartIn(_In):
    instruction: str = ""
    sources: list[SourceRefIn] = Field(default_factory=list, max_length=10)


class KpiSourceIn(_In):
    kpi_no: int = Field(ge=1)
    computable: bool
    reason: str = ""
    plan: PartIn = Field(default_factory=PartIn)
    fact: PartIn = Field(default_factory=PartIn)
    formula: str = ""
    employee_link: str = ""


class SourcesIn(_In):
    kpis: list[KpiSourceIn] = Field(min_length=1, max_length=30)
    position_hint: str = ""


class EmployeeIn(_In):
    employee_key: str = ""
    fio: str
    position: str = ""
    department: str = ""
    confidence: int = Field(ge=0, le=100)
    reason: str = ""


class EmployeesIn(_In):
    employees: list[EmployeeIn] = Field(min_length=1, max_length=200)


class EvidenceIn(_In):
    entity: str = ""
    filter: str = ""
    value: str | float | int | None = None
    note: str = ""


class ResultIn(_In):
    employee_key: str = ""
    fio: str = ""
    plan: float | None = None
    fact: float | None = None
    percent: float | None = Field(default=None, ge=0, le=1000)
    unit: str = ""
    explanation: str
    evidence: list[EvidenceIn] = Field(default_factory=list, max_length=20)


class ResultsIn(_In):
    results: list[ResultIn] = Field(min_length=1, max_length=100)


def _refs(part: PartIn) -> list[kpi_service.SourceRef]:
    return [
        kpi_service.SourceRef(clean(ref.entity), clean(ref.fields), clean(ref.filter), clean(ref.note))
        for ref in part.sources
        if clean(ref.entity)
    ]


def kpi_source(item: KpiSourceIn) -> kpi_service.KpiSource:
    plan, fact = _refs(item.plan), _refs(item.fact)
    source = kpi_service.KpiSource(
        kpi_no=item.kpi_no,
        computable=item.computable,
        reason=clean(item.reason),
        plan_instruction=item.plan.instruction.strip(),
        fact_instruction=item.fact.instruction.strip(),
        plan_sources=plan,
        fact_sources=fact,
        formula=item.formula.strip(),
        employee_link=item.employee_link.strip(),
    )
    if not source.computable:
        if not source.reason:
            raise ToolRefused(f"KPI №{item.kpi_no}: computable=false — напиши в reason, чего не хватает")
        return source
    # План бывает нормой из положения, а факт без таблицы 1С или документа-источника не посчитать.
    missing = [
        label
        for label, ok in (
            ("plan.instruction", source.plan_instruction),
            ("fact.instruction", source.fact_instruction),
            ("fact.sources", fact),
            ("employee_link", source.employee_link),
        )
        if not ok
    ]
    if missing:
        raise ToolRefused(
            f"KPI №{item.kpi_no}: чтобы считать, нужны {', '.join(missing)}. "
            "Не нашёл — запиши computable=false и причину"
        )
    return source


def employee(item: EmployeeIn) -> kpi_service.Employee:
    fio = clean(item.fio)
    if not fio:
        raise ToolRefused("У сотрудника пустое ФИО")
    return kpi_service.Employee(
        fio=fio,
        confidence=item.confidence,
        employee_key=clean(item.employee_key),
        position=clean(item.position),
        department=clean(item.department),
        reason=clean(item.reason),
    )


def result(item: ResultIn) -> kpi_service.Result:
    if not clean(item.employee_key) and not clean(item.fio):
        raise ToolRefused("У результата нет employee_key и fio — чей это процент?")
    explanation = item.explanation.strip()
    if not explanation:
        raise ToolRefused(f"«{item.fio or item.employee_key}»: объясни в explanation, почему такой процент")
    return kpi_service.Result(
        explanation=explanation,
        employee_key=clean(item.employee_key),
        fio=clean(item.fio),
        plan=item.plan,
        fact=item.fact,
        percent=item.percent,
        unit=clean(item.unit),
        evidence=[
            {
                "entity": clean(ref.entity),
                "filter": clean(ref.filter),
                "value": "" if ref.value is None else clean(ref.value),
                "note": clean(ref.note),
            }
            for ref in item.evidence
        ],
    )


# ---------- запуск ----------


def _workspace() -> Path:
    raw = os.environ.get(WORKSPACE_ENV, "").strip()
    if not raw:
        raise ToolRefused("Инструмент запускается только из рабочего каталога агента")
    return Path(raw)


def run_info(workspace: Path) -> tuple[str, int, str]:
    try:
        data = json.loads((workspace / RUN_FILE).read_text(encoding="utf-8"))
        return str(data["kind"]), int(data["id"]), str(data["run_id"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ToolRefused(f"Нет {RUN_FILE} запуска") from exc


def _json_arg(raw: str, workspace: Path) -> dict[str, Any]:
    """JSON — путь к файлу в рабочем каталоге или сам объект."""
    text = raw.strip().strip('"')
    if not text.startswith("{"):
        path = Path(text)
        if not path.is_absolute():
            path = workspace / path
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ToolRefused(f"Не прочитан файл {path.name}: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ToolRefused(f"Это не JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolRefused("JSON должен быть объектом")
    return data


def _problems(exc: ValidationError) -> str:
    rows = []
    for error in exc.errors()[:8]:
        where = ".".join(str(part) for part in error.get("loc", ()))
        rows.append(f"{where}: {error.get('msg', '')}")
    return "; ".join(rows)


def _parse(model: type[BaseModel], payload: dict[str, Any]) -> Any:
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise ToolRefused(f"JSON не подходит: {_problems(exc)}") from exc


# ---------- команды ----------


def staff(args: list[str]) -> dict[str, Any]:
    """staff [ГГГГ-ММ-ДД] [слова…]: без слов — должности, сколько на них людей и в каких подразделениях,
    со словами — люди."""
    as_of = date.today()
    if args and _DAY.match(args[0]):
        as_of = date.fromisoformat(args[0])
        args = args[1:]
    people = itc_onec.staff(as_of)
    words = [word.casefold().replace("ё", "е") for word in args if word.strip()]
    if not words:
        places: dict[str, dict[str, int]] = {}
        for person in people:
            where = " · ".join(part for part in (person["department"], person.get("organization", "")) if part)
            counted = places.setdefault(person["position"], {})
            counted[where] = counted.get(where, 0) + 1
        return {
            "as_of": as_of.isoformat(),
            "people": len(people),
            "positions": {
                position: {
                    "people": sum(counted.values()),
                    "departments": [
                        where for where, _ in sorted(counted.items(), key=lambda item: -item[1])[:STAFF_PLACES]
                    ],
                }
                for position, counted in sorted(places.items())
            },
            "hint": "Людей должности: staff [дата] слова из названия должности, подразделения или организации",
        }
    found = [
        person
        for person in people
        if all(
            word in f"{person['position']} {person['department']} {person.get('organization', '')}".casefold().replace(
                "ё", "е"
            )
            for word in words
        )
    ]
    return {
        "as_of": as_of.isoformat(),
        "total": len(found),
        "people": [
            {
                key: person.get(key, "")
                for key in ("employee_key", "fio", "position", "department", "organization", "event", "rate")
            }
            for person in found[:STAFF_ROWS]
        ],
    }


def read(command: str, args: list[str], workspace: Path) -> dict[str, Any]:
    if command == "onec-entities":
        return {"ok": True, **itc_onec.find_entities(" ".join(args))}
    if command == "onec-fields":
        if not args:
            raise ToolRefused("Укажи таблицу: onec-fields Document_ЭтапПроизводства2_2")
        return {"ok": True, **itc_onec.fields(" ".join(args))}
    if command == "onec-query":
        if not args:
            raise ToolRefused('Передай JSON-файл: {"path":"…","filter":"…","select":"…","top":20}')
        payload = _json_arg(" ".join(args), workspace)
        options = {key: payload[key] for key in ("filter", "select", "orderby", "expand", "skip", "count") if key in payload}
        if "top" in payload:
            options["top"] = payload["top"]
        return {"ok": True, **itc_onec.query(str(payload.get("path") or payload.get("entity") or ""), **options)}
    return {"ok": True, **staff(args)}


def write(db: Session, command: str, workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
    kind, row_id, run_id = run_info(workspace)
    if command not in WRITE_COMMANDS.get(kind, set()):
        allowed = ", ".join(sorted(WRITE_COMMANDS.get(kind, set())))
        raise ToolRefused(f"В этом запуске команды {command} нет. Записывать можно: {allowed}")
    if command == "kpi-source-save":
        request = _parse(SourcesIn, payload)
        saved = kpi_service.save_sources(
            db, row_id, run_id, [kpi_source(item) for item in request.kpis], position_hint=clean(request.position_hint)
        )
        step = "Разбери оставшиеся KPI." if saved["missing"] else "Все KPI разобраны — закончи коротким итогом."
        return {"ok": True, **saved, "next_step": step}
    if command == "employees-save":
        request = _parse(EmployeesIn, payload)
        saved = kpi_service.save_employees(db, row_id, run_id, [employee(item) for item in request.employees])
        return {"ok": True, **saved, "next_step": "Посчитай KPI каждому сотруднику с уверенностью от 60."}
    request = _parse(ResultsIn, payload)
    saved = kpi_service.save_results(db, row_id, run_id, [result(item) for item in request.results])
    step = "Посчитай оставшихся." if saved["not_calculated_yet"] else "Все посчитаны — закончи коротким итогом."
    return {"ok": True, **saved, "next_step": step}


def main(argv: list[str]) -> int:
    command, args = argv[0], argv[1:]
    try:
        workspace = _workspace()
        if command in READ_COMMANDS:
            sources._emit(read(command, args, workspace))
            return 0
        from app.db.session import SessionLocal

        db = SessionLocal()
        try:
            sources._emit(write(db, command, workspace, _json_arg(" ".join(args), workspace)))
        finally:
            db.close()
        return 0
    except (ToolRefused, MotivationError, itc_onec.ItcOnecError) as exc:
        sources._emit({"ok": False, "refused": True, "error": str(exc)})
        return 1
    except Exception as exc:  # noqa: BLE001 — агент видит причину, а не трассировку с адресом базы
        sources._emit({"ok": False, "error": str(exc) or exc.__class__.__name__})
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
