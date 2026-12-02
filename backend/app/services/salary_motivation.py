"""Мотивация на вкладке «Зарплата» Оркестратора: должности компании и их KPI из положения о премировании.

Каждая загрузка положения — строка itc_motivation_upload. Пока серверный агент разбирает документ,
загрузка в статусе processing и должности копятся под ней. Агент закончил — загрузка становится current,
прежняя current уходит в archived: её должности остаются в базе и открываются из архива.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, distinct, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.salary_motivation import MotivationKpi, MotivationUpload

# Турбулентность на вкладке пока заблокирована.
COMPANIES = ("ИТЦ",)
DOCUMENT_TYPES = (".docx", ".pdf", ".xlsx", ".txt", ".md", ".png", ".jpg", ".jpeg")
MAX_DOCUMENT_BYTES = 30 * 1024 * 1024
LIST_LIMIT = 50
# Агент отмечается каждые несколько секунд. Молчит дольше — процесс сервера, где он шёл, уже не работает.
STALE_AFTER = timedelta(minutes=2)
ACTIVITY_CHARS = 220
INTERRUPTED = "Разбор прерван: сервер, где работал агент, перезапускался"


class MotivationError(Exception):
    """Ошибка, которую видит человек или агент: текст объясняет, что не так."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class Kpi:
    no: int
    name: str
    weight_pct: float
    formula: str = ""
    source: str = ""


@dataclass
class Position:
    position: str
    kpis: list[Kpi]
    card_no: int | None = None
    code: str = ""
    department: str = ""
    service: str = ""
    group: str = ""
    unit: str = ""
    warnings: list[str] = field(default_factory=list)


def clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def _fold(value: str) -> str:
    return clean(value).casefold().replace("ё", "е")


def split_org(department: str) -> tuple[str, str, str]:
    """Служба — первый уровень пути (бывает и «Производство»). Группа — уровень со словом «группа».

    Отделы, участки и прочие уровни остаются подразделением.
    """
    parts = [clean(piece) for piece in re.split(r"\s*/\s*", department) if clean(piece)]
    if not parts:
        return "", "", ""
    group = ""
    rest: list[str] = []
    for part in parts[1:]:
        if not group and "групп" in _fold(part):
            group = part
        else:
            rest.append(part)
    return parts[0], group, " / ".join(rest)


def check_company(company: str) -> str:
    name = clean(company)
    if name not in COMPANIES:
        raise MotivationError(f"Компания «{name}» пока недоступна")
    return name


def check_document(file_name: str, data: bytes) -> str:
    name = clean(re.split(r"[\\/]", file_name or "")[-1])
    if not name.lower().endswith(DOCUMENT_TYPES):
        raise MotivationError(f"Положение принимается в форматах {', '.join(DOCUMENT_TYPES)}")
    if not data:
        raise MotivationError("Файл пустой")
    if len(data) > MAX_DOCUMENT_BYTES:
        raise MotivationError(f"Файл больше {MAX_DOCUMENT_BYTES // (1024 * 1024)} МБ")
    return name


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def stamp(value: datetime | None) -> str:
    return aware(value).isoformat() if value else ""


def number(value: Decimal | float) -> float:
    number = float(value)
    return int(number) if number.is_integer() else round(number, 2)


def upload_view(row: MotivationUpload, counts: tuple[int, int] = (0, 0)) -> dict[str, Any]:
    return {
        "id": row.id,
        "company": row.company,
        "file_name": row.file_name,
        "document_title": row.document_title,
        "calculation_rule": row.calculation_rule,
        "status": row.status,
        "error": row.error,
        "author": row.author,
        "activity": row.activity,
        "created_at": stamp(row.created_at),
        "published_at": stamp(row.published_at),
        "archived_at": stamp(row.archived_at),
        "positions": counts[0],
        "kpis": counts[1],
    }


def _counts(db: Session, ids: list[int]) -> dict[int, tuple[int, int]]:
    if not ids:
        return {}
    rows = db.execute(
        select(MotivationKpi.upload_id, func.count(distinct(MotivationKpi.card_no)), func.count(MotivationKpi.id))
        .where(MotivationKpi.upload_id.in_(ids))
        .group_by(MotivationKpi.upload_id)
    ).all()
    return {int(upload_id): (int(cards), int(kpis)) for upload_id, cards, kpis in rows}


