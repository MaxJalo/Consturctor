"""Документы-источники мотивации помимо 1С: человек прикрепляет файлы, агенты KPI их учитывают.

Каждый документ — строка itc_salary_source и файл в хранилище. Прикреплённый без описания документ
разбирает серверный агент: пишет, что это за документ и какие данные в нём хранятся. Не понял — документ
ждёт описания от человека (needs_input). Документ остаётся источником компании, пока его не открепят.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.salary_motivation import SalarySource
from app.services.salary_motivation import (
    ACTIVITY_CHARS,
    DOCUMENT_TYPES,
    INTERRUPTED,
    MAX_DOCUMENT_BYTES,
    STALE_AFTER,
    MotivationError,
    aware,
    clean,
    stamp,
    utc_now,
)

SOURCE_TYPES = (*DOCUMENT_TYPES, ".csv")
MAX_SOURCES = 20
DESCRIPTION_CHARS = 6000
NEED_DESCRIPTION = "Агент не смог понять, что это за документ. Напишите, что в нём и какие данные он хранит."


def storage_root() -> Path:
    from app.config import settings

    return Path(settings.platform_task_storage_dir).parent / "salary_sources"


def file_path(row: SalarySource) -> Path:
    return storage_root() / str(row.id) / row.file_name


def source_view(row: SalarySource) -> dict[str, Any]:
    return {
        "id": row.id,
        "company": row.company,
        "file_name": row.file_name,
        "size_bytes": row.size_bytes,
        "status": row.status,
        "description": row.description,
        "described_by": row.described_by,
        "question": row.question,
        "error": row.error,
        "activity": row.activity,
        "author": row.author,
        "created_at": stamp(row.created_at),
        "finished_at": stamp(row.finished_at),
    }


def check_file(file_name: str, data: bytes) -> str:
    name = clean(re.split(r"[\\/]", file_name or "")[-1])
    if not name.lower().endswith(SOURCE_TYPES):
        raise MotivationError(f"Источник принимается в форматах {', '.join(SOURCE_TYPES)}")
    if not data:
        raise MotivationError(f"«{name}» пустой")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise MotivationError(f"«{name}» больше {MAX_DOCUMENT_BYTES // (1024 * 1024)} МБ")
    return name


def check_description(value: str) -> str:
    text = (value or "").replace("\r\n", "\n").strip()
    if len(text) > DESCRIPTION_CHARS:
        raise MotivationError(f"Описание длиннее {DESCRIPTION_CHARS} символов")
    return text


def list_sources(db: Session, company: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(SalarySource).where(SalarySource.company == company).order_by(SalarySource.created_at, SalarySource.id)
    ).all()
    return [source_view(row) for row in rows]


def ready_sources(db: Session, company: str) -> list[SalarySource]:
    """Документы, которые агенты KPI учитывают: только с описанием."""
    return list(
        db.scalars(
            select(SalarySource)
            .where(SalarySource.company == company, SalarySource.status == "ready")
            .order_by(SalarySource.created_at, SalarySource.id)
        ).all()
    )


def create_source(
    db: Session, *, company: str, file_name: str, data: bytes, author: str, run_id: str, description: str = ""
) -> SalarySource:
    """Прикрепить документ. С описанием человека он сразу готов, без описания его разберёт агент."""
    attached = db.scalar(select(func.count(SalarySource.id)).where(SalarySource.company == company)) or 0
    if attached >= MAX_SOURCES:
        raise MotivationError(f"У компании уже {MAX_SOURCES} документов-источников — открепите ненужные", 409)
    text = check_description(description)
    row = SalarySource(
        company=company,
        file_name=file_name,
        size_bytes=len(data),
        author=author,
        description=text,
    )
    if text:
        row.status, row.described_by, row.finished_at = "ready", "user", utc_now()
    else:
        row.status, row.run_id, row.activity, row.heartbeat_at = "processing", run_id, "Готовлю документ", utc_now()
    db.add(row)
    db.flush()
    path = file_path(row)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        db.rollback()
        raise MotivationError(f"Не удалось сохранить «{file_name}»: {exc}", 500) from exc
    db.commit()
    db.refresh(row)
    return row


def _get(db: Session, source_id: int, company: str) -> SalarySource:
    row = db.get(SalarySource, source_id)
    if row is None or row.company != company:
        raise MotivationError("Документ-источник не найден", 404)
    return row


def describe(db: Session, source_id: int, company: str, description: str) -> SalarySource:
    """Описание человека. Если агент ещё разбирает документ, он останавливается: описание уже есть."""
    row = _get(db, source_id, company)
    text = check_description(description)
    if not text:
        raise MotivationError("Напишите, что это за документ и какие данные в нём хранятся")
    row.description = text
    row.described_by = "user"
    row.status = "ready"
    row.question = ""
    row.activity = ""
    row.finished_at = utc_now()
    db.commit()
    db.refresh(row)
    return row


def detach(db: Session, source_id: int, company: str) -> None:
    row = _get(db, source_id, company)
    folder = file_path(row).parent
    db.delete(row)
    db.commit()
    shutil.rmtree(folder, ignore_errors=True)


def _locked(db: Session, source_id: int) -> SalarySource | None:
    return db.scalars(select(SalarySource).where(SalarySource.id == source_id).with_for_update()).first()


def save_description(db: Session, source_id: int, run_id: str, *, description: str = "", question: str = "") -> str:
    """Вывод агента: описание документа или вопрос человеку. Статус меняется, когда агент закончит."""
    row = _locked(db, source_id)
    if row is None or not run_id or row.run_id != run_id:
        db.rollback()
        raise MotivationError("Этот запуск не разбирает документ-источник — записывать некуда")
    if row.status != "processing":
        db.rollback()
        raise MotivationError("Документ уже описан или откреплён — больше ничего не записывай и закончи работу")
    row.description = check_description(description)
    row.question = clean(question)[:DESCRIPTION_CHARS]
    db.commit()
    return "ready" if row.description else "needs_input"


def finish(db: Session, source_id: int, outcome: str, error: str = "", summary: str = "") -> str | None:
    """Итог агента. None — документ уже не разбирается: его описал человек или открепили."""
    row = _locked(db, source_id)
    if row is None or row.status != "processing":
        db.rollback()
        return None
    row.activity = ""
    row.summary = summary[:DESCRIPTION_CHARS]
    row.finished_at = utc_now()
    if row.description:
        row.status, row.described_by, row.question, row.error = "ready", "agent", "", ""
    else:
        # Агент не описал документ — описание даст человек, а причина видна рядом с вопросом.
        row.status = "needs_input"
        row.question = row.question or NEED_DESCRIPTION
        row.error = "" if outcome == "finished" else (error or "Агент не закончил разбор")
    db.commit()
    return row.status


def beat(db: Session, source_id: int, activity: str) -> bool:
    """Агент жив. False — разбор надо остановить: документ описал человек или его открепили."""
    row = db.get(SalarySource, source_id)
    if row is None or row.status != "processing":
        db.rollback()
        return False
    row.heartbeat_at = utc_now()
    if activity:
        row.activity = activity[:ACTIVITY_CHARS]
    db.commit()
    return True


def close_stale(db: Session, company: str) -> bool:
    """Разбор, чей агент давно не отмечался, закрыть: документ ждёт описания человека."""
    now = utc_now()
    closed = False
    for row in db.scalars(
        select(SalarySource).where(SalarySource.company == company, SalarySource.status == "processing")
    ).all():
        seen = row.heartbeat_at or row.created_at
        if seen is not None and now - aware(seen) <= STALE_AFTER:
            continue
        closed = finish(db, row.id, "error", INTERRUPTED) is not None or closed
    return closed
