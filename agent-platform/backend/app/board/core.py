"""Лист ИИ-агентов: каждый агент ведёт свои плитки и одну свою область. Человек лист только смотрит.

Плитки агент меняет только содержимым: заголовок, описание, план и факт или значение, пороги светофора.
Область — код агента: разметка, стили, скрипт и данные; её показывает изолированный фрейм. Чужие
плитки и области агенту не видны и не доступны. Лист — у вошедшего человека (owner) и общий для
платформ Оркестратора и Конструктора: агент, которого создают в Конструкторе, пишет на тот же лист.
"""

from __future__ import annotations

import itertools
import json
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.board import tiles
from app.board.repo import Repo

MAX_TILES = 6
AREA_WIDTHS = ("half", "full")
MIN_HEIGHT, MAX_HEIGHT, DEFAULT_HEIGHT = 160, 900, 360
AREA_TITLE_CHARS = 60
CODE_LIMITS = {"html": 200_000, "css": 100_000, "js": 200_000}
DATA_LIMIT = 500_000
FRAME_ERRORS = 10
ERROR_CHARS = 500
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


class BoardError(ValueError):
    """Действие не выполнено: текст объясняет агенту или человеку, почему."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Agent:
    key: str
    title: str


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value or "")


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


class Board:
    def __init__(
        self,
        repo: Repo,
        owner: Callable[[], str],
        service_state: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self._repo = repo
        self._owner = owner
        self._service_state = service_state or (lambda area: {"state": "none", "url": "", "error": ""})
        # После перезапуска платформы номер другой: окно Оркестратора перечитает лист целиком.
        self._revs = itertools.count(int(time.time() * 1000))
        self.rev = next(self._revs)
        self._frame_errors: dict[str, deque[dict[str, str]]] = {}

    def set_service_state(self, service_state: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self._service_state = service_state

    def owner(self) -> str:
        owner = self._owner().strip()
        if not owner:
            raise BoardError("Лист агентов — у вошедшего человека: войдите заново", 409)
        return owner

    def bump(self) -> None:
        self.rev = next(self._revs)

    # -- для окна Оркестратора --------------------------------------------
    def view(self) -> dict[str, Any]:
        owner = self.owner()
        return {
            "rev": self.rev,
            "owner": owner,
            "tiles": [self._tile_view(row) for row in self._repo.list_tiles(owner)],
            "areas": [self._area_view(row) for row in self._repo.list_areas(owner)],
        }

    def _tile_view(self, row: dict[str, Any]) -> dict[str, Any]:
        content = row["content"]
        return {
            **content,
            "id": row["id"],
            "agent": {"key": row["agent_key"], "title": row["agent_title"]},
            "tone": tiles.tone(content),
            "percent": tiles.percent(content),
            "updated_at": _stamp(row["updated_at"]),
        }

    def _area_view(self, row: dict[str, Any]) -> dict[str, Any]:
        service = self._service_state(row)
        port = service.get("port") or 0 if service.get("state") == "running" else 0
        return {
            "id": row["id"],
            "agent": {"key": row["agent_key"], "title": row["agent_title"]},
            "title": row["title"],
            "width": row["width"],
            "height": row["height"],
            "code_rev": row["code_rev"],
            "data_rev": row["data_rev"],
            "data": row["data"],
            "service": service,
            "frame_url": f"/api/v1/board/areas/{row['id']}/frame?v={row['code_rev']}&s={port}",
            "updated_at": _stamp(row["updated_at"]),
        }

    def area_by_id(self, area_id: str) -> dict[str, Any]:
        row = self._repo.area_by_id(area_id) if _UUID.match(area_id or "") else None
        if row is None or row["owner"] != self.owner():
            raise BoardError("Такой области на листе нет", 404)
        return row

    def note_frame_error(self, area_id: str, message: str) -> None:
        """Ошибку скрипта области ловит окно Оркестратора; агент увидит её в board.view."""
        self.area_by_id(area_id)
        errors = self._frame_errors.setdefault(area_id, deque(maxlen=FRAME_ERRORS))
        errors.append({"at": _now().isoformat(), "message": " ".join(message.split())[:ERROR_CHARS]})

    def set_data(self, area_id: str, data: Any) -> dict[str, Any]:
        """Данные области от сервиса агента: окно Оркестратора передаст их скрипту без перезагрузки."""
        self.area_by_id(area_id)
        if _size(data) > DATA_LIMIT:
            raise BoardError(f"Данные больше {DATA_LIMIT // 1000} КБ — передавайте только то, что видно в области")
        data_rev = self._repo.set_data(area_id, data, _now())
        if data_rev is None:
            raise BoardError("Такой области на листе нет", 404)
        self.bump()
        return {"data_rev": data_rev}

    def report_service(self, area_id: str, state: dict[str, Any]) -> None:
        """Что Оркестратор знает о сервисе области: его видит агент, которого запустили в Конструкторе."""
        self._repo.set_service_state(area_id, state)

    # -- для агента ---------------------------------------------------------
    def agent_view(self, agent: Agent) -> dict[str, Any]:
        owner = self.owner()
        own_tiles = [self._tile_view(row) for row in self._repo.list_tiles(owner) if row["agent_key"] == agent.key]
        area = self._repo.area(owner, agent.key)
        return {
            "owner": owner,
            "agent": agent.title,
            "tiles": own_tiles,
            "tiles_left": MAX_TILES - len(own_tiles),
            "area": (
                {
                    **self._area_view(area),
                    "html": area["html"],
                    "css": area["css"],
                    "js": area["js"],
                    "script_errors": list(self._frame_errors.get(area["id"], [])),
                }
                if area
                else None
            ),
            "limits": {
                "tiles": MAX_TILES,
                "title_chars": tiles.TITLE_CHARS,
                "description_chars": tiles.DESCRIPTION_CHARS,
                "value_chars": tiles.VALUE_CHARS,
                "area_height": [MIN_HEIGHT, MAX_HEIGHT],
                "code_chars": CODE_LIMITS,
                "data_chars": DATA_LIMIT,
            },
        }

    def save_tile(self, agent: Agent, args: dict[str, Any]) -> dict[str, Any]:
        owner = self.owner()
        rows = self._repo.list_tiles(owner)
        own = [row for row in rows if row["agent_key"] == agent.key]
        tile_id = str(args.get("tile_id") or "").strip()
        content = tiles.clean(args)
        now = _now()
        if tile_id:
            row = next((item for item in own if item["id"] == tile_id), None)
            if row is None:
                raise BoardError(f"Плитки {tile_id} у этого агента нет: менять можно только свои плитки", 404)
        else:
            if len(own) >= MAX_TILES:
                raise BoardError(f"У агента уже {MAX_TILES} плиток — обновите или удалите свою, новую не добавить")
            row = {
                "id": str(uuid.uuid4()),
                "owner": owner,
                "agent_key": agent.key,
                "position": max((item["position"] for item in rows), default=0) + 1,
                "created_at": now,
            }
        row.update(agent_title=agent.title, content=content, updated_at=now)
        self._repo.save_tile(row)
        self.bump()
        return self._tile_view(row)

    def delete_tile(self, agent: Agent, tile_id: str) -> dict[str, Any]:
        if not _UUID.match(tile_id or "") or not self._repo.delete_tile(self.owner(), agent.key, tile_id):
            raise BoardError(f"Плитки {tile_id} у этого агента нет: удалять можно только свои плитки", 404)
        self.bump()
        return {"deleted": tile_id}

    def own_area(self, agent: Agent) -> dict[str, Any] | None:
        return self._repo.area(self.owner(), agent.key)

    def save_area(self, agent: Agent, args: dict[str, Any]) -> dict[str, Any]:
        owner = self.owner()
        row = self._repo.area(owner, agent.key)
        now = _now()
        if row is None:
            if not str(args.get("html") or "").strip():
                raise BoardError("Новой области нужна разметка html")
            row = {
                "id": str(uuid.uuid4()),
                "owner": owner,
                "agent_key": agent.key,
                "title": agent.title,
                "width": "half",
                "height": DEFAULT_HEIGHT,
                "html": "",
                "css": "",
                "js": "",
                "data": None,
                "service": None,
                "code_rev": 0,
                "data_rev": 0,
                "created_at": now,
            }
        code_changed = row["code_rev"] == 0
        if "title" in args:
            title = " ".join(str(args["title"] or "").split())
            if not title or len(title) > AREA_TITLE_CHARS:
                raise BoardError(f"Заголовок области — от 1 до {AREA_TITLE_CHARS} символов")
            row["title"] = title
        if "width" in args:
            if args["width"] not in AREA_WIDTHS:
                raise BoardError("width: half — половина листа, full — во всю ширину")
            row["width"] = args["width"]
        if "height" in args:
            height = args["height"]
            if isinstance(height, bool) or not isinstance(height, int) or not MIN_HEIGHT <= height <= MAX_HEIGHT:
                raise BoardError(f"height — целое число пикселей от {MIN_HEIGHT} до {MAX_HEIGHT}")
            row["height"] = height
        for field, limit in CODE_LIMITS.items():
            if field not in args:
                continue
            code = str(args[field] or "")
            if len(code) > limit:
                raise BoardError(f"{field} длиннее {limit // 1000} тысяч символов")
            code_changed = code_changed or code != row[field]
            row[field] = code
        if "data" in args:
            if _size(args["data"]) > DATA_LIMIT:
                raise BoardError(f"Данные больше {DATA_LIMIT // 1000} КБ — передавайте только то, что видно в области")
            row["data"] = args["data"]
            row["data_rev"] += 1
        if code_changed:
            row["code_rev"] += 1
            self._frame_errors.pop(row["id"], None)
        row.update(agent_title=agent.title, updated_at=now)
        self._repo.save_area(row)
        self.bump()
        return self._area_view(row)

    def set_service(self, agent: Agent, service: dict[str, Any] | None) -> dict[str, Any]:
        row = self._repo.area(self.owner(), agent.key)
        if row is None:
            raise BoardError("Сначала создайте свою область: board.area_save, потом подключайте к ней сервис", 409)
        row.update(service=service, updated_at=_now())
        self._repo.save_area(row)
        self.bump()
        return row

    def delete_area(self, agent: Agent) -> dict[str, Any]:
        owner = self.owner()
        row = self._repo.area(owner, agent.key)
        if row is None or not self._repo.delete_area(owner, agent.key):
            raise BoardError("Своей области у агента нет", 404)
        self._frame_errors.pop(row["id"], None)
        self.bump()
        return {"deleted": row["id"]}

    def service_areas(self) -> list[dict[str, Any]]:
        return [row for row in self._repo.list_areas(self.owner()) if row.get("service")]
