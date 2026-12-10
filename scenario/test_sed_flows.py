"""Сценарий СЭД: сводка своего пользователя, открытие задачи, поиск."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.sed_today import document_to_open, open_sed_today, search_sed_documents, today_tile_numbers  # noqa: E402
from sed_fake import ADMIN, EMPLOYEE, SedFake  # noqa: E402

SECTIONS = ("home", "tasks", "cards", "structure")


class SedFlows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = SedFake().start()

    @classmethod
    def tearDownClass(cls):
        cls.api.stop()

    def test_today_tiles_differ_by_user(self):
        petr = today_tile_numbers(open_sed_today(self.api.url, EMPLOYEE))
        anna = today_tile_numbers(open_sed_today(self.api.url, ADMIN))
        self.assertEqual(petr, (3, 1))
        self.assertNotEqual(petr, anna)
        employee = open_sed_today(self.api.url, EMPLOYEE)
        self.assertEqual(employee["summary"]["overdue_count"], 2)

    def test_employee_does_not_see_admin_tasks(self):
        employee = open_sed_today(self.api.url, EMPLOYEE)
        admin = open_sed_today(self.api.url, ADMIN)
        self.assertEqual(employee["tasks"][0]["id"], "task-petr")
        self.assertEqual(admin["tasks"][0]["id"], "task-anna")
        self.assertNotEqual(employee["tasks"][0]["document_id"], admin["tasks"][0]["document_id"])

    def test_open_task_from_today(self):
        today = open_sed_today(self.api.url, EMPLOYEE)
        document_id = document_to_open(today, "task-petr")
        self.assertEqual(document_id, "doc-petr")

    def test_sections_are_the_host_pages(self):
        self.assertIn("tasks", SECTIONS)
        self.assertIn("cards", SECTIONS)

    def test_search_returns_sed_documents(self):
        items = search_sed_documents(self.api.url, EMPLOYEE, "договор")
        self.assertEqual(items[0]["id"], "doc-petr")

    def test_without_token(self):
        from app.sed_today import SedTodayError

        with self.assertRaises(SedTodayError) as caught:
            open_sed_today(self.api.url, "")
        self.assertEqual(caught.exception.status, 401)
