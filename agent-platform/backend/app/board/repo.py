"""Где лежит лист агентов: таблицы turbotest.board_* общей базы Constructor.

Строки — словари. Плитка: id, owner, agent_key, agent_title, content, position, created_at, updated_at.
Область: id, owner, agent_key, agent_title, title, width, height, html, css, js, data, service,
service_state, code_rev, data_rev, created_at, updated_at. У одного агента одного владельца — одна область.
service — что запускать (с файлами сервиса), service_state — что о нём сообщил Оркестратор; save_area
service_state не трогает, а данные сервиса пишет set_data, не перезаписывая код области.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from functools import lru_cache
from typing import Any, Protocol

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from app.config import settings


class BoardUnavailable(RuntimeError):
    pass


class Repo(Protocol):
    def list_tiles(self, owner: str) -> list[dict[str, Any]]: ...
    def save_tile(self, row: dict[str, Any]) -> None: ...
    def delete_tile(self, owner: str, agent_key: str, tile_id: str) -> bool: ...
    def list_areas(self, owner: str) -> list[dict[str, Any]]: ...
    def area(self, owner: str, agent_key: str) -> dict[str, Any] | None: ...
    def area_by_id(self, area_id: str) -> dict[str, Any] | None: ...
    def save_area(self, row: dict[str, Any]) -> None: ...
    def set_data(self, area_id: str, data: Any, updated_at: datetime) -> int | None: ...
    def set_service_state(self, area_id: str, state: dict[str, Any]) -> None: ...
    def delete_area(self, owner: str, agent_key: str) -> bool: ...


class MemoryRepo:
    """Лист в памяти процесса — для тестов."""

    def __init__(self) -> None:
        self.tiles: dict[str, dict[str, Any]] = {}
        self.areas: dict[str, dict[str, Any]] = {}

    def list_tiles(self, owner: str) -> list[dict[str, Any]]:
        rows = [dict(row) for row in self.tiles.values() if row["owner"] == owner]
        return sorted(rows, key=lambda row: (row["position"], row["created_at"]))

    def save_tile(self, row: dict[str, Any]) -> None:
        self.tiles[row["id"]] = dict(row)

    def delete_tile(self, owner: str, agent_key: str, tile_id: str) -> bool:
        row = self.tiles.get(tile_id)
        if row is None or (row["owner"], row["agent_key"]) != (owner, agent_key):
            return False
        del self.tiles[tile_id]
        return True

    def list_areas(self, owner: str) -> list[dict[str, Any]]:
        rows = [dict(row) for row in self.areas.values() if row["owner"] == owner]
        return sorted(rows, key=lambda row: row["created_at"])

    def area(self, owner: str, agent_key: str) -> dict[str, Any] | None:
        found = next((row for row in self.areas.values() if (row["owner"], row["agent_key"]) == (owner, agent_key)), None)
        return dict(found) if found else None

    def area_by_id(self, area_id: str) -> dict[str, Any] | None:
        row = self.areas.get(area_id)
        return dict(row) if row else None

    def save_area(self, row: dict[str, Any]) -> None:
        kept = (self.areas.get(row["id"]) or {}).get("service_state")
        self.areas[row["id"]] = {**row, "service_state": kept}

    def set_data(self, area_id: str, data: Any, updated_at: datetime) -> int | None:
        row = self.areas.get(area_id)
        if row is None:
            return None
        row.update(data=data, data_rev=row["data_rev"] + 1, updated_at=updated_at)
        return row["data_rev"]

    def set_service_state(self, area_id: str, state: dict[str, Any]) -> None:
        if area_id in self.areas:
            self.areas[area_id]["service_state"] = dict(state)

    def delete_area(self, owner: str, agent_key: str) -> bool:
        found = self.area(owner, agent_key)
        if found is None:
            return False
        del self.areas[found["id"]]
        return True


_DDL = (
    "CREATE SCHEMA IF NOT EXISTS turbotest",
    """
    CREATE TABLE IF NOT EXISTS turbotest.board_tiles (
        id uuid PRIMARY KEY,
        owner text NOT NULL,
        agent_key text NOT NULL,
        agent_title text NOT NULL DEFAULT '',
        content jsonb NOT NULL,
        position integer NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS board_tiles_owner ON turbotest.board_tiles (owner, position, created_at)",
    """
    CREATE TABLE IF NOT EXISTS turbotest.board_areas (
        id uuid PRIMARY KEY,
        owner text NOT NULL,
        agent_key text NOT NULL,
        agent_title text NOT NULL DEFAULT '',
        title text NOT NULL DEFAULT '',
        width text NOT NULL DEFAULT 'half',
        height integer NOT NULL DEFAULT 360,
        html text NOT NULL DEFAULT '',
        css text NOT NULL DEFAULT '',
        js text NOT NULL DEFAULT '',
        data jsonb,
        service jsonb,
        code_rev integer NOT NULL DEFAULT 1,
        data_rev integer NOT NULL DEFAULT 1,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL,
        CONSTRAINT board_areas_agent UNIQUE (owner, agent_key)
    )
    """,
    "ALTER TABLE turbotest.board_areas ADD COLUMN IF NOT EXISTS service_state jsonb",
)
_TILE_COLUMNS = "id::text AS id, owner, agent_key, agent_title, content, position, created_at, updated_at"
_AREA_COLUMNS = (
    "id::text AS id, owner, agent_key, agent_title, title, width, height, html, css, js, data, service, "
    "service_state, code_rev, data_rev, created_at, updated_at"
)
# Чужую плитку или область не перезаписать и в обход проверок: ON CONFLICT сверяет владельца и агента.
_SAVE_TILE = text(
    """
    INSERT INTO turbotest.board_tiles (id, owner, agent_key, agent_title, content, position, created_at, updated_at)
    VALUES (CAST(:id AS uuid), :owner, :agent_key, :agent_title, CAST(:content AS jsonb), :position,
            :created_at, :updated_at)
    ON CONFLICT (id) DO UPDATE SET
        agent_title = EXCLUDED.agent_title,
        content = EXCLUDED.content,
        position = EXCLUDED.position,
        updated_at = EXCLUDED.updated_at
    WHERE turbotest.board_tiles.owner = EXCLUDED.owner AND turbotest.board_tiles.agent_key = EXCLUDED.agent_key
    """
)
_SAVE_AREA = text(
    """
    INSERT INTO turbotest.board_areas (
        id, owner, agent_key, agent_title, title, width, height, html, css, js, data, service,
        code_rev, data_rev, created_at, updated_at
    ) VALUES (
        CAST(:id AS uuid), :owner, :agent_key, :agent_title, :title, :width, :height, :html, :css, :js,
        CAST(:data AS jsonb), CAST(:service AS jsonb), :code_rev, :data_rev, :created_at, :updated_at
    )
    ON CONFLICT (owner, agent_key) DO UPDATE SET
        agent_title = EXCLUDED.agent_title,
        title = EXCLUDED.title,
        width = EXCLUDED.width,
        height = EXCLUDED.height,
        html = EXCLUDED.html,
        css = EXCLUDED.css,
        js = EXCLUDED.js,
        data = EXCLUDED.data,
        service = EXCLUDED.service,
        code_rev = EXCLUDED.code_rev,
        data_rev = EXCLUDED.data_rev,
        updated_at = EXCLUDED.updated_at
    """
)
_SET_DATA = text(
    """
    UPDATE turbotest.board_areas
    SET data = CAST(:data AS jsonb), data_rev = data_rev + 1, updated_at = :updated_at
    WHERE id = CAST(:id AS uuid)
    RETURNING data_rev
    """
)
_SET_SERVICE_STATE = text(
    "UPDATE turbotest.board_areas SET service_state = CAST(:state AS jsonb) WHERE id = CAST(:id AS uuid)"
)


