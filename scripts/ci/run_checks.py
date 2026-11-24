"""Те же проверки, что CI требует перед слиянием в main.

Сценарий поднимает настоящий backend: задайте CONSTRUCTOR_TEST_DATABASE_URL и
CONSTRUCTOR_TEST_REDIS_URL (пустые Postgres и Redis), иначе он будет пропущен.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

CHECKS = {
    "сборка десктопа": [
        [PY, "scripts/ci/desktop_build.py"],
        [PY, "scripts/ci/run_pytest.py", "desktop"],
        [PY, "scripts/ci/run_pytest.py", "tools"],
    ],
    "тесты бэкенда": [
        [PY, "scripts/ci/verify_content.py"],
        [PY, "-m", "unittest", "discover", "-s", "scripts/ci", "-p", "test_*.py"],
        [PY, "scripts/ci/run_pytest.py", "backend"],
        [PY, "scripts/ci/run_pytest.py", "platform"],
        [PY, "scripts/ci/run_pytest.py", "asr"],
    ],
    "сценарий: открыть список агентов": [
        [PY, "-m", "unittest", "discover", "-s", "scenario", "-v"],
    ],
}


def main():
    for name, commands in CHECKS.items():
        print(f"=== {name}", flush=True)
        for command in commands:
            print("+", " ".join(command), flush=True)
            result = subprocess.run(command, cwd=ROOT)
            if result.returncode != 0:
                raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
