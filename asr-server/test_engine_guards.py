from __future__ import annotations

import struct
import wave
from pathlib import Path

import pytest

torch = pytest.importorskip("torch")

import engine


def test_nvidia_smi_errno22_uses_cuda(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(engine.subprocess, "run", boom)
    monkeypatch.setattr(engine, "torch_gpu_mem", lambda: (4 * 1024**3, 32 * 1024**3))
    used, total = engine.nvidia_smi_mem()
    assert used == 4 * 1024**3
    assert total == 32 * 1024**3


def test_load_audio_pcm_when_soundfile_errno22(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "tone.wav"
    samples = [0] * 24000
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(struct.pack("<" + "h" * len(samples), *samples))

    def boom(*_args, **_kwargs):
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(engine.sf, "read", boom)
    audio, rate = engine.load_audio(path, 0)
    assert rate == 16000
    assert len(audio) == 24000


def test_load_pretrained_retries_without_mmap(monkeypatch) -> None:
    monkeypatch.setattr(engine, "use_mmap_weights", lambda: True)
    calls: list[dict] = []

    class Factory:
        @staticmethod
        def from_pretrained(_name: str, **kwargs):
            calls.append(kwargs)
            if kwargs.get("low_cpu_mem_usage"):
                raise OSError(22, "Invalid argument")
            return "ok"

    model = engine.load_pretrained(Factory, "demo", dtype="float16")
    assert model == "ok"
    assert any(item.get("low_cpu_mem_usage") is False for item in calls)
