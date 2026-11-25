"""Те же три проверки, что CI требует перед слиянием в main."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable

CHECKS = {
    "сборка десктопа": [[PY, "scripts/ci/desktop_build.py"]],
    "тесты десктопа": [[PY, "scripts/ci/run_desktop_tests.py"]],
    "сценарий: открыть список агентов": [[PY, "-m", "unittest", "discover", "-s", "scenario", "-v"]],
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
