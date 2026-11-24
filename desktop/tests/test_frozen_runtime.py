from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from app.frozen_runtime import (
    COM_WORKER_EXE_NAME,
    agent_python_command,
    com_worker_bootstrap_code,
    com_worker_command,
    desktop_root,
    entry_mode,
    run_agent_python,
)
from app.tools.ac import code_execution_tools
from app.tools.ac.code_execution_tools import (
    _agent_python_env,
    _python_command_prefix,
    _python_run_command,
    script_command_prefix,
)
from app.tools.ac.workers.subprocess_com_worker import _build_worker_command


def test_cursor_key_prefers_shipped_desktop_over_profile(tmp_path, monkeypatch) -> None:
    from app.config import _cursor_env_candidates, reload_cursor_api_key

    desktop = tmp_path / "desktop"
    desktop.mkdir()
    (desktop / ".env").write_text("CURSOR_API_KEY=crsr_shipped_key\n", encoding="utf-8")
    profile = tmp_path / "roaming" / "constructor-desktop-electron"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("CURSOR_API_KEY=crsr_stale_key\n", encoding="utf-8")
    monkeypatch.setenv("CONSTRUCTOR_DESKTOP_ROOT", str(desktop))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    paths = _cursor_env_candidates()
    assert paths.index(desktop / ".env") < paths.index(profile / ".env")
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    assert reload_cursor_api_key() == "crsr_shipped_key"


def test_entry_mode_flags() -> None:
    assert entry_mode(["main.py"]) == "gui"
    assert entry_mode(["ConstructorDesktop.exe", "--com-worker"]) == "com-worker"
    assert entry_mode(["ConstructorDesktop.exe", "--agent-python-runner", "x.py"]) == (
        "agent-python"
    )


def test_entry_mode_sibling_exe_name() -> None:
    assert (
        entry_mode(
            [COM_WORKER_EXE_NAME],
            frozen=True,
            executable=rf"C:\app\{COM_WORKER_EXE_NAME}",
        )
        == "com-worker"
    )
    assert (
        entry_mode(
            ["ConstructorDesktop.exe"],
            frozen=True,
            executable=r"C:\app\ConstructorDesktop.exe",
        )
        == "gui"
    )


def test_com_worker_command_uses_sibling_when_present(tmp_path: Path) -> None:
    gui = tmp_path / "ConstructorDesktop.exe"
    sibling = tmp_path / COM_WORKER_EXE_NAME
    gui.write_bytes(b"x")
    sibling.write_bytes(b"x")
    assert com_worker_command(str(gui), "app.tools.ac.workers.com_worker_process", frozen=True) == [
        str(sibling)
    ]


def test_com_worker_command_falls_back_to_flag(tmp_path: Path) -> None:
    gui = tmp_path / "ConstructorDesktop.exe"
    gui.write_bytes(b"x")
    assert com_worker_command(str(gui), "mod", frozen=True) == [str(gui), "--com-worker"]
    command = com_worker_command("python", "mod", frozen=False, desktop=tmp_path)
    assert command[:2] == ["python", "-c"]
    assert command[2] == com_worker_bootstrap_code("mod", tmp_path)


def test_agent_python_command_uses_console_sibling(tmp_path: Path) -> None:
    gui = tmp_path / "ConstructorDesktop.exe"
    sibling = tmp_path / COM_WORKER_EXE_NAME
    gui.write_bytes(b"x")
    sibling.write_bytes(b"x")
    assert agent_python_command(str(gui), frozen=True) == [str(sibling), "--agent-python-runner"]
    assert agent_python_command("python", frozen=False) == ["python"]


def test_desktop_root_frozen_is_exe_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CONSTRUCTOR_DESKTOP_ROOT", raising=False)
    exe = tmp_path / "ConstructorDesktop.exe"
    exe.write_bytes(b"x")
    assert desktop_root(frozen=True, executable=str(exe)) == tmp_path


def test_desktop_root_uses_env_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CONSTRUCTOR_DESKTOP_ROOT", str(tmp_path))
    exe = tmp_path / "ConstructorDesktop.exe"
    exe.write_bytes(b"x")
    assert desktop_root(frozen=False) == tmp_path.resolve()
    assert desktop_root(frozen=True, executable=str(exe)) == tmp_path.resolve()


def test_build_worker_command_unfrozen() -> None:
    command = _build_worker_command("app.tools.ac.workers.com_worker_process")
    assert command[1] == "-c"
    assert "sys.path.insert" in command[2]
    assert "from app.tools.ac.workers.com_worker_process import main" in command[2]


def test_unfrozen_com_worker_imports_app_without_pythonpath() -> None:
    command = com_worker_command(
        sys.executable,
        "app.tools.ac.workers.com_worker_process",
        frozen=False,
    )
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONPATH"] = ""
    completed = subprocess.run(
        command,
        input="{}",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    combined = f"{completed.stdout or ''}{completed.stderr or ''}"
    assert "No module named 'app'" not in combined
    assert "INVALID_WORKER_TASK" in (completed.stdout or "")


def test_python_prefix_unfrozen() -> None:
    prefix = _python_command_prefix()
    assert prefix
    assert "--agent-python-runner" not in prefix


def test_python_run_command_is_unbuffered_utf8(tmp_path: Path) -> None:
    target = tmp_path / "build_slots.py"
    command = _python_run_command(["python"], target, ["--out", "x.json"])
    assert command[:4] == ["python", "-u", "-X", "utf8"]
    assert "-I" not in command
    assert command[-3:] == [str(target), "--out", "x.json"]


def test_agent_python_env_drops_sidecar_pythonpath(monkeypatch) -> None:
    monkeypatch.setenv("PYTHONPATH", r"C:\sidecar\desktop")
    env = _agent_python_env()
    assert "PYTHONPATH" not in env
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONUTF8"] == "1"


def test_script_prefix_skips_python_without_psycopg(monkeypatch) -> None:
    code_execution_tools._SCRIPT_PREFIX = None
    sidecar = [r"C:\Python312-32\python.exe"]
    project = [r"C:\Python313\python.exe"]
    monkeypatch.setattr(code_execution_tools, "_interpreter_candidates", lambda: [sidecar, project])

    def has_driver(command: list[str], module: str) -> bool:
        return module == "psycopg" and command == project

    monkeypatch.setattr(code_execution_tools, "_imports_module", has_driver)
    assert script_command_prefix() == project
    code_execution_tools._SCRIPT_PREFIX = None


def test_run_agent_python_executes_script(tmp_path: Path, capsys) -> None:
    script = tmp_path / "hello.py"
    script.write_text("print('ok-from-runner')\n", encoding="utf-8")
    code = run_agent_python(["worker.exe", "--agent-python-runner", str(script)])
    assert code == 0
    assert "ok-from-runner" in capsys.readouterr().out


def test_spec_is_onedir_with_com_worker() -> None:
    spec = Path(__file__).resolve().parents[1] / "NewConstructor.spec"
    text = spec.read_text(encoding="utf-8")
    assert "exclude_binaries=True" in text
    assert "COLLECT(" in text
    assert 'name="ConstructorDesktop"' in text
    assert 'name="ConstructorComWorker"' in text
    assert "console=True" in text
    assert "ERP_PASSWORD" not in text
    assert "console=False" in text
    assert '"torch"' in text or "'torch'" in text
    assert "collect_all" not in text
