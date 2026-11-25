"""Обязательная проверка «сценарий: открыть список агентов».

Десктоп Оркестратора открывает список агентов через API Конструктора.
Клиент десктопа — функция open_agent_list(base_url, token) в desktop/app/agent_list.py,
она возвращает список агентов. Пока каталога desktop/ нет, проверяется только сам стенд.
"""

import importlib
import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_api import AGENTS, TOKEN, FakeApi  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"


def _get(url, token=None):
    request = urllib.request.Request(url, method="GET")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None


class OpenAgentListScenario(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = FakeApi().start()

    @classmethod
    def tearDownClass(cls):
        cls.api.stop()

    def test_01_stand_serves_agent_list(self):
        status, agents = _get(f"{self.api.url}/api/v1/workflows", TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(agents, AGENTS)

    def test_02_stand_refuses_request_without_token(self):
        status, _ = _get(f"{self.api.url}/api/v1/workflows")
        self.assertEqual(status, 401)

    def test_03_desktop_opens_agent_list(self):
        """Десктоп открывает список агентов через API."""
        if not DESKTOP.is_dir():
            self.skipTest("Кода десктопа пока нет: каталог desktop/ не создан.")
        sys.path.insert(0, str(DESKTOP))
        try:
            client = importlib.import_module("app.agent_list")
        except ModuleNotFoundError as error:
            self.fail(f"В desktop/ нет клиента списка агентов desktop/app/agent_list.py: {error}")
        agents = client.open_agent_list(self.api.url, TOKEN)
        self.assertIsInstance(agents, list)
        self.assertEqual([agent["id"] for agent in agents], [agent["id"] for agent in AGENTS])
        for agent in agents:
            self.assertTrue(agent["title"])


if __name__ == "__main__":
    unittest.main()
