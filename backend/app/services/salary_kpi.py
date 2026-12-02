"""Расчёт KPI должностей на вкладке «Зарплата»: разбор должности и расчёт KPI по сотрудникам.

Кнопка у должности запускает разбор: серверный агент ищет в 1С ИТЦ таблицы плана и факта для каждого KPI
и пишет, как их считать. KPI без плана или факта посчитать нельзя — на странице он красный. Значок
запуска у KPI запускает расчёт: агент находит сотрудников должности и считает каждому процент с объяснением.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.salary_motivation import (
    MotivationKpi,
    MotivationUpload,
    SalaryAnalysis,
    SalaryKpiCalc,
    SalaryKpiEmployee,
    SalaryKpiSource,
)
from app.services.salary_motivation import (
    ACTIVITY_CHARS,
    STALE_AFTER,
    MotivationError,
    aware,
    clean,
    number,
    stamp,
    utc_now,
)

# Сотрудника с меньшей уверенностью агент не записывает, с уверенностью от CALC_CONFIDENCE — считает.
MIN_CONFIDENCE = 50
CALC_CONFIDENCE = 60
NO_ANSWER = "Агент не дал по этому KPI ответа — запустите разбор заново"
INTERRUPTED = "Агент прерван: сервер, где он работал, перезапускался"


@dataclass
class SourceRef:
    entity: str
    fields: str = ""
    filter: str = ""
    note: str = ""

    def view(self) -> dict[str, str]:
        return {"entity": self.entity, "fields": self.fields, "filter": self.filter, "note": self.note}


@dataclass
class KpiSource:
    kpi_no: int
    computable: bool
    reason: str = ""
    plan_instruction: str = ""
    fact_instruction: str = ""
    plan_sources: list[SourceRef] = field(default_factory=list)
    fact_sources: list[SourceRef] = field(default_factory=list)
    formula: str = ""
    employee_link: str = ""


@dataclass
class Employee:
    fio: str
    confidence: int
    employee_key: str = ""
    position: str = ""
    department: str = ""
    reason: str = ""

    @property
    def person_key(self) -> str:
        return self.employee_key.lower() if self.employee_key else clean(self.fio).casefold().replace("ё", "е")


@dataclass
class Result:
    explanation: str
    employee_key: str = ""
    fio: str = ""
    plan: float | None = None
    fact: float | None = None
    percent: float | None = None
    unit: str = ""
    evidence: list[dict[str, str]] = field(default_factory=list)


def month(value: str) -> date:
    """«2026-11» → 1 ноября 2026."""
    try:
        year, number_ = (int(part) for part in clean(value).split("-", 1))
        return date(year, number_, 1)
    except (TypeError, ValueError) as exc:
        raise MotivationError("Период — месяц в виде ГГГГ-ММ") from exc


def month_end(start: date) -> date:
    return start.replace(day=calendar.monthrange(start.year, start.month)[1])


def _optional(value: Decimal | None) -> int | float | None:
    return None if value is None else number(value)


# ---------- что видит страница ----------


def analysis_view(row: SalaryAnalysis) -> dict[str, Any]:
    return {
        "id": row.id,
        "upload_id": row.upload_id,
        "card_no": row.card_no,
        "status": row.status,
        "activity": row.activity,
        "error": row.error,
        "summary": row.summary,
        "position_hint": row.position_hint,
        "author": row.author,
        "created_at": stamp(row.created_at),
        "finished_at": stamp(row.finished_at),
    }


def source_view(row: SalaryKpiSource) -> dict[str, Any]:
    return {
        "kpi_no": row.kpi_no,
        "computable": row.computable,
        "reason": row.reason,
        "plan_instruction": row.plan_instruction,
        "fact_instruction": row.fact_instruction,
        "plan_sources": list(row.plan_sources or []),
        "fact_sources": list(row.fact_sources or []),
        "formula": row.formula,
        "employee_link": row.employee_link,
    }


def employee_view(row: SalaryKpiEmployee) -> dict[str, Any]:
    return {
        "employee_key": row.employee_key,
        "fio": row.fio,
        "position": row.position_1c,
        "department": row.department_1c,
        "confidence": row.confidence,
        "match_reason": row.match_reason,
        "computed": row.computed,
        "plan": _optional(row.plan_value),
        "fact": _optional(row.fact_value),
        "percent": _optional(row.percent),
        "unit": row.unit,
        "explanation": row.explanation,
        "evidence": list(row.evidence or []),
    }


def calc_view(row: SalaryKpiCalc, employees: list[SalaryKpiEmployee]) -> dict[str, Any]:
    ordered = sorted(employees, key=lambda item: (-item.confidence, item.fio))
    return {
        "id": row.id,
        "kpi_no": row.kpi_no,
        "period": row.period.strftime("%Y-%m"),
        "status": row.status,
        "activity": row.activity,
        "error": row.error,
        "summary": row.summary,
        "author": row.author,
        "created_at": stamp(row.created_at),
        "finished_at": stamp(row.finished_at),
        "employees": [employee_view(item) for item in ordered],
    }


def _card_kpis(db: Session, upload_id: int, card_no: int) -> list[MotivationKpi]:
    return list(
        db.scalars(
            select(MotivationKpi)
            .where(MotivationKpi.upload_id == upload_id, MotivationKpi.card_no == card_no)
            .order_by(MotivationKpi.kpi_no)
        ).all()
    )


def _analysis(db: Session, upload_id: int, card_no: int) -> SalaryAnalysis | None:
    return db.scalars(
        select(SalaryAnalysis).where(SalaryAnalysis.upload_id == upload_id, SalaryAnalysis.card_no == card_no)
    ).first()


def position_state(db: Session, upload_id: int, card_no: int) -> dict[str, Any]:
    """Разбор должности и последний расчёт каждого её KPI."""
    kpis = _card_kpis(db, upload_id, card_no)
    if not kpis:
        raise MotivationError("Такой должности в положении нет", 404)
    analysis = _analysis(db, upload_id, card_no)
    sources: dict[int, SalaryKpiSource] = {}
    calcs: dict[int, SalaryKpiCalc] = {}
    employees: dict[int, list[SalaryKpiEmployee]] = {}
    if analysis is not None:
        sources = {
            row.kpi_no: row
            for row in db.scalars(select(SalaryKpiSource).where(SalaryKpiSource.analysis_id == analysis.id)).all()
        }
        for row in db.scalars(
            select(SalaryKpiCalc)
            .where(SalaryKpiCalc.analysis_id == analysis.id)
            .order_by(SalaryKpiCalc.created_at, SalaryKpiCalc.id)
        ).all():
            calcs[row.kpi_no] = row
        ids = [row.id for row in calcs.values()]
        if ids:
            for row in db.scalars(select(SalaryKpiEmployee).where(SalaryKpiEmployee.calc_id.in_(ids))).all():
                employees.setdefault(row.calc_id, []).append(row)
    return {
        "upload_id": upload_id,
        "card_no": card_no,
        "analysis": analysis_view(analysis) if analysis else None,
        "kpis": [
            {
                "no": kpi.kpi_no,
                "source": source_view(sources[kpi.kpi_no]) if kpi.kpi_no in sources else None,
                "calc": (
                    calc_view(calcs[kpi.kpi_no], employees.get(calcs[kpi.kpi_no].id, []))
                    if kpi.kpi_no in calcs
                    else None
                ),
            }
            for kpi in kpis
        ],
    }


def marks(db: Session, upload_id: int) -> dict[int, dict[str, Any]]:
    """Отметки в списке должностей: разобрана ли должность и сколько её KPI нельзя посчитать."""
    rows = db.scalars(select(SalaryAnalysis).where(SalaryAnalysis.upload_id == upload_id)).all()
    if not rows:
        return {}
    blocked: dict[int, int] = {}
    for analysis_id, computable in db.execute(
        select(SalaryKpiSource.analysis_id, SalaryKpiSource.computable).where(
            SalaryKpiSource.analysis_id.in_([row.id for row in rows])
        )
    ).all():
        if not computable:
            blocked[analysis_id] = blocked.get(analysis_id, 0) + 1
    return {row.card_no: {"status": row.status, "blocked": blocked.get(row.id, 0)} for row in rows}


# ---------- разбор должности ----------


def _drop_analysis(db: Session, analysis_id: int) -> None:
    calc_ids = list(db.scalars(select(SalaryKpiCalc.id).where(SalaryKpiCalc.analysis_id == analysis_id)).all())
    if calc_ids:
        db.execute(delete(SalaryKpiEmployee).where(SalaryKpiEmployee.calc_id.in_(calc_ids)))
        db.execute(delete(SalaryKpiCalc).where(SalaryKpiCalc.id.in_(calc_ids)))
    db.execute(delete(SalaryKpiSource).where(SalaryKpiSource.analysis_id == analysis_id))
    db.execute(delete(SalaryAnalysis).where(SalaryAnalysis.id == analysis_id))


def open_analysis(
    db: Session, *, upload_id: int, card_no: int, author: str, run_id: str, force: bool = False
) -> tuple[SalaryAnalysis, bool]:
    """Кнопка у должности. (разбор, начат ли новый): разобранную должность второй раз не разбираем."""
    upload = db.get(MotivationUpload, upload_id)
    if upload is None:
        raise MotivationError("Такой версии положения нет", 404)
    if upload.status != "current":
        raise MotivationError("Разбирать можно должности действующего положения", 409)
    kpis = _card_kpis(db, upload_id, card_no)
    if not kpis:
        raise MotivationError("Такой должности в положении нет", 404)
    existing = _analysis(db, upload_id, card_no)
    if existing is not None and (existing.status == "processing" or (existing.status == "done" and not force)):
        return existing, False
    if existing is not None:
        _drop_analysis(db, existing.id)
    row = SalaryAnalysis(
        upload_id=upload_id,
        card_no=card_no,
        company=upload.company,
        position_name=kpis[0].position_name,
        status="processing",
        run_id=run_id,
        author=author,
        activity="Готовлю задание для агента",
        heartbeat_at=utc_now(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise MotivationError("Эта должность уже разбирается", 409) from exc
    db.refresh(row)
    return row, True


def _working(db: Session, model: type, row_id: int, run_id: str, what: str):
    row = db.scalars(select(model).where(model.id == row_id).with_for_update()).first()
    if row is None or not run_id or row.run_id != run_id:
        db.rollback()
        raise MotivationError(f"Этот запуск не ведёт {what} — записывать некуда")
    if row.status != "processing":
        db.rollback()
        raise MotivationError(f"{what.capitalize()} уже закончен — записывать в него нельзя")
    if row.cancel_requested:
        db.rollback()
        raise MotivationError("Работу остановил человек — больше ничего не записывай и закончи")
    return row


def save_sources(
    db: Session, analysis_id: int, run_id: str, items: list[KpiSource], *, position_hint: str = ""
) -> dict[str, Any]:
    """Записать вывод разбора по KPI. Тот же kpi_no заменяет прежний вывод."""
    analysis = _working(db, SalaryAnalysis, analysis_id, run_id, "разбор должности")
    numbers = {kpi.kpi_no for kpi in _card_kpis(db, analysis.upload_id, analysis.card_no)}
    unknown = sorted({item.kpi_no for item in items} - numbers)
    if unknown:
        db.rollback()
        raise MotivationError(f"У должности нет KPI №{', '.join(map(str, unknown))}. Есть: {sorted(numbers)}")
    if position_hint:
        analysis.position_hint = position_hint
    existing = {
        row.kpi_no: row
        for row in db.scalars(select(SalaryKpiSource).where(SalaryKpiSource.analysis_id == analysis_id)).all()
    }
    for item in items:
        row = existing.get(item.kpi_no) or SalaryKpiSource(analysis_id=analysis_id, kpi_no=item.kpi_no)
        row.computable = item.computable
        row.reason = item.reason
        row.plan_instruction = item.plan_instruction
        row.fact_instruction = item.fact_instruction
        row.plan_sources = [ref.view() for ref in item.plan_sources]
        row.fact_sources = [ref.view() for ref in item.fact_sources]
        row.formula = item.formula
        row.employee_link = item.employee_link
        row.updated_at = utc_now()
        db.add(row)
        existing[item.kpi_no] = row
    db.commit()
    return {
        "saved": len(items),
        "computable": sorted(no for no, row in existing.items() if row.computable),
        "blocked": sorted(no for no, row in existing.items() if not row.computable),
        "missing": sorted(numbers - set(existing)),
    }


def finish_analysis(db: Session, analysis_id: int, outcome: str, error: str = "", summary: str = "") -> str | None:
    """Итог разбора. None — разбор уже закрыт."""
    analysis = db.scalars(select(SalaryAnalysis).where(SalaryAnalysis.id == analysis_id).with_for_update()).first()
    if analysis is None or analysis.status != "processing":
        db.rollback()
        return None
    analysis.activity = ""
    analysis.finished_at = utc_now()
    analysis.summary = summary[:8000]
    saved = set(db.scalars(select(SalaryKpiSource.kpi_no).where(SalaryKpiSource.analysis_id == analysis_id)).all())
    if outcome == "finished" and saved:
        for kpi in _card_kpis(db, analysis.upload_id, analysis.card_no):
            if kpi.kpi_no not in saved:
                db.add(SalaryKpiSource(analysis_id=analysis_id, kpi_no=kpi.kpi_no, computable=False, reason=NO_ANSWER))
        analysis.status = "done"
        analysis.error = ""
        db.commit()
        return "done"
    if outcome == "finished":
        error = "Агент закончил работу, но не записал вывода ни по одному KPI"
    db.execute(delete(SalaryKpiSource).where(SalaryKpiSource.analysis_id == analysis_id))
    analysis.status = "cancelled" if outcome == "cancelled" else "error"
    analysis.error = error or ("Разбор остановлен" if outcome == "cancelled" else "Разбор не удался")
    db.commit()
    return analysis.status


# ---------- расчёт KPI по сотрудникам ----------


def start_calc(
    db: Session, *, analysis_id: int, kpi_no: int, period: date, author: str, run_id: str
) -> SalaryKpiCalc:
    analysis = db.get(SalaryAnalysis, analysis_id)
    if analysis is None:
        raise MotivationError("Разбор должности не найден", 404)
    if analysis.status != "done":
        raise MotivationError("Сначала дождитесь конца разбора должности", 409)
    source = db.scalars(
        select(SalaryKpiSource).where(SalaryKpiSource.analysis_id == analysis_id, SalaryKpiSource.kpi_no == kpi_no)
    ).first()
    if source is None:
        raise MotivationError(f"У должности нет KPI №{kpi_no}", 404)
    if not source.computable:
        raise MotivationError(f"KPI №{kpi_no} посчитать нельзя: {source.reason or 'нет плана или факта'}", 409)
    if period > date.today().replace(day=1):
        raise MotivationError("Этот месяц ещё не начался", 400)
    row = SalaryKpiCalc(
        analysis_id=analysis_id,
        kpi_no=kpi_no,
        period=period,
        status="processing",
        run_id=run_id,
        author=author,
        activity="Готовлю задание для агента",
        heartbeat_at=utc_now(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise MotivationError(f"KPI №{kpi_no} уже считается", 409) from exc
    db.refresh(row)
    return row


def _employees(db: Session, calc_id: int) -> dict[str, SalaryKpiEmployee]:
    return {
        row.person_key: row
        for row in db.scalars(select(SalaryKpiEmployee).where(SalaryKpiEmployee.calc_id == calc_id)).all()
    }


def save_employees(db: Session, calc_id: int, run_id: str, items: list[Employee]) -> dict[str, Any]:
    """Сотрудники должности. Тот же сотрудник обновляется, посчитанный процент у него остаётся."""
    _working(db, SalaryKpiCalc, calc_id, run_id, "расчёт KPI")
    known = _employees(db, calc_id)
    skipped = [item.fio for item in items if item.confidence < MIN_CONFIDENCE]
    for item in items:
        if item.confidence < MIN_CONFIDENCE:
            continue
        row = known.get(item.person_key) or SalaryKpiEmployee(calc_id=calc_id, person_key=item.person_key)
        row.employee_key = item.employee_key
        row.fio = item.fio
        row.position_1c = item.position
        row.department_1c = item.department
        row.confidence = item.confidence
        row.match_reason = item.reason
        row.updated_at = utc_now()
        db.add(row)
        known[item.person_key] = row
    db.commit()
    to_calc = [row for row in known.values() if row.confidence >= CALC_CONFIDENCE]
    return {
        "employees_total": len(known),
        "to_calculate": len(to_calc),
        "skipped_low_confidence": skipped,
    }


def _find(known: dict[str, SalaryKpiEmployee], result: Result) -> SalaryKpiEmployee | None:
    if result.employee_key and result.employee_key.lower() in known:
        return known[result.employee_key.lower()]
    folded = clean(result.fio).casefold().replace("ё", "е")
    if folded in known:
        return known[folded]
    return next((row for row in known.values() if clean(row.fio).casefold().replace("ё", "е") == folded), None)


def _decimal(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(value, 4)))


def save_results(db: Session, calc_id: int, run_id: str, items: list[Result]) -> dict[str, Any]:
    """Процент сотрудника по KPI с объяснением. Повторная запись заменяет прежнюю."""
    _working(db, SalaryKpiCalc, calc_id, run_id, "расчёт KPI")
    known = _employees(db, calc_id)
    warnings: list[str] = []
    for item in items:
        row = _find(known, item)
        if row is None:
            db.rollback()
            who = item.fio or item.employee_key
            raise MotivationError(f"Сотрудник «{who}» не записан — сначала employees-save")
        row.computed = True
        row.plan_value = _decimal(item.plan)
        row.fact_value = _decimal(item.fact)
        row.percent = None if item.percent is None else Decimal(str(round(item.percent, 2)))
        row.unit = item.unit
        row.explanation = item.explanation
        row.evidence = item.evidence
        row.updated_at = utc_now()
        if item.percent is not None and item.percent > 100:
            warnings.append(f"«{row.fio}»: {item.percent:g}% — сверь с правилом расчёта, обычно оно ограничивает 100%")
    db.commit()
    waiting = sorted(row.fio for row in known.values() if row.confidence >= CALC_CONFIDENCE and not row.computed)
    return {"saved": len(items), "not_calculated_yet": waiting, "warnings": warnings}


def finish_calc(db: Session, calc_id: int, outcome: str, error: str = "", summary: str = "") -> str | None:
    calc = db.scalars(select(SalaryKpiCalc).where(SalaryKpiCalc.id == calc_id).with_for_update()).first()
    if calc is None or calc.status != "processing":
        db.rollback()
        return None
    calc.activity = ""
    calc.finished_at = utc_now()
    calc.summary = summary[:8000]
    if outcome == "finished":
        calc.status = "done"
        calc.error = ""
    else:
        # Посчитанное до ошибки остаётся: страница покажет его вместе с причиной.
        calc.status = "cancelled" if outcome == "cancelled" else "error"
        calc.error = error or ("Расчёт остановлен" if outcome == "cancelled" else "Расчёт не удался")
    db.commit()
    return calc.status


# ---------- агент жив, остановка, зависшие ----------


def beat(db: Session, model: type, row_id: int, activity: str) -> bool:
    """Агент жив. False — его надо остановить: человек нажал «Остановить» или строку уже закрыли."""
    row = db.get(model, row_id)
    if row is None or row.status != "processing":
        db.rollback()
        return False
    row.heartbeat_at = utc_now()
    if activity and not row.cancel_requested:
        row.activity = activity[:ACTIVITY_CHARS]
    stop = row.cancel_requested
    db.commit()
    return not stop


def _stale(row: Any, now: datetime) -> bool:
    seen = row.heartbeat_at or row.created_at
    return seen is None or now - aware(seen) > STALE_AFTER


def _finish(db: Session, model: type, row_id: int, outcome: str, error: str) -> str | None:
    if model is SalaryAnalysis:
        return finish_analysis(db, row_id, outcome, error)
    return finish_calc(db, row_id, outcome, error)


def request_cancel(db: Session, model: type, row_id: int) -> Any:
    row = db.get(model, row_id)
    if row is None:
        raise MotivationError("Не найдено", 404)
    if row.status != "processing":
        raise MotivationError("Агент здесь уже не работает", 409)
    if _stale(row, utc_now()):
        _finish(db, model, row_id, "cancelled", "Остановлено")
        return db.get(model, row_id)
    row.cancel_requested = True
    row.activity = "Останавливаю агента…"
    db.commit()
    return row


def close_stale(db: Session, upload_id: int, card_no: int) -> None:
    """Разбор и расчёты должности, чей агент давно не отмечался, закрыть."""
    analysis = _analysis(db, upload_id, card_no)
    if analysis is None:
        return
    now = utc_now()
    rows: list[tuple[type, Any]] = [(SalaryAnalysis, analysis)]
    rows += [
        (SalaryKpiCalc, calc)
        for calc in db.scalars(
            select(SalaryKpiCalc).where(SalaryKpiCalc.analysis_id == analysis.id, SalaryKpiCalc.status == "processing")
        ).all()
    ]
    for model, row in rows:
        if row.status == "processing" and _stale(row, now):
            if row.cancel_requested:
                _finish(db, model, row.id, "cancelled", "Остановлено")
            else:
                _finish(db, model, row.id, "error", INTERRUPTED)
