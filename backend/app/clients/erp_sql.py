"""Read-only client for 1C SQL Server database erp_pm (v8users + departments + positions)."""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

import pyodbc

from app.config import settings

logger = logging.getLogger(__name__)

# SQL Server ODBC runs one statement per connection at a time (no MARS): a
# connection is checked out by one caller until _release_connection returns it.
_pool_lock = threading.Lock()
_idle_conns: list[tuple[pyodbc.Connection, float]] = []
_reopen_lock = threading.Lock()
_CONN_TTL_SEC = 300.0
_MAX_IDLE_CONNS = 4
_PROBE_TIMEOUT_SEC = 5
_staff_cache_lock = threading.Lock()
_staff_cache: tuple[float, list["ErpStaffAssignment"]] | None = None
_STAFF_CACHE_SEC = 60.0

_DEPARTMENT_JOIN_SQL = """
    LEFT JOIN dbo._Reference513 d1 WITH (NOLOCK)
        ON u._Fld10996RRef = d1._IDRRef
    LEFT JOIN dbo._Reference513 d2 WITH (NOLOCK)
        ON u._Fld74621RRef = d2._IDRRef
    LEFT JOIN dbo._Reference513 d3 WITH (NOLOCK)
        ON u._Fld166077RRef = d3._IDRRef
    LEFT JOIN dbo._Reference513 d4 WITH (NOLOCK)
        ON u._Fld166081RRef = d4._IDRRef
    LEFT JOIN dbo._Reference513 d5 WITH (NOLOCK)
        ON u._Fld166082RRef = d5._IDRRef
"""

_DEPARTMENT_EXPR = """
    CAST(
        COALESCE(
            NULLIF(LTRIM(RTRIM(d1._Description)), N''),
            NULLIF(LTRIM(RTRIM(d2._Description)), N''),
            NULLIF(LTRIM(RTRIM(d3._Description)), N''),
            NULLIF(LTRIM(RTRIM(d4._Description)), N''),
            NULLIF(LTRIM(RTRIM(d5._Description)), N''),
            N''
        ) AS nvarchar(256)
    )
"""

# Current staff assignment: person (_Reference596) -> InfoRg43757 -> position (_Reference164).
# Open-ended assignments use DateTo near year 5999 (1C empty/infinite date).
_POSITION_BY_FIO_SQL = """
    SELECT TOP 1
        CAST(pos._Description AS nvarchar(256)) AS Position
    FROM dbo._Reference596 person WITH (NOLOCK)
    INNER JOIN dbo._InfoRg43757 t WITH (NOLOCK)
        ON t._Fld43761RRef = person._IDRRef
    INNER JOIN dbo._Reference164 pos WITH (NOLOCK)
        ON t._Fld43766RRef = pos._IDRRef
    WHERE LTRIM(RTRIM(person._Description)) = ?
      AND LTRIM(RTRIM(pos._Description)) <> N''
      AND t._Fld43775 >= '5999-01-01'
    ORDER BY t._Fld43774 DESC
"""

_POSITION_BY_FIO_FALLBACK_SQL = """
    SELECT TOP 1
        CAST(pos._Description AS nvarchar(256)) AS Position
    FROM dbo._Reference596 person WITH (NOLOCK)
    INNER JOIN dbo._InfoRg43757 t WITH (NOLOCK)
        ON t._Fld43761RRef = person._IDRRef
    INNER JOIN dbo._Reference164 pos WITH (NOLOCK)
        ON t._Fld43766RRef = pos._IDRRef
    WHERE LTRIM(RTRIM(person._Description)) = ?
      AND LTRIM(RTRIM(pos._Description)) <> N''
    ORDER BY t._Fld43774 DESC
"""

_FIO_EXPR = "LTRIM(RTRIM(COALESCE(NULLIF(v.Descr, N''), v.Name)))"


@dataclass(frozen=True, slots=True)
class ErpUserRow:
    id: str
    name: str
    descr: str
    data: bytes | None = None
    department: str = ""
    position: str = ""

    @property
    def fio(self) -> str:
        descr = (self.descr or "").strip()
        return descr if descr else (self.name or "").strip()


@dataclass(frozen=True, slots=True)
class ErpUserProfile:
    fio: str
    department: str = ""
    position: str = ""


@dataclass(frozen=True, slots=True)
class ErpOrgDept:
    id: str
    name: str
    parent_id: str
    is_root: bool = False
    head_fio: str = ""


@dataclass(frozen=True, slots=True)
class ErpSubordinate:
    fio: str
    position: str
    department: str


class ErpSqlError(Exception):
    pass


class AmbiguousUserError(ErpSqlError):
    pass


class UserNotFoundError(ErpSqlError):
    pass


def _parse_domain_user(user: str) -> tuple[str, str]:
    if "\\" in user:
        domain, username = user.split("\\", 1)
        return domain, username
    if "@" in user:
        username, domain = user.split("@", 1)
        return domain, username
    return "", user


@contextmanager
def _windows_impersonation(user: str, password: str) -> Generator[None, None, None]:
    """Impersonate a Windows account for Trusted_Connection (как в Constructor)."""
    import win32con
    import win32security

    domain, username = _parse_domain_user(user)
    logon_types = (
        win32con.LOGON32_LOGON_NEW_CREDENTIALS,
        win32con.LOGON32_LOGON_NETWORK,
        win32con.LOGON32_LOGON_INTERACTIVE,
    )

    last_error: Exception | None = None
    token = None
    for logon_type in logon_types:
        try:
            token = win32security.LogonUser(
                username,
                domain or None,
                password,
                logon_type,
                win32con.LOGON32_PROVIDER_DEFAULT,
            )
            break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            token = None

    if token is None:
        raise ErpSqlError(f"Windows LogonUser failed for {user!r}: {last_error}")

    win32security.ImpersonateLoggedOnUser(token)
    try:
        yield
    finally:
        win32security.RevertToSelf()
        token.Close()


