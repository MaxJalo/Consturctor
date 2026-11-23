"""Сборка десктопа. Это обязательная проверка «сборка десктопа»."""

import compileall
import hashlib
import importlib.util
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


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


def build_desktop():
    desktop = ROOT / "desktop"
    version_file = ROOT / "VERSION"
    if not desktop.is_dir():
        raise SystemExit("Не найден каталог desktop.")
    if not compileall.compile_dir(str(desktop), quiet=1):
        raise SystemExit("Сборка десктопа не прошла.")
    _load_client(desktop / "agent_list.py")

    sources = sorted(
        path for path in desktop.rglob("*.py") if "__pycache__" not in path.parts
    )
    if version_file.exists():
        sources.append(version_file)
    if not sources:
        raise SystemExit("В десктопе нет исходников.")

    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    archive_path = dist / "ConstructorDesktop.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        for path in sources:
            data = path.read_bytes().replace(b"\r\n", b"\n")
            info = zipfile.ZipInfo(path.relative_to(ROOT).as_posix())
            info.date_time = (2026, 1, 1, 0, 0, 0)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data, compresslevel=9)
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    print(f"Сборка десктопа: {archive_path}")
    print(f"sha256={digest}")
    return archive_path


def _load_client(path):
    spec = importlib.util.spec_from_file_location("constructor_desktop_agent_list", path)
    if spec is None or spec.loader is None:
        raise SystemExit("Не удалось загрузить десктопный клиент.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not callable(getattr(module, "open_agent_list", None)):
        raise SystemExit("В десктопе нет функции open_agent_list.")


if __name__ == "__main__":
    build_desktop()
