"""Обязательная проверка «тесты десктопа».

Всегда: тесты правил выпуска (scripts/ci/test_*.py).
Если есть desktop/tests — pytest Python-части на компьютере пользователя.
Если в desktop-electron/package.json есть скрипт test — npm test.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ELECTRON = ROOT / "desktop-electron"
DESKTOP_TESTS = ROOT / "desktop" / "tests"
TEST_TIMEOUT_S = 300


def _run(args, cwd: Path) -> int:
    print(f"+ {' '.join(str(a) for a in args)}  (cwd={cwd.relative_to(ROOT).as_posix() or '.'})", flush=True)
    return subprocess.run([str(a) for a in args], cwd=cwd).returncode


def _npm() -> str:
    found = shutil.which("npm") or shutil.which("npm.cmd")
    if not found:
        raise SystemExit("Не найден npm: для тестов Electron нужен Node.js 22.")
    return found


def main() -> int:
    failed = _run(
        [sys.executable, "-m", "unittest", "discover", "-s", "scripts/ci", "-p", "test_*.py", "-v"],
        ROOT,
    )

    if DESKTOP_TESTS.is_dir():
        args = [sys.executable, "-m", "pytest", "tests", "-q", "-rfE", "-p", "no:cacheprovider"]
        try:
            import pytest_timeout  # noqa: F401
        except ImportError:
            pass
        else:
            args.append(f"--timeout={TEST_TIMEOUT_S}")
        failed = _run(args, ROOT / "desktop") or failed
    else:
        print("desktop/tests пока нет: тесты Python-части пропущены.", flush=True)

    package_json = ELECTRON / "package.json"
    scripts = {}
    if package_json.is_file():
        scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts") or {}
    if "test" in scripts:
        if not (ELECTRON / "node_modules").is_dir():
            install = "ci" if (ELECTRON / "package-lock.json").is_file() else "install"
            failed = _run([_npm(), install, "--no-audit", "--no-fund"], ELECTRON) or failed
        failed = _run([_npm(), "test"], ELECTRON) or failed
    else:
        print("Скрипта test в desktop-electron пока нет: тесты Electron пропущены.", flush=True)

    return failed


if __name__ == "__main__":
    raise SystemExit(main())
