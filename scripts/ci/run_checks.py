"""Три проверки, которые main требует перед слиянием."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CHECKS = [
    [sys.executable, "scripts/ci/desktop_build.py"],
    [sys.executable, "-m", "unittest", "discover", "-s", "backend", "-v"],
    [sys.executable, "-m", "unittest", "discover", "-s", "scenario", "-v"],
]


def main():
    for command in CHECKS:
        print("+", " ".join(command))
        result = subprocess.run(command, cwd=ROOT)
        if result.returncode != 0:
            raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
