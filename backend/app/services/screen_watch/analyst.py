"""Агент процессов по записи экрана: раз в 30 минут раскладывает расшифровки на бизнес-процессы.

Берёт новые расшифрованные фрагменты наблюдения и запускает конфигурацию 2 (Cursor SDK,
тот же runner, что у серверных агентов). Агент дописывает processes.json: относит каждый
промежуток времени к уже найденному процессу или заводит новый. Нерасшифрованные фрагменты
ждут в очереди и попадут в следующий запуск.
"""

from __future__ import annotations

import json
import logging
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchFragment, ScreenWatchPause
from app.services.screen_watch import campaigns
from app.services.server_agents import access_advisor

logger = logging.getLogger(__name__)

AGENT_TITLE = "Видео экрана: бизнес-процессы"
HISTORY_AGENT_ID = "server-screen-watch"
FALLBACK_MODEL = "auto"
INTERVAL_S = 30 * 60
FIRST_DELAY_S = 120
MAX_FRAGMENTS = 360
RUN_LEASE = timedelta(minutes=40)
WORK_ROOT = access_advisor.BACKEND_DIR / "var" / "server-agents" / "screen-watch"
_LOCK = threading.Lock()
_busy: set[str] = set()
_busy_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def tick_screen_watch_analyst() -> None:
    if not _LOCK.acquire(blocking=False):
        return
    try:
        from app.services.screen_watch import documents, screen_agent

        _sweep()
        _finish_expired()
        documents.resume()
        screen_agent.resume()
        problem = access_advisor.runner_problem()
        if problem:
            logger.warning("screen watch analyst skipped: %s", problem)
            return
        for campaign_id in _campaigns_with_news():
            if not analyze(campaign_id):
                logger.warning("screen watch analyst: разбор остановился, остальные наблюдения ждут следующего запуска")
                break
        documents.start_all_requested()
    except Exception:
        logger.exception("screen watch analyst tick failed")
    finally:
        _LOCK.release()


def analyze_soon(campaign_id: str, *, fresh: bool = False) -> bool:
    """Разобрать наблюдение вне расписания — по кнопке на странице."""
    if access_advisor.runner_problem():
        return False
    with _busy_lock:
        if campaign_id in _busy:
            return True
    threading.Thread(
        target=analyze, args=(campaign_id,), kwargs={"fresh": fresh}, name="screen-watch-analyze", daemon=True
    ).start()
    return True


def has_news(db: Session, campaign_id: str) -> bool:
    return (
        db.scalar(
            select(ScreenWatchFragment.id)
            .where(
                ScreenWatchFragment.campaign_id == campaign_id,
                ScreenWatchFragment.status == "done",
                ScreenWatchFragment.analyzed.is_(False),
            )
            .limit(1)
        )
        is not None
    )


def rebuild(db: Session, row: ScreenWatchCampaign) -> None:
    """«Разобрать заново»: все расшифровки ещё раз. Процессы заменяются, только когда новый разбор удался."""
    from app.services.screen_watch import documents

    started = _utc(row.analysis_started_at)
    if row.analysis_status == "running" and started and started > _now() - RUN_LEASE:
        raise campaigns.WatchError("Разбор уже идёт")
    done = db.scalars(
        select(ScreenWatchFragment).where(
            ScreenWatchFragment.campaign_id == row.id, ScreenWatchFragment.status == "done"
        )
    ).all()
    if not done:
        raise campaigns.WatchError("Расшифрованных фрагментов ещё нет")
    documents.discard(db, row)
    for item in done:
        item.analyzed = False
    # Страница, открытая в это время, не должна начать обычный разбор поверх старых процессов.
    row.analysis_started_at = _now()
    db.commit()


def _finish_expired() -> None:
    today = campaigns._today().isoformat()
    db = SessionLocal()
    try:
        for row in db.scalars(select(ScreenWatchCampaign).where(ScreenWatchCampaign.status == campaigns.ACTIVE)).all():
            campaigns._finish_if_over(row, today)
        db.commit()
    finally:
        db.close()


def _campaigns_with_news() -> list[str]:
    db = SessionLocal()
    try:
        return list(
            db.scalars(
                select(ScreenWatchFragment.campaign_id)
                .join(ScreenWatchCampaign, ScreenWatchCampaign.id == ScreenWatchFragment.campaign_id)
                .where(
                    ScreenWatchFragment.status == "done",
                    ScreenWatchFragment.analyzed.is_(False),
                    # Запись для ИИ-агента разбирает свой агент после остановки, по процессам её не раскладываем.
                    ScreenWatchCampaign.purpose != campaigns.AGENT,
                )
                .distinct()
            ).all()
        )
    finally:
        db.close()