def list_uploads(db: Session, company: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(MotivationUpload)
        .where(MotivationUpload.company == company)
        .order_by(MotivationUpload.created_at.desc(), MotivationUpload.id.desc())
        .limit(LIST_LIMIT)
    ).all()
    counts = _counts(db, [row.id for row in rows])
    return [upload_view(row, counts.get(row.id, (0, 0))) for row in rows]


def get_upload(db: Session, upload_id: int) -> dict[str, Any] | None:
    row = db.get(MotivationUpload, upload_id)
    if row is None:
        return None
    return upload_view(row, _counts(db, [row.id]).get(row.id, (0, 0)))


def positions(db: Session, upload_id: int, card_no: int | None = None) -> list[dict[str, Any]]:
    query = select(MotivationKpi).where(MotivationKpi.upload_id == upload_id)
    if card_no is not None:
        query = query.where(MotivationKpi.card_no == card_no)
    rows = db.scalars(query.order_by(MotivationKpi.card_no, MotivationKpi.kpi_no)).all()
    cards: dict[int, dict[str, Any]] = {}
    for row in rows:
        card = cards.setdefault(
            row.card_no,
            {
                "card_no": row.card_no,
                "code": row.position_code,
                "position": row.position_name,
                "department": row.department,
                "service": row.service_name,
                "group": row.group_name,
                "unit": row.unit_name,
                "kpis": [],
            },
        )
        card["kpis"].append(
            {
                "no": row.kpi_no,
                "name": row.kpi_name,
                "weight_pct": number(row.weight_pct),
                "formula": row.formula,
                "source": row.source_name,
            }
        )
    return list(cards.values())


