"""Анализ бизнес-процессов пользователя: документы, процессы, паспорта, наблюдения и записи экрана."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BpWorkspace(Base):
    """Одна строка на пользователя: должность, этап анализа и журнал."""

    __tablename__ = "bp_workspaces"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    fio: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    position: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    processes_position: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    processes_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Набор документов, по которому выделены процессы: изменился — «Далее» выделяет заново.
    processes_docs: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="idle")
    stage: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    log: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class BpDocument(Base):
    __tablename__ = "bp_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    original_path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    text_file: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    type: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    type_auto: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    number: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    chars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vision: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    analyzed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extract_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extra: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BpProcess(Base):
    __tablename__ = "bp_processes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    code: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    trigger: Mapped[str] = mapped_column(Text, nullable=False, default="")
    result: Mapped[str] = mapped_column(Text, nullable=False, default="")
    automation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    regulation_sections: Mapped[str] = mapped_column(Text, nullable=False, default="")
    related_docs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    passport: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    discovery: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    extra: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class BpRecording(Base):
    """Запись экрана сеанса наблюдения. Видео лежит на диске, строка создаётся при старте."""

    __tablename__ = "bp_recordings"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    process_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    video_path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    mime: Mapped[str] = mapped_column(String(64), nullable=False, default="video/webm")
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="recording")
    author: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    started_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    ended_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    dialog: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
