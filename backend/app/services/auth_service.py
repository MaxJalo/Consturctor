from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from sqlalchemy import select

from app.clients.erp_sql import (
    ErpSqlError,
    find_user_by_id,
    get_user_profile_by_fio,
    ping,
)
from app.config import settings
from app.core.jwt import create_access_token
from app.db.session import SessionLocal
from app.models.org import OrgMember, OrgUnit
from app.schemas.auth import LoginResponse, OrgMapMember, OrgMapResponse, OrgMapUnit, UserDirectoryItem, UserOut
from app.services import app_users
from app.services.local_passwords import (
    is_managed_hash,
    verify_password as verify_local_password,
    verify_sha1_passwords,
)
from app.services.name_mail_resolver import latin_slug_from_login, resolve_name_mail_for_user
from app.services.profile_overrides import apply_profile_overrides
from app.services.sessions import DEFAULT_CLIENT, new_session_id, normalize_client, replace_session

logger = logging.getLogger(__name__)

# Вход и подсказки ФИО не делят очередь с инструментами. Те держат поток общего
# пула asyncio.to_thread минутами (прокси на шлюз, OData), и кнопка «Входим…»
# ждёт, пока освободится поток, хотя сама проверка в Postgres занимает миллисекунды.
_AUTH_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="auth")

# Подсказки ФИО на экране входа — не дергать erp_pm на каждый символ.
_FIO_LIST_CACHE_TTL_SEC = 120.0
_fio_list_cache: dict[str, tuple[float, list[str]]] = {}
_erp_reachable_cache: tuple[float, bool] | None = None
_ERP_REACHABLE_CACHE_TTL_SEC = 12.0


async def _in_auth_pool(func, /, *args):
    return await asyncio.get_running_loop().run_in_executor(_AUTH_EXECUTOR, func, *args)


def _trace(message: str) -> None:
    try:
        print(message, flush=True)
    except OSError:
        pass
    try:
        logger.info(message)
    except OSError:
        pass

def _apply_overrides(fio: str, department: str, position: str) -> tuple[str, str]:
    return apply_profile_overrides(fio, department, position)


def _apply_position_override(fio: str, position: str) -> str:
    _, next_position = apply_profile_overrides(fio, "", position)
    return next_position


def _fio_key(value: str) -> str:
    return " ".join((value or "").split()).casefold()


# Локальные сотрудники. Срабатывают только при ORCH_DEV_AUTH=1.
_DEV_ACCOUNTS = (
    {
        "fio": "Анна Де Армас",
        "password": "anna",
        "id": "A11ADEA24A5000000000000000000001",
        "department": "Тест",
        "position": "Администратор документооборота",
    },
    {
        "fio": "Соколов Пётр",
        "also": "Пётр Соколов",
        "password": "petr",
        "id": "A11ADEA24A5000000000000000000002",
        "department": "Продажи",
        "position": "Менеджер",
    },
    {
        "fio": "Мария Лебедева",
        "password": "maria",
        "id": "A11ADEA24A5000000000000000000003",
        "department": "Кадры",
        "position": "Специалист по кадрам",
    },
)


def _dev_account_by_fio(fio: str) -> dict[str, str] | None:
    key = _fio_key(fio)
    for account in _DEV_ACCOUNTS:
        names = [account["fio"], account.get("also", "")]
        if any(name and _fio_key(name) == key for name in names):
            return account
    return None


def _dev_account_by_id(user_id: str) -> dict[str, str] | None:
    for account in _DEV_ACCOUNTS:
        if account["id"] == (user_id or "").strip():
            return account
    return None


def _dev_user_out(account: dict[str, str] | None = None) -> UserOut:
    chosen = account or _DEV_ACCOUNTS[0]
    return UserOut(
        id=chosen["id"],
        fio=chosen["fio"],
        department=chosen["department"],
        position=chosen["position"],
        role="user",
        is_admin=False,
        can_change_department=False,
        activity_status="online",
    )


