"""Открытые задачи пользователя из 1С:Документооборота (HTTP SOAP dm.1cws).

Автономный клиент: стандартная библиотека Python.
Хост — DOK_HTTP_SERVER/PORT (есть значения по умолчанию).
SOAP Basic: если desktop передал логин и пароль сеанса — только они
(без ODATA_* / DOK_HTTP_*). Для CLI-дампа без сеанса — сервисные пары
DOK_HTTP_* → DOCFLOW_ODATA_* → ODATA_* → ERP_*.
ФИО сеанса режет дамп (исполнитель/автор).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import logging
import os
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

logger = logging.getLogger(__name__)
_DEFAULT_LIST_TIMEOUT_SEC = 420.0
_DEFAULT_CACHE_TTL_SEC = 1800.0
_LOGIN_CHECK_TIMEOUT_SEC = 30.0
# Полный список открытых задач этой базы — десятки тысяч строк и несколько минут.
# В запрос кладём границу по дате начала: старше этого окна задачи не качаем.
_OPEN_DUMP_WINDOW_DAYS = 180
# Повторный заход сразу после выгрузки не ждёт ещё несколько минут.
_FORCE_REUSE_SEC = 10 * 60
_SHARED_DISK_FILES = 3
_OPEN_DUMP_KIND = "open_dump"
_cache_guard = threading.Lock()
_key_locks: dict[str, threading.Lock] = {}
_inbox_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_refreshing: set[str] = set()
# Полная выгрузка грузит ДО 3–4 минуты; параллельные выгрузки под разными
# учётками друг друга только замедляют. На весь процесс — одна.
_dump_gate = threading.BoundedSemaphore(1)
_verified_logins: dict[str, float] = {}

DM_NS = "http://www.1c.ru/dm"
NS = {"m": DM_NS}
SOAP_ACTION = "http://www.1c.ru/dm#DMService:execute"
EMPTY_DATE_PREFIX = "0001-01-01"
XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"


@dataclass(frozen=True)
class DokConfig:
    server: str
    port: int
    user: str
    password: str
    timeout: float
    base_path: str
    encoding: str = "utf-8"

    def soap_url(self) -> str:
        return f"http://{self.server}:{self.port}{self.base_path}/ws/dm.1cws"

    def with_encoding(self, encoding: str) -> "DokConfig":
        if encoding == self.encoding:
            return self
        return DokConfig(
            server=self.server,
            port=self.port,
            user=self.user,
            password=self.password,
            timeout=self.timeout,
            base_path=self.base_path,
            encoding=encoding,
        )

    def auth_header(self) -> str:
        token = base64.b64encode(f"{self.user}:{self.password}".encode(self.encoding)).decode("ascii")
        return f"Basic {token}"


def _strip_env_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw = stripped.split("=", 1)
        values[key.strip()] = _strip_env_value(raw)
    return values


def discover_env_files(explicit: str | None) -> list[Path]:
    if explicit:
        return [Path(explicit)]
    here = Path(__file__).resolve()
    cwd = Path.cwd()
    candidates = [
        cwd / ".env",
        here.parent / ".env",
    ]
    for parent in here.parents:
        candidates.append(parent / ".env")
        candidates.append(parent / "infrastructure" / ".env")
        if parent.name in {"backend", "NewConstructor"}:
            break
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        resolved = path.resolve() if path.exists() else path
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(path)
    return unique


def env_get(files: list[dict[str, str]], key: str, default: str = "") -> str:
    if key in os.environ and str(os.environ[key]).strip():
        return str(os.environ[key]).strip()
    for mapping in files:
        value = str(mapping.get(key) or "").strip()
        if value:
            return value
    return default


def _settings_mapping() -> dict[str, str]:
    try:
        from app.config import settings
    except Exception:
        return {}
    return {
        "DOK_HTTP_SERVER": str(getattr(settings, "dok_http_server", "") or "").strip(),
        "DOK_HTTP_PORT": str(getattr(settings, "dok_http_port", "") or "").strip(),
        "DOK_HTTP_USER": str(getattr(settings, "dok_http_user", "") or "").strip(),
        "DOK_HTTP_PASSWORD": str(getattr(settings, "dok_http_password", "") or "").strip(),
        "DOK_HTTP_TIMEOUT": str(getattr(settings, "dok_http_timeout", "") or "").strip(),
        "DOK_HTTP_BASE_PATH": str(getattr(settings, "dok_http_base_path", "") or "").strip(),
        "DOCFLOW_ODATA_USERNAME": str(getattr(settings, "docflow_odata_username", "") or "").strip(),
        "DOCFLOW_ODATA_PASSWORD": str(getattr(settings, "docflow_odata_password", "") or "").strip(),
        "ODATA_USERNAME": str(getattr(settings, "odata_username", "") or "").strip(),
        "ODATA_PASSWORD": str(getattr(settings, "odata_password", "") or "").strip(),
        "ERP_LOGIN": str(getattr(settings, "erp_login", "") or "").strip(),
        "ERP_PASSWORD": str(getattr(settings, "erp_password", "") or "").strip(),
    }


_SOAP_CREDENTIAL_PAIRS = (
    ("DOK_HTTP_USER", "DOK_HTTP_PASSWORD"),
    ("DOCFLOW_ODATA_USERNAME", "DOCFLOW_ODATA_PASSWORD"),
    ("ODATA_USERNAME", "ODATA_PASSWORD"),
    ("ERP_LOGIN", "ERP_PASSWORD"),
)


def _pick_soap_credentials(loaded: list[dict[str, str]]) -> tuple[str, str]:
    """Service account for SOAP Basic when the session did not send a password."""
    for user_key, pass_key in _SOAP_CREDENTIAL_PAIRS:
        user = env_get(loaded, user_key)
        secret = env_get(loaded, pass_key)
        if user and secret:
            return user, secret
    return "", ""


def load_config(
    *,
    env_file: str | None = None,
    username: str | None = None,
    password: str | None = None,
    require_user: bool = True,
) -> DokConfig:
    # Документооборот /doc принимает учётку 1С (обычно ФИО + пароль сеанса).
    # ODATA_* — erp_pm, на dm.1cws часто даёт HTTP 401.
    session_user = (username or "").strip()
    session_secret = (password or "").strip()
    loaded = [load_env_file(path) for path in discover_env_files(env_file)]
    settings_map = _settings_mapping()
    if any(settings_map.values()):
        loaded.append(settings_map)
    server = env_get(loaded, "DOK_HTTP_SERVER", "192.168.2.229")
    # Desktop session: never substitute OData / .env service account.
    if session_user or session_secret:
        user, secret = session_user, session_secret
    else:
        user, secret = _pick_soap_credentials(loaded)
    if not server:
        raise RuntimeError("Задайте DOK_HTTP_SERVER в окружении или .env")
    if require_user and not user:
        raise RuntimeError(
            "Документооборот SOAP: нет пользователя. Войдите с паролем 1С."
        )
    if require_user and not secret:
        raise RuntimeError(
            "Документооборот SOAP: нет пароля. Войдите с паролем 1С."
        )
    return DokConfig(
        server=server,
        port=int(env_get(loaded, "DOK_HTTP_PORT", "81") or "81"),
        user=user,
        password=secret,
        timeout=float(env_get(loaded, "DOK_HTTP_TIMEOUT", "210") or "210"),
        base_path=(env_get(loaded, "DOK_HTTP_BASE_PATH", "/doc") or "/doc").rstrip("/") or "/doc",
    )


def soap_configured(*, env_file: str | None = None) -> bool:
    """Host plus a service credential pair (DOK_HTTP_*, DOCFLOW_ODATA_*, ODATA_*, ERP_*)."""
    try:
        config = load_config(env_file=env_file, require_user=False)
    except (RuntimeError, ValueError, OSError):
        return False
    return bool(config.server and config.user and config.password)


def decode_body(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def envelope(request_xml: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
        f'xmlns:dm="{DM_NS}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema">'
        f"<soap:Body><dm:execute>{request_xml}</dm:execute></soap:Body></soap:Envelope>"
    )


def condition(property_name: str, value_xml: str, operator: str | None = None) -> str:
    op_xml = (
        f"<dm:comparisonOperator>{xml_escape(operator)}</dm:comparisonOperator>"
        if operator
        else ""
    )
    return (
        "<dm:conditions>"
        f"<dm:property>{xml_escape(property_name)}</dm:property>"
        f"{value_xml}{op_xml}"
        "</dm:conditions>"
    )


def string_value(value: str) -> str:
    return f'<dm:value xsi:type="xs:string">{xml_escape(value)}</dm:value>'


def bool_value(value: bool) -> str:
    return f'<dm:value xsi:type="xs:boolean">{"true" if value else "false"}</dm:value>'


def datetime_value(value: datetime) -> str:
    return f'<dm:value xsi:type="xs:dateTime">{value.strftime("%Y-%m-%dT%H:%M:%S")}</dm:value>'


def object_id_value(object_id: str, type_name: str = "DMUser") -> str:
    return (
        '<dm:value xsi:type="dm:DMObjectID">'
        f"<dm:id>{xml_escape(object_id)}</dm:id>"
        f"<dm:type>{xml_escape(type_name)}</dm:type>"
        "</dm:value>"
    )


def performer_value(user: dict[str, str]) -> str:
    type_name = user.get("type") or "DMUser"
    return (
        '<dm:value xsi:type="dm:DMBusinessProcessTaskExecutor">'
        "<dm:user>"
        f"<dm:name>{xml_escape(user.get('name') or '')}</dm:name>"
        "<dm:objectID>"
        f"<dm:id>{xml_escape(user.get('id') or '')}</dm:id>"
        f"<dm:type>{xml_escape(type_name)}</dm:type>"
        "</dm:objectID>"
        "</dm:user>"
        "</dm:value>"
    )


def _dump_cache_key(
    endpoint: str,
    only_open: bool,
    soap_user: str = "",
    soap_secret: str = "",
) -> str:
    secret_fp = hashlib.sha256(soap_secret.encode("utf-8")).hexdigest()[:16] if soap_secret else ""
    return f"{_dump_scope(endpoint, only_open)}{soap_user}|{secret_fp}"


def _dump_scope(endpoint: str, only_open: bool) -> str:
    return f"dump|{endpoint}|{int(only_open)}|"


def _lock_for(key: str) -> threading.Lock:
    with _cache_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


def _cache_ttl_sec() -> float:
    try:
        from app.config import settings

        return max(60.0, float(getattr(settings, "dok_http_cache_ttl_sec", 0) or _DEFAULT_CACHE_TTL_SEC))
    except Exception:
        return _DEFAULT_CACHE_TTL_SEC


def _cache_dir() -> Path:
    try:
        from app.config import settings

        path = Path(getattr(settings, "dok_inbox_cache_dir", "") or "")
        if path:
            path.mkdir(parents=True, exist_ok=True)
            return path
    except Exception:
        pass
    path = Path(__file__).resolve().parents[3] / "storage" / "docflow_inbox"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cache_path(key: str) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
    return _cache_dir() / f"{digest}.json"


def _read_disk_cache(key: str) -> tuple[float, dict[str, Any]] | None:
    path = _cache_path(key)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    payload = data.get("payload") if isinstance(data, dict) else None
    fetched_at = data.get("fetched_at") if isinstance(data, dict) else None
    if not isinstance(payload, dict) or not fetched_at:
        return None
    return float(fetched_at), payload


def _write_disk_cache(key: str, fetched_at: float, payload: dict[str, Any]) -> None:
    path = _cache_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = {k: v for k, v in payload.items() if k not in {"cached", "cached_at"}}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"fetched_at": fetched_at, "payload": stored}, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    tmp.replace(path)


def _cache_entry(key: str) -> tuple[float, dict[str, Any]] | None:
    hit = _inbox_cache.get(key)
    if hit:
        return hit
    disk = _read_disk_cache(key)
    if disk:
        _inbox_cache[key] = disk
    return disk


def _store_cache(key: str, payload: dict[str, Any]) -> dict[str, Any]:
    fetched_at = time.time()
    stored = {k: v for k, v in payload.items() if k not in {"cached", "cached_at"}}
    _inbox_cache[key] = (fetched_at, stored)
    try:
        _write_disk_cache(key, fetched_at, stored)
    except OSError as exc:
        logger.warning("dok_soap cache write failed: %s", exc)
    return _with_cache_meta(stored, cached=False, fetched_at=fetched_at)


_MEMO_NUMBER_RE = re.compile(r"Служебная записка\s+0*(\d{3,})", re.IGNORECASE)
_memo_index: tuple[float, dict[str, list[dict[str, Any]]]] | None = None


def _memo_number_key(number: str) -> str:
    return str(number or "").strip().lstrip("0")


def memo_tasks_index() -> dict[str, list[dict[str, Any]]]:
    """Открытые задачи ДО из последней полной выгрузки, по номеру служебной записки."""
    global _memo_index
    try:
        files = sorted(_cache_dir().glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return {}
    if not files:
        return {}
    newest = files[0]
    mtime = newest.stat().st_mtime
    if _memo_index and _memo_index[0] == mtime:
        return _memo_index[1]
    try:
        data = json.loads(newest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _memo_index[1] if _memo_index else {}
    payload = data.get("payload") if isinstance(data, dict) else None
    index: dict[str, list[dict[str, Any]]] = {}
    for row in _dump_rows(payload if isinstance(payload, dict) else {}):
        text = f"{row.get('target') or ''} {row.get('name') or ''}"
        match = _MEMO_NUMBER_RE.search(text)
        if match:
            index.setdefault(_memo_number_key(match.group(1)), []).append(row)
    _memo_index = (mtime, index)
    return index


def memo_open_tasks(number: str) -> list[dict[str, Any]]:
    return memo_tasks_index().get(_memo_number_key(number), [])


def merge_target_tasks(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Одна задача из двух выборок ДО: пустые поля дополняются, executed не затирается."""
    unique: dict[str, dict[str, Any]] = {}
    for rows in groups:
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("id") or "").strip().casefold()
            if not key:
                continue
            current = unique.get(key)
            if current is None:
                unique[key] = dict(row)
                continue
            for field, value in row.items():
                if value in (None, "", False):
                    continue
                if current.get(field) in (None, "", False):
                    current[field] = value
    return list(unique.values())


