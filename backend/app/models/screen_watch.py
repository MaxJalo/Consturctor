"""«Видео экрана»: наблюдение за работой сотрудника по записи экрана."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ScreenWatchCampaign(Base):
    """Одно наблюдение: сколько рабочих дней снимать и что из записи получилось."""

    __tablename__ = "screen_watch_campaigns"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    fio: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    position: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    days_total: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Дни (YYYY-MM-DD по часам компьютера сотрудника), в которые он работал и запись шла.
    days: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # «Прочее»: последний день записи (YYYY-MM-DD, включительно). Пусто — срок в рабочих днях days_total.
    until_day: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    # День, на который сотрудник остановил запись до завтра. Назавтра запись начинается сама.
    rest_day: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    # Сотрудник остановил запись ответом «Да, создать регламент»: документы заводятся сами после разбора.
    documents_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # agent — запись одного процесса для ИИ-агента до остановки сотрудником; пусто — наблюдение для регламента.
    purpose: Mapped[str] = mapped_column(String(16), nullable=False, default="", index=True)
    # Разбор записи для ИИ-агента: процесс, вопросы и ответы сотрудника, инструкция, созданный агент.
    agent: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    # Ключ записывающего приложения: запись идёт без входа в систему, в том числе после перезагрузки.
    key_hash: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    processes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    analysis_status: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    analysis_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Неудачные ходы разбора подряд: порция меньше; после analyst.MAX_FAILURES — только по кнопке.
    analysis_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    analysis_run: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    analysis_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ScreenWatchPause(Base):
    """Пауза, которую сотрудник поставил сам. Пока ended_at пуст, запись не идёт."""

    __tablename__ = "screen_watch_pauses"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # День и время по часам компьютера сотрудника, как у фрагментов.
    day: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    time_from: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    time_to: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    # Где нажали: recorder — трей или страница на записывающем компьютере, page — страница без записи.
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    # Куда сотрудник отлучился. Можно оставить пустым.
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Чем закончилась: resume — сотрудник продолжил, stop — наблюдение остановили на паузе.
    ended_by: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ScreenWatchDocument(Base):
    """Документ Word по итогам наблюдения: инструкция по одному процессу или общий регламент."""

    __tablename__ = "screen_watch_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # instruction — по процессу process_id; regulation — по всем процессам, собирается последним.
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="instruction")
    process_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # pending → running → done; error — можно повторить.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    markdown: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ScreenWatchFragment(Base):
    """30 секунд записи экрана. Пока Gemini не расшифровал фрагмент, он ждёт в очереди."""

    __tablename__ = "screen_watch_fragments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    day: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    # Время начала по часам компьютера сотрудника, HH:MM:SS.
    local_time: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    mime: Mapped[str] = mapped_column(String(64), nullable=False, default="video/webm")
    events: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # pending → processing → done; error — ждёт повтора; lost — файла нет.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    transcript: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    transcribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Расшифровку уже разобрал агент процессов.
    analyzed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
