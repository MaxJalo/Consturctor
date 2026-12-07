"""Мотивация компаний для вкладки «Зарплата» Оркестратора: загрузки положения о премировании, KPI должностей,
разбор должностей по таблицам 1С, документы-источники помимо 1С и расчёт KPI по сотрудникам."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

_ID = BigInteger().with_variant(Integer, "sqlite")


class MotivationUpload(Base):
    """Одна загрузка положения. processing — агент разбирает, current — действующий список компании,
    archived — прежний список, error и cancelled — разбор не удался или его остановили."""

    __tablename__ = "itc_motivation_upload"
    __table_args__ = (
        # У компании один действующий список и не больше одного идущего разбора.
        Index(
            "itc_motivation_upload_current",
            "company",
            unique=True,
            postgresql_where=text("status = 'current'"),
            sqlite_where=text("status = 'current'"),
        ),
        Index(
            "itc_motivation_upload_processing",
            "company",
            unique=True,
            postgresql_where=text("status = 'processing'"),
            sqlite_where=text("status = 'processing'"),
        ),
        Index("itc_motivation_upload_run", "run_id"),
    )

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    document_title: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    calculation_rule: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    run_id: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    author: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # Что агент делает сейчас — строка для страницы, пока идёт разбор.
    activity: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MotivationKpi(Base):
    """KPI одной должности загрузки. Строки одной карты должности связаны card_no."""

    __tablename__ = "itc_motivation_kpi"
    __table_args__ = (
        UniqueConstraint("upload_id", "card_no", "kpi_no", name="itc_motivation_kpi_upload_card_kpi_key"),
        Index("itc_motivation_kpi_service_idx", "service_name", "group_name"),
    )

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    upload_id: Mapped[int] = mapped_column(
        _ID,
        ForeignKey("itc_motivation_upload.id", ondelete="CASCADE", name="itc_motivation_kpi_upload_fk"),
        nullable=False,
    )
    company: Mapped[str] = mapped_column(Text, nullable=False)
    card_no: Mapped[int] = mapped_column(Integer, nullable=False)
    position_code: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    position_name: Mapped[str] = mapped_column(Text, nullable=False)
    department: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    service_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    group_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    unit_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    kpi_no: Mapped[int] = mapped_column(Integer, nullable=False)
    kpi_name: Mapped[str] = mapped_column(Text, nullable=False)
    weight_pct: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)
    formula: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    source_name: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")


class _AgentRun:
    """Поля строки, над которой работает серверный агент: статус, что он делает, отметка «жив», отмена."""

    status: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    activity: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # Итоговый ответ агента.
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    author: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SalaryAnalysis(_AgentRun, Base):
    """Разбор должности: агент ищет в 1С таблицы плана и факта для каждого её KPI.
    processing, done, error, cancelled. Одна строка на карточку должности загрузки."""

    __tablename__ = "itc_salary_analysis"
    __table_args__ = (
        UniqueConstraint("upload_id", "card_no", name="itc_salary_analysis_card_key"),
        Index("itc_salary_analysis_run", "run_id"),
    )

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    upload_id: Mapped[int] = mapped_column(
        _ID,
        ForeignKey("itc_motivation_upload.id", ondelete="CASCADE", name="itc_salary_analysis_upload_fk"),
        nullable=False,
    )
    card_no: Mapped[int] = mapped_column(Integer, nullable=False)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    position_name: Mapped[str] = mapped_column(Text, nullable=False)
    # Под какими названиями должность встречается в 1С — для поиска сотрудников.
    position_hint: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")


class SalaryKpiSource(Base):
    """Вывод разбора по одному KPI: можно ли посчитать и откуда в 1С брать план и факт."""

    __tablename__ = "itc_salary_kpi_source"
    __table_args__ = (UniqueConstraint("analysis_id", "kpi_no", name="itc_salary_kpi_source_kpi_key"),)

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    analysis_id: Mapped[int] = mapped_column(
        _ID,
        ForeignKey("itc_salary_analysis.id", ondelete="CASCADE", name="itc_salary_kpi_source_analysis_fk"),
        nullable=False,
    )
    kpi_no: Mapped[int] = mapped_column(Integer, nullable=False)
    computable: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    plan_instruction: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    fact_instruction: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    plan_sources: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    fact_sources: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    formula: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # Как строки таблиц привязать к конкретному сотруднику.
    employee_link: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SalaryKpiCalc(_AgentRun, Base):
    """Расчёт одного KPI должности по её сотрудникам за месяц. Прежние расчёты остаются в истории."""

    __tablename__ = "itc_salary_kpi_calc"
    __table_args__ = (
        Index(
            "itc_salary_kpi_calc_processing",
            "analysis_id",
            "kpi_no",
            unique=True,
            postgresql_where=text("status = 'processing'"),
            sqlite_where=text("status = 'processing'"),
        ),
        Index("itc_salary_kpi_calc_run", "run_id"),
    )

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    analysis_id: Mapped[int] = mapped_column(
        _ID,
        ForeignKey("itc_salary_analysis.id", ondelete="CASCADE", name="itc_salary_kpi_calc_analysis_fk"),
        nullable=False,
    )
    kpi_no: Mapped[int] = mapped_column(Integer, nullable=False)
    # Первое число расчётного месяца.
    period: Mapped[date] = mapped_column(Date, nullable=False)


class SalarySource(_AgentRun, Base):
    """Документ-источник компании помимо 1С: агенты KPI учитывают его, пока его не открепят.
    processing — агент составляет описание, ready — описание есть, needs_input — описание должен дать человек."""

    __tablename__ = "itc_salary_source"
    __table_args__ = (
        Index("itc_salary_source_company", "company"),
        Index("itc_salary_source_run", "run_id"),
    )

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Что за документ и какие данные в нём хранятся.
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # agent или user — кто написал описание.
    described_by: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    # Что агент не понял в документе — вопрос человеку при needs_input.
    question: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")


class SalaryKpiEmployee(Base):
    """Сотрудник, которого расчёт отнёс к должности, и его процент по KPI с объяснением."""

    __tablename__ = "itc_salary_kpi_employee"
    __table_args__ = (UniqueConstraint("calc_id", "person_key", name="itc_salary_kpi_employee_person_key"),)

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    calc_id: Mapped[int] = mapped_column(
        _ID,
        ForeignKey("itc_salary_kpi_calc.id", ondelete="CASCADE", name="itc_salary_kpi_employee_calc_fk"),
        nullable=False,
    )
    # Ссылка сотрудника в 1С, а без неё — ФИО в нижнем регистре.
    person_key: Mapped[str] = mapped_column(Text, nullable=False)
    employee_key: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    fio: Mapped[str] = mapped_column(Text, nullable=False)
    position_1c: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    department_1c: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    confidence: Mapped[int] = mapped_column(Integer, nullable=False)
    match_reason: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    computed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    plan_value: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    fact_value: Mapped[Decimal | None] = mapped_column(Numeric(20, 4), nullable=True)
    percent: Mapped[Decimal | None] = mapped_column(Numeric(9, 2), nullable=True)
    unit: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    evidence: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
