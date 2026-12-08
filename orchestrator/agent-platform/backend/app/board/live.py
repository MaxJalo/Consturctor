"""Лист и сервисы этого процесса платформы: владелец — вошедший человек."""

from __future__ import annotations

from pathlib import Path

from app.board.core import Board
from app.board.repo import PgRepo
from app.board.services import Supervisor
from app.config import settings

board = Board(PgRepo(), owner=lambda: settings.constructor_user_fio)
supervisor = Supervisor(
    board,
    root=lambda: Path(settings.platform_data_dir),
    api_url=lambda: f"http://127.0.0.1:{settings.api_port}",
    run_services=settings.board_run_services,
)
