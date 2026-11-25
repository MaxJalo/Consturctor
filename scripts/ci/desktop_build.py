"""Сборка десктопа Оркестратора. Это обязательная проверка «сборка десктопа».

Части включаются сами, когда появляются в репозитории:
  desktop-electron/package.json — Electron: npm ci, npm run typecheck (если есть), npm run build;
  desktop/                      — Python-часть на компьютере пользователя: компиляция.
Итог — dist/OrchestratorDesktop.zip: собранный Electron (app/out), Python-часть
(resources/desktop) и VERSION. Пока кода нет, в архиве только VERSION.
"""

import compileall
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ELECTRON = ROOT / "desktop-electron"
DESKTOP = ROOT / "desktop"
ARCHIVE_NAME = "OrchestratorDesktop.zip"

PAYLOAD_SKIP_PARTS = {"__pycache__", "tests", "node_modules", ".pytest_cache"}
PAYLOAD_SKIP_NAMES = {".env"}
PAYLOAD_SKIP_SUFFIXES = {".pyc", ".pyo"}
TEXT_SUFFIXES = {".py", ".ts", ".js", ".json", ".md", ".txt", ".html", ".css", ".mjs", ".cjs"}


def _utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


_utf8_stdio()


def _npm() -> str:
    found = shutil.which("npm") or shutil.which("npm.cmd")
    if not found:
        raise SystemExit("Не найден npm: для сборки десктопа нужен Node.js 22.")
    return found


def _run(args, cwd: Path):
    env = dict(os.environ)
    # Бинарник Electron нужен только для запуска окна, не для сборки.
    env["ELECTRON_SKIP_BINARY_DOWNLOAD"] = "1"
    print("+ " + " ".join(str(a) for a in args), flush=True)
    subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True)


def has_electron() -> bool:
    return (ELECTRON / "package.json").is_file()


def has_desktop() -> bool:
    return DESKTOP.is_dir()


def check_version() -> str:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if has_electron():
        package = json.loads((ELECTRON / "package.json").read_text(encoding="utf-8"))
        if package.get("version") != version:
            raise SystemExit(
                f"VERSION ({version}) не совпадает с версией desktop-electron/package.json "
                f"({package.get('version')}). Меняйте оба файла вместе."
            )
    return version


def compile_desktop():
    if not compileall.compile_dir(str(DESKTOP), quiet=1, legacy=False):
        raise SystemExit("Python-часть десктопа не компилируется: desktop/")
    print("Python-часть десктопа компилируется.", flush=True)


def build_electron() -> Path:
    package = json.loads((ELECTRON / "package.json").read_text(encoding="utf-8"))
    scripts = package.get("scripts") or {}
    if "build" not in scripts:
        raise SystemExit("В desktop-electron/package.json нет скрипта build.")
    if not (ELECTRON / "node_modules").is_dir():
        if (ELECTRON / "package-lock.json").is_file():
            _run([_npm(), "ci", "--no-audit", "--no-fund"], ELECTRON)
        else:
            _run([_npm(), "install", "--no-audit", "--no-fund"], ELECTRON)
    if "typecheck" in scripts:
        _run([_npm(), "run", "typecheck"], ELECTRON)
    _run([_npm(), "run", "build"], ELECTRON)
    out = ELECTRON / "out"
    if not out.is_dir() or not any(out.rglob("*")):
        raise SystemExit("npm run build не создал desktop-electron/out.")
    return out


def _tree(prefix: str, base: Path):
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        inner = path.relative_to(base)
        if PAYLOAD_SKIP_PARTS.intersection(inner.parts[:-1]) or path.name in PAYLOAD_SKIP_NAMES:
            continue
        if path.suffix in PAYLOAD_SKIP_SUFFIXES:
            continue
        yield f"{prefix}/{inner.as_posix()}", path


def _payload_files():
    if has_electron():
        yield from _tree("app/out", ELECTRON / "out")
    if has_desktop():
        yield from _tree("resources/desktop", DESKTOP)
    yield "VERSION", ROOT / "VERSION"


def pack() -> Path:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    archive_path = dist / ARCHIVE_NAME
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, path in _payload_files():
            data = path.read_bytes()
            if path.suffix in TEXT_SUFFIXES or path.name == "VERSION":
                data = data.replace(b"\r\n", b"\n")
            info = zipfile.ZipInfo(name)
            info.date_time = (2026, 1, 1, 0, 0, 0)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data, compresslevel=9)
    return archive_path


def build_desktop() -> Path:
    version = check_version()
    if has_desktop():
        compile_desktop()
    if has_electron():
        build_electron()
    if not has_desktop() and not has_electron():
        print("Кода десктопа пока нет: собран архив только с VERSION.", flush=True)
    archive_path = pack()
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    print(f"Сборка десктопа {version}: {archive_path}")
    print(f"sha256={digest}")
    return archive_path


if __name__ == "__main__":
    build_desktop()
