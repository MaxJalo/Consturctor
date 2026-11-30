"""Сборка десктопа Конструктора. Это обязательная проверка «сборка десктопа».

Electron собирается так же, как перед установщиком (electron-vite build), типы TypeScript
проверяются, Python-часть агентов компилируется. Итог — dist/ConstructorDesktop.zip:
собранный Electron и каталоги, которые установщик кладёт в resources.
Серверный каталог backend/ в архив не входит. Файлы .env в архив CI тоже не входят:
их копирует установщик на машине, где они лежат.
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
SDK_AGENT = ROOT / "desktop" / "sdk-agent"
TYPECHECK_BASELINE = Path(__file__).resolve().parent / "typecheck_baseline.json"

# Окна, которые Electron открывает: главное, оверлей агента, подсматривальщик и его значок.
RENDERER_PAGES = ("index.html", "overlay.html", "screenwatch.html", "screenwatch-badge.html")

PYTHON_TREES = (
    "desktop/app",
    "desktop-electron/pybridge",
    "orchestrator/agent-platform/backend/app",
    "tools",
)

# Что лежит в resources установщика (desktop-electron/scripts/afterSign.cjs) — то же в архиве.
PAYLOAD = {
    "resources/pybridge": "desktop-electron/pybridge",
    "resources/desktop": "desktop",
    "resources/tools": "tools",
    "resources/agent-platform": "orchestrator/agent-platform",
}
PAYLOAD_SKIP_PARTS = {"__pycache__", "tests", "node_modules", ".pytest_cache"}
# .env в архив CI не кладётся: ключи есть только на машине сборки установщика.
PAYLOAD_SKIP_NAMES = {".env"}
PAYLOAD_SKIP_SUFFIXES = {".pyc", ".pyo", ".spec"}
# Сессии платформы агентов живут в %LOCALAPPDATA%, не в поставке.
PAYLOAD_SKIP_DIRS = {"resources/agent-platform": ("platform/data",)}

TSC_ERROR = re.compile(r"^(?P<file>[^(\s][^(]*)\(\d+,\d+\): error TS\d+")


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


def compile_python():
    for rel in PYTHON_TREES:
        if not compileall.compile_dir(str(ROOT / rel), quiet=1, legacy=False):
            raise SystemExit(f"Python-код не компилируется: {rel}")
    print("Python агентов и платформы компилируется.", flush=True)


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


def typecheck_ratchet(key: str, cwd: Path, project: str, baseline: dict) -> None:
    """Старые ошибки типов записаны в typecheck_baseline.json. Новых быть не должно."""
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


def build_electron(baseline: dict) -> Path:
    if not (ELECTRON / "node_modules").is_dir():
        _run([_npm(), "ci", "--no-audit", "--no-fund"], ELECTRON)
    typecheck_ratchet("desktop-electron/tsconfig.node.json", ELECTRON, "tsconfig.node.json", baseline)
    typecheck_ratchet("desktop-electron/tsconfig.web.json", ELECTRON, "tsconfig.web.json", baseline)
    _run([_npm(), "run", "build"], ELECTRON)
    out = ELECTRON / "out"
    expected = [out / "main" / "index.js", out / "preload" / "index.js"]
    expected += [out / "renderer" / page for page in RENDERER_PAGES]
    missing = [str(path.relative_to(ROOT)) for path in expected if not path.is_file()]
    if missing:
        raise SystemExit("Сборка Electron без файлов: " + ", ".join(missing))
    return out


def check_sdk_agent(baseline: dict) -> None:
    if not (SDK_AGENT / "node_modules").is_dir():
        _run([_npm(), "ci", "--no-audit", "--no-fund"], SDK_AGENT)
    typecheck_ratchet("desktop/sdk-agent/tsconfig.json", SDK_AGENT, "tsconfig.json", baseline)


def is_constructor_backend(path: Path) -> bool:
    """Серверный backend Constructor в дистрибутив не входит. Платформа агентов — другой каталог."""
    try:
        path.resolve().relative_to((ROOT / "backend").resolve())
    except ValueError:
        return False
    return True


def payload_name_forbidden(name: str) -> bool:
    folded = name.replace("\\", "/")
    if folded == "backend" or folded.startswith("backend/"):
        return True
    if folded.startswith("resources/backend/") and folded != "resources/backend/.env":
        return True
    return False


def _payload_files():
    out = ELECTRON / "out"
    for path in sorted(out.rglob("*")):
        if path.is_file():
            yield f"app/out/{path.relative_to(out).as_posix()}", path
    for prefix, rel in PAYLOAD.items():
        base = ROOT / rel
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            inner = path.relative_to(base)
            if is_constructor_backend(path):
                continue
            if PAYLOAD_SKIP_PARTS.intersection(inner.parts[:-1]) or path.name in PAYLOAD_SKIP_NAMES:
                continue
            if path.suffix in PAYLOAD_SKIP_SUFFIXES:
                continue
            if inner.as_posix().startswith(PAYLOAD_SKIP_DIRS.get(prefix, ())):
                continue
            name = f"{prefix}/{inner.as_posix()}"
            if payload_name_forbidden(name):
                raise SystemExit(f"В дистрибутив попал backend Constructor: {name}")
            yield name, path
    yield "VERSION", ROOT / "VERSION"


def pack() -> Path:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    archive_path = dist / "ConstructorDesktop.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, path in _payload_files():
            data = path.read_bytes()
            if path.suffix in {".py", ".ts", ".js", ".json", ".md", ".txt", ".html", ".css", ".mjs", ".cjs"}:
                data = data.replace(b"\r\n", b"\n")
            info = zipfile.ZipInfo(name)
            info.date_time = (2026, 1, 1, 0, 0, 0)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data, compresslevel=9)
    return archive_path


def build_desktop():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from constructor_manifest import check

    problems = check(ROOT)
    if problems:
        raise SystemExit("Состав Конструктора не прошёл проверку:\n" + "\n".join(f"- {p}" for p in problems))
    baseline = json.loads(TYPECHECK_BASELINE.read_text(encoding="utf-8"))
    compile_python()
    build_electron(baseline)
    check_sdk_agent(baseline)
    archive_path = pack()
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    print(f"Сборка десктопа: {archive_path}")
    print(f"sha256={digest}")
    return archive_path


if __name__ == "__main__":
    build_desktop()