def try_dev_login(fio: str, password: str, client: str = DEFAULT_CLIENT) -> LoginResponse | None:
    """Вход без 1С. None — это не тестовый сотрудник, обычный вход продолжается."""
    if not settings.orch_dev_auth:
        return None
    account = _dev_account_by_fio(fio)
    if account is None:
        return None
    if password != account["password"]:
        raise AuthError("Неверный логин или пароль", status_code=401)
    user = _dev_user_out(account)
    session_id = new_session_id()
    client = normalize_client(client)
    replace_session(user.id, session_id, client)
    token = create_access_token(
        user_id=user.id,
        fio=user.fio,
        department=user.department,
        position=user.position,
        session_id=session_id,
        client=client,
    )
    _trace(f"Auth login dev-stub id={user.id} fio={user.fio} client={client}")
    return LoginResponse(access_token=token, user=user)


def _merge_dev_fio(items: list[str], search: str | None) -> list[str]:
    extra = [
        account["fio"]
        for account in _DEV_ACCOUNTS
        if not search or _fio_key(search) in _fio_key(account["fio"])
    ]
    present = {_fio_key(item) for item in items}
    return [*[fio for fio in extra if _fio_key(fio) not in present], *items]


def _merge_dev_directory(items: list[UserDirectoryItem], search: str | None) -> list[UserDirectoryItem]:
    present = {item.id for item in items}
    extra = [
        UserDirectoryItem(
            id=account["id"],
            fio=account["fio"],
            position=account["position"],
            department=account["department"],
        )
        for account in _DEV_ACCOUNTS
        if account["id"] not in present and (not search or _fio_key(search) in _fio_key(account["fio"]))
    ]
    return [*extra, *items]


def _erp_sql_bypass_enabled() -> bool:
    return bool(settings.auth_skip_erp_sql)


def _auth_gateway_base() -> str:
    return (settings.auth_erp_gateway_url or "").strip().rstrip("/")


def _erp_auth_unavailable_message(
    *,
    gateway_failed: bool = False,
    gateway_unreachable: bool = False,
) -> str:
    gw = _auth_gateway_base()
    local = (
        f"На этом backend нет доступа к erp_pm (ERP_SQL_SERVER={settings.erp_sql_server!r}). "
    )
    if gw and gateway_unreachable:
        return (
            f"{local}Gateway {gw} не отвечает (порт 7812 недоступен с этого ПК). "
            "Поднимите constructor-gateway на 192.168.1.157 или дождитесь его запуска, "
            "затем войдите снова (можно BACKEND_URL=http://192.168.1.157:7812 в run_dev.bat)."
        )
    if gw and gateway_failed:
        return (
            f"{local}Прокси AUTH_ERP_GATEWAY_URL={gw} не принял вход — проверьте LAN до "
            "сервера gateway (192.168.1.157:7812) или укажите в desktop "
            "BACKEND_URL=http://192.168.1.157:7812."
        )
    if gw:
        return (
            f"{local}VPN на ПК не нужен, если gateway доступен ({gw}). "
            "Проверьте сеть или BACKEND_URL=http://192.168.1.157:7812."
        )
    server = settings.erp_sql_server or "ii1"
    driver = settings.erp_sql_driver or "SQL Server"
    sql_hint = (
        f"Вход через SQL {server}:1433 (база {settings.erp_sql_database}, драйвер ODBC {driver!r}). "
        "Проверьте сеть до сервера, установку ODBC и ERP_SQL_* в backend/.env."
    )
    if not settings.erp_sql_trusted_connection:
        if not (settings.erp_sql_user or "").strip():
            sql_hint += " Нужны ERP_SQL_USER и ERP_SQL_PASSWORD — read-only учётку выдаёт DBA."
        elif not settings.erp_sql_password:
            sql_hint += " Задайте ERP_SQL_PASSWORD для read-only SQL-учётки."
    return f"{local}{sql_hint}"


