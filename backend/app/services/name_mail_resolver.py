"""Latin mail slug (*@turbo-don.ru) when v8users.Name is Cyrillic FIO."""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from pathlib import Path
from typing import Callable

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_TURBO_DOMAIN = "turbo-don.ru"
_DISCOVER_CACHE: dict[str, tuple[str, float]] = {}
_DISCOVER_CACHE_TTL_SEC = 3600.0
_NEGATIVE_TTL_SEC = 300.0
_PROBE_TIMEOUT_SEC = 4.0
_discover_lock = threading.Lock()
_disk_loaded_path: Path | None = None

_CYRILLIC_TO_LATIN: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "sch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}


def latin_slug_from_login(raw: str) -> str:
    """v8users.Name — латинский логин для корпоративной почты."""
    text = (raw or "").strip().lower()
    if not text:
        return ""
    if "@" in text:
        text = text.split("@", 1)[0].strip()
    if any("\u0400" <= ch <= "\u04ff" for ch in text):
        return ""
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
    if not text or any(ch not in allowed for ch in text):
        return ""
    return text


def _transliterate_word(word: str) -> str:
    out: list[str] = []
    for ch in (word or "").strip().casefold().replace("ё", "е"):
        if "\u0400" <= ch <= "\u04ff":
            out.append(_CYRILLIC_TO_LATIN.get(ch, ""))
        elif ch.isascii() and (ch.isalnum() or ch in "._-"):
            out.append(ch)
    return "".join(out)


def guess_name_mail_slugs(fio: str) -> list[str]:
    """Typical turbo-don.ru patterns from ФИО (e.surname, ea.surname, …)."""
    parts = [p.strip() for p in (fio or "").split() if p.strip()]
    if len(parts) < 2:
        return []
    surname = _transliterate_word(parts[0]).lower()
    given = _transliterate_word(parts[1]).lower()
    if not surname or not given:
        return []
    initials = "".join(_transliterate_word(p)[:1] for p in parts[1:] if _transliterate_word(p))
    i1 = given[:1]
    i2 = given[:2] if len(given) >= 2 else given
    raw_candidates = [
        f"{i1}.{surname}",
        f"{i2}.{surname}",
        f"{initials}.{surname}" if initials else "",
        f"{given}.{surname}",
        f"{i1}{surname}",
        f"{initials}{surname}" if initials else "",
        surname,
    ]
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_candidates:
        slug = latin_slug_from_login(item)
        if not slug or slug in seen:
            continue
        seen.add(slug)
        out.append(slug)
    return out


def _fio_cache_key(fio: str) -> str:
    return " ".join((fio or "").split()).casefold()


def _cache_path() -> Path:
    return Path(__file__).resolve().parents[2] / ".cache" / "name_mail_slugs.json"


def _turbo_api_base() -> str:
    return (settings.turboproject_api_base or "").strip().rstrip("/")


def _ensure_disk_loaded() -> None:
    global _disk_loaded_path
    path = _cache_path()
    with _discover_lock:
        if _disk_loaded_path == path:
            return
        _disk_loaded_path = path
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        now = time.monotonic()
        for key, slug in raw.items():
            if isinstance(key, str) and isinstance(slug, str) and latin_slug_from_login(slug):
                _DISCOVER_CACHE.setdefault(key, (slug, now))


def _persist_locked() -> None:
    payload = {key: slug for key, (slug, _ts) in _DISCOVER_CACHE.items() if slug}
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        logger.warning("Could not persist name_mail cache", exc_info=True)


def _remember(fio_key: str, slug: str) -> None:
    with _discover_lock:
        _DISCOVER_CACHE[fio_key] = (slug, time.monotonic())
        if slug:
            _persist_locked()


def cached_name_mail_slug(fio: str) -> str:
    """Slug already resolved for this FIO. Empty when unknown or a recent miss."""
    fio_key = _fio_cache_key(fio)
    if not fio_key:
        return ""
    _ensure_disk_loaded()
    now = time.monotonic()
    with _discover_lock:
        cached = _DISCOVER_CACHE.get(fio_key)
        if cached is None:
            return ""
        slug, ts = cached
        ttl = _DISCOVER_CACHE_TTL_SEC if slug else _NEGATIVE_TTL_SEC
        if now - ts >= ttl:
            return ""
        return slug


def _cache_fresh(fio_key: str) -> bool:
    now = time.monotonic()
    with _discover_lock:
        cached = _DISCOVER_CACHE.get(fio_key)
        if cached is None:
            return False
        slug, ts = cached
        ttl = _DISCOVER_CACHE_TTL_SEC if slug else _NEGATIVE_TTL_SEC
        return now - ts < ttl


def _try_turbo_login(email: str, password: str, *, client: httpx.Client) -> bool:
    base = _turbo_api_base()
    if not base or not email or not password:
        return False
    url = f"{base}/api/auth/login"
    try:
        response = client.post(
            url,
            json={"email": email, "password": password},
            timeout=_PROBE_TIMEOUT_SEC,
        )
    except httpx.HTTPError:
        return False
    if response.status_code != 200:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    return bool(str(payload.get("token") or "").strip())


def _probe_sequential(
    slugs: list[str],
    password: str,
    probe: Callable[[str, str], bool],
) -> str:
    for slug in slugs[:10]:
        if probe(f"{slug}@{_TURBO_DOMAIN}", password):
            return slug
    return ""


def _probe_parallel(slugs: list[str], password: str) -> str:
    batch = slugs[:7]

    def one(slug: str) -> str:
        email = f"{slug}@{_TURBO_DOMAIN}"
        try:
            with httpx.Client(timeout=_PROBE_TIMEOUT_SEC) as client:
                if _try_turbo_login(email, password, client=client):
                    return slug
        except Exception:
            logger.debug("name_mail probe failed for %s", email, exc_info=True)
        return ""

    with ThreadPoolExecutor(max_workers=len(batch)) as pool:
        futures = [pool.submit(one, slug) for slug in batch]
        try:
            for fut in as_completed(futures, timeout=_PROBE_TIMEOUT_SEC + 1.0):
                slug = fut.result()
                if slug:
                    return slug
        except FuturesTimeout:
            return ""
    return ""


def discover_name_mail_slug(
    fio: str,
    password: str,
    *,
    login_probe: Callable[[str, str], bool] | None = None,
) -> str:
    """Find latin slug by probing TurboProject login with guessed emails."""
    fio_key = _fio_cache_key(fio)
    if not fio_key or not (password or "").strip():
        return ""
    _ensure_disk_loaded()
    if _cache_fresh(fio_key):
        return cached_name_mail_slug(fio)

    slugs = guess_name_mail_slugs(fio)
    if not slugs:
        return ""

    if login_probe is not None:
        found = _probe_sequential(slugs, password, login_probe)
    elif _turbo_api_base():
        found = _probe_parallel(slugs, password)
    else:
        return ""

    if found:
        _remember(fio_key, found)
        logger.info("Resolved name_mail slug for %s via TurboProject probe", fio)
        return found
    _remember(fio_key, "")
    return ""


def resolve_name_mail_for_user(
    *,
    fio: str,
    erp_name: str = "",
    erp_descr: str = "",
    password: str = "",
    login_probe: Callable[[str, str], bool] | None = None,
) -> str:
    for raw in (erp_name, erp_descr):
        slug = latin_slug_from_login(raw)
        if slug:
            return slug
    cached = cached_name_mail_slug(fio)
    if cached:
        return cached
    return discover_name_mail_slug(fio, password, login_probe=login_probe)
