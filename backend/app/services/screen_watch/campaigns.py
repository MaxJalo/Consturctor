"""Наблюдение за работой: рабочие дни, ключ записывающего приложения, приём фрагментов.

Срок наблюдения считается в днях, когда сотрудник работал за компьютером: «2 дня» — это
два разных дня, в которые запись реально шла, даже если между ними были выходные или отпуск.
День засчитывается по часам компьютера сотрудника при первом фрагменте или старте записи.
«Прочее» — срок по календарю: запись идёт по выбранный день включительно.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.jwt import AuthContext
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchFragment, ScreenWatchPause

# 1 день, 2 дня, неделя — пять рабочих дней.
ALLOWED_DAYS = (1, 2, 5)
# «Прочее»: дата окончания не дальше этого срока.
MAX_UNTIL_DAYS = 90
MAX_FRAGMENT_BYTES = 64 * 1024 * 1024
MAX_FRAGMENT_MS = 5 * 60_000
MAX_EVENTS = 400
ACTIVE, FINISHED, STOPPED = "active", "finished", "stopped"
# Запись одного процесса для ИИ-агента: без срока, до остановки сотрудником, без регламента.
AGENT = "agent"
BUSY_FOR_AGENT = "Идёт наблюдение для регламента — остановите его на странице «Видео экрана», чтобы записать процесс для агента"
BUSY_FOR_WATCH = "Идёт запись процесса для ИИ-агента — остановите её, чтобы начать наблюдение"
ANALYSIS_EVERY = timedelta(minutes=30)
RECENT = 12
PAUSES_SHOWN = 50
# Нажатие паузы без связи доходит позже, со временем нажатия; будущему времени не верим.
CLOCK_AHEAD = timedelta(minutes=5)

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME = re.compile(r"^\d{2}:\d{2}:\d{2}$")


class WatchError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _today() -> date:
    return datetime.now().astimezone().date()


def valid_day(day: str) -> str:
    """День по часам сотрудника. Сутки в обе стороны — на разницу часовых поясов и часов компьютера."""
    value = (day or "").strip()
    if not _DAY.match(value):
        raise WatchError("Неверный день записи")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise WatchError("Неверный день записи") from None
    if abs((parsed - _today()).days) > 1:
        raise WatchError("Часы компьютера расходятся с сервером больше чем на сутки")
    return value


def active_for(db: Session, user_id: str) -> ScreenWatchCampaign | None:
    return db.scalars(
        select(ScreenWatchCampaign)
        .where(ScreenWatchCampaign.user_id == user_id, ScreenWatchCampaign.status == ACTIVE)
        .order_by(ScreenWatchCampaign.created_at.desc())
        .limit(1)
    ).first()


def latest_for(db: Session, user_id: str, purpose: str = "") -> ScreenWatchCampaign | None:
    """Последнее наблюдение для регламента (purpose пуст) или последняя запись для ИИ-агента."""
    mine = (ScreenWatchCampaign.user_id == user_id, ScreenWatchCampaign.purpose == purpose)
    return db.scalars(
        select(ScreenWatchCampaign)
        .where(*mine, ScreenWatchCampaign.status == ACTIVE)
        .order_by(ScreenWatchCampaign.created_at.desc())
        .limit(1)
    ).first() or db.scalars(
        select(ScreenWatchCampaign).where(*mine).order_by(ScreenWatchCampaign.created_at.desc()).limit(1)
    ).first()


def owned(db: Session, user_id: str, campaign_id: str) -> ScreenWatchCampaign:
    row = db.get(ScreenWatchCampaign, campaign_id)
    if row is None or row.user_id != user_id:
        raise KeyError("Наблюдение не найдено")
    return row


def _issue_key(row: ScreenWatchCampaign) -> str:
    secret = secrets.token_urlsafe(32)
    row.key_hash = _hash(secret)
    return f"{row.id}.{secret}"


def _until(raw: str) -> date:
    value = (raw or "").strip()
    try:
        parsed = date.fromisoformat(value) if _DAY.match(value) else None
    except ValueError:
        parsed = None
    if parsed is None:
        raise WatchError("Неверная дата окончания записи")
    today = _today()
    if parsed < today:
        raise WatchError("Дата окончания записи уже прошла")
    if (parsed - today).days > MAX_UNTIL_DAYS:
        raise WatchError(f"Дата окончания записи — не дальше чем через {MAX_UNTIL_DAYS} дней")
    return parsed


def create(db: Session, auth: AuthContext, days: int, until: str = "") -> tuple[ScreenWatchCampaign, str]:
    until_day = ""
    if until:
        last = _until(until)
        until_day = last.isoformat()
        days = (last - _today()).days + 1
    elif days not in ALLOWED_DAYS:
        raise WatchError("Срок наблюдения: 1 день, 2 дня, неделя или дата окончания")
    now = _now()
    running = db.scalars(
        select(ScreenWatchCampaign).where(
            ScreenWatchCampaign.user_id == auth.user_id, ScreenWatchCampaign.status == ACTIVE
        )
    ).all()
    if any(old.purpose == AGENT for old in running):
        raise WatchError(BUSY_FOR_WATCH)
    for old in running:
        old.status = STOPPED
        old.finished_at = now
        old.key_hash = ""
    row = ScreenWatchCampaign(
        id=uuid.uuid4().hex,
        user_id=auth.user_id,
        fio=auth.fio or "",
        position=auth.position or "",
        days_total=days,
        days=[],
        until_day=until_day,
        status=ACTIVE,
        processes=[],
    )
    key = _issue_key(row)
    db.add(row)
    db.commit()
    return row, key


def create_for_agent(db: Session, auth: AuthContext) -> tuple[ScreenWatchCampaign, str]:
    """Запись процесса для ИИ-агента. Пока идёт другая запись экрана этого сотрудника, новая не начинается."""
    running = active_for(db, auth.user_id)
    if running is not None:
        raise WatchError("Запись процесса для ИИ-агента уже идёт" if running.purpose == AGENT else BUSY_FOR_AGENT)
    row = ScreenWatchCampaign(
        id=uuid.uuid4().hex,
        user_id=auth.user_id,
        fio=auth.fio or "",
        position=auth.position or "",
        days_total=0,
        days=[],
        status=ACTIVE,
        processes=[],
        purpose=AGENT,
        agent={},
    )
    key = _issue_key(row)
    db.add(row)
    db.commit()
    return row, key


def reissue_key(db: Session, row: ScreenWatchCampaign) -> str:
    if row.status != ACTIVE:
        raise WatchError("Наблюдение уже закончилось")
    key = _issue_key(row)
    db.commit()
    return key


def stop(db: Session, row: ScreenWatchCampaign) -> None:
    if row.status == ACTIVE:
        row.status = STOPPED
        row.finished_at = _now()
        pause = open_pause(db, row)
        if pause is not None:
            _close_pause(pause, row.finished_at, "", "stop")
    row.key_hash = ""
    db.commit()


def finish(db: Session, row: ScreenWatchCampaign) -> None:
    """«Создать регламент сейчас»: период закончен досрочно. Ключ остаётся — дойдут фрагменты из очереди."""
    if row.status != ACTIVE:
        return
    from app.services.screen_watch import documents, screen_agent

    row.status = FINISHED
    row.finished_at = _now()
    if row.purpose == AGENT:
        # Регламента нет: после расшифровки хвоста ИИ разбирает показанный процесс для агента.
        screen_agent.recorded(row)
    else:
        # Документы, собранные по кнопке посреди записи, пересобираются по всей записи.
        documents.discard(db, row, strict=False)
        row.documents_requested = True
    pause = open_pause(db, row)
    if pause is not None:
        _close_pause(pause, row.finished_at, "", "stop")
    db.commit()


def set_rest(db: Session, row: ScreenWatchCampaign, resting: bool, day: str = "") -> dict[str, Any]:
    """Остановить запись до завтра или продолжить сегодня. Наблюдение при этом идёт дальше."""
    day = valid_day(day) if day else _today().isoformat()
    if resting:
        if row.status != ACTIVE:
            raise WatchError("Наблюдение уже закончилось")
        row.rest_day = day
        # Пауза до завтра не тянется: назавтра запись начинается сама.
        pause = open_pause(db, row)
        if pause is not None:
            _close_pause(pause, _now(), "", "rest")
    elif row.rest_day == day:
        row.rest_day = ""
    db.commit()
    return recorder_state(db, row, day)


def open_pause(db: Session, row: ScreenWatchCampaign) -> ScreenWatchPause | None:
    return db.scalars(
        select(ScreenWatchPause)
        .where(ScreenWatchPause.campaign_id == row.id, ScreenWatchPause.ended_at.is_(None))
        .order_by(ScreenWatchPause.started_at.desc())
        .limit(1)
    ).first()


def _close_pause(pause: ScreenWatchPause, at: datetime, local_time: str, ended_by: str) -> None:
    pause.ended_at = max(at, _utc(pause.started_at))
    pause.time_to = local_time
    pause.ended_by = ended_by


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _pressed_at(row: ScreenWatchCampaign, at_ms: int | None) -> datetime:
    now = _now()
    if not at_ms:
        return now
    try:
        at = datetime.fromtimestamp(int(at_ms) / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return now
    created = _utc(row.created_at) if row.created_at else now
    return now if at > now + CLOCK_AHEAD or at < created else at


COMMENT_LIMIT = 300


def _away_comment(raw: str) -> str:
    return " ".join((raw or "").split())[:COMMENT_LIMIT].strip()


def set_paused(
    db: Session,
    row: ScreenWatchCampaign,
    paused: bool,
    *,
    source: str,
    at_ms: int | None = None,
    day: str = "",
    local_time: str = "",
    comment: str = "",
) -> dict[str, Any]:
    """Пауза или продолжение по нажатию сотрудника. Повторное нажатие ничего не меняет."""
    day = valid_day(day) if day else _today().isoformat()
    local_time = local_time if _TIME.match(local_time or "") else ""
    at = _pressed_at(row, at_ms)
    current = open_pause(db, row)
    if paused:
        if row.status != ACTIVE:
            raise WatchError("Наблюдение уже закончилось")
        if current is None:
            note = _away_comment(comment)
            db.add(
                ScreenWatchPause(
                    id=uuid.uuid4().hex,
                    campaign_id=row.id,
                    user_id=row.user_id,
                    started_at=at,
                    day=day,
                    time_from=local_time,
                    source=source[:16],
                    comment=note,
                )
            )
    elif current is not None:
        _close_pause(current, at, local_time, "resume")
    db.commit()
    return recorder_state(db, row, day)


def by_key(db: Session, raw: str) -> ScreenWatchCampaign:
    campaign_id, _, secret = (raw or "").strip().partition(".")
    row = db.get(ScreenWatchCampaign, campaign_id) if campaign_id and secret else None
    if row is None or not row.key_hash or not hmac.compare_digest(row.key_hash, _hash(secret)):
        raise PermissionError("Ключ записи недействителен")
    return row


def period_ended(row: ScreenWatchCampaign, today: str) -> bool:
    """Выбранный срок прошёл: календарный день окончания позади или все рабочие дни записаны и последний закончился."""
    if row.purpose == AGENT:
        return False
    if row.until_day:
        return today > row.until_day
    days = list(row.days or [])
    return bool(days) and len(days) >= row.days_total and today > max(days)


def _finish_if_over(row: ScreenWatchCampaign, today: str) -> None:
    if row.status == ACTIVE and period_ended(row, today):
        row.status = FINISHED
        row.finished_at = _now()


def _take_day(row: ScreenWatchCampaign, day: str) -> bool:
    """Засчитать день записи. False — день не входит в наблюдение."""
    days = list(row.days or [])
    if day in days:
        return True
    _finish_if_over(row, day)
    if row.status != ACTIVE:
        return False
    if row.until_day:
        if day > row.until_day:
            return False
    elif row.purpose != AGENT and len(days) >= row.days_total:
        return False
    row.days = sorted([*days, day])
    return True


def recorder_state(db: Session, row: ScreenWatchCampaign, day: str) -> dict[str, Any]:
    days = list(row.days or [])
    active = row.status == ACTIVE
    pause = open_pause(db, row) if active else None
    rest_day = row.rest_day if active else ""
    return {
        "campaignId": row.id,
        "status": row.status,
        "recording": active and day in days and pause is None and rest_day != day,
        "paused": pause is not None,
        "pausedAt": int(_utc(pause.started_at).timestamp() * 1000) if pause else 0,
        "pausedComment": (pause.comment or "") if pause else "",
        "restDay": rest_day,
        "finished": not active,
        "daysTotal": row.days_total,
        "untilDay": row.until_day or "",
        "days": days,
    }


def start_day(db: Session, row: ScreenWatchCampaign, day: str) -> dict[str, Any]:
    day = valid_day(day)
    # День на паузе или остановленный до завтра не засчитывается: сотрудник сам попросил не снимать.
    if row.status != ACTIVE or (open_pause(db, row) is None and row.rest_day != day):
        _take_day(row, day)
    db.commit()
    return recorder_state(db, row, day)


def _clean_events(raw: Any, started_ms: int, duration_ms: int) -> list[dict[str, Any]]:
    from app.services.bp_discovery.observer import _clean_event

    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:MAX_EVENTS]:
        event = _clean_event(item)
        if event and started_ms - 1000 <= event["ts"] <= started_ms + duration_ms + 1000:
            out.append(event)
    return out


def fragment_dir(row: ScreenWatchCampaign, day: str) -> Path:
    return settings.screen_watch_storage_dir / row.user_id / row.id / day


def accept_fragment(
    db: Session,
    row: ScreenWatchCampaign,
    *,
    day: str,
    local_time: str,
    started_ms: int,
    duration_ms: int,
    mime: str,
    data: bytes,
    events: Any,
) -> dict[str, Any]:
    day = valid_day(day)
    if not data:
        raise WatchError("Пустой фрагмент")
    if len(data) > MAX_FRAGMENT_BYTES:
        raise WatchError("Фрагмент больше 64 МБ")
    if not _TIME.match(local_time or ""):
        raise WatchError("Неверное время фрагмента")
    duration_ms = max(0, min(int(duration_ms or 0), MAX_FRAGMENT_MS))
    # Фрагмент дня, который уже засчитан, принимаем и после конца наблюдения: он мог ждать связи.
    if not _take_day(row, day):
        db.commit()
        return {"accepted": False, **recorder_state(db, row, day)}
    fragment_id = uuid.uuid4().hex
    folder = fragment_dir(row, day)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{local_time.replace(':', '')}-{fragment_id[:8]}.webm"
    path.write_bytes(data)
    db.add(
        ScreenWatchFragment(
            id=fragment_id,
            campaign_id=row.id,
            user_id=row.user_id,
            day=day,
            local_time=local_time,
            started_at=datetime.fromtimestamp(started_ms / 1000, tz=timezone.utc),
            duration_ms=duration_ms,
            path=str(path),
            bytes=len(data),
            mime=(mime or "video/webm").split(";")[0][:64],
            events=_clean_events(events, started_ms, duration_ms),
            status="pending",
            next_attempt_at=_now(),
        )
    )
    db.commit()
    return {"accepted": True, "fragmentId": fragment_id, **recorder_state(db, row, day)}


def _minutes(interval: dict[str, Any]) -> int:
    try:
        start = datetime.strptime(str(interval.get("from")), "%H:%M")
        end = datetime.strptime(str(interval.get("to")), "%H:%M")
    except ValueError:
        return 0
    return max(0, int((end - start).total_seconds() // 60))


def state_out(db: Session, row: ScreenWatchCampaign) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(ScreenWatchFragment.status, func.count())
            .where(ScreenWatchFragment.campaign_id == row.id)
            .group_by(ScreenWatchFragment.status)
        ).all()
    )
    recorded_ms = db.scalar(
        select(func.coalesce(func.sum(ScreenWatchFragment.duration_ms), 0)).where(
            ScreenWatchFragment.campaign_id == row.id
        )
    )
    waiting_analysis = db.scalar(
        select(func.count()).where(
            ScreenWatchFragment.campaign_id == row.id,
            ScreenWatchFragment.status == "done",
            ScreenWatchFragment.analyzed.is_(False),
        )
    )
    recent = db.scalars(
        select(ScreenWatchFragment)
        .where(ScreenWatchFragment.campaign_id == row.id)
        .order_by(ScreenWatchFragment.started_at.desc())
        .limit(RECENT)
    ).all()
    today = _today().isoformat()
    processes = []
    for item in row.processes or []:
        if not isinstance(item, dict):
            continue
        intervals = [part for part in item.get("intervals") or [] if isinstance(part, dict)]
        processes.append({**item, "intervals": intervals, "minutes": sum(_minutes(part) for part in intervals)})
    last = row.analyzed_at or row.analysis_started_at
    pauses = db.scalars(
        select(ScreenWatchPause)
        .where(ScreenWatchPause.campaign_id == row.id)
        .order_by(ScreenWatchPause.started_at.desc())
        .limit(PAUSES_SHOWN)
    ).all()
    now = _now()
    finished = _utc(row.finished_at) if row.finished_at else None
    paused_ms = 0
    pauses_out = []
    current = None
    for pause in pauses:
        start = _utc(pause.started_at)
        end = _utc(pause.ended_at) if pause.ended_at else (finished or now)
        paused_ms += max(0, int((end - start).total_seconds() * 1000))
        if pause.ended_at is None and row.status == ACTIVE:
            current = pause
        pauses_out.append(
            {
                "id": pause.id,
                "day": pause.day,
                "from": start.isoformat(),
                "to": _utc(pause.ended_at).isoformat() if pause.ended_at else "",
                "timeFrom": pause.time_from or "",
                "timeTo": pause.time_to or "",
                "minutes": round(max(0, (end - start).total_seconds()) / 60),
                "endedBy": pause.ended_by or "",
                "comment": pause.comment or "",
            }
        )
    return {
        "id": row.id,
        "purpose": row.purpose or "",
        "status": row.status,
        "paused": current is not None,
        "pausedAt": _utc(current.started_at).isoformat() if current else "",
        "pausedMinutes": round(paused_ms / 60_000),
        "pauses": pauses_out,
        "daysTotal": row.days_total,
        "untilDay": row.until_day or "",
        "restDay": row.rest_day if row.status == ACTIVE else "",
        "days": list(row.days or []),
        "today": today,
        "createdAt": row.created_at.isoformat() if row.created_at else "",
        "finishedAt": row.finished_at.isoformat() if row.finished_at else "",
        "fragments": {
            "total": sum(counts.values()),
            "done": counts.get("done", 0),
            "pending": counts.get("pending", 0) + counts.get("processing", 0),
            "failed": counts.get("error", 0),
            "lost": counts.get("lost", 0),
            "waitingAnalysis": int(waiting_analysis or 0),
        },
        "recordedMinutes": round(int(recorded_ms or 0) / 60_000),
        "processes": processes,
        "summary": row.summary or "",
        "analysis": {
            "status": row.analysis_status or "",
            "error": row.analysis_error or "",
            "analyzedAt": row.analyzed_at.isoformat() if row.analyzed_at else "",
            "nextAt": (last + ANALYSIS_EVERY).isoformat() if last else "",
        },
        "recent": [
            {
                "id": item.id,
                "day": item.day,
                "time": item.local_time,
                "status": item.status,
                "summary": item.summary or "",
                "error": item.error if item.status in {"error", "lost"} else "",
            }
            for item in recent
        ],
    }
