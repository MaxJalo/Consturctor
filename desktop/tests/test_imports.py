"""Каждый модуль desktop/app импортируется с зависимостями из desktop/requirements.txt."""

import importlib
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
WINDOWS_ONLY = ("pythoncom", "pywintypes", "win32", "uiautomation", "winotify")


def _modules():
    names = []
    for path in sorted(APP.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        parts = ("app", *path.relative_to(APP).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        names.append(".".join(parts))
    return names


@pytest.mark.parametrize("name", _modules())
def test_module_imports(name):
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as error:
        missing = (error.name or "").split(".")[0]
        if sys.platform != "win32" and missing.startswith(WINDOWS_ONLY):
            pytest.skip(f"только Windows: {missing}")
        raise
