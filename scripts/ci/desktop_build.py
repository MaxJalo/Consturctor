"""Сборка десктопа Оркестратора. Это обязательная проверка «сборка десктопа».

Части включаются сами, когда появляются в репозитории:
  desktop-electron/package.json — Electron: npm ci, типы TypeScript, npm run build;
  desktop/                      — Python-часть на компьютере пользователя: компиляция;
  desktop/sdk-agent/            — раннер Cursor SDK: типы TypeScript.
Старые ошибки типов записаны по файлам в typecheck_baseline.json. Новых быть не должно.
Итог — dist/OrchestratorDesktop.zip: собранный Electron (app/out), Python-часть
(resources/desktop) и VERSION. Пока кода нет, в архиве только VERSION.
"""

import compileall
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ELECTRON = ROOT / "desktop-electron"
DESKTOP = ROOT / "desktop"
SDK_AGENT = DESKTOP / "sdk-agent"
ARCHIVE_NAME = "OrchestratorDesktop.zip"
TYPECHECK_BASELINE = Path(__file__).resolve().parent / "typecheck_baseline.json"
TSC_ERROR = re.compile(r"^(?P<file>[^(\s][^(]*)\(\d+,\d+\): error TS\d+")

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


def _run(args, cwd: Path, *, capture=False):
    env = dict(os.environ)
    # Бинарник Electron нужен только для запуска окна, не для сборки.
    env["ELECTRON_SKIP_BINARY_DOWNLOAD"] = "1"
    print("+ " + " ".join(str(a) for a in args), flush=True)
    return subprocess.run(
        [str(a) for a in args],
        cwd=cwd,
        env=env,
        check=not capture,
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _npm_install(cwd: Path):
    if (cwd / "node_modules").is_dir():
        return
    install = "ci" if (cwd / "package-lock.json").is_file() else "install"
    _run([_npm(), install, "--no-audit", "--no-fund"], cwd)


def tsc_errors(cwd: Path, project: str) -> dict[str, int]:
    result = _run([_npm(), "exec", "--", "tsc", "--noEmit", "-p", project], cwd, capture=True)
    counts: dict[str, int] = {}
    for line in (result.stdout + result.stderr).splitlines():
        match = TSC_ERROR.match(line.strip())
        if match:
            name = match.group("file").replace("\\", "/")
            counts[name] = counts.get(name, 0) + 1
    if result.returncode != 0 and not counts:
        raise SystemExit(f"tsc -p {project} упал без списка ошибок:\n{result.stdout}\n{result.stderr}")
    return counts


def typecheck_ratchet(cwd: Path, project: str) -> None:
    key = (cwd / project).relative_to(ROOT).as_posix()
    baseline = json.loads(TYPECHECK_BASELINE.read_text(encoding="utf-8"))
    found = tsc_errors(cwd, project)
    allowed = baseline.get(key, {})
    worse = {name: count for name, count in found.items() if count > allowed.get(name, 0)}
    if worse:
        lines = [f"  {name}: {count} (было {allowed.get(name, 0)})" for name, count in sorted(worse.items())]
        raise SystemExit(f"Новые ошибки TypeScript в {key}:\n" + "\n".join(lines))
    total, was = sum(found.values()), sum(allowed.values())
    if total < was:
        print(f"{key}: ошибок типов стало меньше ({was} → {total}). Уменьшите typecheck_baseline.json.", flush=True)
    print(f"Типы {key}: {total} старых ошибок, новых нет.", flush=True)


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
    _npm_install(ELECTRON)
    for project in ("tsconfig.node.json", "tsconfig.web.json"):
        if (ELECTRON / project).is_file():
            typecheck_ratchet(ELECTRON, project)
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
    if (SDK_AGENT / "tsconfig.json").is_file():
        _npm_install(SDK_AGENT)
        typecheck_ratchet(SDK_AGENT, "tsconfig.json")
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