async def _local_erp_reachable() -> bool:
    try:
        ping_timeout = max(15.0, float(settings.erp_sql_timeout or 45) + 10.0)
        return await asyncio.wait_for(asyncio.to_thread(ping), timeout=ping_timeout)
    except (TimeoutError, ErpSqlError):
        return False
    except Exception:
        logger.warning("Unexpected ERP ping error", exc_info=True)
        return False


async def _local_erp_reachable_quick(max_sec: float = 12.0) -> bool:
    """Probe for login routing. A cold ii1 lookup can take about 11s; do not hold the ODBC lock for 45."""
    global _erp_reachable_cache
    now = time.monotonic()
    if _erp_reachable_cache is not None and now - _erp_reachable_cache[0] < _ERP_REACHABLE_CACHE_TTL_SEC:
        return _erp_reachable_cache[1]
    probe_sec = max(2, int(max_sec))
    try:
        ok = await asyncio.wait_for(
            asyncio.to_thread(ping, login_timeout=probe_sec),
            timeout=max_sec + 1.0,
        )
    except (TimeoutError, ErpSqlError):
        ok = False
    except Exception:
        logger.warning("Unexpected ERP quick ping error", exc_info=True)
        ok = False
    # Stamp the result after the probe. A 12s timeout otherwise expires the cache immediately.
    _erp_reachable_cache = (time.monotonic(), bool(ok))
    return bool(ok)


def _user_out_from_gateway_payload(raw: dict[str, Any]) -> UserOut:
    user_id = str(raw.get("id") or raw.get("user_id") or "").strip()
    fio = str(raw.get("fio") or "").strip()
    if not user_id or not fio:
        raise AuthError("Некорректный ответ gateway при входе", status_code=503)
    department = str(raw.get("department") or "")
    position = str(raw.get("position") or "")
    name_mail = str(raw.get("name_mail") or raw.get("nameMail") or "")
    return _to_user_out(
        user_id=user_id,
        fio=fio,
        department=department,
        position=position,
        name_mail=name_mail,
    )


def _login_via_erp_gateway(fio: str, password: str, client: str = DEFAULT_CLIENT) -> LoginResponse:
    base = _auth_gateway_base()
    if not base:
        raise AuthError(_erp_auth_unavailable_message(), status_code=503)
    client = normalize_client(client)
    url = f"{base}/api/v1/auth/login"
    try:
        with httpx.Client(timeout=60.0) as http:
            response = http.post(
                url,
                json={"fio": fio, "password": password, "client": client},
            )
    except httpx.HTTPError as exc:
        logger.warning("ERP auth gateway unreachable at %s: %s", url, exc)
        raise AuthError(
            _erp_auth_unavailable_message(gateway_unreachable=True),
            status_code=503,
        ) from exc

    if response.status_code == 401:
        raise AuthError("Неверный логин или пароль", status_code=401)
    if response.status_code >= 400:
        logger.warning(
            "ERP auth gateway login HTTP %s: %s",
            response.status_code,
            response.text[:300],
        )
        raise AuthError(
            _erp_auth_unavailable_message(gateway_failed=True),
            status_code=503,
        )

    payload = response.json()
    user_raw = payload.get("user")
    if not isinstance(user_raw, dict):
        raise AuthError(
            _erp_auth_unavailable_message(gateway_failed=True),
            status_code=503,
        )

    user_out = _user_out_from_gateway_payload(user_raw)
    session_id = new_session_id()
    replace_session(user_out.id, session_id, client)
    token = create_access_token(
        user_id=user_out.id,
        fio=user_out.fio,
        department=user_out.department or "",
        position=user_out.position or "",
        session_id=session_id,
        client=client,
    )
    _trace(
        f"Auth login via gateway id={user_out.id} fio={user_out.fio} "
        f"gateway={base} client={client}"
    )
    return LoginResponse(access_token=token, user=user_out)


