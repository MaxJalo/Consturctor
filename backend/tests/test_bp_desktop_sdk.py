import zipfile
from pathlib import Path

import pytest

from app.services.bp_discovery.cursor_runner import AgentSession, CursorRunError, check_ready, run_agent
from app.services.bp_discovery.desktop_sdk import DesktopSdk, zip_workspace


def test_turn_waits_for_desktop_event() -> None:
    sdk = DesktopSdk()
    pushed: list[dict] = []
    sdk._push = lambda user_id, payload: pushed.append(payload)  # type: ignore[method-assign]
    box = sdk._register("user", "session")
    sdk.submit("user", "session", {"type": "ready"})
    sdk.submit("user", "session", {"type": "done", "id": "other", "status": "ok", "answer": "stale"})
    sdk.submit("user", "session", {"type": "done", "id": "turn", "status": "ok", "answer": "hello"})
    done = sdk._wait(
        "user",
        "session",
        box,
        lambda event: event.get("type") == "done" and event.get("id") == "turn",
        timeout=2,
        should_stop=None,
        on_event=None,
        accept=None,
        turn_id="turn",
        timeout_message="timeout",
    )
    assert done["answer"] == "hello"
    assert pushed == []


def test_ready_answer_cancels_the_rest() -> None:
    sdk = DesktopSdk()
    pushed: list[dict] = []
    sdk._push = lambda user_id, payload: pushed.append(payload)  # type: ignore[method-assign]
    sdk.online = lambda user_id: True  # type: ignore[method-assign]
    box = sdk._register("user", "session")
    sdk.submit("user", "session", {"type": "segment_end", "id": "turn", "text": "{\"ok\": true}"})
    done = sdk._wait(
        "user",
        "session",
        box,
        lambda event: event.get("type") == "done",
        timeout=2,
        should_stop=None,
        on_event=None,
        accept=lambda text: "ok" in text,
        turn_id="turn",
        timeout_message="timeout",
    )
    assert done["answer"] == "{\"ok\": true}"
    assert pushed[-1]["type"] == "bp_sdk_cancel"


def test_open_session_does_not_spawn_on_server(tmp_path: Path) -> None:
    sdk = DesktopSdk()

    def push(user_id: str, payload: dict) -> None:
        sdk.submit(user_id, payload["sessionId"], {"type": "session", "status": "ok"})

    sdk._push = push  # type: ignore[method-assign]
    sdk.online = lambda user_id: True  # type: ignore[method-assign]
    session_id = sdk.open_session(user_id="user", cwd=tmp_path, on_event=None, should_stop=None)
    assert session_id
    assert sdk._queue("user", session_id) is not None


def test_check_ready_requires_constructor_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.bp_discovery.desktop_sdk.desktop_sdk.online",
        lambda user_id: False,
    )
    with pytest.raises(CursorRunError, match="Constructor"):
        check_ready("user-1")


def test_run_agent_goes_to_desktop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "app.services.bp_discovery.desktop_sdk.desktop_sdk.run_once",
        lambda prompt, **kwargs: "desktop",
    )

    def boom(*args, **kwargs):
        raise AssertionError("server spawn")

    monkeypatch.setattr("app.services.bp_discovery.cursor_runner.subprocess.Popen", boom)
    assert run_agent("hi", cwd=tmp_path, user_id="user-1") == "desktop"


def test_session_open_goes_to_desktop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "app.services.bp_discovery.desktop_sdk.desktop_sdk.open_session",
        lambda **kwargs: "sid-1",
    )

    def boom(*args, **kwargs):
        raise AssertionError("server spawn")

    monkeypatch.setattr("app.services.bp_discovery.cursor_runner.subprocess.Popen", boom)
    session = AgentSession(tmp_path, user_id="user-1")
    session.open()
    assert session._sdk_id == "sid-1"
    assert session._process is None


def test_zip_workspace_keeps_relative_names(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_text("hello", encoding="utf-8")
    archive = zip_workspace(tmp_path)
    try:
        with zipfile.ZipFile(archive) as packed:
            assert packed.read("docs/a.txt") == b"hello"
    finally:
        archive.unlink(missing_ok=True)


def test_image_outside_workspace_is_dropped(tmp_path: Path) -> None:
    from app.services.bp_discovery.desktop_sdk import _relative_images

    inside = tmp_path / "vision" / "page.jpg"
    inside.parent.mkdir()
    inside.write_bytes(b"jpg")
    outside = tmp_path.parent / "other.jpg"
    assert _relative_images(tmp_path, [str(inside), str(outside)]) == ["vision/page.jpg"]