def _timeline_item(row: ScreenWatchFragment) -> dict[str, Any]:
    transcript = row.transcript or {}
    try:
        until = (datetime.strptime(row.local_time, "%H:%M:%S") + timedelta(milliseconds=row.duration_ms or 0)).strftime(
            "%H:%M:%S"
        )
    except ValueError:
        until = ""
    return {
        "id": row.id,
        "day": row.day,
        "from": row.local_time,
        "to": until,
        "active": bool(transcript.get("active", True)),
        "apps": transcript.get("apps") or [],
        "summary": transcript.get("summary") or row.summary or "",
        "steps": transcript.get("steps") or [],
        "objects": transcript.get("objects") or [],
        "process_hint": transcript.get("process_hint") or "",
    }


def _claim(campaign_id: str) -> tuple[ScreenWatchCampaign | None, list[ScreenWatchFragment]]:
    db = SessionLocal()
    try:
        row = db.get(ScreenWatchCampaign, campaign_id, with_for_update=True)
        if row is None:
            return None, []
        started = _utc(row.analysis_started_at)
        if row.analysis_status == "running" and started and started > _now() - RUN_LEASE:
            db.rollback()
            return None, []
        fragments = db.scalars(
            select(ScreenWatchFragment)
            .where(
                ScreenWatchFragment.campaign_id == campaign_id,
                ScreenWatchFragment.status == "done",
                ScreenWatchFragment.analyzed.is_(False),
            )
            .order_by(ScreenWatchFragment.started_at.asc())
            .limit(MAX_FRAGMENTS)
        ).all()
        if not fragments:
            db.rollback()
            return None, []
        row.analysis_status = "running"
        row.analysis_error = ""
        row.analysis_started_at = _now()
        db.commit()
        db.refresh(row)
        for item in fragments:
            db.refresh(item)
        db.expunge_all()
        return row, list(fragments)
    finally:
        db.close()


def analyze(campaign_id: str, *, fresh: bool = False) -> bool:
    with _busy_lock:
        if campaign_id in _busy:
            return True
        _busy.add(campaign_id)
    try:
        # Регламент собирается по всем расшифровкам: полная порция — значит, за ней есть ещё.
        while True:
            campaign, fragments = _claim(campaign_id)
            if campaign is None:
                break
            if not _analyze_once(campaign, fragments, fresh=fresh):
                return False
            fresh = False
            if len(fragments) < MAX_FRAGMENTS:
                break
        from app.services.screen_watch import documents

        try:
            documents.start_requested(campaign_id)
        except Exception:
            logger.exception("screen watch documents did not start for %s", campaign_id)
        return True
    finally:
        with _busy_lock:
            _busy.discard(campaign_id)


def _analyze_once(campaign: ScreenWatchCampaign, fragments: list[ScreenWatchFragment], *, fresh: bool) -> bool:
    run_id = str(uuid.uuid4())
    workspace = WORK_ROOT / run_id
    try:
        result = _execute(run_id, workspace, campaign, fragments, fresh=fresh)
    except Exception as exc:
        logger.exception("screen watch analysis failed for %s", campaign.id)
        _remember(campaign.id, error=str(exc))
        access_advisor._remember_history(
            run_id=run_id,
            prompt="",
            plan="",
            status="error",
            error=str(exc)[:2000],
            sdk_agent_id="",
            events=[],
            agent_id=HISTORY_AGENT_ID,
            agent_title=AGENT_TITLE,
        )
        return False
    _remember(campaign.id, data=result["data"], fragment_ids=[item.id for item in fragments], run_id=run_id)
    access_advisor._remember_history(
        run_id=run_id,
        prompt=result["prompt"],
        plan="",
        status="finished",
        error="",
        sdk_agent_id=result["agent_id"],
        events=result["events"],
        agent_id=HISTORY_AGENT_ID,
        agent_title=AGENT_TITLE,
    )
    logger.info(
        "screen watch analysis %s: campaign=%s fragments=%s processes=%s",
        run_id,
        campaign.id,
        len(fragments),
        len(result["data"].get("processes") or []),
    )
    return True


