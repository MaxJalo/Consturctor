from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "desktop-electron" / "scripts" / "afterSign.cjs"


def test_installer_gets_env_files_without_backend_code(tmp_path: Path) -> None:
    node = shutil.which("node") or shutil.which("node.exe")
    assert node, "node is required to check the installer resource hook"
    repo = tmp_path / "repo"
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "app" / "main.py").write_text("server = True\n", encoding="utf-8")
    (repo / "backend" / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://db/constructor\nAPI_PORT=7812\nODATA_PASSWORD=secret\n",
        encoding="utf-8",
    )
    (repo / "desktop").mkdir()
    (repo / "desktop" / ".env").write_text("BACKEND_URL=http://192.168.2.172:7812\n", encoding="utf-8")
    (repo / ".env").write_text("ERP_SQL_USER=only-root\n", encoding="utf-8")
    resources = tmp_path / "resources"
    (resources / "agent-platform" / "backend").mkdir(parents=True)

    subprocess.run(
        ["node", "-e", "require(process.argv[1]).placeInstallerEnv(process.argv[2], process.argv[3])", str(SCRIPT), str(repo), str(resources)],
        check=True,
    )

    backend = resources / "backend"
    assert [item.name for item in backend.iterdir()] == [".env"]
    assert not (backend / "app").exists()
    shipped = (backend / ".env").read_text(encoding="utf-8")
    assert "ODATA_PASSWORD=secret" in shipped
    assert "ERP_SQL_USER=only-root" in shipped
    assert "API_PORT=7812" in shipped
    platform = (resources / "agent-platform" / "backend" / ".env").read_text(encoding="utf-8")
    assert "CONSTRUCTOR_DATABASE_URL=postgresql+psycopg://db/constructor" in platform
    assert "API_PORT" not in platform
    assert "ODATA_PASSWORD=secret" in platform


def _place(repo: Path, resources: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["node", "-e", "require(process.argv[1]).placeInstallerEnv(process.argv[2], process.argv[3])", str(SCRIPT), str(repo), str(resources)],
        capture_output=True,
        text=True,
    )


def test_installer_database_points_at_the_server_not_the_users_computer(tmp_path: Path) -> None:
    assert shutil.which("node") or shutil.which("node.exe"), "node is required to check the installer resource hook"
    repo = tmp_path / "repo"
    (repo / "backend").mkdir(parents=True)
    (repo / "backend" / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://constructor:pw@127.0.0.1:5435/constructor\n", encoding="utf-8"
    )
    (repo / "desktop").mkdir()
    (repo / "desktop" / ".env").write_text("BACKEND_URL=http://192.168.1.157:7812\n", encoding="utf-8")
    resources = tmp_path / "resources"

    assert _place(repo, resources).returncode == 0
    lan = "postgresql+psycopg://constructor:pw@192.168.1.157:5435/constructor"
    assert f"DATABASE_URL={lan}" in (resources / "backend" / ".env").read_text(encoding="utf-8")
    platform = (resources / "agent-platform" / "backend" / ".env").read_text(encoding="utf-8")
    assert f"CONSTRUCTOR_DATABASE_URL={lan}" in platform and "127.0.0.1" not in platform

    # Адрес сервера сборки неизвестен — установщик с базой на 127.0.0.1 не собирается.
    (repo / "desktop" / ".env").write_text("BACKEND_URL=http://127.0.0.1:7812\n", encoding="utf-8")
    failed = _place(repo, tmp_path / "other")
    assert failed.returncode != 0 and "DATABASE_URL points at this machine" in failed.stderr