def tasks_for_target(
    config: DokConfig,
    target_id: str,
    target_type: str,
    *,
    timeout: float,
) -> list[dict[str, Any]]:
    """Задачи документа ДО: история маршрута и текущий открытый шаг.

    withExecuted=true в этой базе отдаёт только исполненные задачи. Открытая
    «Проверить исполнение» в такую выборку не попадает — её читаем отдельно.
    """
    target_id = str(target_id or "").strip()
    if not target_id:
        return []
    filters = [condition("withExecuted", bool_value(True))]
    if target_type:
        filters.append(condition("target", object_id_value(target_id, target_type)))
    root = execute_dm(
        config,
        '<dm:request xsi:type="dm:DMGetObjectListRequest">'
        "<dm:type>DMBusinessProcessTask</dm:type>"
        "<dm:query>"
        f"{''.join(filters)}"
        "<dm:limit>300</dm:limit>"
        "</dm:query>"
        "</dm:request>",
        timeout=timeout,
    )
    executed = [row for row in parse_tasks(root) if row["target_id"].casefold() == target_id.casefold()]
    try:
        opened = open_tasks_for_target(config, target_id, target_type, timeout=timeout)
    except (RuntimeError, ValueError, OSError) as exc:
        logger.warning("open tasks for target %s failed: %s", target_id, str(exc)[:200])
        opened = []
    return merge_target_tasks(executed, opened)


def invalidate_inbox_cache() -> None:
    """Сброс кеша входящих задач: после закрытия список должен читаться из ДО."""
    with _cache_guard:
        _inbox_cache.clear()
    try:
        for path in _cache_dir().glob("*.json"):
            path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("dok_soap cache drop failed: %s", exc)


def _payload_without_tasks(payload: dict[str, Any], wanted: set[str]) -> dict[str, Any] | None:
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return None
    kept = [
        row
        for row in rows
        if str((row or {}).get("id") or "").strip().casefold() not in wanted
    ]
    if len(kept) == len(rows):
        return None
    updated = dict(payload)
    updated["rows"] = kept
    if "count" in updated:
        updated["count"] = len(kept)
    return updated


def _drop_task_on_disk(wanted: set[str]) -> None:
    try:
        files = list(_cache_dir().glob("*.json"))
    except OSError as exc:
        logger.warning("dok_soap cache list failed: %s", exc)
        return
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        payload = data.get("payload") if isinstance(data, dict) else None
        if not isinstance(payload, dict):
            continue
        updated = _payload_without_tasks(payload, wanted)
        if updated is None:
            continue
        data["payload"] = updated
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.warning("dok_soap cache task drop failed: %s", exc)


def drop_task_from_inbox_cache(*task_ids: str) -> None:
    """Убрать закрытые задачи из кеша ящика, не стирая остальную выгрузку.

    Общая выгрузка ДО одна на все учётки. Сброс всего кеша заставил бы
    следующий просмотр снова качать журнал несколько минут.
    """
    wanted = {str(item or "").strip().casefold() for item in task_ids if str(item or "").strip()}
    if not wanted:
        return
    changed: list[tuple[str, float, dict[str, Any]]] = []
    with _cache_guard:
        for key, (fetched_at, payload) in list(_inbox_cache.items()):
            if not isinstance(payload, dict):
                continue
            updated = _payload_without_tasks(payload, wanted)
            if updated is None:
                continue
            _inbox_cache[key] = (fetched_at, updated)
            changed.append((key, fetched_at, updated))
    for key, fetched_at, payload in changed:
        try:
            _write_disk_cache(key, fetched_at, payload)
        except OSError as exc:
            logger.warning("dok_soap cache task drop failed: %s", exc)
    _drop_task_on_disk(wanted)
    try:
        from app.services.docflow_redis_cache import forget_cached_tasks

        forget_cached_tasks(*task_ids)
    except Exception as exc:  # noqa: BLE001 — список в Redis не должен срывать отметку
        logger.warning("docflow redis task drop failed: %s", exc)


def _with_cache_meta(payload: dict[str, Any], *, cached: bool, fetched_at: float) -> dict[str, Any]:
    out = dict(payload)
    out["cached"] = cached
    out["cached_at"] = datetime.fromtimestamp(fetched_at).strftime("%Y-%m-%d %H:%M:%S")
    return out