def _list_fios_via_erp_gateway(
    search: str | None, limit: int = 200, only_shown: bool = False
) -> list[str]:
    base = _auth_gateway_base()
    if not base:
        return []
    url = f"{base}/api/v1/auth/users"
    params: dict[str, str | int] = {"limit": limit}
    if search:
        params["search"] = search
    if only_shown:
        params["only_shown"] = "true"
    try:
        with httpx.Client(timeout=30.0) as http:
            response = http.get(url, params=params)
    except httpx.HTTPError as exc:
        logger.warning("ERP auth gateway user list failed: %s", exc)
        return []
    if response.status_code >= 400:
        return []
    data = response.json()
    items = data.get("items")
    if not isinstance(items, list):
        return []
    return [str(x) for x in items if str(x).strip()]


def _bypass_account_rows() -> list[tuple[str, str, str]]:
    """Local logins while erp_pm SQL is skipped: (fio, password, user_id)."""
    rows: list[tuple[str, str, str]] = []
    primary_fio = settings.erp_login.strip()
    if primary_fio and settings.erp_password:
        rows.append((primary_fio, settings.erp_password, settings.auth_bypass_user_id.strip()))
    raw = (settings.auth_bypass_accounts or "").strip()
    for chunk in raw.split(";;"):
        parts = [part.strip() for part in chunk.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            continue
        rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else ""))
    return rows


def _match_bypass_account(fio: str, password: str) -> tuple[str, str] | None:
    for expected_fio, expected_password, user_id in _bypass_account_rows():
        if _fio_key(fio) == _fio_key(expected_fio) and password == expected_password:
            return expected_fio, user_id
    return None


def _bypass_credentials_ok(fio: str, password: str) -> bool:
    return _match_bypass_account(fio, password) is not None


def _bypass_session_identity(fio: str, fallback_user_id: str = "") -> tuple[str, str, str, str]:
    existing = None
    try:
        existing = app_users.find_app_user_by_fio(fio)
    except Exception:
        logger.warning("App user lookup failed during bypass login for %s", fio, exc_info=True)
    if existing is not None:
        return existing.id, existing.fio, existing.department or "", existing.position or ""
    user_id = (fallback_user_id or "").strip()
    if _fio_key(fio) == _fio_key(settings.erp_login) and not user_id:
        user_id = settings.auth_bypass_user_id.strip()
    if not user_id:
        raise AuthError("Не задан пользователь для временного входа", status_code=503)
    return user_id, fio, "", ""


def _local_directory_fios(search: str | None, limit: int) -> list[str]:
    try:
        users = app_users.search_app_users(search, limit=limit)
    except Exception:
        logger.warning("Local user directory unavailable", exc_info=True)
        return []
    items: list[str] = []
    seen: set[str] = set()
    for user in users:
        fio = " ".join((user.fio or "").split())
        key = _fio_key(fio)
        if not fio or key in seen:
            continue
        seen.add(key)
        items.append(fio)
    return items


def _directory_items_from_app_users(search: str | None) -> list[UserDirectoryItem]:
    try:
        users = app_users.search_app_users(search)
    except Exception:
        logger.warning("Local user directory unavailable", exc_info=True)
        return []
    items: list[UserDirectoryItem] = []
    seen: set[str] = set()
    for user in users:
        fio = " ".join((user.fio or "").split())
        key = _fio_key(fio)
        if not fio or not user.id or key in seen:
            continue
        seen.add(key)
        items.append(
            UserDirectoryItem(
                id=user.id,
                fio=fio,
                position=user.position or "",
                department=user.department or "",
            )
        )
    return items


