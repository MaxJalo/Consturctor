"""Стенд для сценария: настоящий backend Конструктора и платформа агентов на свободных портах.

Базу и Redis даёт окружение: CONSTRUCTOR_TEST_DATABASE_URL и CONSTRUCTOR_TEST_REDIS_URL.
В CI это сервисы задания, локально — docker compose. Общую базу на 192.168.1.157 стенд не трогает.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
PLATFORM_DIR = ROOT / "orchestrator" / "agent-platform" / "backend"
SHARED_HOSTS = ("192.168.1.157", "ii1")
START_TIMEOUT_S = 120

TEST_FIO = "Проверкин Сценарий Тестович"
TEST_PASSWORD = "ci-scenario-password"
TEST_USER_ID = "00000000-0000-4000-8000-00000000c1c1"


class StandUnavailable(RuntimeError):
    pass


def stand_services() -> tuple[str, str]:
    database_url = os.environ.get("CONSTRUCTOR_TEST_DATABASE_URL", "").strip()
    redis_url = os.environ.get("CONSTRUCTOR_TEST_REDIS_URL", "").strip()
    if not database_url or not redis_url:
        raise StandUnavailable(
            "Задайте CONSTRUCTOR_TEST_DATABASE_URL и CONSTRUCTOR_TEST_REDIS_URL "
            "(пустые Postgres и Redis, например из docker compose)."
        )
    for url in (database_url, redis_url):
        if any(host in url for host in SHARED_HOSTS):
            raise StandUnavailable(f"Сценарий не запускается на общей базе: {url.split('@')[-1]}")
    return database_url, redis_url


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@dataclass
class Service:
    name: str
    url: str
    process: subprocess.Popen
    log_path: Path
    _log: object = field(repr=False, default=None)

    def log_tail(self, lines: int = 60) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=15)
        if self._log is not None:
            self._log.close()


def _start(name: str, args: list[str], cwd: Path, env: dict[str, str], health: str) -> Service:
    port = int(env["API_PORT"])
    log_path = Path(tempfile.gettempdir()) / f"constructor-scenario-{name}-{port}.log"
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        args,
        cwd=cwd,
        env={**os.environ, **env},
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    service = Service(name, f"http://127.0.0.1:{port}", process, log_path, log)
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            service.stop()
            raise RuntimeError(f"{name} остановился с кодом {process.returncode}:\n{service.log_tail()}")
        try:
            if httpx.get(service.url + health, timeout=3).status_code == 200:
                return service
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    service.stop()
    raise RuntimeError(f"{name} не ответил за {START_TIMEOUT_S} с:\n{service.log_tail()}")


def start_backend(database_url: str, redis_url: str) -> Service:
    env = {
        "API_HOST": "127.0.0.1",
        "API_PORT": str(free_port()),
        "DATABASE_URL": database_url,
        "REDIS_URL": redis_url,
        "JWT_SECRET": "constructor-scenario",
        "LLM_PROVIDER": "stub",
        # Вход без erp_pm: тот же временный вход, что на стенде без доступа к 1С.
        "AUTH_SKIP_ERP_SQL": "1",
        "ERP_LOGIN": TEST_FIO,
        "ERP_PASSWORD": TEST_PASSWORD,
        "AUTH_BYPASS_USER_ID": TEST_USER_ID,
        "AUTH_ERP_GATEWAY_URL": "",
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    return _start("backend", [sys.executable, "-m", "app.main"], BACKEND_DIR, env, "/health/live")


def start_agent_platform(backend: Service, database_url: str, token: str, workdir: Path) -> Service:
    env = {
        "API_HOST": "127.0.0.1",
        "API_PORT": str(free_port()),
        "PLATFORM_DATA_DIR": str(workdir / "platform-data"),
        "PLATFORM_ASSIGN_OWNER": "true",
        "TOOLS_WORKSPACES_ROOT": str(workdir / "agent-workspaces"),
        "CONSTRUCTOR_API_URL": backend.url,
        "CONSTRUCTOR_API_TOKEN": token,
        "CONSTRUCTOR_USER_FIO": TEST_FIO,
        "CONSTRUCTOR_DATABASE_URL": database_url,
        "CONSTRUCTOR_SYNC_ENABLED": "false",
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    return _start("agent-platform", [sys.executable, "-u", "run_platform.py"], PLATFORM_DIR, env, "/health")
