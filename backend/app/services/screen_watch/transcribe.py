"""Очередь расшифровки: Gemini смотрит 30 секунд записи экрана и пишет, что делал сотрудник.

Фрагмент сначала сохраняется на диск и в очередь, а уже потом идёт в Gemini. Если Gemini
недоступен или ответил ошибкой, фрагмент остаётся в очереди и повторяется с нарастающей паузой —
запись при этом не теряется и не тормозит.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select

from app.config import settings
from app.db.session import SessionLocal
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchFragment
from app.services.bp_discovery import config as bp_config
from app.services.bp_discovery.gemini_text import GeminiError, _parse
from app.services.bp_discovery.observer import describe_event

logger = logging.getLogger(__name__)

TICK_S = 5
FIRST_DELAY_S = 20
PARALLEL = 3
LEASE = timedelta(minutes=10)
REVIVE_WINDOW = timedelta(days=2)
MAX_BACKOFF_S = 3600
INLINE_LIMIT = 14 * 1024 * 1024
REQUEST_TIMEOUT_S = 240
FILE_READY_S = 180
EVENT_LINES = 80
_LOCK = threading.Lock()

BASE = "https://generativelanguage.googleapis.com"

SYSTEM = """Ты наблюдатель-аналитик бизнес-процессов. Тебе показывают фрагмент записи экрана рабочего \
компьютера сотрудника (около 30 секунд) и журнал его действий мышью и клавиатурой за это время. \
С сотрудником ты не разговариваешь. Твоя задача — точно и коротко записать, что он делал.

Правила:
- Пиши только то, что видно на экране или есть в журнале действий. Не додумывай цели и причины.
- Журнал снят прямо с компьютера: программа (имя процесса, например ms-teams.exe, Telegram.exe, OUTLOOK.EXE, \
1cv8c.exe) и заголовок окна в нём точные. Программу, окно, собеседника, тему письма, документ из заголовка бери \
из журнала, даже если на видео окно похоже на другую программу. Называй программу обычным именем \
(ms-teams.exe — Microsoft Teams). По видео описывай, что он делал внутри окна.
- Называй программы, окна, разделы, документы, справочники, отчёты, письма, номера и названия так, \
как они видны на экране («1С:Документооборот, карточка входящего документа №123»).
- Действия описывай глаголами: открыл, нашёл, заполнил поле, приложил файл, отправил, провёл, распечатал.
- Пароли, банковские реквизиты карт и содержание личной переписки не переписывай. Для рабочих писем \
достаточно темы и сути.
- Если на экране ничего не происходит (заставка, блокировка, простой без движения) — active=false.
- Сама программа «Конструктор» (окно записи) — не рабочая деятельность.
Отвечай только JSON."""

PROMPT = """Начало фрагмента по часам сотрудника: {day} {time}, длина {seconds} с.
Сотрудник: {fio}{position}.

Журнал действий за фрагмент (время — по часам сотрудника):
{events}

