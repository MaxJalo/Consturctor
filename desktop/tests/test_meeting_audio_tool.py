from __future__ import annotations

from datetime import datetime

from app.tools.ac.meeting_audio_tool import (
    TOOL_NAME,
    MeetingAudioTool,
    safe_subject,
    wav_file_name,
    wav_header,
)


def test_subject_becomes_windows_file_name() -> None:
    when = datetime(2026, 11, 6, 8, 57)
    assert safe_subject("Планёрка: KPI/факт") == "Планёрка KPI факт"
    assert safe_subject("   ") == "Совещание"
    assert wav_file_name("Рабочая группа", when) == "2026-11-06_08-57 Рабочая группа.wav"


def test_wav_header_is_mono_pcm() -> None:
    header = wav_header(32000, 48000)
    assert header[:4] == b"RIFF"
    assert header[8:12] == b"WAVE"
    assert int.from_bytes(header[22:24], "little") == 1
    assert int.from_bytes(header[24:28], "little") == 48000
    assert int.from_bytes(header[34:36], "little") == 16
    assert int.from_bytes(header[40:44], "little") == 32000


def test_status_does_not_open_the_microphone(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.tools.ac.meeting_audio_tool.RECORDER.status",
        lambda: {"phase": "idle", "path": "", "dir": "C:/docs", "elapsed_ms": 0, "sample_rate": 0},
    )
    result = MeetingAudioTool().execute({"action": "status"})
    assert result.ok is True
    assert result.tool_name == TOOL_NAME
    assert (result.output_data or {})["phase"] == "idle"


def test_unknown_action_is_rejected() -> None:
    result = MeetingAudioTool().execute({"action": "pause"})
    assert result.ok is False
    assert result.error_type == "BAD_ACTION"