@lru_cache(maxsize=1)
def _engine() -> Engine:
    return create_engine(
        settings.constructor_database_url,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=2,
        pool_recycle=1800,
        future=True,
        connect_args={
            "connect_timeout": settings.constructor_connect_timeout,
            "options": "-c statement_timeout=15000",
        },
    )


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


class PgRepo:
    def __init__(self) -> None:
        self._ready = False
        self._lock = threading.Lock()

    def _run(self, statement: Any, params: dict[str, Any] | None = None, *, write: bool = False) -> Any:
        try:
            self._ensure()
            engine = _engine()
            with engine.begin() if write else engine.connect() as conn:
                result = conn.execute(statement, params or {})
                return [dict(row) for row in result.mappings()] if result.returns_rows else result.rowcount
        except BoardUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            raise BoardUnavailable(f"База листа агентов недоступна: {first}") from exc

    def _ensure(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            with _engine().begin() as conn:
                for statement in _DDL:
                    conn.execute(text(statement))
            self._ready = True

    def list_tiles(self, owner: str) -> list[dict[str, Any]]:
        return self._run(
            text(f"SELECT {_TILE_COLUMNS} FROM turbotest.board_tiles WHERE owner = :owner ORDER BY position, created_at"),
            {"owner": owner},
        )

    def save_tile(self, row: dict[str, Any]) -> None:
        self._run(_SAVE_TILE, {**row, "content": _json(row["content"])}, write=True)

    def delete_tile(self, owner: str, agent_key: str, tile_id: str) -> bool:
        deleted = self._run(
            text(
                "DELETE FROM turbotest.board_tiles "
                "WHERE id = CAST(:id AS uuid) AND owner = :owner AND agent_key = :agent_key"
            ),
            {"id": tile_id, "owner": owner, "agent_key": agent_key},
            write=True,
        )
        return bool(deleted)

    def list_areas(self, owner: str) -> list[dict[str, Any]]:
        return self._run(
            text(f"SELECT {_AREA_COLUMNS} FROM turbotest.board_areas WHERE owner = :owner ORDER BY created_at"),
            {"owner": owner},
        )

    def area(self, owner: str, agent_key: str) -> dict[str, Any] | None:
        rows = self._run(
            text(f"SELECT {_AREA_COLUMNS} FROM turbotest.board_areas WHERE owner = :owner AND agent_key = :agent_key"),
            {"owner": owner, "agent_key": agent_key},
        )
        return rows[0] if rows else None

    def area_by_id(self, area_id: str) -> dict[str, Any] | None:
        rows = self._run(
            text(f"SELECT {_AREA_COLUMNS} FROM turbotest.board_areas WHERE id = CAST(:id AS uuid)"),
            {"id": area_id},
        )
        return rows[0] if rows else None

    def save_area(self, row: dict[str, Any]) -> None:
        params = {key: value for key, value in row.items() if key != "service_state"}
        self._run(_SAVE_AREA, {**params, "data": _json(row["data"]), "service": _json(row["service"])}, write=True)

    def set_data(self, area_id: str, data: Any, updated_at: datetime) -> int | None:
        rows = self._run(_SET_DATA, {"id": area_id, "data": _json(data), "updated_at": updated_at}, write=True)
        return rows[0]["data_rev"] if rows else None

    def set_service_state(self, area_id: str, state: dict[str, Any]) -> None:
        self._run(_SET_SERVICE_STATE, {"id": area_id, "state": _json(state)}, write=True)

    def delete_area(self, owner: str, agent_key: str) -> bool:
        deleted = self._run(
            text("DELETE FROM turbotest.board_areas WHERE owner = :owner AND agent_key = :agent_key"),
            {"owner": owner, "agent_key": agent_key},
            write=True,
        )
        return bool(deleted)