Верни JSON:
{{
  "active": true,
  "apps": ["программы, в которых он работал"],
  "summary": "одно-два предложения: что сотрудник делал за эти секунды",
  "steps": [{{"at": "ЧЧ:ММ:СС", "action": "что сделал и с каким объектом"}}],
  "objects": ["документы, письма, контрагенты, номера, отчёты, с которыми он работал"],
  "process_hint": "рабочая задача, частью которой это выглядит («Регистрация входящих писем»), или пусто"
}}"""


class TranscribeError(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def model() -> str:
    return (settings.screen_watch_gemini_model or "").strip() or bp_config.reasoning_model()


def available() -> bool:
    return bool(bp_config.gemini_key())


def _request(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None, method: str = "POST", timeout: float = 60):
    request = urllib.request.Request(
        url, data=data, method=method, headers={"x-goog-api-key": bp_config.gemini_key(), **(headers or {})}
    )
    return urllib.request.urlopen(request, timeout=timeout)


def _http_error(exc: urllib.error.HTTPError) -> TranscribeError:
    detail = exc.read().decode("utf-8", "replace")[:400]
    return TranscribeError(f"Gemini HTTP {exc.code}: {detail}")


def _upload(path: Path, mime: str) -> str:
    """Файлы больше лимита встроенных данных идут через Files API (хранится у Google 48 часов)."""
    size = path.stat().st_size
    start = _request(
        f"{BASE}/upload/v1beta/files",
        data=json.dumps({"file": {"display_name": path.name}}).encode("utf-8"),
        headers={
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(size),
            "X-Goog-Upload-Header-Content-Type": mime,
            "Content-Type": "application/json",
        },
    )
    with start as response:
        upload_url = response.headers.get("X-Goog-Upload-URL") or response.headers.get("x-goog-upload-url")
    if not upload_url:
        raise TranscribeError("Gemini не выдал адрес загрузки файла")
    with _request(
        upload_url,
        data=path.read_bytes(),
        headers={"Content-Length": str(size), "X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize"},
        timeout=REQUEST_TIMEOUT_S,
    ) as response:
        info = json.loads(response.read().decode("utf-8")).get("file") or {}
    name, uri = str(info.get("name") or ""), str(info.get("uri") or "")
    deadline = time.monotonic() + FILE_READY_S
    state = str(info.get("state") or "")
    while state == "PROCESSING" and time.monotonic() < deadline:
        time.sleep(3)
        with _request(f"{BASE}/v1beta/{name}", method="GET", timeout=30) as response:
            state = str(json.loads(response.read().decode("utf-8")).get("state") or "")
    if state not in {"ACTIVE", ""} or not uri:
        raise TranscribeError(f"Gemini не принял видео: {state or 'нет адреса'}")
    return uri


def _video_part(path: Path, mime: str) -> dict[str, Any]:
    if path.stat().st_size <= INLINE_LIMIT:
        return {"inlineData": {"mimeType": mime, "data": base64.b64encode(path.read_bytes()).decode()}}
    return {"fileData": {"mimeType": mime, "fileUri": _upload(path, mime)}}


def _generate(body: dict[str, Any]) -> dict[str, Any]:
    url = f"{BASE}/v1beta/models/{model().removeprefix('models/')}:generateContent"
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        with _request(url, data=payload, headers={"Content-Type": "application/json"}, timeout=REQUEST_TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        if exc.code != 400 or "hinking" not in detail:
            raise TranscribeError(f"Gemini HTTP {exc.code}: {detail[:400]}") from None
    # Модели без уровней рассуждения не принимают thinkingConfig.
    body["generationConfig"].pop("thinkingConfig", None)
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    try:
        with _request(url, data=payload, headers={"Content-Type": "application/json"}, timeout=REQUEST_TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise _http_error(exc) from None


def _clock(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000).astimezone().strftime("%H:%M:%S")


def events_text(events: list[dict[str, Any]], started_ms: int, local_time: str) -> str:
    """Время событий пересчитывается в часы сотрудника от начала фрагмента."""
    lines = []
    try:
        base = datetime.strptime(local_time, "%H:%M:%S")
    except ValueError:
        base = None
    for event in events[-EVENT_LINES:]:
        item = dict(event)
        if base is not None:
            item["time"] = (base + timedelta(milliseconds=int(event.get("ts", 0)) - started_ms)).strftime("%H:%M:%S")
        else:
            item["time"] = _clock(int(event.get("ts", 0)))
        lines.append(describe_event(item))
    return "\n".join(lines) or "(действий мышью и клавиатурой не было или журнал недоступен)"


def transcribe(fragment: ScreenWatchFragment, campaign: ScreenWatchCampaign | None) -> dict[str, Any]:
    path = Path(fragment.path)
    if not path.is_file():
        raise FileNotFoundError(f"нет файла фрагмента {path.name}")
    started_ms = int(fragment.started_at.timestamp() * 1000)
    prompt = PROMPT.format(
        day=fragment.day,
        time=fragment.local_time,
        seconds=round((fragment.duration_ms or 30_000) / 1000),
        fio=(campaign.fio if campaign else "") or "сотрудник",
        position=f", {campaign.position}" if campaign and campaign.position else "",
        events=events_text(list(fragment.events or []), started_ms, fragment.local_time),
    )
    body: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [_video_part(path, fragment.mime or "video/webm"), {"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.2,
            "thinkingConfig": {"thinkingLevel": "low"},
        },
    }
    data = _generate(body)
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        reason = (data.get("promptFeedback") or {}).get("blockReason") or "пустой ответ"
        raise TranscribeError(f"Gemini: {reason}") from None
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    try:
        result = _parse(text)
    except GeminiError as exc:
        raise TranscribeError(str(exc)) from None
    return _normalize(result)


def _strings(value: Any, limit: int, size: int = 200) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip()[:size] for item in value if str(item).strip()][:limit]


def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
    steps = []
    for item in raw.get("steps") or []:
        if isinstance(item, dict) and str(item.get("action") or "").strip():
            steps.append({"at": str(item.get("at") or "")[:8], "action": str(item["action"]).strip()[:400]})
    return {
        "active": bool(raw.get("active", True)),
        "apps": _strings(raw.get("apps"), 8, 120),
        "summary": str(raw.get("summary") or "").strip()[:1200],
        "steps": steps[:20],
        "objects": _strings(raw.get("objects"), 20),
        "process_hint": str(raw.get("process_hint") or "").strip()[:200],
    }


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(MAX_BACKOFF_S, 30 * 2 ** max(0, attempts - 1)))


def _own_files():
    # База общая с другими backend (локальные у Оркестратора), а файл лежит только у принявшего его.
    return ScreenWatchFragment.path.startswith(str(settings.screen_watch_storage_dir), autoescape=True)


def _revive_own(db) -> None:
    """Вернуть в очередь свои фрагменты, которые чужой backend без файла пометил потерянными."""
    rows = db.scalars(
        select(ScreenWatchFragment)
        .where(
            ScreenWatchFragment.status == "lost",
            ScreenWatchFragment.started_at >= _now() - REVIVE_WINDOW,
            _own_files(),
        )
        .with_for_update(skip_locked=True)
    ).all()
    for row in rows:
        if Path(row.path).is_file():
            row.status, row.error, row.next_attempt_at = "pending", "", None


def _claim(limit: int) -> list[str]:
    now = _now()
    db = SessionLocal()
    try:
        _revive_own(db)
        rows = db.scalars(
            select(ScreenWatchFragment)
            .where(
                ScreenWatchFragment.status.in_(("pending", "error", "processing")),
                or_(ScreenWatchFragment.next_attempt_at.is_(None), ScreenWatchFragment.next_attempt_at <= now),
                _own_files(),
            )
            .order_by(ScreenWatchFragment.started_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            row.status = "processing"
            row.next_attempt_at = now + LEASE
        db.commit()
        return [row.id for row in rows]
    finally:
        db.close()


def _process(fragment_id: str) -> None:
    db = SessionLocal()
    try:
        row = db.get(ScreenWatchFragment, fragment_id)
        if row is None:
            return
        campaign = db.get(ScreenWatchCampaign, row.campaign_id)
        try:
            result = transcribe(row, campaign)
        except FileNotFoundError as exc:
            row.status, row.error, row.next_attempt_at = "lost", str(exc), None
        except Exception as exc:  # noqa: BLE001 — любой сбой оставляет фрагмент в очереди
            row.attempts = int(row.attempts or 0) + 1
            row.status = "error"
            row.error = str(exc)[:2000]
            row.next_attempt_at = _now() + backoff(row.attempts)
            logger.info("screen watch: fragment %s not transcribed (%s): %s", row.id, row.attempts, row.error[:200])
        else:
            row.status, row.error, row.next_attempt_at = "done", "", None
            row.transcript = result
            row.summary = result["summary"] or ("Простой" if not result["active"] else "")
            row.transcribed_at = _now()
        db.commit()
    finally:
        db.close()


def tick_transcriber() -> int:
    """Расшифровать очередную пачку фрагментов. Возвращает, сколько взято в работу."""
    if not available() or not _LOCK.acquire(blocking=False):
        return 0
    try:
        ids = _claim(PARALLEL)
        if not ids:
            return 0
        with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="screen-watch") as pool:
            list(pool.map(_process, ids))
        return len(ids)
    finally:
        _LOCK.release()
