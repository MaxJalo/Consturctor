"""Публикация агента платформы в базу оркестратора: public.workflows Constructor.

«Для всех» — одна запись автора библиотеки. Каталог оркестратора
(AgentLibraryGridTab) показывает только агентов, у владельца которых в ФИО есть
«Ильченко», поэтому публичная копия ставится этому пользователю.

«Выборочно» — копия тем пользователям, которые видны на странице входа
оркестратора (1С, «Показывать в списке выбора», GET /api/v1/auth/users?only_shown=true).
У копии стоит library_source_id, и каталог её не берёт: агент виден только
на доске выбранного пользователя.

«Владельцу» — агент, созданный в Constructor, записывается тому, кто вошёл (id и ФИО из JWT).
Копия помечена platform_owner: публикации «для всех» и «выборочно» её не снимают.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import Engine

from app.config import settings
from app.platform.sessions import PlatformAgent
from app.tools.constructor_session import ConstructorSessionError, access_token

# Каталог библиотеки оркестратора оставляет только агентов этого автора.
_LIBRARY_AUTHOR = "%ильченко%"
_LOGIN_LIMIT = 5000


class LibraryError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


_USERS = text(
    """
    SELECT id, btrim(fio) AS fio, btrim(position) AS position, btrim(department) AS department
    FROM users
    WHERE btrim(fio) <> ''
    """
)
_LIBRARY_AUTHORS = text(
    """
    SELECT id, btrim(fio) AS fio, btrim(position) AS position, btrim(department) AS department
    FROM users
    WHERE fio ILIKE :pattern AND btrim(fio) <> ''
    """
)
_FIND = text(
    """
    SELECT id, user_id
    FROM workflows
    WHERE notes = :notes
    ORDER BY updated_at DESC
    """
)
_FIND_OWNED = text(
    """
    SELECT id, local_run
    FROM workflows
    WHERE notes = :notes AND user_id = :user_id
    ORDER BY updated_at DESC
    """
)
_INSERT_USER = text(
    """
    INSERT INTO users (
        id, fio, department, position, activity_status, is_support, created_at, updated_at
    ) VALUES (
        :id, :fio, :department, :position, 'online', false, :now, :now
    )
    ON CONFLICT (id) DO NOTHING
    """
)
_INSERT = text(
    """
    INSERT INTO workflows (
        id, user_id, title, phase, notes, document_name, document_text,
        plan_json, attachments_meta, local_run,
        plan_agent_id, plan_run_id, exec_agent_id, exec_run_id,
        last_result, branch, pr_url, created_at, updated_at
    ) VALUES (
        :id, :user_id, :title, 'done', :notes, '', '',
        CAST(:plan_json AS json), CAST('{}' AS json), CAST(:local_run AS json),
        '', '', '', '',
        '', '', '', :now, :now
    )
    """
)
_UPDATE = text(
    """
    UPDATE workflows SET
        user_id = :user_id,
        title = :title,
        phase = 'done',
        plan_json = CAST(:plan_json AS json),
        local_run = CAST(:local_run AS json),
        updated_at = :now
    WHERE id = :id
    """
)
_RETIRE = (
    text(
        """
        UPDATE workflows SET
            phase = 'deleted',
            local_run = CAST(
                jsonb_set(
                    CAST(COALESCE(local_run, CAST('{}' AS json)) AS jsonb),
                    '{deleted}',
                    CAST('true' AS jsonb),
                    true
                ) AS json
            ),
            updated_at = :now
        WHERE notes = :notes AND phase <> 'deleted' AND id NOT IN :keep
            AND COALESCE(local_run ->> 'platform_owner', '') <> 'true'
        """
    )
    .bindparams(bindparam("keep", expanding=True))
)


@lru_cache(maxsize=1)
def _engine() -> Engine:
    return create_engine(
        settings.constructor_database_url,
        pool_pre_ping=True,
        pool_size=1,
        max_overflow=1,
        future=True,
        connect_args={"connect_timeout": settings.constructor_connect_timeout},
    )


def _mark(agent_id: str) -> str:
    return f"platform:{agent_id}"


def _erp_rank(user_id: str) -> int:
    """Настоящий id 1С — 32 hex. Тестовые копии вроде E11C4E11K… проигрывают."""
    token = user_id.strip().upper()
    if len(token) == 32 and all(char in "0123456789ABCDEF" for char in token):
        return 1
    return 0


def _prefer(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return max(rows, key=lambda row: (_erp_rank(str(row.get("id") or "")), str(row.get("id") or "")))


def _by_fio(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        fio = str(row.get("fio") or "").strip()
        if fio and str(row.get("id") or "").strip():
            grouped.setdefault(fio.casefold(), []).append(row)
    return {key: _prefer(items) for key, items in grouped.items()}


def _documents(agent: PlatformAgent, *, grant: str, owner: bool = False) -> tuple[str, str]:
    title = agent.title.strip() or "Без названия"
    instruction = agent.instruction.strip()
    plan = {
        "title": title,
        "goal": ((agent.passport.goal if agent.passport else "") or agent.request).strip(),
        "playbook": {"name": title, "instructions": instruction, "status": "verified"},
    }
    run: dict[str, Any] = {
        "published": True,
        "status": "published",
        "kind": "agent",
        "unformed": False,
        "deleted": False,
        "paused": False,
        "runtime": "cursor",
        "ui_mode": "chat",
        "playbook": {"name": title, "instructions": instruction, "status": "verified"},
        "platform": {
            "agent_id": agent.id,
            "config_id": agent.config_id,
            "passport": agent.passport.model_dump() if agent.passport else None,
            "icon_svg": agent.icon_svg,
            "schedule": (
                {**agent.schedule.model_dump(), "summary": agent.schedule.summary()} if agent.schedule else None
            ),
        },
    }
    # Копия «только этим людям» не должна снова попасть в общий каталог.
    if grant:
        run["library_source_id"] = grant
    if owner:
        run["platform_owner"] = True
    return json.dumps(plan, ensure_ascii=False), json.dumps(run, ensure_ascii=False)


def _login_fios() -> list[str]:
    """Те же ФИО, что подсказка на странице входа оркестратора."""
    url = f"{settings.constructor_api_url.rstrip('/')}/api/v1/auth/users"
    try:
        response = httpx.get(
            url,
            params={"only_shown": "true", "limit": str(_LOGIN_LIMIT)},
            timeout=30.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise LibraryError(f"Список пользователей оркестратора недоступен: {exc}", status_code=502) from exc
    if response.status_code >= 400:
        raise LibraryError(
            f"Список пользователей оркестратора: HTTP {response.status_code}",
            status_code=502,
        )
    raw = response.json().get("items")
    if not isinstance(raw, list):
        raise LibraryError("Оркестратор вернул пустой список пользователей", status_code=502)
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        fio = str(item or "").strip()
        key = fio.casefold()
        if fio and key not in seen:
            seen.add(key)
            names.append(fio)
    if not names:
        raise LibraryError("На странице входа оркестратора нет пользователей", status_code=502)
    return names


def list_login_users() -> list[dict[str, str]]:
    """Пользователи страницы входа. id пустой, если человек ещё не входил в оркестратор."""
    names = _login_fios()
    with _engine().connect() as conn:
        known = _by_fio([dict(row) for row in conn.execute(_USERS).mappings()])
    items: list[dict[str, str]] = []
    for fio in names:
        row = known.get(fio.casefold())
        items.append(
            {
                "id": str(row["id"]).strip() if row else "",
                "fio": fio,
                "position": str(row["position"] or "").strip() if row else "",
                "department": str(row["department"] or "").strip() if row else "",
            }
        )
    return items


def find_user(fio: str) -> dict[str, str] | None:
    """Пользователь оркестратора по ФИО: должность и подразделение из базы Constructor."""
    key = fio.strip().casefold()
    if not key:
        return None
    with _engine().connect() as conn:
        row = _by_fio([dict(row) for row in conn.execute(_USERS).mappings()]).get(key)
    if row is None:
        return None
    return {
        "fio": str(row["fio"] or "").strip(),
        "position": str(row["position"] or "").strip(),
        "department": str(row["department"] or "").strip(),
    }


def _directory_user(fio: str, token: str) -> dict[str, str]:
    url = f"{settings.constructor_api_url.rstrip('/')}/api/v1/auth/directory"
    try:
        response = httpx.get(
            url,
            params={"search": fio},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise LibraryError(f"Справочник оркестратора недоступен: {exc}", status_code=502) from exc
    if response.status_code in (401, 403):
        raise LibraryError("Оркестратор не принял сессию для справочника пользователей", status_code=502)
    if response.status_code >= 400:
        raise LibraryError(f"Справочник оркестратора: HTTP {response.status_code}", status_code=502)
    raw = response.json().get("items")
    exact = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("fio") or "").strip()
            user_id = str(item.get("id") or "").strip()
            if user_id and name.casefold() == fio.casefold():
                exact.append(item)
    if not exact:
        raise LibraryError(f"В 1С нет пользователя «{fio}»")
    picked = _prefer(
        [
            {
                "id": str(item.get("id") or "").strip(),
                "fio": str(item.get("fio") or "").strip(),
                "position": str(item.get("position") or "").strip(),
                "department": str(item.get("department") or "").strip(),
            }
            for item in exact
        ]
    )
    return picked


def _ensure_user(conn: Any, fio: str, known: dict[str, dict[str, Any]], token: str) -> str:
    row = known.get(fio.casefold())
    if row:
        return str(row["id"]).strip()
    if not token:
        try:
            token = access_token()
        except ConstructorSessionError as exc:
            raise LibraryError(str(exc), status_code=502) from exc
    found = _directory_user(fio, token)
    now = datetime.now(timezone.utc)
    conn.execute(
        _INSERT_USER,
        {
            "id": found["id"],
            "fio": found["fio"] or fio,
            "department": found["department"],
            "position": found["position"],
            "now": now,
        },
    )
    known[fio.casefold()] = found
    return found["id"]


def _library_owner(conn: Any, known: dict[str, dict[str, Any]]) -> str:
    authors = _by_fio([dict(row) for row in conn.execute(_LIBRARY_AUTHORS, {"pattern": _LIBRARY_AUTHOR}).mappings()])
    if authors:
        picked = _prefer(list(authors.values()))
        known[str(picked["fio"]).casefold()] = picked
        return str(picked["id"]).strip()
    for fio in _login_fios():
        if "ильченко" in fio.casefold():
            return _ensure_user(conn, fio, known, "")
    raise LibraryError(
        "В оркестраторе нет пользователя Ильченко — библиотека показывает только агентов этого автора"
    )


def _chosen_fios(raw: list[str]) -> list[str]:
    pending: list[str] = []
    for item in raw:
        fio = item.strip()
        if fio and fio.casefold() not in {name.casefold() for name in pending}:
            pending.append(fio)
    if not pending:
        raise LibraryError("Выберите хотя бы одного пользователя")
    allowed = {fio.casefold(): fio for fio in _login_fios()}
    chosen: list[str] = []
    unknown: list[str] = []
    for fio in pending:
        canonical = allowed.get(fio.casefold())
        if canonical is None:
            unknown.append(fio)
            continue
        if canonical not in chosen:
            chosen.append(canonical)
    if unknown:
        sample = ", ".join(unknown[:3])
        raise LibraryError(f"Этих пользователей нет на странице входа: {sample}")
    if not chosen:
        raise LibraryError("Выберите хотя бы одного пользователя")
    return chosen


def publish(agent: PlatformAgent, *, audience: str = "all", fios: list[str] | None = None) -> list[str]:
    """Поставить агента в библиотеку («all») или выдать копиями выбранным людям («selected»)."""
    if audience not in {"all", "selected"}:
        raise LibraryError("Неизвестный режим публикации")
    if not agent.instruction.strip():
        raise LibraryError("У агента нет инструкции")
    chosen = _chosen_fios(list(fios or [])) if audience == "selected" else []
    grant = _mark(agent.id) if audience == "selected" else ""
    plan_json, local_run = _documents(agent, grant=grant)
    now = datetime.now(timezone.utc)
    mark = _mark(agent.id)
    title = agent.title.strip() or "Без названия"
    with _engine().begin() as conn:
        known = _by_fio([dict(row) for row in conn.execute(_USERS).mappings()])
        token = ""
        if audience == "all":
            user_ids = [_library_owner(conn, known)]
        else:
            user_ids = []
            for fio in chosen:
                if not token and fio.casefold() not in known:
                    try:
                        token = access_token()
                    except ConstructorSessionError as exc:
                        raise LibraryError(
                            f"Пользователя «{fio}» ещё нет в базе оркестратора, "
                            f"а получить его id из 1С не удалось: {exc}",
                            status_code=502,
                        ) from exc
                user_ids.append(_ensure_user(conn, fio, known, token))
        existing: dict[str, list[str]] = {}
        for row in conn.execute(_FIND, {"notes": mark}).mappings():
            existing.setdefault(str(row["user_id"]), []).append(str(row["id"]))
        kept: list[str] = []
        for user_id in dict.fromkeys(user_ids):
            payload = {
                "user_id": user_id,
                "title": title,
                "notes": mark,
                "plan_json": plan_json,
                "local_run": local_run,
                "now": now,
            }
            rows = existing.get(user_id) or []
            if rows:
                conn.execute(_UPDATE, {**payload, "id": rows[0]})
                kept.append(rows[0])
            else:
                workflow_id = str(uuid4())
                conn.execute(_INSERT, {**payload, "id": workflow_id})
                kept.append(workflow_id)
        if kept:
            conn.execute(_RETIRE, {"now": now, "notes": mark, "keep": kept})
    return kept


def _token_owner() -> tuple[str, str]:
    """id и ФИО пользователя из JWT Constructor, под которым работает платформа."""
    try:
        token = access_token()
    except ConstructorSessionError as exc:
        raise LibraryError(str(exc), status_code=502) from exc
    parts = token.split(".")
    try:
        raw = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(raw))
    except (IndexError, ValueError, binascii.Error) as exc:
        raise LibraryError("Сессия Constructor не похожа на JWT", status_code=502) from exc
    user_id = str(payload.get("sub") or "").strip() if isinstance(payload, dict) else ""
    fio = str(payload.get("fio") or "").strip() if isinstance(payload, dict) else ""
    if not user_id:
        raise LibraryError("В сессии Constructor нет id пользователя", status_code=502)
    return user_id, fio or settings.constructor_user_fio.strip()


def _write_owner(agent: PlatformAgent) -> tuple[str, dict[str, Any]]:
    if not agent.instruction.strip():
        raise LibraryError("У агента нет инструкции")
    user_id, fio = _token_owner()
    mark = _mark(agent.id)
    plan_json, local_run = _documents(agent, grant=mark, owner=True)
    run = json.loads(local_run)
    now = datetime.now(timezone.utc)
    with _engine().begin() as conn:
        conn.execute(_INSERT_USER, {"id": user_id, "fio": fio, "department": "", "position": "", "now": now})
        rows = list(conn.execute(_FIND_OWNED, {"notes": mark, "user_id": user_id}).mappings())
        # Расписание в Constructor меняет только apply_schedule: по разнице schedule_draft backend
        # пересобирает триггеры, поэтому прямая запись оставляет прежний черновик.
        previous = rows[0]["local_run"] if rows else None
        previous = json.loads(previous) if isinstance(previous, str) else previous
        if isinstance(previous, dict) and isinstance(previous.get("schedule_draft"), dict):
            run["schedule_draft"] = previous["schedule_draft"]
        payload = {
            "user_id": user_id,
            "title": agent.title.strip() or "Без названия",
            "notes": mark,
            "plan_json": plan_json,
            "local_run": json.dumps(run, ensure_ascii=False),
            "now": now,
        }
        if rows:
            workflow_id = str(rows[0]["id"])
            conn.execute(_UPDATE, {**payload, "id": workflow_id})
        else:
            workflow_id = str(uuid4())
            conn.execute(_INSERT, {**payload, "id": workflow_id})
    return workflow_id, run


def assign_owner(agent: PlatformAgent) -> str:
    """Записать агента вошедшему пользователю: одна запись на агента, повторный вызов её обновляет."""
    return _write_owner(agent)[0]


def apply_schedule(agent: PlatformAgent) -> str:
    """Подтверждённое расписание — в Constructor: schedule_draft агента и триггеры, по которым его запускает оркестратор.

    Триггеры пересобирает сам backend (PATCH local-run → sync_recurring_triggers_from_draft);
    «вручную» снимает плановые запуски.
    """
    if agent.schedule is None or not agent.schedule.confirmed:
        raise LibraryError("Расписание ещё не подтверждено")
    workflow_id, run = _write_owner(agent)
    run["schedule_draft"] = {
        "name": agent.title.strip(),
        "goal": (agent.passport.goal if agent.passport else "") or agent.request.strip()[:500],
        "triggers": agent.schedule.triggers(),
    }
    try:
        token = access_token()
    except ConstructorSessionError as exc:
        raise LibraryError(str(exc), status_code=502) from exc
    url = f"{settings.constructor_api_url.rstrip('/')}/api/v1/workflows/{workflow_id}/local-run"
    try:
        response = httpx.patch(
            url,
            json={"local_run": run},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise LibraryError(f"Constructor недоступен: {exc}", status_code=502) from exc
    if response.status_code in (401, 403):
        raise LibraryError("Constructor не принял сессию — войдите заново", status_code=502)
    if response.status_code >= 400:
        raise LibraryError(f"Constructor не сохранил расписание: HTTP {response.status_code}", status_code=502)
    return workflow_id