def create_upload(db: Session, *, company: str, file_name: str, author: str, run_id: str) -> MotivationUpload:
    row = MotivationUpload(
        company=company,
        file_name=file_name,
        author=author,
        run_id=run_id,
        status="processing",
        activity="Готовлю документ для агента",
        heartbeat_at=utc_now(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise MotivationError(
            f"Положение компании «{company}» уже разбирается — дождитесь конца или остановите разбор", 409
        ) from exc
    db.refresh(row)
    return row


def _locked(db: Session, upload_id: int) -> MotivationUpload | None:
    return db.scalars(select(MotivationUpload).where(MotivationUpload.id == upload_id).with_for_update()).first()


def _totals(db: Session, upload_id: int) -> tuple[int, int]:
    return _counts(db, [upload_id]).get(upload_id, (0, 0))


def save_positions(
    db: Session,
    upload_id: int,
    run_id: str,
    items: list[Position],
    *,
    calculation_rule: str = "",
    document_title: str = "",
    replace: bool = False,
) -> dict[str, Any]:
    """Записать должности разбора. Тот же card_no или та же должность в том же подразделении
    заменяет ранее записанную."""
    upload = _locked(db, upload_id)
    if upload is None or not run_id or upload.run_id != run_id:
        db.rollback()
        raise MotivationError("Этот запуск не разбирает положение о премировании — записывать некуда")
    if upload.status != "processing":
        db.rollback()
        raise MotivationError("Разбор этого положения уже закончен — записывать в него нельзя")
    if upload.cancel_requested:
        db.rollback()
        raise MotivationError("Разбор остановлен человеком — больше ничего не записывай и закончи работу")
    if replace:
        db.execute(delete(MotivationKpi).where(MotivationKpi.upload_id == upload_id))
    if calculation_rule:
        upload.calculation_rule = calculation_rule
    if document_title:
        upload.document_title = document_title
    known: dict[tuple[str, str], int] = {}
    for card_no, position_name, department in db.execute(
        select(MotivationKpi.card_no, MotivationKpi.position_name, MotivationKpi.department)
        .where(MotivationKpi.upload_id == upload_id)
        .distinct()
    ).all():
        known[(_fold(position_name), _fold(department))] = int(card_no)
    used = set(known.values())
    next_no = max(used, default=0) + 1
    replaced = 0
    warnings: list[str] = []
    for item in items:
        key = (_fold(item.position), _fold(item.department))
        card_no = item.card_no or known.get(key) or next_no
        if card_no in used:
            replaced += 1
            db.execute(
                delete(MotivationKpi).where(MotivationKpi.upload_id == upload_id, MotivationKpi.card_no == card_no)
            )
        service, group, unit = item.service, item.group, item.unit
        if not service:
            service, group, unit = split_org(item.department)
        db.add_all(
            MotivationKpi(
                upload_id=upload_id,
                company=upload.company,
                card_no=card_no,
                position_code=item.code,
                position_name=item.position,
                department=item.department,
                service_name=service,
                group_name=group,
                unit_name=unit,
                kpi_no=kpi.no,
                kpi_name=kpi.name,
                weight_pct=Decimal(str(kpi.weight_pct)),
                formula=kpi.formula,
                source_name=kpi.source,
            )
            for kpi in item.kpis
        )
        db.flush()
        used.add(card_no)
        known = {other: number for other, number in known.items() if number != card_no}
        known[key] = card_no
        next_no = max(next_no, card_no + 1)
        warnings.extend(item.warnings)
    positions_total, kpis_total = _totals(db, upload_id)
    db.commit()
    return {
        "saved": len(items),
        "replaced": replaced,
        "positions_total": positions_total,
        "kpis_total": kpis_total,
        "warnings": warnings,
    }


def finish_upload(db: Session, upload_id: int, outcome: str, error: str = "") -> str | None:
    """Итог разбора. None — загрузка уже не в разборе: её закрыли раньше."""
    upload = _locked(db, upload_id)
    if upload is None or upload.status != "processing":
        db.rollback()
        return None
    _, kpis = _totals(db, upload_id)
    upload.activity = ""
    if outcome == "finished" and kpis:
        db.execute(
            update(MotivationUpload)
            .where(MotivationUpload.company == upload.company, MotivationUpload.status == "current")
            .values(status="archived", archived_at=utc_now())
        )
        upload.status = "current"
        upload.published_at = utc_now()
        upload.error = ""
        db.commit()
        return "current"
    if outcome == "finished":
        error = "Агент закончил работу, но не записал ни одной должности"
    status = "cancelled" if outcome == "cancelled" else "error"
    # Недоделанный список действующим не станет, а ход агента остаётся в истории запусков.
    db.execute(delete(MotivationKpi).where(MotivationKpi.upload_id == upload_id))
    upload.status = status
    upload.error = error or ("Разбор остановлен" if status == "cancelled" else "Разбор не удался")
    db.commit()
    return status


def beat(db: Session, upload_id: int, activity: str) -> bool:
    """Агент жив. False — разбор надо остановить: человек нажал «Остановить» или загрузку уже закрыли."""
    upload = db.get(MotivationUpload, upload_id)
    if upload is None or upload.status != "processing":
        db.rollback()
        return False
    upload.heartbeat_at = utc_now()
    if activity and not upload.cancel_requested:
        upload.activity = activity[:ACTIVITY_CHARS]
    stop = upload.cancel_requested
    db.commit()
    return not stop


def _stale(upload: MotivationUpload, now: datetime) -> bool:
    seen = upload.heartbeat_at or upload.created_at
    return seen is None or now - aware(seen) > STALE_AFTER


def request_cancel(db: Session, upload_id: int) -> None:
    upload = db.get(MotivationUpload, upload_id)
    if upload is None:
        raise MotivationError("Загрузка не найдена", 404)
    if upload.status != "processing":
        raise MotivationError("Это положение уже не разбирается", 409)
    if _stale(upload, utc_now()):
        finish_upload(db, upload_id, "cancelled", "Разбор остановлен")
        return
    upload.cancel_requested = True
    upload.activity = "Останавливаю агента…"
    db.commit()


def close_stale(db: Session, company: str) -> bool:
    """Разбор, чей агент давно не отмечался, закрыть. True — что-то закрыли."""
    now = utc_now()
    closed = False
    for upload in db.scalars(
        select(MotivationUpload).where(MotivationUpload.company == company, MotivationUpload.status == "processing")
    ).all():
        if not _stale(upload, now):
            continue
        if upload.cancel_requested:
            status = finish_upload(db, upload.id, "cancelled", "Разбор остановлен")
        else:
            status = finish_upload(db, upload.id, "error", INTERRUPTED)
        closed = status is not None or closed
    return closed
