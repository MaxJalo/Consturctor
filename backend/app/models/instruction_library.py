"""Библиотека инструкций: сведения, которые сотрудники публикуют для всех, и кто их включил для себя."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class LibraryInstruction(Base):
    """Запись библиотеки. Видна всем; править и удалять может только автор."""

    __tablename__ = "library_instructions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    author_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    author_fio: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Меняется только при правке автором, не когда запись включают другие.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LibraryInstructionUse(Base):
    """Сотрудник включил запись для себя: её сведения получает анализ его регламентов."""

    __tablename__ = "library_instruction_uses"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instruction_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("library_instructions.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
