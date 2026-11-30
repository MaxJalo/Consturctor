"""Выпуск установщика Конструктора в сетевую папку обновлений.

Папка версии:
  \\\\192.168.1.198\\Files\\Электронный АРХИВ\\Мангасарян\\UpdateConstructor\\<версия>\\Constructor-Setup.exe

Рядом с папками версий лежит latest.json. Его читает десктоп и ставит более новую версию.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

SHARE_ROOT = Path(r"\\192.168.1.198\Files\Электронный АРХИВ\Мангасарян\UpdateConstructor")
INSTALLER_NAME = "Constructor-Setup.exe"
CATALOG_NAME = "latest.json"

ELECTRON_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ELECTRON_ROOT.parent


def version_folder_name(version: str) -> str:
    text = (version or "").strip().lstrip("vV")
    if not text or any(part in {".", ".."} for part in text.replace("\\", "/").split("/")):
        raise ValueError(f"некорректная версия: {version!r}")
    if "/" in text or "\\" in text or ":" in text:
        raise ValueError(f"версия не может быть путём: {version!r}")
    return text


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def publish_installer(
    setup: Path,
    version: str,
    share_root: Path = SHARE_ROOT,
    commit: str = "",
) -> Path:
    """Кладёт установщик в папку версии и обновляет latest.json."""
    setup = setup.resolve()
    if not setup.is_file():
        raise FileNotFoundError(f"установщик не найден: {setup}")
    folder = version_folder_name(version)
    root = Path(share_root)
    dest_dir = root / folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / INSTALLER_NAME
    dest.write_bytes(setup.read_bytes())
    catalog = {
        "version": folder,
        "installer": f"{folder}/{INSTALLER_NAME}",
        "sha256": file_sha256(dest),
        "commit": (commit or "").strip(),
    }
    payload = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    temp = root / f".{CATALOG_NAME}.tmp"
    temp.write_text(payload, encoding="utf-8")
    temp.replace(root / CATALOG_NAME)
    return dest


def read_package_version() -> str:
    data = json.loads((ELECTRON_ROOT / "package.json").read_text(encoding="utf-8"))
    version = str(data.get("version") or "").strip()
    if not version:
        raise RuntimeError("в desktop-electron/package.json нет version")
    return version


def git_head() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def build_constructor_installer(backend_url: str = "") -> Path:
    script = ELECTRON_ROOT / "scripts" / "build_installer.py"
    cmd = [sys.executable, str(script), "--constructor-only"]
    if backend_url.strip():
        cmd.extend(["--backend-url", backend_url.strip()])
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    subprocess.run(cmd, cwd=str(ELECTRON_ROOT), env=env, check=True)
    setup = ELECTRON_ROOT / "release" / INSTALLER_NAME
    if not setup.is_file():
        raise FileNotFoundError(f"сборка не создала {setup}")
    return setup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Выпустить установщик Конструктора в папку обновлений")
    parser.add_argument("--build", action="store_true", help="Собрать установщик из текущего кода, затем скопировать")
    parser.add_argument("--setup", default="", help="Готовый Constructor-Setup.exe, если сборка уже есть")
    parser.add_argument("--version", default="", help="Версия папки. Пусто — version из package.json")
    parser.add_argument("--share", default="", help="Корень папки обновлений")
    parser.add_argument("--backend-url", default="", help="BACKEND_URL внутри установщика")
    args = parser.parse_args(argv)

    version = (args.version or read_package_version()).strip()
    share = Path(args.share) if args.share.strip() else SHARE_ROOT
    if args.build:
        setup = build_constructor_installer(args.backend_url)
    else:
        setup = Path(args.setup) if args.setup.strip() else ELECTRON_ROOT / "release" / INSTALLER_NAME
    dest = publish_installer(setup, version, share, commit=git_head())
    print(f"update published: {dest}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