def _login_via_local_directory(
    fio: str,
    client: str = DEFAULT_CLIENT,
    password: str = "",
) -> LoginResponse:
    """JWT for a user stored in Postgres.

    erp_pm is not contacted. A managed password_hash is checked when the row has one.
    Rows without a hash still sign in: the 1C password blob was never copied here.
    """
    try:
        existing = app_users.find_app_user_by_fio(fio)
    except Exception as exc:
        logger.warning("Local user lookup failed for %s", fio, exc_info=True)
        raise AuthError("Не удалось прочитать пользователей из базы", status_code=503) from exc
    if existing is None or not (existing.id or "").strip() or not (existing.fio or "").strip():
        raise AuthError("Неверный логин или пароль", status_code=401)
    stored_hash = str(getattr(existing, "password_hash", None) or "").strip()
    sha1 = str(getattr(existing, "password_sha1", None) or "").strip()
    sha1_upper = str(getattr(existing, "password_sha1_upper", None) or "").strip()
    if sha1 or sha1_upper:
        if not verify_sha1_passwords(sha1, sha1_upper, password):
            raise AuthError("Неверный логин или пароль", status_code=401)
    elif is_managed_hash(stored_hash) and not verify_local_password(stored_hash, password):
        raise AuthError("Неверный логин или пароль", status_code=401)
    canon_fio = existing.fio
    department, position = _apply_overrides(
        canon_fio,
        existing.department or "",
        existing.position or "",
    )
    user_id = existing.id
    session_id = new_session_id()
    client = normalize_client(client)
    replace_session(user_id, session_id, client)
    token = create_access_token(
        user_id=user_id,
        fio=canon_fio,
        department=department,
        position=position,
        session_id=session_id,
        client=client,
    )
    name_mail = ""
    if _fio_key(canon_fio) == _fio_key(settings.erp_login):
        name_mail = (settings.my_name_mail or "").strip().lower()
    user_out = _to_user_out(
        user_id=user_id,
        fio=canon_fio,
        department=department,
        position=position,
        name_mail=name_mail,
    )
    if not is_managed_hash(stored_hash) and not sha1 and not sha1_upper:
        logger.info(
            "Auth login from postgres users without a stored password hash id=%s fio=%s client=%s",
            user_id,
            canon_fio,
            client,
        )
    _trace(
        f"Auth login local-directory id={user_id} fio={canon_fio} "
        f"department={department or '-'} position={position or '-'} client={client}"
    )
    return LoginResponse(access_token=token, user=user_out)


def _login_via_bypass(fio: str, password: str, client: str = DEFAULT_CLIENT) -> LoginResponse:
    matched = _match_bypass_account(fio, password)
    if matched is None:
        raise AuthError("Неверный логин или пароль", status_code=401)
    canon, fallback_user_id = matched
    user_id, canon_fio, department, position = _bypass_session_identity(canon, fallback_user_id)
    department, position = _apply_overrides(canon_fio, department, position)
    session_id = new_session_id()
    client = normalize_client(client)
    replace_session(user_id, session_id, client)
    token = create_access_token(
        user_id=user_id,
        fio=canon_fio,
        department=department,
        position=position,
        session_id=session_id,
        client=client,
    )
    name_mail = ""
    if _fio_key(canon_fio) == _fio_key(settings.erp_login):
        name_mail = (settings.my_name_mail or "").strip().lower()
    user_out = _to_user_out(
        user_id=user_id,
        fio=canon_fio,
        department=department,
        position=position,
        name_mail=name_mail,
    )
    _trace(
        f"Auth login bypass id={user_id} fio={canon_fio} "
        f"department={department or '-'} position={position or '-'}"
    )
    return LoginResponse(access_token=token, user=user_out)


def _name_mail_from_erp_login(raw: str) -> str:
    return latin_slug_from_login(raw)


def _name_mail_for_erp_user(erp_user: Any, *, password: str = "") -> str:
    return resolve_name_mail_for_user(
        fio=getattr(erp_user, "fio", "") or "",
        erp_name=getattr(erp_user, "name", "") or "",
        erp_descr=getattr(erp_user, "descr", "") or "",
        password=password,
    )


def _schedule_name_mail_discover(erp_user: Any, password: str) -> None:
    """TurboProject guesses must not hold the login response."""
    if _name_mail_for_erp_user(erp_user):
        return
    pwd = (password or "").strip()
    if not pwd:
        return
    fio = getattr(erp_user, "fio", "") or ""
    erp_name = getattr(erp_user, "name", "") or ""
    erp_descr = getattr(erp_user, "descr", "") or ""

    def _run() -> None:
        try:
            resolve_name_mail_for_user(
                fio=fio,
                erp_name=erp_name,
                erp_descr=erp_descr,
                password=pwd,
            )
        except Exception:
            logger.warning("name_mail discovery failed for %s", fio, exc_info=True)

    threading.Thread(target=_run, name="name-mail-discover", daemon=True).start()