def _shared_disk_dump(
    endpoint: str, only_open: bool, *, newer_than: float
) -> tuple[float, dict[str, Any]] | None:
    try:
        files = sorted(_cache_dir().glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for path in files[:_SHARED_DISK_FILES]:
        try:
            if path.stat().st_mtime <= newer_than:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        payload = data.get("payload")
        fetched_at = float(data.get("fetched_at") or 0)
        if (
            isinstance(payload, dict)
            and payload.get("kind") == _OPEN_DUMP_KIND
            and payload.get("endpoint") == endpoint
            and payload.get("only_open") is only_open
            and fetched_at > newer_than
        ):
            return fetched_at, payload
    return None


def _shared_dump(
    endpoint: str, only_open: bool, *, newer_than: float
) -> tuple[float, dict[str, Any]] | None:
    """Самая свежая полная выгрузка этого ДО под любой учёткой сеанса.

    ДО отдаёт в выгрузке одни и те же задачи под любой учёткой, а пользователю
    уходит только срез по его ФИО из JWT.
    """
    scope = _dump_scope(endpoint, only_open)
    with _cache_guard:
        hits = [
            hit
            for key, hit in list(_inbox_cache.items())
            if key.startswith(scope) and _is_shareable_dump(hit[1])
        ]
    best = max(hits, key=lambda hit: hit[0], default=None)
    if best is not None and best[0] > newer_than:
        return best
    return _shared_disk_dump(endpoint, only_open, newer_than=newer_than)


def _verify_login(key: str, config: DokConfig, user_fio: str) -> None:
    """Чужую выгрузку отдаём, только если ДО принял логин и пароль этого сеанса."""
    with _cache_guard:
        checked_at = _verified_logins.get(key, 0.0)
    if time.time() - checked_at < _cache_ttl_sec():
        return
    try:
        find_user(config, user_fio, timeout=_LOGIN_CHECK_TIMEOUT_SEC)
    except ValueError:
        pass
    _mark_login_verified(key)


def _mark_login_verified(key: str) -> None:
    with _cache_guard:
        _verified_logins[key] = time.time()


def _adopt_shared_dump(
    key: str,
    *,
    endpoint: str,
    only_open: bool,
    newer_than: float,
    config: DokConfig,
    user_fio: str,
) -> tuple[float, dict[str, Any]] | None:
    shared = _shared_dump(endpoint, only_open, newer_than=newer_than)
    if shared is None:
        return None
    _verify_login(key, config, user_fio)
    with _cache_guard:
        _inbox_cache[key] = shared
    logger.info(
        "dok_soap dump shared age=%.0fs raw=%s", time.time() - shared[0], len(_dump_rows(shared[1]))
    )
    return shared


def _store_own_dump(
    key: str,
    config: DokConfig,
    *,
    only_open: bool,
    since: datetime | None = None,
) -> tuple[float, dict[str, Any]]:
    dump = fetch_open_dump(config, only_open=only_open, since=since)
    _store_cache(key, dump)
    _mark_login_verified(key)
    return _inbox_cache.get(key) or (time.time(), dump)


def _schedule_refresh(
    key: str,
    *,
    endpoint: str,
    only_open: bool,
    user_fio: str,
    stale_at: float,
    env_file: str | None,
    username: str | None,
    password: str | None,
) -> None:
    with _cache_guard:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def _run() -> None:
        try:
            config = load_config(env_file=env_file, username=username, password=password)
            newer_than = max(stale_at, time.time() - _cache_ttl_sec())
            if _adopt_shared_dump(
                key,
                endpoint=endpoint,
                only_open=only_open,
                newer_than=newer_than,
                config=config,
                user_fio=user_fio,
            ):
                return
            # Идёт чужая выгрузка: следующий запрос после неё возьмёт её результат.
            if not _dump_gate.acquire(blocking=False):
                return
            try:
                _store_own_dump(
                    key,
                    config,
                    only_open=only_open,
                    since=datetime.now() - timedelta(days=_OPEN_DUMP_WINDOW_DAYS),
                )
            finally:
                _dump_gate.release()
        except Exception as exc:  # noqa: BLE001 — background refresh must not crash
            logger.warning("dok_soap background refresh failed: %s", exc)
        finally:
            with _cache_guard:
                _refreshing.discard(key)

    threading.Thread(target=_run, name="dok-soap-refresh", daemon=True).start()


def soap_timeout_message(timeout: float) -> str:
    return f"Документооборот SOAP: нет ответа за {int(timeout)} с"


def _is_timeout_reason(reason: object) -> bool:
    text = str(reason or "").lower()
    return "timed out" in text or "timeout" in text


def _auth_encodings(config: DokConfig) -> list[str]:
    blob = f"{config.user}{config.password}"
    if not any(ord(ch) > 127 for ch in blob):
        return [config.encoding]
    seen: list[str] = []
    for encoding in (config.encoding, "utf-8", "cp1251"):
        if encoding not in seen:
            seen.append(encoding)
    return seen


def _ensure_docflow_tcp(config: DokConfig, *, connect_timeout: float = 12.0) -> None:
    try:
        with socket.create_connection((config.server, config.port), timeout=connect_timeout):
            return
    except OSError as exc:
        raise RuntimeError(
            f"Нет связи с документооборотом {config.server}:{config.port} ({exc}). "
            "Проверьте VPN или сеть до сервера 1С."
        ) from exc


def soap_fault_text(text: str, limit: int = 4000) -> str:
    """Текст faultstring целиком: причина XDTO стоит в конце длинной цепочки."""
    match = re.search(r"<faultstring[^>]*>(.*?)</faultstring>", text or "", flags=re.S)
    body = html.unescape(match.group(1)) if match else (text or "")
    return " ".join(body.split())[:limit]


def _execute_dm_once(config: DokConfig, request_xml: str, *, timeout: float) -> ET.Element:
    _ensure_docflow_tcp(config)
    body = envelope(request_xml).encode("utf-8")
    request = Request(
        config.soap_url(),
        data=body,
        method="POST",
        headers={
            "Authorization": config.auth_header(),
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": SOAP_ACTION,
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            text = decode_body(response.read())
            status = getattr(response, "status", 200)
    except HTTPError as error:
        text = decode_body(error.read() or b"")
        from app.services.upstream_error_log import record_response

        record_response("POST", config.soap_url(), int(error.code), text, elapsed_sec=0.0)
        if error.code in {401, 402, 403}:
            raise RuntimeError(
                f"HTTP {error.code}: Документооборот отклонил Basic-учётку"
            ) from error
        raise RuntimeError(f"HTTP {error.code}: {soap_fault_text(text)}") from error
    except TimeoutError as error:
        from app.services.upstream_error_log import record_failure

        record_failure("POST", config.soap_url(), error, elapsed_sec=timeout)
        raise RuntimeError(soap_timeout_message(timeout)) from error
    except URLError as error:
        from app.services.upstream_error_log import record_failure

        record_failure("POST", config.soap_url(), error, elapsed_sec=timeout)
        if _is_timeout_reason(error.reason):
            raise RuntimeError(soap_timeout_message(timeout)) from error
        raise RuntimeError(f"Нет связи с ДО: {error.reason}") from error
    if status > 299:
        raise RuntimeError(f"HTTP {status}: {text[:800]}")

    root = ET.fromstring(text)
    for node in root.findall(".//m:return", NS):
        type_name = node.attrib.get(XSI_TYPE, "")
        if type_name.endswith("DMError"):
            subject = node.findtext("m:subject", default="", namespaces=NS)
            description = node.findtext("m:description", default="", namespaces=NS)
            raise RuntimeError(f"{subject}: {description}".strip(": "))
    fault = root.find(".//{http://schemas.xmlsoap.org/soap/envelope/}Fault")
    if fault is not None:
        raise RuntimeError(fault.findtext("faultstring") or text[:800])
    return root


def execute_dm(config: DokConfig, request_xml: str, *, timeout: float) -> ET.Element:
    last_error: RuntimeError | None = None
    for encoding in _auth_encodings(config):
        try:
            return _execute_dm_once(config.with_encoding(encoding), request_xml, timeout=timeout)
        except RuntimeError as error:
            last_error = error
            if _is_soap_http_auth_error(str(error)):
                continue
            raise
        except (LookupError, UnicodeEncodeError):
            continue
    if last_error is not None:
        raise last_error
    raise RuntimeError("Документооборот отклонил Basic-учётку")


def _is_soap_http_auth_error(text: str) -> bool:
    return bool(re.search(r"\bHTTP\s*40[123]\b", text or "", flags=re.I))


def xml_text(node: ET.Element | None, path: str) -> str:
    if node is None:
        return ""
    found = node.find(path, NS)
    return (found.text or "").strip() if found is not None else ""


def parse_users(root: ET.Element) -> list[dict[str, str]]:
    users: list[dict[str, str]] = []
    for item in root.findall(".//m:items", NS):
        obj = item.find("m:object", NS)
        if obj is None:
            continue
        user_id = xml_text(obj, "m:objectID/m:id")
        if not user_id:
            continue
        users.append(
            {
                "name": xml_text(obj, "m:name"),
                "id": user_id,
                "type": xml_text(obj, "m:objectID/m:type") or "DMUser",
            }
        )
    return users


def importance_level(raw: str) -> str:
    """Важность задачи ДО → high | normal | low. Пусто, если 1С её не отдала."""
    text = (raw or "").strip().casefold()
    if not text:
        return ""
    if "высок" in text or "критич" in text or "срочн" in text:
        return "high"
    if "низк" in text:
        return "low"
    if "обычн" in text or "средн" in text or "нормальн" in text:
        return "normal"
    return ""


def task_row(obj: ET.Element) -> dict[str, Any]:
    due = xml_text(obj, "m:dueDate")
    end = xml_text(obj, "m:endDate")
    importance_raw = xml_text(obj, "m:importance/m:name") or xml_text(obj, "m:importance/m:objectID/m:id")
    return {
        "name": xml_text(obj, "m:name"),
        "id": xml_text(obj, "m:objectID/m:id"),
        "performer": xml_text(obj, "m:performer/m:user/m:name")
        or xml_text(obj, "m:performer/m:name"),
        "author": xml_text(obj, "m:author/m:name"),
        "begin": xml_text(obj, "m:beginDate"),
        "due": "" if due.startswith(EMPTY_DATE_PREFIX) else due,
        "end": "" if end.startswith(EMPTY_DATE_PREFIX) else end,
        "executed": xml_text(obj, "m:executed") == "true",
        "execution_mark": xml_text(obj, "m:executionMark"),
        "step": xml_text(obj, "m:businessProcessStep"),
        "number": xml_text(obj, "m:number"),
        "description": xml_text(obj, "m:description"),
        "comment": xml_text(obj, "m:executionComment"),
        "check_comment": xml_text(obj, "m:checkComment"),
        "target": xml_text(obj, "m:target/m:name"),
        "target_id": xml_text(obj, "m:target/m:objectID/m:id"),
        "target_type": xml_text(obj, "m:target/m:objectID/m:type"),
        "state": xml_text(obj, "m:state/m:name"),
        "importance_name": importance_raw,
        "importance": importance_level(importance_raw),
    }


def parse_tasks(root: ET.Element) -> list[dict[str, Any]]:
    objects = list(root.findall(".//m:items/m:object", NS))
    if not objects:
        objects = list(root.findall(".//m:objects", NS))
    rows = [task_row(obj) for obj in objects]
    return [row for row in rows if row["id"]]


def find_user(config: DokConfig, name: str, *, timeout: float | None = None) -> dict[str, str]:
    fio = name.strip()
    if not fio:
        raise ValueError("Пустое ФИО пользователя ДО")
    root = execute_dm(
        config,
        '<dm:request xsi:type="dm:DMGetObjectListRequest">'
        "<dm:type>DMUser</dm:type>"
        "<dm:query>"
        f"{condition('name', string_value(fio))}"
        "<dm:limit>5</dm:limit>"
        "</dm:query>"
        "</dm:request>",
        timeout=timeout or max(config.timeout, 30.0),
    )
    users = parse_users(root)
    if not users:
        raise ValueError(f"Пользователь ДО не найден: «{fio}»")
    for item in users:
        if normalize_person(item.get("name") or "") == normalize_person(fio):
            return item
    for item in users:
        if person_names_match(fio, str(item.get("name") or "")):
            return item
    return users[0]


def parse_soap_datetime(value: str | None) -> datetime | None:
    text = str(value or "").strip()
    if not text or text.startswith(EMPTY_DATE_PREFIX):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "")[:19])
    except ValueError:
        return None


def is_today_or_overdue(
    row: dict[str, Any],
    *,
    today: date | None = None,
) -> bool:
    """Open task due today / earlier, or without due but started today."""
    if row.get("executed") or row.get("done"):
        return False
    day = today or date.today()
    due = parse_soap_datetime(str(row.get("due") or row.get("due_at") or ""))
    if due is not None:
        return due.date() <= day
    began = parse_soap_datetime(str(row.get("begin") or row.get("created_at") or ""))
    return began is not None and began.date() == day


def list_open_tasks(
    config: DokConfig,
    since: datetime | None,
    *,
    timeout: float,
    only_open: bool = True,
    user: dict[str, str] | None = None,
    limit: int = 500,
    filter_mode: Literal["byUser", "performer"] | None = "byUser",
    due_to: datetime | None = None,
) -> list[dict[str, Any]]:
    filters = [condition("withExecuted", bool_value(not only_open))]
    if since is not None:
        filters.append(condition("beginDate", datetime_value(since), ">="))
    if due_to is not None:
        filters.append(condition("dueDate", datetime_value(due_to), "<="))
    if user and user.get("id") and filter_mode == "byUser":
        filters.append(
            condition("byUser", object_id_value(user["id"], user.get("type") or "DMUser"))
        )
    elif user and user.get("id") and filter_mode == "performer":
        filters.append(condition("performer", performer_value(user)))

    # columnSet строго из полей, которые эта база отдаёт быстро: лишнее имя
    # (например importance) заставляет ДО молчать до таймаута.
    columns = [
        "name",
        "performer",
        "author",
        "beginDate",
        "dueDate",
        "executed",
        "description",
        "target",
    ]
    root = execute_dm(
        config,
        '<dm:request xsi:type="dm:DMGetObjectListRequest">'
        "<dm:type>DMBusinessProcessTask</dm:type>"
        "<dm:query>"
        f"{''.join(filters)}"
        f"<dm:limit>{max(1, min(int(limit), 500))}</dm:limit>"
        + "".join(f"<dm:columnSet>{name}</dm:columnSet>" for name in columns)
        + "</dm:query>"
        "</dm:request>",
        timeout=timeout,
    )
    rows = parse_tasks(root)
    if only_open:
        return [row for row in rows if not row["executed"]]
    return rows


def retrieve_tasks(config: DokConfig, task_ids: list[str], *, timeout: float) -> list[dict[str, Any]]:
    if not task_ids:
        return []
    ids_xml = "".join(
        "<dm:objectIds>"
        f"<dm:id>{xml_escape(task_id)}</dm:id>"
        "<dm:type>DMBusinessProcessTask</dm:type>"
        "</dm:objectIds>"
        for task_id in task_ids
    )
    root = execute_dm(
        config,
        f'<dm:request xsi:type="dm:DMRetrieveRequest">{ids_xml}</dm:request>',
        timeout=timeout,
    )
    return parse_tasks(root)


def business_process_id_for_task(config: DokConfig, task_id: str, *, timeout: float) -> str:
    """УИД бизнес-процесса задачи ДО. TaskPatch закрывает процесс, не карточку задачи."""
    task_id = str(task_id or "").strip()
    if not task_id:
        return ""
    ids_xml = (
        "<dm:objectIds>"
        f"<dm:id>{xml_escape(task_id)}</dm:id>"
        "<dm:type>DMBusinessProcessTask</dm:type>"
        "</dm:objectIds>"
    )
    root = execute_dm(
        config,
        f'<dm:request xsi:type="dm:DMRetrieveRequest">{ids_xml}</dm:request>',
        timeout=timeout,
    )

    def local_name(tag: str) -> str:
        return tag.split("}")[-1]

    for node in root.iter():
        if local_name(node.tag) not in {"businessProcess", "parentBusinessProcess"}:
            continue
        for child in node.iter():
            if local_name(child.tag) != "id":
                continue
            text = (child.text or "").strip()
            if text and text.casefold() != task_id.casefold():
                return text
    tags = sorted({local_name(node.tag) for node in root.iter()})
    logger.info("TaskPatch: в карточке %s нет УИД процесса, теги=%s", task_id, ",".join(tags)[:400])
    return ""


def _object_xml(node: ET.Element, *, tag: str = "") -> str:
    """Элемент ответа ДО обратно в XML запроса: префиксы dm/xsi и xsi:type через dm."""
    ET.register_namespace("dm", DM_NS)
    ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
    clone = ET.fromstring(ET.tostring(node, encoding="unicode"))
    if tag:
        clone.tag = f"{{{DM_NS}}}{tag}"
    for item in clone.iter():
        type_name = item.attrib.get(XSI_TYPE)
        if type_name:
            item.set(XSI_TYPE, f"dm:{type_name.split(':')[-1]}")
    return ET.tostring(clone, encoding="unicode")


def _task_ids_xml(task_id: str) -> str:
    return (
        "<dm:objectIds>"
        f"<dm:id>{xml_escape(task_id)}</dm:id>"
        "<dm:type>DMBusinessProcessTask</dm:type>"
        "</dm:objectIds>"
    )


def _retrieve_task_node(config: DokConfig, task_id: str, *, timeout: float) -> ET.Element:
    root = execute_dm(
        config,
        f'<dm:request xsi:type="dm:DMRetrieveRequest">{_task_ids_xml(task_id)}</dm:request>',
        timeout=timeout,
    )
    node = root.find(".//m:objects", NS)
    if node is None:
        node = root.find(".//m:items/m:object", NS)
    if node is None:
        raise RuntimeError("Документооборот не вернул карточку задачи")
    return node


def retrieve_task_card(config: DokConfig, task_id: str, *, timeout: float) -> dict[str, Any]:
    return task_row(_retrieve_task_node(config, task_id, timeout=timeout))


def open_tasks_for_target(
    config: DokConfig,
    target_id: str,
    target_type: str,
    *,
    timeout: float,
) -> list[dict[str, Any]]:
    """Незавершённые задачи по документу. Доработка создаёт задачу с новым УИД."""
    target_id = str(target_id or "").strip()
    target_type = str(target_type or "").strip()
    if not target_id:
        return []
    def request(filters: list[str]) -> list[dict[str, Any]]:
        root = execute_dm(
            config,
            '<dm:request xsi:type="dm:DMGetObjectListRequest">'
            "<dm:type>DMBusinessProcessTask</dm:type>"
            "<dm:query>"
            f"{''.join(filters)}"
            "<dm:limit>500</dm:limit>"
            "<dm:columnSet>name</dm:columnSet>"
            "<dm:columnSet>performer</dm:columnSet>"
            "<dm:columnSet>author</dm:columnSet>"
            "<dm:columnSet>beginDate</dm:columnSet>"
            "<dm:columnSet>dueDate</dm:columnSet>"
            "<dm:columnSet>executed</dm:columnSet>"
            "<dm:columnSet>description</dm:columnSet>"
            "<dm:columnSet>businessProcessStep</dm:columnSet>"
            "<dm:columnSet>target</dm:columnSet>"
            "</dm:query>"
            "</dm:request>",
            timeout=timeout,
        )
        # Эта база игнорирует часть условий, поэтому предмет проверяем сами.
        return [
            row
            for row in parse_tasks(root)
            if not row["executed"] and row["target_id"].casefold() == target_id.casefold()
        ]

    open_filter = condition("withExecuted", bool_value(False))
    if not target_type:
        return request([open_filter])
    try:
        return request([open_filter, condition("target", object_id_value(target_id, target_type))])
    except RuntimeError as exc:
        logger.warning("Фильтр по предмету %s не принят: %s", target_id, str(exc)[:200])
        return request([open_filter])


def accept_task(config: DokConfig, task: ET.Element, *, timeout: float) -> None:
    """Принять задачу к исполнению. Непринятую задачу ДО не даёт выполнить.

    Передаём карточку целиком: XDTO проверяет структуру DMBusinessProcessTask,
    заглушка из одного objectID не проходит проверку.
    """
    execute_dm(
        config,
        '<dm:request xsi:type="dm:DMAcceptTasksRequest">'
        f'{_object_xml(task, tag="tasks")}'
        "</dm:request>",
        timeout=timeout,
    )


def is_object_locked_error(text: str) -> bool:
    """Пессимистическая блокировка объекта в 1С (часто своей же прошлой веб-сессией)."""
    return bool(
        re.search(
            r"уже\s+заблокирован|ЗаблокироватьДанныеДляРедактирования|Ошибка\s+блокировки",
            text or "",
            re.I,
        )
    )


def _apply_execution_fields(
    node: ET.Element, *, mark: str, comment: str, accept: bool
) -> None:
    """Готовит карточку задачи к завершению: приём (при необходимости), executed и пометка."""
    if accept:
        accepted = node.find("m:accepted", NS)
        if accepted is not None:
            accepted.text = "true"
    executed = node.find("m:executed", NS)
    if executed is None:
        raise RuntimeError("В карточке задачи нет признака исполнения")
    executed.text = "true"
    # Без пометки исполнения ДО принимает объект, но задачу не завершает.
    mark_node = node.find("m:executionMark", NS)
    if mark_node is None:
        mark_node = ET.Element(f"{{{DM_NS}}}executionMark")
        node.insert(list(node).index(executed) + 1, mark_node)
    mark_node.text = mark
    if comment:
        note = node.find("m:executionComment", NS)
        if note is None:
            note = ET.SubElement(node, f"{{{DM_NS}}}executionComment")
        note.text = comment


def _update_task_with_retry(
    config: DokConfig,
    node: ET.Element,
    *,
    timeout: float,
    attempts: int = 4,
    delay: float = 3.0,
) -> ET.Element:
    """DMUpdateRequest с повтором, если объект временно заблокирован веб-сессией 1С."""
    last: RuntimeError | None = None
    for attempt in range(1, attempts + 1):
        try:
            return execute_dm(
                config,
                f'<dm:request xsi:type="dm:DMUpdateRequest">{_object_xml(node)}</dm:request>',
                timeout=timeout,
            )
        except RuntimeError as exc:
            last = exc
            if is_object_locked_error(str(exc)) and attempt < attempts:
                logger.warning(
                    "Задача заблокирована веб-сессией 1С, повтор %s/%s через %.0f c: %s",
                    attempt,
                    attempts,
                    delay,
                    str(exc)[:200],
                )
                time.sleep(delay)
                continue
            raise
    assert last is not None
    raise last


def mark_task_executed(
    config: DokConfig,
    task_id: str,
    *,
    timeout: float,
    comment: str = "",
    mark: str = "ExecutedPositive",
) -> dict[str, Any]:
    """Завершение задачи: executed = true и executionMark (результат: исполнено, согласовано, отказ…)."""
    task_id = str(task_id or "").strip()
    if not task_id:
        raise RuntimeError("Не указан task_id")
    node = _retrieve_task_node(config, task_id, timeout=timeout)
    logger.info(
        "Задача %s до отметки: executed=%s, executionMark=%s, accepted=%s, шаг=%s",
        task_id,
        xml_text(node, "m:executed") or "—",
        xml_text(node, "m:executionMark") or "—",
        xml_text(node, "m:accepted") or "—",
        xml_text(node, "m:businessProcessStep") or "—",
    )
    already_accepted = xml_text(node, "m:accepted") == "true"

    # Приём и исполнение — одним DMUpdateRequest в одной веб-сессии 1С.
    # Раздельные запросы открывают две WS-сессии: первая (приём) держит
    # блокировку объекта, вторая (исполнение) падает «Объект уже заблокирован».
    _apply_execution_fields(node, mark=mark, comment=comment, accept=not already_accepted)
    update = _update_task_with_retry(config, node, timeout=timeout)

    if (
        not already_accepted
        and xml_text(update.find(".//m:objects", NS), "m:executed") != "true"
    ):
        # Маршрут потребовал формального приёма задачи отдельным запросом.
        logger.info("Задача %s не завершилась совмещённым приёмом, принимаю отдельно", task_id)
        node = _retrieve_task_node(config, task_id, timeout=timeout)
        if xml_text(node, "m:executed") != "true":
            try:
                accept_task(config, node, timeout=timeout)
            except RuntimeError as exc:
                logger.warning("Задача %s не принята к исполнению: %s", task_id, str(exc)[:300])
            node = _retrieve_task_node(config, task_id, timeout=timeout)
            _apply_execution_fields(node, mark=mark, comment=comment, accept=False)
            update = _update_task_with_retry(config, node, timeout=timeout)

    updated = update.find(".//m:objects", NS)
    logger.info(
        "Задача %s после DMUpdateRequest: executed=%s, executionMark=%s",
        task_id,
        xml_text(updated, "m:executed") or "—",
        xml_text(updated, "m:executionMark") or "—",
    )
    rows = parse_tasks(update)
    return rows[0] if rows else {"id": task_id, "executed": True}


def dm_request_type_names(config: DokConfig, *, timeout: float) -> list[str]:
    """Имена запросов DM из WSDL. Нужны, когда сервис не знает наш xsi:type."""
    url = f"http://{config.server}:{config.port}{config.base_path}/ws/dm.1cws?wsdl"
    request = Request(url, method="GET", headers={"Authorization": config.auth_header()})
    try:
        with urlopen(request, timeout=timeout) as response:
            text = decode_body(response.read())
    except (HTTPError, URLError, TimeoutError) as error:
        raise RuntimeError(f"WSDL документооборота недоступен: {error}") from error
    names = {match for match in re.findall(r'name="(DM\w*Request)"', text)}
    path = _cache_dir() / "dm_wsdl.xml"
    path.write_text(text, encoding="utf-8")
    logger.info("dok_soap WSDL сохранён в %s, запросов=%s", path, len(names))
    return sorted(names)


ROLE_EXECUTOR = "executor"
ROLE_AUTHOR = "author"
ROLE_BOTH = "both"
# Задача другого сотрудника, которую пользователь ведёт за него (замещение / помощник).
ROLE_DELEGATE = "delegate"

SOURCE_INBOX = "документооборот"
SOURCE_FROM_ME = "документооборот (от меня)"
CHANNEL_SOAP = "soap"


def normalize_person(value: str) -> str:
    return " ".join(value.lower().replace("ё", "е").split())


def _surname_and_initials(key: str) -> tuple[str, list[str]] | None:
    parts = key.split()
    if len(parts) < 2:
        return None
    surname = parts[0]
    tail = " ".join(parts[1:])
    if "." not in tail:
        return None
    initials: list[str] = []
    for chunk in tail.replace(".", " ").split():
        letter = chunk.strip()
        if letter:
            initials.append(letter[0])
    if not initials:
        return None
    return surname, initials


def _initials_match_name_parts(initials: list[str], name_parts: list[str]) -> bool:
    if not initials or not name_parts:
        return False
    if len(initials) == 1:
        return initials[0] == name_parts[0][0]
    needed = min(len(initials), len(name_parts))
    return all(initials[index] == name_parts[index][0] for index in range(needed))


def person_names_match(actor: str, candidate: str) -> bool:
    """Session FIO vs author/performer from SOAP (full name, initials, ё/е)."""
    actor_key = normalize_person(actor)
    cand_key = normalize_person(candidate)
    if not actor_key or not cand_key:
        return False
    if actor_key == cand_key:
        return True
    actor_parts = actor_key.split()
    cand_parts = cand_key.split()
    if len(actor_parts) >= 2 and len(cand_parts) >= 2:
        if actor_parts[0] == cand_parts[0] and actor_parts[1] == cand_parts[1]:
            return True
    actor_init = _surname_and_initials(actor_key)
    cand_init = _surname_and_initials(cand_key)
    if actor_init and len(cand_parts) >= 2:
        surname, initials = actor_init
        if surname == cand_parts[0] and _initials_match_name_parts(initials, cand_parts[1:]):
            return True
    if cand_init and len(actor_parts) >= 2:
        surname, initials = cand_init
        if surname == actor_parts[0] and _initials_match_name_parts(initials, actor_parts[1:]):
            return True
    if len(actor_key) >= 10 and len(cand_key) >= 10:
        if actor_key.startswith(cand_key) or cand_key.startswith(actor_key):
            return True
    return False


person_matches = person_names_match


def task_role_for_user(row: dict[str, Any], user_fio: str) -> str | None:
    """executor / author / both when the dump row belongs to the session FIO."""
    mine = (user_fio or "").strip()
    if not mine:
        return None
    is_performer = person_names_match(mine, str(row.get("performer") or ""))
    is_author = person_names_match(mine, str(row.get("author") or ""))
    if is_performer and is_author:
        return ROLE_BOTH
    if is_performer:
        return ROLE_EXECUTOR
    if is_author:
        return ROLE_AUTHOR
    return None


def source_for_role(role: str) -> str:
    if role in {ROLE_AUTHOR, ROLE_BOTH}:
        return SOURCE_FROM_ME
    return SOURCE_INBOX


def parse_delegate_fios(value: Any) -> list[str]:
    """ФИО тех, за кого пользователь работает (замещение / помощник): список или строка через , ; перевод строки."""
    items = value if isinstance(value, (list, tuple)) else re.split(r"[,;\n]+", str(value or ""))
    out: list[str] = []
    for item in items:
        name = " ".join(str(item or "").split())
        if name and name.casefold() not in {existing.casefold() for existing in out}:
            out.append(name)
    return out


_PROBE_OK_TTL_SEC = 12 * 3600.0
_PROBE_FAIL_TTL_SEC = 1800.0
_PROBE_TIMEOUT_SEC = 30.0
# Больше стольких строк или чужих исполнителей — сервер фильтр byUser не применил.
_PROBE_MAX_ROWS = 480
_PROBE_MAX_DELEGATES = 5


def _probe_path(user_fio: str) -> Path:
    digest = hashlib.sha256(normalize_person(user_fio).encode("utf-8")).hexdigest()[:32]
    folder = _cache_dir() / "delegates"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{digest}.json"


def read_delegate_probe(user_fio: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_probe_path(user_fio).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def probe_by_user_delegates(config: DokConfig, user_fio: str) -> dict[str, Any]:
    """Спрашивает ДО «задачи пользователя» (byUser). Если сервер фильтр выполнил,
    чужие исполнители в ответе — те, за кого пользователь работает (замещение / помощник)."""
    cached = read_delegate_probe(user_fio)
    if cached:
        ttl = _PROBE_OK_TTL_SEC if cached.get("status") in {"ok", "ignored"} else _PROBE_FAIL_TTL_SEC
        if time.time() - float(cached.get("checked_at") or 0) < ttl:
            return cached
    started = time.perf_counter()
    result: dict[str, Any]
    try:
        user = find_user(config, user_fio)
        rows = list_open_tasks(
            config,
            None,
            timeout=_PROBE_TIMEOUT_SEC,
            user=user,
            limit=_PROBE_MAX_ROWS,
            filter_mode="byUser",
        )
    except (RuntimeError, ValueError) as exc:
        text = str(exc)
        status = "ignored" if _is_timeout_reason(text) else "error"
        result = {"status": status, "delegates": [], "detail": text[:300]}
    else:
        others: dict[str, int] = {}
        for row in rows:
            performer = " ".join(str(row.get("performer") or "").split())
            if not performer or person_names_match(user_fio, performer):
                continue
            if person_names_match(user_fio, str(row.get("author") or "")):
                continue
            others[performer] = others.get(performer, 0) + 1
        ignored = len(rows) >= _PROBE_MAX_ROWS or len(others) > _PROBE_MAX_DELEGATES
        result = {
            "status": "ignored" if ignored else "ok",
            "delegates": [] if ignored else sorted(others),
            "raw": len(rows),
        }
    result["checked_at"] = time.time()
    logger.info(
        "dok_soap byUser probe fio=%s status=%s delegates=%s raw=%s in %.1fs",
        user_fio,
        result["status"],
        result.get("delegates"),
        result.get("raw"),
        time.perf_counter() - started,
    )
    try:
        _probe_path(user_fio).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        logger.warning("dok_soap probe cache write failed: %s", exc)
    return result


def known_delegates(user_fio: str, extra: Any = None) -> list[str]:
    """Проба byUser из кеша + ФИО из настроек пользователя."""
    probe = read_delegate_probe(user_fio) or {}
    names = [*parse_delegate_fios(extra), *parse_delegate_fios(probe.get("delegates") or [])]
    return [name for name in parse_delegate_fios(names) if not person_names_match(user_fio, name)]


def _filter_ignored(rows: list[dict[str, Any]], user_name: str) -> bool:
    mine = normalize_person(user_name)
    others = {
        normalize_person(str(row.get("performer") or ""))
        for row in rows
        if normalize_person(str(row.get("performer") or "")) not in {"", mine}
    }
    return len(others) >= 3


def fetch_open_dump(
    config: DokConfig,
    *,
    only_open: bool = True,
    since: datetime | None = None,
) -> dict[str, Any]:
    """Общий список открытых задач. Без человека: эта база часто не режет byUser и limit.

    since ограничивает beginDate, чтобы не выгружать всю историю.
    """
    started = time.perf_counter()
    timeout = max(float(config.timeout), _DEFAULT_LIST_TIMEOUT_SEC)
    logger.info("dok_soap dump start since=%s", since.date().isoformat() if since else "-")
    from app.services.upstream_error_log import record

    since_label = since.date().isoformat() if since else "-"
    record(f"SOAP dump start timeout={int(timeout)}s since={since_label} {config.soap_url()}")
    try:
        rows = list_open_tasks(
            config,
            since,
            timeout=timeout,
            only_open=only_open,
            user=None,
            limit=500,
            filter_mode=None,
            due_to=None,
        )
    except Exception as exc:
        record(
            f"SOAP dump FAIL in {time.perf_counter() - started:.1f}s "
            f"{type(exc).__name__}: {exc}"
        )
        raise
    elapsed = time.perf_counter() - started
    record(f"SOAP dump done in {elapsed:.1f}s raw={len(rows)} since={since_label}")
    logger.info("dok_soap dump list=%.1fs raw=%s since=%s", elapsed, len(rows), since_label)
    return {
        "kind": _OPEN_DUMP_KIND,
        "endpoint": config.soap_url(),
        "only_open": only_open,
        "count": len(rows),
        "rows": rows,
    }


def fetch_scoped_open_tasks(
    config: DokConfig,
    user_fio: str,
    *,
    only_open: bool,
    since: datetime | None,
    due_to: datetime | None,
) -> tuple[str, list[dict[str, Any]]] | None:
    """Список задач одного человека.

    ('user', rows) — сервер применил фильтр, строк немного.
    ('all', rows) — в ответе общий список, его можно кешировать как выгрузку.
    None — запрос не удался, нужна отдельная общая выгрузка.
    Повторный общий запрос после успешного ответа не делаем.
    """
    timeout = max(float(config.timeout), _DEFAULT_LIST_TIMEOUT_SEC)
    try:
        user = find_user(config, user_fio, timeout=min(timeout, _LOGIN_CHECK_TIMEOUT_SEC))
    except (RuntimeError, ValueError) as exc:
        logger.info("dok_soap scoped user lookup skipped: %s", str(exc)[:200])
        return None
    last_error: RuntimeError | None = None
    for mode in ("byUser", "performer"):
        try:
            rows = list_open_tasks(
                config,
                since,
                timeout=timeout,
                only_open=only_open,
                user=user,
                limit=200,
                filter_mode=mode,
                due_to=due_to,
            )
        except RuntimeError as exc:
            last_error = exc
            if _is_timeout_reason(exc) or "нет связи" in str(exc).lower():
                raise
            continue
        # Маленький список — это срез человека, даже если в нём чужие исполнители
        # (замещение). Общим кешем он не становится: иначе один сотрудник
        # затрёт выгрузку для остальных. Общий список узнаём по объёму.
        unfiltered = len(rows) >= _PROBE_MAX_ROWS
        logger.info(
            "dok_soap scoped mode=%s raw=%s filtered=%s",
            mode,
            len(rows),
            not unfiltered,
        )
        if unfiltered:
            return "all", rows
        if rows:
            return "user", rows
    if last_error is not None:
        logger.info("dok_soap scoped failed: %s", str(last_error)[:200])
    return ("user", []) if last_error is None else None


def fetch_user_closed_tasks(
    user_fio: str,
    *,
    date_from: datetime,
    date_to: datetime | None = None,
    env_file: str | None = None,
    username: str | None = None,
    password: str | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Исполненные задачи пользователя за период.

    Полная выгрузка с withExecuted идёт минутами, поэтому список запрашивается
    с границами по beginDate и dueDate и без кеша дампа.
    """
    config = load_config(env_file=env_file, username=username, password=password)
    user: dict[str, str] | None = None
    try:
        user = find_user(config, user_fio)
    except (RuntimeError, ValueError, OSError) as exc:
        logger.warning("dok_soap closed: user lookup failed: %s", str(exc)[:200])
    started = time.perf_counter()
    rows = list_open_tasks(
        config,
        date_from,
        timeout=max(float(config.timeout), 120.0),
        only_open=False,
        user=user,
        limit=limit,
        filter_mode="byUser" if user else None,
        due_to=date_to,
    )
    logger.info(
        "dok_soap closed list=%.1fs raw=%s fio=%s",
        time.perf_counter() - started,
        len(rows),
        user_fio,
    )
    sliced = slice_dump_for_user({"endpoint": config.soap_url(), "rows": rows}, user_fio)
    executed = [row for row in sliced["rows"] if row.get("executed")]
    return {
        "endpoint": config.soap_url(),
        "user_fio": user_fio,
        "since": date_from.date().isoformat(),
        "count": len(executed),
        "rows": executed,
        "dump_count": len(rows),
    }


def _dump_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("rows")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def _is_shareable_dump(payload: dict[str, Any]) -> bool:
    """Чужой сеанс может взять только общий список, не срез одного человека."""
    return payload.get("kind") != "user_inbox"


def _is_open_dump(payload: dict[str, Any]) -> bool:
    """Полный список текущих задач, а не срез периода с уже исполненными."""
    if payload.get("only_open") is False:
        return False
    kind = payload.get("kind")
    return kind in {None, "", _OPEN_DUMP_KIND}


def _dump_row_id(row: dict[str, Any]) -> str:
    return str(row.get("id") or row.get("number") or "").strip()


def _open_dump_snapshots() -> list[tuple[float, list[dict[str, Any]]]]:
    """Снимки открытого ящика по времени выгрузки, от старого к новому."""
    directory = _cache_dir()
    snapshots: list[tuple[float, list[dict[str, Any]]]] = []
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        payload = data.get("payload")
        if not isinstance(payload, dict) or not _is_open_dump(payload):
            continue
        snapshots.append((float(data.get("fetched_at") or 0), _dump_rows(payload)))
    snapshots.sort(key=lambda item: item[0])
    return snapshots


def read_cached_dump_rows() -> tuple[list[dict[str, Any]], bool]:
    """Текущие задачи из самой свежей выгрузки. Сеть не вызываем.

    Старый снимок не подмешиваем в открытые: после переноса срока или исполнения
    задача уходит из нового списка «Задачи мне», а в прежнем файле ещё числится открытой.
    Второй флаг — есть ли в выбранном снимке выполненные задачи.
    """
    snapshots = _open_dump_snapshots()
    if not snapshots:
        return [], False
    rows = [dict(row) for row in snapshots[-1][1]]
    includes_completed = bool(any(row.get("executed") for row in rows))
    return rows, includes_completed


def read_cached_left_inbox_rows() -> list[dict[str, Any]]:
    """Задачи, которые были в прошлом снимке и уже не в текущем ящике.

    В 1С их нет в «Задачи мне»: срок перенесли и закрыли старую карточку
    либо задачу исполнили. Для расчёта это выполненные, не просроченные.
    """
    snapshots = _open_dump_snapshots()
    if len(snapshots) < 2:
        return []
    current_ids = {_dump_row_id(row) for row in snapshots[-1][1]}
    current_ids.discard("")
    left: dict[str, dict[str, Any]] = {}
    for _fetched_at, rows in reversed(snapshots[:-1]):
        for row in rows:
            key = _dump_row_id(row)
            if not key or key in current_ids or key in left:
                continue
            item = dict(row)
            item["executed"] = True
            left[key] = item
    return list(left.values())


def fetch_performer_period_rows(
    performer: str,
    date_from: date,
    date_to: date,
    *,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Задачи исполнителя за период, включая выполненные. Ответ кладём в тот же кэш."""
    name = str(performer or "").strip()
    if not name:
        return []
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    config = load_config()
    key = (
        f"period|{config.soap_url()}|{date_from.isoformat()}|{date_to.isoformat()}|"
        f"{normalize_person(name)}|executed"
    )
    lock = _lock_for(key)
    with lock:
        if not force_refresh:
            hit = _cache_entry(key)
            if hit:
                fetched_at, payload = hit
                if time.time() - fetched_at < _cache_ttl_sec():
                    return [dict(row) for row in _dump_rows(payload)]
        user = find_user(config, name)
        since = datetime.combine(date_from, datetime.min.time())
        finish = datetime.combine(date_to, datetime.max.time()).replace(microsecond=0)
        timeout = min(max(float(config.timeout), 30.0), 90.0)
        listed = list_open_tasks(
            config,
            since,
            timeout=timeout,
            only_open=False,
            user=user,
            limit=0,
            filter_mode="performer",
        )
        kept: list[dict[str, Any]] = []
        for row in listed:
            began = parse_soap_datetime(str(row.get("begin") or ""))
            if began is None or began > finish:
                continue
            if not person_matches(str(row.get("performer") or ""), name):
                continue
            kept.append(dict(row))
        _store_cache(
            key,
            {
                "endpoint": config.soap_url(),
                "only_open": False,
                "count": len(kept),
                "rows": kept,
            },
        )
        return kept


def task_dedup_key(row: dict[str, Any]) -> str:
    """Stable identity for SOAP dump rows (1C may repeat the same task)."""
    for field in ("id", "number"):
        value = str(row.get(field) or "").strip()
        if value:
            return f"id:{value.casefold()}"
    desc = " ".join(str(row.get("description") or row.get("target") or row.get("name") or "").split())
    due = str(row.get("due") or "").strip()[:10]
    author = normalize_person(str(row.get("author") or ""))
    performer = normalize_person(str(row.get("performer") or ""))
    if desc or due:
        return f"sig:{author}|{performer}|{desc.casefold()}|{due}"
    return ""


def slice_dump_for_user(
    dump: dict[str, Any],
    user_fio: str,
    *,
    today_and_overdue: bool = False,
    delegate_fios: list[str] | None = None,
) -> dict[str, Any]:
    today = date.today()
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    delegates = delegate_fios or []
    for row in _dump_rows(dump):
        role = task_role_for_user(row, user_fio)
        on_behalf_of = ""
        if role is None and delegates:
            performer = str(row.get("performer") or "")
            if any(person_names_match(name, performer) for name in delegates):
                role = ROLE_DELEGATE
                on_behalf_of = performer
        if role is None:
            continue
        key = task_dedup_key(row)
        if key:
            if key in seen:
                continue
            seen.add(key)
        tagged = dict(row)
        tagged["role"] = role
        if on_behalf_of:
            tagged["on_behalf_of"] = on_behalf_of
        rows.append(tagged)
    if today_and_overdue:
        rows = [row for row in rows if is_today_or_overdue(row, today=today)]
    return {
        "endpoint": str(dump.get("endpoint") or ""),
        "user_ref": "",
        "user_fio": user_fio,
        "since": today.isoformat() if today_and_overdue else "",
        "count": len(rows),
        "rows": rows,
        "dump_count": len(_dump_rows(dump)),
    }


def fetch_inbox(
    config: DokConfig,
    user_fio: str,
    *,
    since_days: int,
    only_open: bool = True,
    retrieve: bool = True,
    today_and_overdue: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    user = find_user(config, user_fio)
    found_user_at = time.perf_counter()
    today = date.today()
    since = None if today_and_overdue else datetime.now() - timedelta(days=max(int(since_days), 1))
    due_to = (
        datetime.combine(today, datetime.max.time()).replace(microsecond=0)
        if today_and_overdue
        else None
    )
    timeout = max(float(config.timeout), _DEFAULT_LIST_TIMEOUT_SEC)
    raw: list[dict[str, Any]] = []
    last_error: RuntimeError | None = None
    used_mode = ""

    def _list(mode: str, due: datetime | None) -> list[dict[str, Any]]:
        return list_open_tasks(
            config,
            since,
            timeout=timeout,
            only_open=only_open,
            user=user,
            limit=80,
            filter_mode=mode,
            due_to=due,
        )

    logger.info(
        "dok_soap inbox start fio=%s scope=%s",
        user.get("name") or user_fio,
        "today_overdue" if today_and_overdue else "period",
    )
    for mode in ("byUser", "performer"):
        try:
            raw = _list(mode, due_to)
        except RuntimeError as error:
            last_error = error
            text = str(error)
            if _is_timeout_reason(text) or "нет связи" in text.lower():
                raise
            if due_to is not None:
                try:
                    raw = _list(mode, None)
                except RuntimeError as retry_error:
                    last_error = retry_error
                    if _is_timeout_reason(str(retry_error)) or "нет связи" in str(retry_error).lower():
                        raise
                    continue
            else:
                continue
        used_mode = mode
        if _filter_ignored(raw, user["name"]):
            logger.info(
                "dok_soap %s ignored server filter, keep dump raw=%s and filter in Python",
                mode,
                len(raw),
            )
        break
    if not used_mode:
        if last_error is not None:
            raise last_error
        raise RuntimeError("Документооборот SOAP: не удалось отобрать задачи исполнителя")
    listed_at = time.perf_counter()
    rows = [row for row in raw if task_role_for_user(row, user["name"])]
    if today_and_overdue:
        rows = [row for row in rows if is_today_or_overdue(row, today=today)]
    if rows and retrieve:
        details = {
            row["id"]: row
            for row in retrieve_tasks(
                config, [row["id"] for row in rows], timeout=min(timeout, 20.0)
            )
        }
        rows = [details.get(row["id"], row) for row in rows]
    logger.info(
        "dok_soap inbox user=%.1fs list=%.1fs mode=%s scope=%s raw=%s kept=%s",
        found_user_at - started,
        listed_at - found_user_at,
        used_mode,
        "today_overdue" if today_and_overdue else "period",
        len(raw),
        len(rows),
    )
    return {
        "endpoint": config.soap_url(),
        "user_ref": user["id"],
        "user_fio": user["name"],
        "since": today.isoformat() if today_and_overdue else since.strftime("%Y-%m-%d") if since else "",
        "count": len(rows),
        "rows": rows,
    }


def fetch_user_inbox_tasks(
    user_fio: str,
    since_days: int = 90,
    *,
    env_file: str | None = None,
    username: str | None = None,
    password: str | None = None,
    only_open: bool = True,
    retrieve: bool = False,
    today_and_overdue: bool = False,
    force_refresh: bool = False,
    delegate_fios: Any = None,
) -> dict[str, Any]:
    """Public API for inbox SOAP (used by dump script and onec.docflow_tasks).

    Сначала один запрос с фильтром по человеку и границей даты. Если сервер
    его проигнорировал и вернул общий список — кешируем его и режем по ФИО.
    Второй такой же запрос не запускаем. Срез одного человека в общий кеш не кладём.
    Задачи тех, за кого пользователь работает, добавляются с ролью delegate:
    из пробы byUser под сессией пользователя и из списка в его настройках.
    """
    try:
        endpoint = load_config(env_file=env_file, username=username, password=password).soap_url()
    except (RuntimeError, ValueError, OSError):
        endpoint = "http://192.168.2.229:81/doc/ws/dm.1cws"
    key = _dump_cache_key(
        endpoint,
        only_open,
        soap_user=(username or "").strip(),
        soap_secret=(password or "").strip(),
    )
    lock = _lock_for(key)

    def _drop_executed_rows(payload: dict[str, Any]) -> dict[str, Any]:
        # Полная выгрузка идёт минуты и в кеше живёт часами; исполненное
        # с тех пор отсеиваем точечной проверкой задач этого пользователя.
        ids = [str(row.get("id") or "") for row in payload["rows"] if row.get("id")][:200]
        try:
            config = load_config(env_file=env_file, username=username, password=password)
            cards = retrieve_tasks(config, ids, timeout=30.0)
        except Exception as exc:  # noqa: BLE001 — список показываем и без проверки
            logger.warning("dok_soap executed check failed: %s", str(exc)[:200])
            return payload
        done = {str(card["id"]).casefold() for card in cards if card.get("executed")}
        if not done:
            return payload
        rows = [row for row in payload["rows"] if str(row.get("id") or "").casefold() not in done]
        logger.info("dok_soap executed check dropped=%s", len(payload["rows"]) - len(rows))
        return {**payload, "rows": rows, "count": len(rows)}

    def _delegates(*, live: bool) -> list[str]:
        if live and username and password:
            try:
                probe_by_user_delegates(
                    load_config(env_file=env_file, username=username, password=password), user_fio
                )
            except Exception as exc:  # noqa: BLE001 — без пробы показываем свои задачи
                logger.warning("dok_soap byUser probe failed: %s", str(exc)[:200])
        return known_delegates(user_fio, delegate_fios)

    def _serve(dump: dict[str, Any], *, cached: bool, fetched_at: float) -> dict[str, Any]:
        payload = slice_dump_for_user(
            dump,
            user_fio,
            today_and_overdue=today_and_overdue,
            delegate_fios=_delegates(live=cached),
        )
        if retrieve and payload["rows"]:
            try:
                config = load_config(env_file=env_file, username=username, password=password)
                details = {
                    row["id"]: row
                    for row in retrieve_tasks(
                        config,
                        [str(row.get("id") or "") for row in payload["rows"] if row.get("id")],
                        timeout=min(max(float(config.timeout), 20.0), 20.0),
                    )
                }
                payload["rows"] = [details.get(row.get("id"), row) for row in payload["rows"]]
            except Exception:
                logger.warning("dok_soap retrieve after dump slice failed")
        elif only_open and cached and payload["rows"]:
            payload = _drop_executed_rows(payload)
        logger.info(
            "dok_soap slice fio=%s cached=%s dump=%s kept=%s",
            user_fio,
            cached,
            payload.get("dump_count"),
            payload.get("count"),
        )
        return _with_cache_meta(payload, cached=cached, fetched_at=fetched_at)

    # Выгрузка идёт минутами под общей блокировкой: пока запрос ждал очереди,
    # её мог обновить сосед — тогда второй раз ДО не дёргаем.
    requested_at = time.time()
    with lock:
        hit = _cache_entry(key)
        reuse_recent = bool(hit and force_refresh and (time.time() - hit[0]) <= _FORCE_REUSE_SEC)
        if hit and (not force_refresh or hit[0] >= requested_at or reuse_recent):
            fetched_at, dump = hit
            age = time.time() - fetched_at
            if not force_refresh and age >= _cache_ttl_sec():
                _schedule_refresh(
                    key,
                    endpoint=endpoint,
                    only_open=only_open,
                    user_fio=user_fio,
                    stale_at=fetched_at,
                    env_file=env_file,
                    username=username,
                    password=password,
                )
            logger.info("dok_soap dump cache hit age=%.0fs raw=%s", age, len(_dump_rows(dump)))
            return _serve(dump, cached=True, fetched_at=fetched_at)
        try:
            config = load_config(env_file=env_file, username=username, password=password)
            newer_than = requested_at if force_refresh else requested_at - _cache_ttl_sec()

            def _adopt() -> tuple[float, dict[str, Any]] | None:
                return _adopt_shared_dump(
                    key,
                    endpoint=endpoint,
                    only_open=only_open,
                    newer_than=newer_than,
                    config=config,
                    user_fio=user_fio,
                )

            shared = _adopt()
            if shared:
                return _serve(shared[1], cached=True, fetched_at=shared[0])
            # Обычный заход может показать уже скачанный список и обновить его следом.
            # Запуск программы и кнопка «Обновить» (force_refresh) ждут живую выгрузку:
            # иначе сотрудник видит многодневный кэш и считает, что 1С не обновилась.
            if not force_refresh:
                stale = _adopt_shared_dump(
                    key,
                    endpoint=endpoint,
                    only_open=only_open,
                    newer_than=0,
                    config=config,
                    user_fio=user_fio,
                )
                if stale:
                    _schedule_refresh(
                        key,
                        endpoint=endpoint,
                        only_open=only_open,
                        user_fio=user_fio,
                        stale_at=stale[0],
                        env_file=env_file,
                        username=username,
                        password=password,
                    )
                    logger.info(
                        "dok_soap serving stale dump age=%.0fs raw=%s",
                        time.time() - stale[0],
                        len(_dump_rows(stale[1])),
                    )
                    return _serve(stale[1], cached=True, fetched_at=stale[0])
            if not _dump_gate.acquire(timeout=_DEFAULT_LIST_TIMEOUT_SEC):
                stale = _cache_entry(key)
                if stale:
                    logger.warning("dok_soap dump gate busy, serving cache age=%.0fs", time.time() - stale[0])
                    return _serve(stale[1], cached=True, fetched_at=stale[0])
                raise RuntimeError("Документооборот занят другой выгрузкой задач, повторите позже")
            try:
                # Пока ждали очередь, выгрузку мог закончить другой пользователь.
                shared = _adopt()
                cached = shared is not None
                if shared is None:
                    window = datetime.now() - timedelta(
                        days=max(int(since_days), _OPEN_DUMP_WINDOW_DAYS)
                    )
                    due_to = None
                    if today_and_overdue:
                        due_to = datetime.combine(date.today(), datetime.max.time()).replace(
                            microsecond=0
                        )
                    scoped = fetch_scoped_open_tasks(
                        config,
                        user_fio,
                        only_open=only_open,
                        since=window,
                        due_to=due_to,
                    )
                    if scoped is not None and scoped[0] == "user":
                        personal = {
                            "kind": "user_inbox",
                            "endpoint": config.soap_url(),
                            "only_open": only_open,
                            "count": len(scoped[1]),
                            "rows": scoped[1],
                        }
                        _store_cache(key, personal)
                        stored = _inbox_cache.get(key) or (time.time(), personal)
                        return _serve(stored[1], cached=False, fetched_at=stored[0])
                    if scoped is not None:
                        full = {
                            "kind": _OPEN_DUMP_KIND,
                            "endpoint": config.soap_url(),
                            "only_open": only_open,
                            "count": len(scoped[1]),
                            "rows": scoped[1],
                        }
                        _store_cache(key, full)
                        _mark_login_verified(key)
                        shared = _inbox_cache.get(key) or (time.time(), full)
                    else:
                        shared = _store_own_dump(
                            key, config, only_open=only_open, since=window
                        )
            finally:
                _dump_gate.release()
            return _serve(shared[1], cached=cached, fetched_at=shared[0])
        except Exception:
            stale = _cache_entry(key)
            if stale:
                fetched_at, dump = stale
                logger.warning("dok_soap live dump failed, serving cache")
                return _serve(dump, cached=True, fetched_at=fetched_at)
            raise


def format_when(value: str | None) -> str:
    text = str(value or "").strip()
    if not text or text.startswith(EMPTY_DATE_PREFIX):
        return "—"
    date = text[:10]
    if len(date) == 10 and date[4] == "-" and date[7] == "-":
        return f"{date[8:10]}.{date[5:7]}.{date[0:4]}"
    return text


def format_table(payload: dict[str, Any]) -> str:
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    header = [
        f"Пользователь: {payload.get('user_fio') or '—'}",
        f"Открытых задач: {payload.get('count', len(rows))}",
        f"С {payload.get('since') or '—'} (невыполненные)",
        "",
    ]
    if not rows:
        return "\n".join([*header, "Открытых задач нет."])

    lines = [
        *header,
        f"{'№':<3} {'Шаг':<14} {'Срок':<12} {'Автор':<28} Задача",
        "-" * 100,
    ]
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        title = str(row.get("description") or row.get("target") or row.get("name") or "").strip()
        name = str(row.get("name") or "").strip()
        extra = f"  ({name})" if name and title != name else ""
        lines.append(
            f"{index:<3} {str(row.get('step') or '—'):<14} "
            f"{format_when(str(row.get('due') or '')):<12} "
            f"{str(row.get('author') or '—'):<28} {title}{extra}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Открытые задачи пользователя из 1С:Документооборота (HTTP SOAP dm.1cws)",
    )
    parser.add_argument("users", nargs="+", help="ФИО одного или нескольких пользователей")
    parser.add_argument("--since-days", type=int, default=90, help="Окно дат, по умолчанию 90")
    parser.add_argument("-o", "--output", help="Сохранить JSON")
    parser.add_argument("--json", action="store_true", help="Печатать JSON, а не таблицу")
    parser.add_argument("--env-file", help="Путь к .env с DOK_HTTP_*")
    args = parser.parse_args(argv)

    try:
        payloads = [
            fetch_user_inbox_tasks(
                user,
                since_days=args.since_days,
                env_file=args.env_file,
            )
            for user in args.users
        ]
    except (RuntimeError, ValueError, OSError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1

    result: dict[str, Any] | list[dict[str, Any]] = (
        payloads[0] if len(payloads) == 1 else payloads
    )
    if args.output:
        Path(args.output).write_text(
            json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        print(f"Сохранено: {args.output}", file=sys.stderr)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0

    print("\n\n".join(format_table(payload) for payload in payloads))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