def _use_windows_impersonation() -> bool:
    """Windows account + password + Trusted_Connection → impersonate, then SSPI."""
    return bool(
        settings.erp_sql_trusted_connection
        and settings.erp_sql_user.strip()
        and settings.erp_sql_password
    )


def _login_timeout() -> int:
    try:
        return max(15, int(settings.erp_sql_timeout or 45))
    except (TypeError, ValueError):
        return 45


_preferred_sql_server: str | None = None


def _this_host_is(server: str) -> bool:
    """True when ERP_SQL_SERVER is this computer. Shared memory does not walk DNS."""
    short = socket.gethostname().split(".")[0].casefold()
    name = (server or "").split(".")[0].casefold()
    return bool(short and name == short)


def _is_local_server(server: str) -> bool:
    name = (server or "").strip().casefold()
    return name in {"(local)", ".", "(localdb)"} or name.startswith("(local)\\")


def _is_ip_literal(server: str) -> bool:
    host = (server or "").strip()
    if host.casefold().startswith("tcp:"):
        host = host[4:]
    host = host.split("\\", 1)[0].split(",", 1)[0].strip()
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _sql_server_candidates() -> list[str]:
    """Shared memory when this PC is the SQL host; otherwise the hostname.

    A raw IP is only a SQL-auth fallback: Windows auth to 192.168.1.157 fails
    with error 18452.
    """
    primary = (settings.erp_sql_server or "ii1").strip()
    out: list[str] = []
    if primary and _this_host_is(primary):
        out.append("(local)")
    if primary and primary not in out:
        out.append(primary)
    windows_auth = _use_windows_impersonation() or settings.erp_sql_trusted_connection
    if primary.casefold() == "ii1" and not windows_auth:
        out.append("192.168.1.157")
    ordered = list(dict.fromkeys(out))
    preferred = (_preferred_sql_server or "").strip()
    if preferred and preferred in ordered:
        return [preferred] + [host for host in ordered if host != preferred]
    return ordered


def _resolve_odbc_driver() -> str:
    configured = (settings.erp_sql_driver or "").strip()
    available = {name.casefold(): name for name in pyodbc.drivers()}
    if configured and configured.casefold() in available:
        return available[configured.casefold()]
    for candidate in (
        "ODBC Driver 18 for SQL Server",
        "ODBC Driver 17 for SQL Server",
        "SQL Server",
    ):
        key = candidate.casefold()
        if key in available:
            return available[key]
    return configured or "SQL Server"


def _server_for_odbc(server: str) -> str:
    """Named pipes to ii1 fail with error 5 and hold the whole login timeout. Use TCP 1433."""
    raw = (server or "").strip()
    if not raw or _is_local_server(raw) or raw.casefold().startswith("tcp:"):
        return raw
    if "\\" in raw or "," in raw:
        return f"tcp:{raw}"
    return f"tcp:{raw},1433"


def _connect_budget(server: str, full: int) -> int:
    """Shared memory and a single IP either answer quickly or will not answer."""
    if _is_local_server(server) or _is_ip_literal(server):
        return min(full, 5)
    return full


def _build_connection_string(*, server: str | None = None, timeout: int | None = None) -> str:
    driver = _resolve_odbc_driver()
    budget = _login_timeout() if timeout is None else max(1, int(timeout))
    host = (server or settings.erp_sql_server or "ii1").strip()
    parts = [
        f"DRIVER={{{driver}}}",
        f"SERVER={_server_for_odbc(host)}",
        f"DATABASE={settings.erp_sql_database}",
        f"Connection Timeout={budget}",
    ]
    # Driver 17 on this host rejects Encrypt=no as an invalid attribute and
    # then ignores Connection Timeout (ODBC falls back to the 15s default).
    # Driver 18 defaults Encrypt=yes, so it must stay explicit.
    encrypt = (settings.erp_sql_encrypt or "no").strip().lower()
    driver_l = driver.casefold()
    if "odbc driver 18" in driver_l:
        parts.append(f"Encrypt={encrypt}")
        parts.append("TrustServerCertificate=yes")
    elif encrypt in {"yes", "true", "1"}:
        parts.append("Encrypt=yes")
        parts.append("TrustServerCertificate=yes")
    if _use_windows_impersonation() or settings.erp_sql_trusted_connection:
        parts.append("Trusted_Connection=yes")
    else:
        parts.append(f"UID={settings.erp_sql_user}")
        parts.append(f"PWD={settings.erp_sql_password}")
    return ";".join(parts) + ";"


def _query_timeout() -> int:
    """Верхняя граница для любого запроса: без неё зависший сокет держит поток вечно."""
    try:
        return max(60, int(settings.erp_sql_timeout or 45))
    except (TypeError, ValueError):
        return 60


def _connect_once(server: str, timeout: int) -> pyodbc.Connection:
    global _preferred_sql_server
    conn_str = _build_connection_string(server=server, timeout=timeout)
    if _use_windows_impersonation():
        with _windows_impersonation(settings.erp_sql_user, settings.erp_sql_password):
            conn = pyodbc.connect(conn_str, autocommit=True, timeout=timeout)
    else:
        conn = pyodbc.connect(conn_str, autocommit=True, timeout=timeout)
    try:
        conn.timeout = _query_timeout()
    except (pyodbc.Error, OSError):
        pass
    _preferred_sql_server = server.strip()
    _ensure_keepalive()
    return conn


