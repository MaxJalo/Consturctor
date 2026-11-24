"""Сценарий Конструктора на живом backend: вход, список агентов, новый агент, регламент, подсматривальщик.

Запросы те же, что шлёт Electron (desktop-electron/src/renderer/src/api/client.ts).
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stand import (  # noqa: E402
    TEST_FIO,
    TEST_PASSWORD,
    StandUnavailable,
    start_agent_platform,
    start_backend,
    stand_services,
)


class OpenAgentListScenario(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.database_url, cls.redis_url = stand_services()
        except StandUnavailable as exc:
            if os.environ.get("CI"):
                raise
            raise unittest.SkipTest(str(exc)) from None
        cls.workdir = Path(tempfile.mkdtemp(prefix="constructor-scenario-"))
        cls.backend = start_backend(cls.database_url, cls.redis_url)
        cls.http = httpx.Client(base_url=cls.backend.url, timeout=60)
        response = cls.http.post(
            "/api/v1/auth/login",
            json={"fio": TEST_FIO, "password": TEST_PASSWORD, "client": "constructor"},
        )
        if response.status_code != 200:
            cls.tearDownClass()
            raise AssertionError(f"Вход не прошёл: {response.status_code} {response.text}")
        cls.token = response.json()["access_token"]
        cls.login = response.json()
        cls.http.headers["Authorization"] = f"Bearer {cls.token}"

    @classmethod
    def tearDownClass(cls):
        for name in ("http",):
            client = getattr(cls, name, None)
            if client is not None:
                client.close()
        backend = getattr(cls, "backend", None)
        if backend is not None:
            backend.stop()
        workdir = getattr(cls, "workdir", None)
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)

    def call(self, method, path, **kwargs):
        response = self.http.request(method, path, **kwargs)
        self.assertLess(
            response.status_code,
            400,
            f"{method} {path} -> {response.status_code}: {response.text[:500]}\n{self.backend.log_tail(30)}",
        )
        return response.json()

    def test_01_backend_health(self):
        """Экран входа проверяет /health. ERP на стенде нет, поэтому degraded здесь — норма."""
        data = self.call("GET", "/health")
        if data["erp_reachable"]:
            self.assertEqual(data["status"], "ok")
        else:
            self.assertEqual(data["status"], "degraded")
        self.assertEqual(data["llm_provider"], "stub")

    def test_02_login_returns_profile(self):
        user = self.login["user"]
        self.assertTrue(user["id"])
        self.assertEqual(user["fio"], TEST_FIO)
        me = self.call("GET", "/api/v1/auth/me")
        self.assertEqual(me["fio"], TEST_FIO)

    def test_03_wrong_password_is_refused(self):
        response = httpx.post(
            f"{self.backend.url}/api/v1/auth/login",
            json={"fio": TEST_FIO, "password": "wrong", "client": "constructor"},
            timeout=30,
        )
        self.assertEqual(response.status_code, 401)

    def test_04_request_without_token_is_refused(self):
        response = httpx.get(f"{self.backend.url}/api/v1/workflows", timeout=30)
        self.assertIn(response.status_code, (401, 403))

    def test_05_desktop_opens_agent_list(self):
        """Десктоп открывает список агентов через API."""
        agents = self.call("GET", "/api/v1/workflows")
        self.assertIsInstance(agents, list)

    def test_06_new_agent_appears_in_list(self):
        created = self.call(
            "POST",
            "/api/v1/workflows",
            data={"notes": "Каждое утро собирать входящие письма отдела и готовить сводку."},
        )
        self.assertTrue(created["id"])
        agents = self.call("GET", "/api/v1/workflows")
        row = next((item for item in agents if item["id"] == created["id"]), None)
        self.assertIsNotNone(row, "новый агент не появился в списке")
        for key in ("id", "title", "phase", "updated_at"):
            self.assertIn(key, row)
        self.assertEqual(self.call("GET", f"/api/v1/workflows/{created['id']}")["id"], created["id"])

    def test_07_agent_board_opens(self):
        board = self.call("GET", "/api/v1/workflows/board")
        self.assertIsInstance(board, dict)

    def test_08_regulation_chat_starts_with_question(self):
        """Чат-бот регламента открывает черновик и сам задаёт первый вопрос."""
        session = self.call("POST", "/api/v1/regulation-creation/sessions", params={"fresh": "true"})
        self.assertTrue(session["draftId"])
        assistant = [m for m in session["messages"] if m["role"] == "assistant"]
        self.assertTrue(assistant and assistant[0]["content"].strip(), "нет первого вопроса регламента")
        history = self.call("GET", "/api/v1/regulation-creation/sessions/history")
        self.assertIsInstance(history, dict)
        self.call("POST", "/api/v1/regulation-creation/sessions/terminate-active")

    def test_09_screen_watch_state(self):
        """Подсматривальщик: страница «Видео экрана» читает состояние наблюдения."""
        state = self.call("GET", "/api/v1/screen-watch")
        self.assertIn("campaign", state)
        self.assertIn("ready", state)

    def test_10_agent_platform_starts_for_user(self):
        """Кнопка «+» на «Создать» поднимает платформу агентов под вошедшим пользователем."""
        platform = start_agent_platform(self.backend, self.database_url, self.token, self.workdir)
        try:
            health = httpx.get(f"{platform.url}/health", timeout=30).json()
            self.assertEqual(health["status"], "ok")
            self.assertGreater(health["tools"], 0, "у платформы агентов нет инструментов")
        finally:
            platform.stop()


if __name__ == "__main__":
    unittest.main()