def _execute(
    run_id: str,
    workspace: Path,
    campaign: ScreenWatchCampaign,
    fragments: list[ScreenWatchFragment],
    *,
    fresh: bool = False,
) -> dict[str, Any]:
    workspace.mkdir(parents=True, exist_ok=True)
    known = (
        {"summary": "", "processes": []}
        if fresh
        else {"summary": campaign.summary or "", "processes": list(campaign.processes or [])}
    )
    (workspace / "processes.json").write_text(json.dumps(known, ensure_ascii=False, indent=2), encoding="utf-8")
    timeline = [_timeline_item(item) for item in fragments]
    (workspace / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    (workspace / "pauses.json").write_text(
        json.dumps(_pauses(campaign.id), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    prompt = _prompt(workspace, campaign, timeline)
    events = run_agent(run_id, workspace, prompt, AGENT_TITLE)
    written = access_advisor._load_json(workspace / "processes.json", "{}")
    if not isinstance(written.get("processes"), list):
        raise RuntimeError("агент не оставил processes.json со списком processes")
    return {
        "prompt": prompt,
        "agent_id": access_advisor._agent_id(events),
        "events": access_advisor._history_events(prompt, [], events),
        "data": merge(known, written),
    }


def run_agent(
    run_id: str,
    workspace: Path,
    prompt: str,
    title: str,
    *,
    model_params: list[dict[str, str]] | None = None,
    timeout_s: int = access_advisor.TURN_TIMEOUT_S,
) -> list[dict[str, Any]]:
    """Один ход конфигурации 2 в каталоге workspace (Cursor SDK), сразу в режиме agent — без хода планирования.

    model_params заменяют параметры модели из config.json.
    """
    model, params = access_advisor._model()
    if model_params is not None:
        params = model_params
    access_advisor.SDK_STORE.mkdir(parents=True, exist_ok=True)
    request = {
        "type": "run",
        "sessionId": run_id,
        "attachments": [],
        "title": title,
        "model": model,
        "modelParams": params,
        "cwd": str(workspace),
        "python": sys.executable,
        "storeDir": str(access_advisor.SDK_STORE),
        "mode": "agent",
        "prompt": prompt,
        "resumeAgentId": "",
    }
    try:
        return access_advisor._turn(request, timeout_s=timeout_s)
    except RuntimeError as exc:
        # Лимит Cursor на выбранную модель не должен останавливать работу: SDK сам предлагает Auto.
        if model == FALLBACK_MODEL or "out of usage" not in str(exc).lower():
            raise
        logger.warning("screen watch agent %s: %s — retrying on %s", run_id, exc, FALLBACK_MODEL)
        return access_advisor._turn({**request, "model": FALLBACK_MODEL, "modelParams": []}, timeout_s=timeout_s)


def _pauses(campaign_id: str) -> list[dict[str, str]]:
    db = SessionLocal()
    try:
        rows = db.scalars(
            select(ScreenWatchPause)
            .where(ScreenWatchPause.campaign_id == campaign_id)
            .order_by(ScreenWatchPause.started_at.asc())
        ).all()
        return [
            {
                "day": row.day,
                "from": (row.time_from or "")[:5],
                "to": (row.time_to or "")[:5] or "ещё на паузе",
                "comment": row.comment or "",
            }
            for row in rows
        ]
    finally:
        db.close()


def _prompt(workspace: Path, campaign: ScreenWatchCampaign, timeline: list[dict[str, Any]]) -> str:
    first, last = timeline[0], timeline[-1]
    who = campaign.fio or "сотрудник"
    if campaign.position:
        who += f", {campaign.position}"
    return f"""Ты серверный аналитик бизнес-процессов. Человека нет, ничего не спрашивай.
Сотрудник: {who}. Его экран записывался фрагментами по 30 секунд, каждый фрагмент уже расшифрован Gemini.
Новые фрагменты: {len(timeline)}, с {first['day']} {first['from']} по {last['day']} {last['to']}.

В рабочем каталоге `{workspace}`:
- processes.json — бизнес-процессы этого сотрудника, найденные в прошлые запуски (может быть пустым);
- timeline.json — новые расшифровки по порядку: id, day, from, to (часы сотрудника), active (был ли за работой),
  apps, summary, steps, objects, process_hint;
- pauses.json — паузы, которые сотрудник ставил сам (day, from, to, comment — куда отлучился).
  В паузу записи нет: не продлевай интервал через паузу и не придумывай, что он делал в это время.

Задача: отнести каждый новый фрагмент к бизнес-процессу и обновить processes.json.

Как делить:
- Бизнес-процесс — повторяемая рабочая деятельность с понятным результатом: «Регистрация входящих писем
  от клиентов в 1С», «Проверка исполнения задач по протоколу совещания», «Подготовка коммерческого предложения».
  Не отдельное действие («нажал кнопку») и не вся работа сразу.
- Продолжение уже известного процесса — новый интервал в нём, не дубль. Тот же процесс другими словами — тоже он.
  Если деятельность не подходит ни к одному процессу — заведи новый, id — следующий свободный bp-N.
- Соседние фрагменты одного процесса с разрывом не больше 5 минут объединяй в один интервал from–to.
  Если последний интервал процесса в processes.json продолжается новыми фрагментами — продли его to.
- Простой (active=false), обед, личные дела, сама программа «Конструктор» — не процессы, их не включай.
- Ничего не выдумывай сверх расшифровок. Названия программ, документов и разделов бери из расшифровок.

Формат processes.json (сохрани файл целиком, валидный JSON в UTF-8):
{{
  "summary": "2–4 предложения: чем сотрудник занимается за всё время наблюдения",
  "processes": [
    {{
      "id": "bp-1",
      "name": "Короткое название процесса",
      "description": "Цель процесса, с чего начинается, основные шаги, результат, в каких программах",
      "apps": ["программы"],
      "steps": ["типовые шаги по порядку"],
      "intervals": [
        {{"day": "YYYY-MM-DD", "from": "ЧЧ:ММ", "to": "ЧЧ:ММ", "what": "что именно он делал в этот промежуток: документы, действия, результат"}}
      ]
    }}
  ]
}}
Старые интервалы и процессы сохраняй, description и steps уточняй, когда появились новые детали.
Работай только с файлами этого каталога: исходный код системы, другие каталоги и .env не читай.
В конце одной фразой: сколько процессов, какие новые, сколько интервалов добавлено."""


def _key(interval: dict[str, Any]) -> tuple[str, str]:
    return str(interval.get("day") or ""), str(interval.get("from") or "")


def _overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a.get("day") != b.get("day"):
        return False
    return str(a.get("from") or "") <= str(b.get("to") or "") and str(b.get("from") or "") <= str(a.get("to") or "")


def _clean_interval(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    day, start, end = (str(raw.get(name) or "").strip()[:10] for name in ("day", "from", "to"))
    if not day or not start:
        return None
    return {"day": day, "from": start[:5], "to": (end or start)[:5], "what": str(raw.get("what") or "").strip()[:2000]}


def _strings(value: Any, limit: int) -> list[str]:
    return [str(item).strip()[:300] for item in value if str(item).strip()][:limit] if isinstance(value, list) else []


def merge(known: dict[str, Any], written: dict[str, Any]) -> dict[str, Any]:
    """Ответ агента поверх прошлого: процесс или интервал, который агент случайно потерял, не пропадает."""
    old = {str(item.get("id")): item for item in known.get("processes") or [] if isinstance(item, dict)}
    fresh: list[tuple[str, dict[str, Any], list[dict[str, str]]]] = []
    seen: set[str] = set()
    for index, raw in enumerate(written.get("processes") or [], start=1):
        if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
            continue
        pid = str(raw.get("id") or "").strip() or f"bp-{index}"
        while pid in seen:
            pid = f"{pid}-{index}"
        seen.add(pid)
        fresh.append((pid, raw, [item for item in (_clean_interval(part) for part in raw.get("intervals") or []) if item]))
    # Интервал, который агент перенёс в другой процесс или слил с соседним, перекрывается новым — его не возвращаем.
    placed = [item for _, _, intervals in fresh for item in intervals]
    out: list[dict[str, Any]] = []
    for pid, raw, intervals in fresh:
        for previous in (old.get(pid) or {}).get("intervals") or []:
            if isinstance(previous, dict) and not any(_overlaps(previous, item) for item in placed):
                intervals.append(previous)
        intervals.sort(key=_key)
        out.append(
            {
                "id": pid,
                "name": str(raw["name"]).strip()[:200],
                "description": str(raw.get("description") or "").strip()[:4000],
                "apps": _strings(raw.get("apps"), 12),
                "steps": _strings(raw.get("steps"), 30),
                "intervals": intervals,
            }
        )
    out.extend(item for pid, item in old.items() if pid not in seen)
    return {"summary": str(written.get("summary") or known.get("summary") or "").strip()[:4000], "processes": out}


def _remember(
    campaign_id: str,
    *,
    data: dict[str, Any] | None = None,
    fragment_ids: list[str] | None = None,
    run_id: str = "",
    error: str = "",
) -> None:
    db = SessionLocal()
    try:
        row = db.get(ScreenWatchCampaign, campaign_id)
        if row is None:
            return
        if data is None:
            row.analysis_status = "error"
            row.analysis_error = error[:2000]
        else:
            row.processes = data["processes"]
            row.summary = data["summary"]
            row.analysis_status = "ok"
            row.analysis_error = ""
            row.analysis_run = run_id
            row.analyzed_at = _now()
            for fragment in db.scalars(
                select(ScreenWatchFragment).where(ScreenWatchFragment.id.in_(fragment_ids or []))
            ).all():
                fragment.analyzed = True
        db.commit()
    finally:
        db.close()


def _sweep() -> None:
    if not WORK_ROOT.is_dir():
        return
    cutoff = time.time() - 7 * 86400
    for child in WORK_ROOT.iterdir():
        try:
            if child.is_dir() and child.stat().st_mtime < cutoff:
                shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue
