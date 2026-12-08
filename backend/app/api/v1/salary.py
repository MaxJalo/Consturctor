"""Зарплата в Оркестраторе: мотивация компании — должности и их KPI из положения о премировании,
документы-источники помимо 1С, разбор должности по таблицам 1С ИТЦ и расчёт KPI по сотрудникам."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.jwt import AuthContext
from app.db.session import get_db
from app.models.salary_motivation import SalaryAnalysis, SalaryKpiCalc
from app.services import salary_kpi as kpi_service
from app.services import salary_motivation as motivation
from app.services import salary_sources
from app.services.server_agents import motivation_agent, salary_kpi_agent, source_agent

router = APIRouter(prefix="/salary/motivation", tags=["salary"])


def _http(exc: motivation.MotivationError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


def _with_marks(db: Session, upload_id: int) -> list[dict[str, Any]]:
    marks = kpi_service.marks(db, upload_id)
    return [{**card, "analysis": marks.get(card["card_no"])} for card in motivation.positions(db, upload_id)]


@router.get("")
def read_motivation(
    company: str = Query(...),
    upload_id: int = Query(default=0, ge=0),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Действующий список компании или версия из архива, идущий разбор и все загрузки."""
    del auth
    try:
        name = motivation.check_company(company)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    motivation.close_stale(db, name)
    uploads = motivation.list_uploads(db, name)
    if upload_id:
        shown = motivation.get_upload(db, upload_id)
        if shown is None or shown["company"] != name:
            raise HTTPException(status_code=404, detail="Такой версии положения нет")
    else:
        shown = next((item for item in uploads if item["status"] == "current"), None)
    return {
        "company": name,
        "upload": shown,
        "positions": _with_marks(db, shown["id"]) if shown else [],
        "processing": next((item for item in uploads if item["status"] == "processing"), None),
        "uploads": uploads,
    }


@router.post("/uploads")
def upload_motivation(
    company: str = Form(...),
    file: UploadFile = File(...),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Загрузить положение: серверный агент разберёт его, и список станет действующим."""
    data = file.file.read(motivation.MAX_DOCUMENT_BYTES + 1)
    run_id = str(uuid.uuid4())
    try:
        name = motivation.check_company(company)
        file_name = motivation.check_document(file.filename or "", data)
        row = motivation.create_upload(
            db, company=name, file_name=file_name, author=(auth.fio or "").strip(), run_id=run_id
        )
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    motivation_agent.start(upload_id=row.id, run_id=run_id, company=name, file_name=file_name, data=data)
    return motivation.upload_view(row)


def _company(company: str) -> str:
    try:
        return motivation.check_company(company)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc


@router.get("/sources")
def read_sources(
    company: str = Query(...),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Документы-источники компании помимо 1С."""
    del auth
    name = _company(company)
    salary_sources.close_stale(db, name)
    return salary_sources.list_sources(db, name)


@router.post("/sources")
def attach_source(
    company: str = Form(...),
    description: str = Form(default=""),
    file: UploadFile = File(...),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Прикрепить документ-источник. Без описания его разберёт агент и сам напишет, что в нём."""
    data = file.file.read(motivation.MAX_DOCUMENT_BYTES + 1)
    run_id = str(uuid.uuid4())
    name = _company(company)
    try:
        row = salary_sources.create_source(
            db,
            company=name,
            file_name=salary_sources.check_file(file.filename or "", data),
            data=data,
            author=(auth.fio or "").strip(),
            run_id=run_id,
            description=description,
        )
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    if row.status == "processing":
        source_agent.start(row.id, run_id)
    return salary_sources.source_view(row)


@router.put("/sources/{source_id}/description")
def describe_source(
    source_id: int,
    company: str = Query(...),
    description: str = Body(..., embed=True),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Описание человека: что это за документ и какие данные в нём хранятся."""
    del auth
    try:
        row = salary_sources.describe(db, source_id, _company(company), description)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    return salary_sources.source_view(row)


@router.delete("/sources/{source_id}")
def detach_source(
    source_id: int,
    company: str = Query(...),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Открепить документ: агенты KPI перестают его учитывать."""
    del auth
    try:
        salary_sources.detach(db, source_id, _company(company))
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    return {"ok": True, "id": source_id}


@router.post("/uploads/{upload_id}/cancel")
def cancel_motivation(
    upload_id: int,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    del auth
    try:
        motivation.request_cancel(db, upload_id)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    return motivation.get_upload(db, upload_id) or {"id": upload_id}


def _state(db: Session, upload_id: int, card_no: int) -> dict[str, Any]:
    kpi_service.close_stale(db, upload_id, card_no)
    try:
        return kpi_service.position_state(db, upload_id, card_no)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc


def _launchable() -> None:
    problem = salary_kpi_agent.launch_problem()
    if problem:
        raise HTTPException(status_code=503, detail=problem)


@router.get("/uploads/{upload_id}/positions/{card_no}")
def read_position(
    upload_id: int,
    card_no: int,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Разбор должности и последний расчёт каждого её KPI."""
    del auth
    return _state(db, upload_id, card_no)


@router.post("/uploads/{upload_id}/positions/{card_no}/analysis")
def analyse_position(
    upload_id: int,
    card_no: int,
    force: bool = Body(default=False, embed=True),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Кнопка расчёта у должности. Разобрана — ready, иначе агент ищет в 1С таблицы плана и факта."""
    run_id = str(uuid.uuid4())
    analysis = _state(db, upload_id, card_no)["analysis"]
    status = analysis["status"] if analysis else ""
    if status in {"", "error", "cancelled"} or (force and status == "done"):
        _launchable()
    try:
        row, started = kpi_service.open_analysis(
            db, upload_id=upload_id, card_no=card_no, author=(auth.fio or "").strip(), run_id=run_id, force=force
        )
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    if started:
        salary_kpi_agent.start_analysis(row.id, run_id)
    return {"started": started, "ready": row.status == "done", **_state(db, upload_id, card_no)}


@router.post("/analyses/{analysis_id}/cancel")
def cancel_analysis(
    analysis_id: int,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    del auth
    try:
        row = kpi_service.request_cancel(db, SalaryAnalysis, analysis_id)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    return _state(db, row.upload_id, row.card_no)


@router.post("/analyses/{analysis_id}/kpis/{kpi_no}/calcs")
def calculate_kpi(
    analysis_id: int,
    kpi_no: int,
    period: str = Body(..., embed=True),
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Значок запуска у KPI: агент находит сотрудников должности и считает каждому процент за месяц."""
    run_id = str(uuid.uuid4())
    try:
        month = kpi_service.month(period)
        analysis = db.get(SalaryAnalysis, analysis_id)
        if analysis is None:
            raise motivation.MotivationError("Разбор должности не найден", 404)
        _launchable()
        row = kpi_service.start_calc(
            db,
            analysis_id=analysis_id,
            kpi_no=kpi_no,
            period=month,
            author=(auth.fio or "").strip(),
            run_id=run_id,
        )
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    salary_kpi_agent.start_calc(row.id, run_id)
    return _state(db, analysis.upload_id, analysis.card_no)


@router.post("/calcs/{calc_id}/cancel")
def cancel_calc(
    calc_id: int,
    auth: AuthContext = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    del auth
    try:
        row = kpi_service.request_cancel(db, SalaryKpiCalc, calc_id)
    except motivation.MotivationError as exc:
        raise _http(exc) from exc
    analysis = db.get(SalaryAnalysis, row.analysis_id)
    return _state(db, analysis.upload_id, analysis.card_no)
