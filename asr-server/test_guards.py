from __future__ import annotations

import os
import struct
import wave
from pathlib import Path

import pytest

from guards import parse_nvidia_smi, public_error, read_pcm_wav, use_mmap_weights


def test_mmap_weights_off_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.delenv("ASR_MMAP_WEIGHTS", raising=False)
    assert use_mmap_weights() is False


def test_mmap_weights_env_overrides(monkeypatch) -> None:
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setenv("ASR_MMAP_WEIGHTS", "1")
    assert use_mmap_weights() is True
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setenv("ASR_MMAP_WEIGHTS", "0")
    assert use_mmap_weights() is False


def test_public_error_has_type_and_line() -> None:
    def boom() -> None:
        raise OSError(22, "Invalid argument")

    try:
        boom()
    except OSError as exc:
        text = public_error(exc)
    assert text.startswith("OSError:")
    assert "Invalid argument" in text
    assert "test_guards.py:" in text
    assert "boom" in text


def test_parse_nvidia_smi() -> None:
    used, total = parse_nvidia_smi("1234, 32607\n")
    assert used == 1234 * 1024**2
    assert total == 32607 * 1024**2


def test_read_pcm_wav(tmp_path: Path) -> None:
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(struct.pack("<" + "h" * 24000, *([0] * 24000)))
    data, rate = read_pcm_wav(path)
    assert rate == 24000
    assert data.shape == (24000, 1)
    assert abs(float(data[0, 0])) < 1e-6
