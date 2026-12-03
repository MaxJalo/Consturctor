from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "desktop-electron" / "pybridge" / "screen_observer_run.py"


def test_observer_starts_without_its_folder_on_sys_path(tmp_path: Path) -> None:
    # -I: как встроенный Python установщика, папка скрипта не попадает в sys.path сама.
    proc = subprocess.Popen(
        [sys.executable, "-I", "-u", str(SCRIPT), "ignored.exe"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        first = proc.stdout.readline()
    finally:
        proc.kill()
        _, err = proc.communicate(timeout=10)
    assert first, err
    # Смена окна может прийти раньше строки ready.
    assert json.loads(first)["type"] in {"ready", "events"}