def _open_connection(*, login_timeout: int | None = None) -> pyodbc.Connection:
    """Открыть соединение по TCP, без ожидания named pipes."""
    full = _login_timeout() if login_timeout is None else max(1, int(login_timeout))
    last_exc: Exception | None = None
    for server in _sql_server_candidates():
        try:
            return _connect_once(server, _connect_budget(server, full))
        except (pyodbc.Error, OSError) as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise ErpSqlError(f"Failed to connect to erp_pm: {last_exc}") from last_exc
    raise ErpSqlError("Failed to connect to erp_pm: no ERP_SQL_SERVER configured")


def _close_quietly(conn: pyodbc.Connection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except (pyodbc.Error, OSError):
        pass


def _probe_connection(conn: pyodbc.Connection) -> bool:
    """Живо ли соединение. Короткий query timeout: мёртвый сокет не должен вешать SQL."""
    previous: int | None = None
    try:
        previous = conn.timeout
        conn.timeout = _PROBE_TIMEOUT_SEC
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
        return True
    except (pyodbc.Error, OSError):
        return False
    finally:
        if previous is not None:
            try:
                conn.timeout = previous
            except (pyodbc.Error, OSError):
                pass


def _connect(*, login_timeout: int | None = None) -> pyodbc.Connection:
    """Взять соединение с erp_pm из пула (вернуть через _release_connection).

    Одно общее на процесс давало «connection is busy». Проба идёт вне
    _pool_lock. Новый логин ждёт ограниченно, чтобы зависший ODBC не
    блокировал SQL всему процессу.
    """
    while True:
        with _pool_lock:
            if not _idle_conns:
                break
            conn, released_at = _idle_conns.pop()
        if time.monotonic() - released_at >= _CONN_TTL_SEC:
            _close_quietly(conn)
            continue
        if _probe_connection(conn):
            return conn
        _close_quietly(conn)
    # Логины под impersonation дорогие — открываем по одному, но ждём ограниченно.
    budget = _login_timeout() if login_timeout is None else max(1, int(login_timeout))
    if not _reopen_lock.acquire(timeout=budget + 5):
        raise ErpSqlError("ERP SQL занят открытием соединения, повторите запрос")
    try:
        return _open_connection(login_timeout=budget)
    finally:
        _reopen_lock.release()


def _release_connection(conn: pyodbc.Connection) -> None:
    """Return the ODBC session to the pool (Windows impersonation is costly)."""
    with _pool_lock:
        if len(_idle_conns) < _MAX_IDLE_CONNS:
            _idle_conns.append((conn, time.monotonic()))
            return
    _close_quietly(conn)


def _row_department(row) -> str:
    if row is None:
        return ""
    dept = getattr(row, "Department", None)
    if dept is None and len(row) > 1:
        dept = row[1]
    return (dept or "").strip()


def _row_position(row) -> str:
    if row is None:
        return ""
    position = getattr(row, "Position", None)
    return (position or "").strip()


def get_position_by_fio(fio: str) -> str:
    """Current job title from HR register (_InfoRg43757 + _Reference164)."""
    fio = fio.strip()
    if not fio:
        return ""
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(_POSITION_BY_FIO_SQL, (fio,))
        row = cur.fetchone()
        if row and _row_position(row):
            return _row_position(row)
        cur.execute(_POSITION_BY_FIO_FALLBACK_SQL, (fio,))
        row = cur.fetchone()
        return _row_position(row)
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to load position: {exc}") from exc
    finally:
        _release_connection(conn)


def ping(*, login_timeout: int | None = None) -> bool:
    """Return True if ERP SQL is reachable."""
    try:
        conn = _connect(login_timeout=login_timeout)
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            return True
        finally:
            _release_connection(conn)
    except (ErpSqlError, OSError, pyodbc.Error):
        return False


_keepalive_guard = threading.Lock()
_keepalive_started = False


def _keepalive_loop() -> None:
    """Keep one erp_pm session open so the next login does not pay for a new ODBC connect."""
    while True:
        time.sleep(45)
        try:
            if not ping():
                logger.warning("ERP SQL keepalive could not reach erp_pm")
        except Exception:
            logger.warning("ERP SQL keepalive failed", exc_info=True)


def _ensure_keepalive() -> None:
    global _keepalive_started
    with _keepalive_guard:
        if _keepalive_started:
            return
        _keepalive_started = True
    threading.Thread(target=_keepalive_loop, name="erp-sql-keepalive", daemon=True).start()


def warmup() -> None:
    """Startup probe: same as ping, used by app.main."""
    if not ping():
        raise ErpSqlError("ERP SQL warmup failed")


def get_user_profile_by_fio(fio: str) -> ErpUserProfile:
    """FIO, department and position from 1C catalogs / HR registers."""
    fio = fio.strip()
    if not fio:
        return ErpUserProfile(fio="")

    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        department = ""
        resolved_fio = fio
        cur.execute(
            f"""
            SELECT
                CAST(u._Description AS nvarchar(256)) AS Fio,
                {_DEPARTMENT_EXPR} AS Department
            FROM dbo._Reference366 u WITH (NOLOCK)
            {_DEPARTMENT_JOIN_SQL}
            WHERE LTRIM(RTRIM(u._Description)) = ?
            """,
            (fio,),
        )
        row = cur.fetchone()
        if row:
            resolved_fio = (row.Fio or fio).strip()
            department = _row_department(row)
        else:
            cur.execute(
                f"""
                SELECT TOP 1
                    CAST(p._Description AS nvarchar(256)) AS Fio,
                    {_DEPARTMENT_EXPR} AS Department
                FROM dbo._Reference366 u WITH (NOLOCK)
                INNER JOIN dbo._Reference596 p WITH (NOLOCK)
                    ON u._Fld10997RRef = p._IDRRef
                {_DEPARTMENT_JOIN_SQL}
                WHERE LTRIM(RTRIM(p._Description)) = ?
                """,
                (fio,),
            )
            row = cur.fetchone()
            if row:
                resolved_fio = (row.Fio or fio).strip()
                department = _row_department(row)

        position = ""
        cur.execute(_POSITION_BY_FIO_SQL, (resolved_fio,))
        pos_row = cur.fetchone()
        if pos_row and _row_position(pos_row):
            position = _row_position(pos_row)
        else:
            cur.execute(_POSITION_BY_FIO_FALLBACK_SQL, (resolved_fio,))
            pos_row = cur.fetchone()
            position = _row_position(pos_row)
        return ErpUserProfile(fio=resolved_fio, department=department, position=position)
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to load user profile: {exc}") from exc
    finally:
        _release_connection(conn)


def find_users_by_fio(fio: str) -> list[ErpUserRow]:
    """Exact match (after trim) on Name or Descr."""
    fio = fio.strip()
    if not fio:
        return []

    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(
            f"""
            SELECT
                CONVERT(varchar(64), v.ID, 2) AS UserId,
                CAST(v.Name AS nvarchar(128)) AS Name,
                CAST(v.Descr AS nvarchar(256)) AS Descr,
                v.Data,
                {_DEPARTMENT_EXPR} AS Department
            FROM dbo.v8users v WITH (NOLOCK)
            LEFT JOIN dbo._Reference366 u WITH (NOLOCK)
                ON LTRIM(RTRIM(u._Description)) = LTRIM(RTRIM(COALESCE(NULLIF(v.Descr, N''), v.Name)))
            {_DEPARTMENT_JOIN_SQL}
            WHERE LTRIM(RTRIM(v.Name)) = ? OR LTRIM(RTRIM(v.Descr)) = ?
            """,
            (fio, fio),
        )
        rows: list[ErpUserRow] = []
        for row in cur.fetchall():
            rows.append(
                ErpUserRow(
                    id=(row.UserId or "").strip().upper(),
                    name=(row.Name or "").strip(),
                    descr=(row.Descr or "").strip(),
                    data=bytes(row.Data) if row.Data is not None else b"",
                    department=_row_department(row),
                )
            )
        return rows
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to query v8users: {exc}") from exc
    finally:
        _release_connection(conn)


def find_user_by_fio_relaxed(fio: str) -> ErpUserRow:
    """Exact FIO match, then surname+name if patronymic typo (Димитриевич vs Дмитриевич)."""
    try:
        return find_user_by_fio(fio)
    except (UserNotFoundError, AmbiguousUserError):
        pass
    parts = [part.strip() for part in (fio or "").split() if part.strip()]
    if len(parts) >= 2:
        for query in (f"{parts[0]} {parts[1]}", parts[0]):
            for candidate in search_user_fios(query, limit=30):
                try:
                    return find_user_by_fio(candidate)
                except (UserNotFoundError, AmbiguousUserError):
                    continue
    raise UserNotFoundError("User not found")


def find_user_by_fio(fio: str) -> ErpUserRow:
    rows = find_users_by_fio(fio)
    if not rows:
        raise UserNotFoundError("User not found")
    unique: dict[str, ErpUserRow] = {r.id: r for r in rows}
    if len(unique) > 1:
        raise AmbiguousUserError("Multiple users match this FIO")
    user = next(iter(unique.values()))
    if not user.department or not user.position:
        profile = get_user_profile_by_fio(user.fio)
        return ErpUserRow(
            id=user.id,
            name=user.name,
            descr=user.descr,
            data=user.data,
            department=user.department or profile.department,
            position=user.position or profile.position,
        )
    return user


def find_user_by_id(user_id: str) -> ErpUserRow | None:
    user_id = (user_id or "").strip().upper()
    if not user_id:
        return None

    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(
            f"""
            SELECT
                CONVERT(varchar(64), v.ID, 2) AS UserId,
                CAST(v.Name AS nvarchar(128)) AS Name,
                CAST(v.Descr AS nvarchar(256)) AS Descr,
                {_DEPARTMENT_EXPR} AS Department
            FROM dbo.v8users v WITH (NOLOCK)
            LEFT JOIN dbo._Reference366 u WITH (NOLOCK)
                ON LTRIM(RTRIM(u._Description)) = LTRIM(RTRIM(COALESCE(NULLIF(v.Descr, N''), v.Name)))
            {_DEPARTMENT_JOIN_SQL}
            WHERE CONVERT(varchar(64), v.ID, 2) = ?
            """,
            (user_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        user = ErpUserRow(
            id=(row.UserId or "").strip().upper(),
            name=(row.Name or "").strip(),
            descr=(row.Descr or "").strip(),
            data=None,
            department=_row_department(row),
        )
        if not user.department or not user.position:
            profile = get_user_profile_by_fio(user.fio)
            return ErpUserRow(
                id=user.id,
                name=user.name,
                descr=user.descr,
                data=None,
                department=user.department or profile.department,
                position=user.position or profile.position,
            )
        return user
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to query v8users by id: {exc}") from exc
    finally:
        _release_connection(conn)


def search_user_fios(
    search: str | None = None,
    limit: int = 200,
    *,
    only_shown: bool = False,
) -> list[str]:
    """Search FIO catalog in erp_pm (read-only). Empty search returns first N names.

    only_shown: same list as the 1C login dialog ("Показывать в списке выбора", v8users.Show).
    """
    shown_sql = "AND v.Show = 1" if only_shown else ""
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        term = (search or "").strip()

        if term:
            # Prefix on whole FIO or any word — avoids "Ман" matching inside "Романовна".
            starts = f"{term}%"
            word_starts = f"% {term}%"
            cur.execute(
                f"""
                SELECT DISTINCT TOP (?) {_FIO_EXPR} AS Fio
                FROM dbo.v8users v WITH (NOLOCK)
                WHERE ({_FIO_EXPR} LIKE ?
                   OR {_FIO_EXPR} LIKE ?
                   OR LTRIM(RTRIM(v.Name)) LIKE ?
                   OR LTRIM(RTRIM(v.Name)) LIKE ?
                   OR LTRIM(RTRIM(v.Descr)) LIKE ?
                   OR LTRIM(RTRIM(v.Descr)) LIKE ?)
                   {shown_sql}
                ORDER BY Fio
                """,
                (limit, starts, word_starts, starts, word_starts, starts, word_starts),
            )
        else:
            cur.execute(
                f"""
                SELECT DISTINCT TOP (?) {_FIO_EXPR} AS Fio
                FROM dbo.v8users v WITH (NOLOCK)
                WHERE {_FIO_EXPR} <> N''
                   {shown_sql}
                ORDER BY Fio
                """,
                (limit,),
            )

        return [(row.Fio or "").strip() for row in cur.fetchall() if (row.Fio or "").strip()]
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to search v8users: {exc}") from exc
    finally:
        _release_connection(conn)


@dataclass(frozen=True, slots=True)
class ErpDirectoryRow:
    id: str
    fio: str


def search_user_directory(search: str | None = None, limit: int = 200) -> list[ErpDirectoryRow]:
    """1C v8users: id + ФИО for the chat directory."""
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        term = (search or "").strip()
        if term:
            starts = f"{term}%"
            word_starts = f"% {term}%"
            cur.execute(
                f"""
                SELECT DISTINCT TOP (?)
                    CONVERT(varchar(64), v.ID, 2) AS UserId,
                    {_FIO_EXPR} AS Fio
                FROM dbo.v8users v WITH (NOLOCK)
                WHERE {_FIO_EXPR} LIKE ?
                   OR {_FIO_EXPR} LIKE ?
                   OR LTRIM(RTRIM(v.Name)) LIKE ?
                   OR LTRIM(RTRIM(v.Name)) LIKE ?
                   OR LTRIM(RTRIM(v.Descr)) LIKE ?
                   OR LTRIM(RTRIM(v.Descr)) LIKE ?
                ORDER BY Fio
                """,
                (limit, starts, word_starts, starts, word_starts, starts, word_starts),
            )
        else:
            cur.execute(
                f"""
                SELECT DISTINCT TOP (?)
                    CONVERT(varchar(64), v.ID, 2) AS UserId,
                    {_FIO_EXPR} AS Fio
                FROM dbo.v8users v WITH (NOLOCK)
                WHERE {_FIO_EXPR} <> N''
                ORDER BY Fio
                """,
                (limit,),
            )
        rows: list[ErpDirectoryRow] = []
        for row in cur.fetchall():
            fio = (row.Fio or "").strip()
            user_id = (row.UserId or "").strip().upper()
            if fio and user_id:
                rows.append(ErpDirectoryRow(id=user_id, fio=fio))
        return rows
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to search v8users directory: {exc}") from exc
    finally:
        _release_connection(conn)


def list_departments(limit: int | None = None) -> list[str]:
    """Действующие подразделения из справочника 1С. Ликвидированные («(ликв.)») не возвращаем."""
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(
            """
            SELECT DISTINCT
                LTRIM(RTRIM(d._Description)) AS Dept
            FROM dbo._Reference513 d WITH (NOLOCK)
            WHERE LTRIM(RTRIM(d._Description)) <> N''
              AND LTRIM(RTRIM(d._Description)) NOT LIKE N'(ликв.)%'
              AND LTRIM(RTRIM(d._Description)) NOT LIKE N'(ликв)%'
              AND LTRIM(RTRIM(d._Description)) NOT LIKE N'[_]ликв%'
            ORDER BY Dept
            """
        )
        names = [(row.Dept or "").strip() for row in cur.fetchall() if (row.Dept or "").strip()]
        return names[:limit] if limit else names
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to list departments: {exc}") from exc
    finally:
        _release_connection(conn)


def _append_missing_heads(
    cur,
    manager_fio: str,
    departments: list[ErpOrgDept],
    people: list[ErpSubordinate],
    seen_people: set[str],
) -> list[ErpSubordinate]:
    missing = []
    for dept in departments:
        head = dept.head_fio
        if not head or head == manager_fio or head in seen_people:
            continue
        if head not in missing:
            missing.append(head)
    if not missing:
        return people
    placeholders = ",".join("?" * len(missing))
    cur.execute(
        f"""
        ;WITH latest AS (
            SELECT
                CAST(p._Description AS nvarchar(256)) AS Person,
                CAST(pos._Description AS nvarchar(256)) AS Position,
                CAST(hr._Description AS nvarchar(256)) AS HrDept,
                ROW_NUMBER() OVER (
                    PARTITION BY p._IDRRef
                    ORDER BY t._Fld43774 DESC
                ) AS rn
            FROM dbo._InfoRg43757 t WITH (NOLOCK)
            INNER JOIN dbo._Reference596 p WITH (NOLOCK)
                ON t._Fld43761RRef = p._IDRRef
            LEFT JOIN dbo._Reference164 pos WITH (NOLOCK)
                ON t._Fld43766RRef = pos._IDRRef
            LEFT JOIN dbo._Reference358 hr WITH (NOLOCK)
                ON t._Fld43765RRef = hr._IDRRef
            WHERE t._Fld43775 >= '5999-01-01'
              AND t._Fld43774 > '2002-01-01'
              AND LTRIM(RTRIM(p._Description)) IN ({placeholders})
        )
        SELECT Person, Position, HrDept
        FROM latest
        WHERE rn = 1
        """,
        missing,
    )
    found: dict[str, tuple[str, str]] = {}
    for row in cur.fetchall():
        found[(row.Person or "").strip()] = (
            (row.Position or "").strip(),
            (row.HrDept or "").strip(),
        )
    extra: list[ErpSubordinate] = []
    for head in missing:
        # Нет открытого назначения — руководитель уже уволен или переведён.
        hit = found.get(head)
        if not hit:
            continue
        position, department = hit
        if not department:
            department = next((d.name for d in departments if d.head_fio == head), "")
        extra.append(ErpSubordinate(fio=head, position=position, department=department))
        seen_people.add(head)
    return people + extra


@dataclass(frozen=True, slots=True)
class ErpStaffAssignment:
    fio: str
    position: str
    hr_department: str
    staff_folder: str
    staff_unit: str
    position_id: str = ""
    person_id: str = ""


# Latest open staffing row per person: DateTo near year 5999, newest DateFrom.
_CURRENT_STAFF_SQL = """
;WITH latest AS (
    SELECT
        CONVERT(varchar(64), p._IDRRef, 2) AS PersonId,
        CAST(p._Description AS nvarchar(256)) AS Person,
        CONVERT(varchar(64), pos._IDRRef, 2) AS PositionId,
        CAST(pos._Description AS nvarchar(256)) AS Position,
        CAST(hr._Description AS nvarchar(256)) AS HrDept,
        CAST(folder._Description AS nvarchar(256)) AS StaffFolder,
        CAST(s._Description AS nvarchar(256)) AS StaffUnit,
        ROW_NUMBER() OVER (
            PARTITION BY p._IDRRef
            ORDER BY t._Fld43774 DESC
        ) AS rn
    FROM dbo._InfoRg43757 t WITH (NOLOCK)
    INNER JOIN dbo._Reference596 p WITH (NOLOCK)
        ON t._Fld43761RRef = p._IDRRef
    INNER JOIN dbo._Reference613X1 s WITH (NOLOCK)
        ON t._Fld43767RRef = s._IDRRef
    LEFT JOIN dbo._Reference613X1 folder WITH (NOLOCK)
        ON s._ParentIDRRef = folder._IDRRef
    LEFT JOIN dbo._Reference164 pos WITH (NOLOCK)
        ON t._Fld43766RRef = pos._IDRRef
    LEFT JOIN dbo._Reference358 hr WITH (NOLOCK)
        ON t._Fld43765RRef = hr._IDRRef
    WHERE t._Fld43775 >= '5999-01-01'
      AND t._Fld43774 > '2002-01-01'
      AND LTRIM(RTRIM(ISNULL(s._Description, N''))) <> N''
)
SELECT PersonId, Person, PositionId, Position, HrDept, StaffFolder, StaffUnit
FROM latest
WHERE rn = 1
  AND LTRIM(RTRIM(ISNULL(Person, N''))) <> N''
"""


def _staff_from_rows(rows) -> list[ErpStaffAssignment]:
    return [
        ErpStaffAssignment(
            fio=(row.Person or "").strip(),
            person_id=(row.PersonId or "").strip().upper(),
            position_id=(row.PositionId or "").strip().upper(),
            position=(row.Position or "").strip(),
            hr_department=(row.HrDept or "").strip(),
            staff_folder=(row.StaffFolder or "").strip(),
            staff_unit=(row.StaffUnit or "").strip(),
        )
        for row in rows
    ]


def _query_current_staff(cur) -> list[ErpStaffAssignment]:
    cur.execute(_CURRENT_STAFF_SQL)
    return _staff_from_rows(cur.fetchall())


def list_current_staff() -> list[ErpStaffAssignment]:
    """Текущие назначения из 1С erp_pm (регистр _InfoRg43757), не снимок Postgres."""
    global _staff_cache
    now = time.monotonic()
    with _staff_cache_lock:
        cached = _staff_cache
        if cached is not None and now - cached[0] < _STAFF_CACHE_SEC:
            return list(cached[1])
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        rows = _query_current_staff(cur)
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to load current staff: {exc}") from exc
    finally:
        _release_connection(conn)
    with _staff_cache_lock:
        _staff_cache = (now, rows)
    return list(rows)


def load_org_structure() -> tuple[list[ErpOrgDept], list[ErpStaffAssignment]]:
    """Вся управленческая структура: подразделения (_Reference513) и текущие назначения.

    Помеченные на удаление подразделения не берём. Ликвидированные («(ликв.) …»)
    отсекает вызывающий код: признак хранится только в наименовании.
    """
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(
            """
            SELECT
                CONVERT(varchar(64), d._IDRRef, 2) AS DeptId,
                CAST(d._Description AS nvarchar(256)) AS Dept,
                CONVERT(varchar(64), d._ParentIDRRef, 2) AS ParentId,
                CAST(hp._Description AS nvarchar(256)) AS HeadFio
            FROM dbo._Reference513 d WITH (NOLOCK)
            LEFT JOIN dbo._Reference596 hp WITH (NOLOCK)
                ON d._Fld14523RRef = hp._IDRRef
            WHERE d._Marked = 0x00
              AND LTRIM(RTRIM(d._Description)) <> N''
            """
        )
        departments = [
            ErpOrgDept(
                id=(row.DeptId or "").strip().upper(),
                name=(row.Dept or "").strip(),
                parent_id=(row.ParentId or "").strip().upper(),
                head_fio=(row.HeadFio or "").strip(),
            )
            for row in cur.fetchall()
        ]
        return departments, _query_current_staff(cur)
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to load org structure: {exc}") from exc
    finally:
        _release_connection(conn)


def staff_in_department(name: str) -> list[tuple[str, str]]:
    """Все текущие сотрудники подразделения и вложенных в него, без ликвидированных."""
    title = (name or "").strip()
    if not title:
        return []
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(
            """
            SELECT
                CONVERT(varchar(64), d._IDRRef, 2) AS DeptId,
                LTRIM(RTRIM(CAST(d._Description AS nvarchar(256)))) AS Dept,
                CONVERT(varchar(64), d._ParentIDRRef, 2) AS ParentId,
                LTRIM(RTRIM(CAST(hp._Description AS nvarchar(256)))) AS HeadFio
            FROM dbo._Reference513 d WITH (NOLOCK)
            LEFT JOIN dbo._Reference596 hp WITH (NOLOCK)
                ON d._Fld14523RRef = hp._IDRRef
            WHERE d._Marked = 0x00
              AND LTRIM(RTRIM(d._Description)) <> N''
            """
        )
        rows = [
            (
                (row.DeptId or "").strip().upper(),
                (row.Dept or "").strip(),
                (row.ParentId or "").strip().upper(),
                (row.HeadFio or "").strip(),
            )
            for row in cur.fetchall()
        ]
        names = _department_tree_names(rows, title)
        if not names:
            names = {title}
        placeholders = ",".join("?" for _ in names)
        params = list(names) + list(names)
        cur.execute(
            f"""
            ;WITH latest AS (
                SELECT
                    CAST(p._Description AS nvarchar(256)) AS Person,
                    CAST(pos._Description AS nvarchar(256)) AS Position,
                    LTRIM(RTRIM(CAST(hr._Description AS nvarchar(256)))) AS HrDept,
                    LTRIM(RTRIM(CAST(folder._Description AS nvarchar(256)))) AS StaffFolder,
                    LTRIM(RTRIM(CAST(s._Description AS nvarchar(256)))) AS StaffUnit,
                    ROW_NUMBER() OVER (
                        PARTITION BY p._IDRRef
                        ORDER BY t._Fld43774 DESC
                    ) AS rn
                FROM dbo._InfoRg43757 t WITH (NOLOCK)
                INNER JOIN dbo._Reference596 p WITH (NOLOCK)
                    ON t._Fld43761RRef = p._IDRRef
                INNER JOIN dbo._Reference613X1 s WITH (NOLOCK)
                    ON t._Fld43767RRef = s._IDRRef
                LEFT JOIN dbo._Reference613X1 folder WITH (NOLOCK)
                    ON s._ParentIDRRef = folder._IDRRef
                LEFT JOIN dbo._Reference164 pos WITH (NOLOCK)
                    ON t._Fld43766RRef = pos._IDRRef
                LEFT JOIN dbo._Reference358 hr WITH (NOLOCK)
                    ON t._Fld43765RRef = hr._IDRRef
                WHERE t._Fld43775 >= '5999-01-01'
                  AND t._Fld43774 > '2002-01-01'
                  AND LTRIM(RTRIM(ISNULL(s._Description, N''))) <> N''
            )
            SELECT Person, Position, HrDept, StaffFolder, StaffUnit
            FROM latest
            WHERE rn = 1
              AND LTRIM(RTRIM(ISNULL(Person, N''))) <> N''
              AND (
                    HrDept IN ({placeholders})
                    OR StaffFolder IN ({placeholders})
              )
            """,
            params,
        )
        people: dict[str, tuple[str, str]] = {}
        for row in cur.fetchall():
            fio = (row.Person or "").strip()
            position = (row.Position or "").strip()
            staff_unit = (row.StaffUnit or "").strip()
            if not fio or _is_liquidated_label(fio) or _is_liquidated_label(position) or _is_liquidated_label(staff_unit):
                continue
            people.setdefault(fio.lower(), (fio, position))
        for _dept_id, dept_name, _parent, head in rows:
            if dept_name in names and head and not _is_liquidated_label(head):
                people.setdefault(head.lower(), (head, "Руководитель"))
        return [people[key] for key in sorted(people)]
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to list department staff: {exc}") from exc
    finally:
        _release_connection(conn)


def _is_liquidated_label(value: str) -> bool:
    text = (value or "").strip().lower()
    return text.startswith("(ликв") or text.startswith("_ликв")


def _department_tree_names(rows: list[tuple[str, str, str, str]], title: str) -> set[str]:
    wanted = title.strip().lower()
    by_id = {dept_id: (dept_name, parent_id) for dept_id, dept_name, parent_id, _head in rows if dept_id}
    roots = [dept_id for dept_id, (dept_name, _parent) in by_id.items() if dept_name.lower() == wanted]
    if not roots:
        return set()
    children: dict[str, list[str]] = {}
    for dept_id, (_dept_name, parent_id) in by_id.items():
        children.setdefault(parent_id, []).append(dept_id)
    names: set[str] = set()
    stack = list(roots)
    seen: set[str] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        dept_name = by_id[current][0]
        if not _is_liquidated_label(dept_name):
            names.add(dept_name)
        stack.extend(children.get(current, []))
    return names


def load_subordinate_org(fio: str) -> tuple[ErpUserProfile, list[ErpOrgDept], list[ErpSubordinate]]:
    """Active people under departments headed by FIO (erp_pm org + staffing).

    Skips dismissed/transferred: only the latest open staffing assignment
    (DateTo >= 5999, DateFrom after 2002) still inside the headed subtree.
    Co-holders of the manager's own staff unit are excluded.
    """
    fio = fio.strip()
    if not fio:
        return ErpUserProfile(fio=""), [], []

    profile = get_user_profile_by_fio(fio)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        cur.execute(
            """
            ;WITH headed AS (
                SELECT d._IDRRef, d._Description, d._ParentIDRRef, d._Fld14523RRef
                FROM dbo._Reference513 d WITH (NOLOCK)
                INNER JOIN dbo._Reference596 p WITH (NOLOCK)
                    ON d._Fld14523RRef = p._IDRRef
                WHERE LTRIM(RTRIM(p._Description)) = ?
                  AND d._Marked = 0x00
                  AND LTRIM(RTRIM(d._Description)) <> N''
            ),
            tree AS (
                SELECT _IDRRef, _Description, _ParentIDRRef, _Fld14523RRef, CAST(1 AS int) AS IsRoot
                FROM headed
                UNION ALL
                SELECT c._IDRRef, c._Description, c._ParentIDRRef, c._Fld14523RRef, 0
                FROM dbo._Reference513 c WITH (NOLOCK)
                INNER JOIN tree t ON c._ParentIDRRef = t._IDRRef
                WHERE c._Marked = 0x00
                  AND LTRIM(RTRIM(c._Description)) <> N''
            )
            SELECT
                CONVERT(varchar(64), t._IDRRef, 2) AS DeptId,
                CAST(t._Description AS nvarchar(256)) AS Dept,
                CONVERT(varchar(64), t._ParentIDRRef, 2) AS ParentId,
                t.IsRoot,
                CAST(hp._Description AS nvarchar(256)) AS HeadFio
            FROM tree t
            LEFT JOIN dbo._Reference596 hp WITH (NOLOCK)
                ON t._Fld14523RRef = hp._IDRRef
            OPTION (MAXRECURSION 32)
            """,
            (fio,),
        )
        departments: list[ErpOrgDept] = []
        dept_names: list[str] = []
        seen_depts: set[str] = set()
        for row in cur.fetchall():
            name = (row.Dept or "").strip()
            dept_id = (row.DeptId or "").strip().upper()
            if not name or dept_id in seen_depts:
                continue
            seen_depts.add(dept_id)
            departments.append(
                ErpOrgDept(
                    id=dept_id,
                    name=name,
                    parent_id=(row.ParentId or "").strip().upper(),
                    is_root=int(row.IsRoot or 0) == 1,
                    head_fio=(row.HeadFio or "").strip(),
                )
            )
            if name not in dept_names:
                dept_names.append(name)

        if not dept_names:
            return profile, [], []

        cur.execute(
            """
            SELECT TOP 1 CONVERT(varchar(64), t._Fld43767RRef, 2) AS StaffId
            FROM dbo._Reference596 p WITH (NOLOCK)
            INNER JOIN dbo._InfoRg43757 t WITH (NOLOCK)
                ON t._Fld43761RRef = p._IDRRef
            INNER JOIN dbo._Reference613X1 s WITH (NOLOCK)
                ON t._Fld43767RRef = s._IDRRef
            WHERE LTRIM(RTRIM(p._Description)) = ?
              AND t._Fld43775 >= '5999-01-01'
              AND t._Fld43774 > '2002-01-01'
              AND LTRIM(RTRIM(s._Description)) <> N''
            ORDER BY t._Fld43774 DESC
            """,
            (fio,),
        )
        staff_row = cur.fetchone()
        manager_staff_id = ((staff_row.StaffId or "").strip().upper() if staff_row else "")

        placeholders = ",".join("?" * len(dept_names))
        cur.execute(
            f"""
            ;WITH latest AS (
                SELECT
                    CAST(p._Description AS nvarchar(256)) AS Person,
                    CAST(pos._Description AS nvarchar(256)) AS Position,
                    CAST(hr._Description AS nvarchar(256)) AS HrDept,
                    CAST(folder._Description AS nvarchar(256)) AS StaffFolder,
                    CONVERT(varchar(64), t._Fld43767RRef, 2) AS StaffId,
                    ROW_NUMBER() OVER (
                        PARTITION BY p._IDRRef
                        ORDER BY t._Fld43774 DESC
                    ) AS rn
                FROM dbo._InfoRg43757 t WITH (NOLOCK)
                INNER JOIN dbo._Reference596 p WITH (NOLOCK)
                    ON t._Fld43761RRef = p._IDRRef
                INNER JOIN dbo._Reference613X1 s WITH (NOLOCK)
                    ON t._Fld43767RRef = s._IDRRef
                LEFT JOIN dbo._Reference613X1 folder WITH (NOLOCK)
                    ON s._ParentIDRRef = folder._IDRRef
                LEFT JOIN dbo._Reference164 pos WITH (NOLOCK)
                    ON t._Fld43766RRef = pos._IDRRef
                LEFT JOIN dbo._Reference358 hr WITH (NOLOCK)
                    ON t._Fld43765RRef = hr._IDRRef
                WHERE t._Fld43775 >= '5999-01-01'
                  AND t._Fld43774 > '2002-01-01'
                  AND LTRIM(RTRIM(ISNULL(s._Description, N''))) <> N''
            )
            SELECT Person, Position, HrDept, StaffFolder, StaffId
            FROM latest
            WHERE rn = 1
              AND LTRIM(RTRIM(Person)) <> ?
              AND (
                    LTRIM(RTRIM(ISNULL(HrDept, N''))) IN ({placeholders})
                 OR LTRIM(RTRIM(ISNULL(StaffFolder, N''))) IN ({placeholders})
              )
            ORDER BY Person
            """,
            [fio, *dept_names, *dept_names],
        )
        name_set = set(dept_names)
        people: list[ErpSubordinate] = []
        seen_people: set[str] = set()
        for row in cur.fetchall():
            person = (row.Person or "").strip()
            staff_id = (row.StaffId or "").strip().upper()
            if not person or person in seen_people:
                continue
            if manager_staff_id and staff_id == manager_staff_id:
                continue
            hr_dept = (row.HrDept or "").strip()
            folder = (row.StaffFolder or "").strip()
            department = hr_dept if hr_dept in name_set else (folder if folder in name_set else hr_dept or folder)
            seen_people.add(person)
            people.append(
                ErpSubordinate(
                    fio=person,
                    position=(row.Position or "").strip(),
                    department=department,
                )
            )
        people = _append_missing_heads(cur, fio, departments, people, seen_people)
        return profile, departments, people
    except pyodbc.Error as exc:
        raise ErpSqlError(f"Failed to load subordinates: {exc}") from exc
    finally:
        _release_connection(conn)