def _to_user_out(
    *,
    user_id: str,
    fio: str,
    department: str,
    position: str = "",
    name_mail: str = "",
) -> UserOut:
    try:
        app_user = app_users.upsert_app_user(
            user_id=user_id,
            fio=fio,
            department=department or "",
            position=position or "",
        )
        out = app_users.to_user_out(app_user)
    except Exception as exc:
        if not settings.app_db_optional:
            logger.exception("Failed to upsert app user id=%s", user_id)
            raise AuthError("Не удалось сохранить пользователя в базе", status_code=503) from exc
        logger.warning("App Postgres unavailable, user id=%s not saved: %s", user_id, exc)
        out = app_users.to_user_out(
            app_users.AppUser(
                id=user_id,
                fio=fio,
                department=department or "",
                position=position or "",
            )
        )
    if name_mail:
        return out.model_copy(update={"name_mail": name_mail})
    return out


class AuthError(Exception):
    def __init__(self, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


async def login(fio: str, password: str, client: str = DEFAULT_CLIENT) -> LoginResponse:
    fio = fio.strip()
    if not fio or not password:
        raise AuthError("Неверный логин или пароль", status_code=401)
    client = normalize_client(client)

    _trace(f"Auth login start fio={fio} client={client}")
    dev_login = try_dev_login(fio, password, client)
    if dev_login is not None:
        return dev_login
    if _erp_sql_bypass_enabled() and settings.erp_login.strip() and settings.erp_password:
        return await _in_auth_pool(_login_via_bypass, fio, password, client)

    _trace("Auth login via postgres users")
    return await _in_auth_pool(_login_via_local_directory, fio, client, password)


async def list_user_fios(
    search: str | None = None, *, limit: int = 200, only_shown: bool = False
) -> list[str]:
    """Login suggestions come from Postgres users. only_shown is ignored."""
    cache_key = _fio_key(f"{search or ''}|{limit}|{int(only_shown)}")
    now = time.monotonic()
    cached = _fio_list_cache.get(cache_key)
    if cached is not None and now - cached[0] < _FIO_LIST_CACHE_TTL_SEC:
        return list(cached[1])

    if _erp_sql_bypass_enabled():
        items = []
        seen: set[str] = set()
        for fio, _password, _user_id in _bypass_account_rows():
            key = _fio_key(fio)
            if key in seen:
                continue
            if search and _fio_key(search) not in key:
                continue
            seen.add(key)
            items.append(fio)
    else:
        items = await _in_auth_pool(_local_directory_fios, search, limit)
    if settings.orch_dev_auth:
        items = _merge_dev_fio(items, search)
    _fio_list_cache[cache_key] = (now, items)
    return items


async def list_user_directory(search: str | None = None) -> list[UserDirectoryItem]:
    if _erp_sql_bypass_enabled():
        items: list[UserDirectoryItem] = []
        seen: set[str] = set()
        for fio, _password, user_id in _bypass_account_rows():
            key = _fio_key(fio)
            if key in seen:
                continue
            if search and _fio_key(search) not in key:
                continue
            seen.add(key)
            items.append(UserDirectoryItem(id=user_id or "local", fio=fio))
    else:
        items = await asyncio.to_thread(_directory_items_from_app_users, search)
    if settings.orch_dev_auth:
        items = _merge_dev_directory(items, search)
    return items


def org_map_from_directory(items: list[UserDirectoryItem]) -> OrgMapResponse:
    """СЭД ждёт units/members. Отдел без кода 1С становится узлом с этим названием."""
    units: dict[str, OrgMapUnit] = {}
    members: list[OrgMapMember] = []
    for item in items:
        department = " ".join((item.department or "").split()) or "Без отдела"
        units.setdefault(department, OrgMapUnit(id=department, name=department))
        members.append(
            OrgMapMember(
                user_id=(item.user_id or item.id or "").strip(),
                fio=(item.full_name or item.fio or "").strip(),
                position=(item.position or "").strip(),
                unit_id=department,
            )
        )
    return OrgMapResponse(units=list(units.values()), members=members)


def _org_map_from_database() -> OrgMapResponse | None:
    db = SessionLocal()
    try:
        units = list(db.scalars(select(OrgUnit)).all())
        if not units:
            return None
        members = list(db.scalars(select(OrgMember)).all())
    except Exception:
        logger.warning("org-map database unavailable", exc_info=True)
        return None
    finally:
        db.close()
    return OrgMapResponse(
        units=[
            OrgMapUnit(id=unit.id, name=unit.name, parent_id=unit.parent_id or "", head_fio=unit.head_fio or "")
            for unit in units
            if (unit.id or "").strip() and (unit.name or "").strip()
        ],
        members=[
            OrgMapMember(
                user_id=member.user_id or "",
                fio=member.fio or "",
                position=member.position or "",
                unit_id=member.unit_id or "",
            )
            for member in members
        ],
    )


async def org_map_for_sed() -> OrgMapResponse:
    stored = await asyncio.to_thread(_org_map_from_database)
    if stored is not None and stored.units:
        return stored
    return org_map_from_directory(await list_user_directory(None))


async def list_department_names() -> list[str]:
    try:
        return await asyncio.to_thread(app_users.list_app_departments)
    except Exception as exc:
        logger.exception("Postgres error listing departments")
        raise AuthError("Не удалось загрузить список отделов", status_code=503) from exc


def _cached_app_user(user_id: str, fio_hint: str | None) -> Any:
    try:
        user = app_users.get_app_user(user_id)
        if user is None and fio_hint:
            user = app_users.find_app_user_by_fio(fio_hint)
        return user
    except Exception as exc:
        if not settings.app_db_optional:
            raise
        logger.warning("App Postgres unavailable, profile id=%s from erp_pm: %s", user_id, exc)
        return None


async def get_current_user_profile(user_id: str, fio_hint: str | None = None) -> UserOut:
    if settings.orch_dev_auth:
        account = _dev_account_by_id(user_id)
        if account is not None:
            return _dev_user_out(account)
    app_cached = await asyncio.to_thread(_cached_app_user, user_id, fio_hint)
    if app_cached is not None and (app_cached.fio or "").strip():
        # Desktop calls /auth/me on every open — do not reopen ODBC if login already synced Postgres.
        return app_users.to_user_out(app_cached)

    if _erp_sql_bypass_enabled():
        fio = (fio_hint or settings.erp_login).strip()
        return await asyncio.to_thread(
            _to_user_out,
            user_id=user_id,
            fio=fio,
            department="",
            position="",
        )

    try:
        erp_user = await asyncio.to_thread(find_user_by_id, user_id)
    except ErpSqlError as exc:
        logger.exception("ERP SQL error loading profile")
        app_user = await asyncio.to_thread(_cached_app_user, user_id, fio_hint)
        if app_user is not None:
            return app_users.to_user_out(app_user)
        raise AuthError(_erp_auth_unavailable_message(), status_code=503) from exc

    if erp_user is None:
        raise AuthError("Пользователь не найден", status_code=404)

    department = erp_user.department
    position = erp_user.position
    if not department or not position:
        try:
            profile = await asyncio.to_thread(
                get_user_profile_by_fio,
                erp_user.fio or (fio_hint or ""),
            )
            department = department or profile.department
            position = position or profile.position
        except ErpSqlError:
            logger.warning("Could not refresh department/position for user id=%s", user_id)
    department, position = _apply_overrides(
        erp_user.fio or (fio_hint or ""),
        department or "",
        position or "",
    )

    return await asyncio.to_thread(
        _to_user_out,
        user_id=erp_user.id,
        fio=erp_user.fio,
        department=department or "",
        position=position or "",
        name_mail=_name_mail_for_erp_user(erp_user),
    )
