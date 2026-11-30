import re
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import constructor_manifest as manifest  # noqa: E402

ROOT = manifest.ROOT
REQUIRED_JOB_NAMES = {
    "desktop-build": "сборка десктопа",
    "backend-tests": "тесты бэкенда",
    "api-scenario-agents": "сценарий: открыть список агентов",
}


class ConstructorContent(unittest.TestCase):
    def test_repository_has_every_part_of_constructor(self):
        self.assertEqual(manifest.check(), [])

    def test_installer_resources_come_from_repository(self):
        sources = manifest.installer_sources()
        for rel in ("desktop-electron/pybridge", "desktop", "tools", "orchestrator/agent-platform"):
            self.assertIn(rel, sources)

    def test_ci_job_names_match_main_protection(self):
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        jobs = text.split("\njobs:\n", 1)[1]
        found = dict(re.findall(r"^  ([\w-]+):\n    name: \"?([^\"\n]+)\"?$", jobs, flags=re.M))
        self.assertEqual(found, REQUIRED_JOB_NAMES)

    def test_typecheck_baseline_points_at_real_projects(self):
        import json

        baseline = json.loads((HERE / "typecheck_baseline.json").read_text(encoding="utf-8"))
        for project, files in baseline.items():
            self.assertTrue((ROOT / project).is_file(), project)
            base = (ROOT / project).parent
            for name in files:
                self.assertTrue((base / name).is_file(), f"{project}: {name}")


class QuarantineList(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(HERE))
        import run_pytest

        self.run_pytest = run_pytest

    def test_every_entry_points_at_existing_test_file(self):
        seen = set()
        for suite in self.run_pytest.SUITES:
            for nodeid, reason in self.run_pytest.quarantined(suite):
                self.assertTrue(reason)
                self.assertNotIn((suite, nodeid), seen, f"повтор: {suite} {nodeid}")
                seen.add((suite, nodeid))
                rel = nodeid.split("::", 1)[0]
                exists = any((cwd / rel).is_file() for cwd, _targets in self.run_pytest.SUITES[suite])
                self.assertTrue(exists, f"{suite} {nodeid}: файла нет, уберите строку")


class ManifestRules(unittest.TestCase):
    def test_orchestrator_app_and_runtime_files_are_refused(self):
        problems = manifest.forbidden_tracked(
            [
                "orchestrator/desktop-electron/package.json",
                "backend/var/server-agents/sdk-store/runs.ndjson",
                "desktop/sdk-agent/node_modules/tsx/package.json",
                "backend/.env",
                "desktop/.env.local",
                "desktop/.env.example",
                "orchestrator/agent-platform/backend/run_platform.py",
            ]
        )
        self.assertEqual(len(problems), 5)
        self.assertFalse(any(".env.example" in p for p in problems))
        self.assertFalse(any("run_platform.py" in p for p in problems))

    def test_access_keys_are_detected(self):
        fake_keys = {
            "google.txt": "GEMINI_API_KEY=" + "AIza" + "x" * 35,
            "github.txt": "token " + "ghp_" + "a" * 36,
            "pem.txt": "-----BEGIN " + "RSA PRIVATE KEY-----",
            "clean.txt": "CURSOR_API_KEY=\nGEMINI_API_KEY=",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, text in fake_keys.items():
                (root / name).write_text(text, encoding="utf-8")
            problems = manifest.secrets_in(list(fake_keys), root)
        self.assertEqual(len(problems), 3)
        self.assertFalse(any("clean.txt" in p for p in problems))

    def test_dist_refuses_constructor_backend(self):
        import desktop_build

        self.assertTrue(desktop_build.is_constructor_backend(ROOT / "backend" / "app" / "main.py"))
        platform = ROOT / "orchestrator" / "agent-platform" / "backend" / "run_platform.py"
        self.assertFalse(desktop_build.is_constructor_backend(platform))
        self.assertTrue(desktop_build.payload_name_forbidden("backend/app/main.py"))
        self.assertTrue(desktop_build.payload_name_forbidden("resources/backend/app/main.py"))
        self.assertFalse(desktop_build.payload_name_forbidden("resources/backend/.env"))
        self.assertFalse(
            desktop_build.payload_name_forbidden("resources/agent-platform/backend/run_platform.py")
        )

    def test_installer_keeps_env_and_drops_backend_tree(self):
        text = (ROOT / "desktop-electron" / "scripts" / "afterSign.cjs").read_text(encoding="utf-8")
        self.assertNotIn("path.join(repoRoot, 'backend')", text)
        self.assertIn("placeInstallerEnv", text)
        self.assertNotIn("rel !== 'backend/.env'", text)

    def test_version_must_match_electron_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "desktop-electron").mkdir()
            (root / "desktop-electron" / "package.json").write_text('{"version": "1.2.3"}', encoding="utf-8")
            (root / "VERSION").write_text("1.2.3\n", encoding="utf-8")
            self.assertEqual(manifest.version_problems(root), [])
            (root / "VERSION").write_text("1.2.4\n", encoding="utf-8")
            self.assertEqual(len(manifest.version_problems(root)), 1)


if __name__ == "__main__":
    unittest.main()
