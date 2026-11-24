"""Защита Windows-вызовов asr-server: mmap весов, nvidia-smi и PCM WAV.

На Windows код 22 (Invalid argument) приходит из mmap, CreateProcess
и libsndfile. Эти функции не тянут torch, чтобы их можно было проверить отдельно.
"""

from __future__ import annotations

import os
import traceback
import wave
from pathlib import Path
from typing import Any


def use_mmap_weights() -> bool:
    """transformers + accelerate при low_cpu_mem_usage читают веса через mmap."""
    raw = (os.environ.get("ASR_MMAP_WEIGHTS") or "").strip().casefold()
    if raw in {"0", "false", "no", "off"}:
        return False
    if raw in {"1", "true", "yes", "on"}:
        return True
    return os.name != "nt"


def public_error(exc: BaseException) -> str:
    """Тип, текст и последняя строка своего кода — не голый str(exc)."""
    frames = traceback.extract_tb(exc.__traceback__) or []
    where = ""
    if frames:
        last = frames[-1]
        where = f" ({Path(last.filename).name}:{last.lineno} {last.name})"
    return f"{type(exc).__name__}: {exc}{where}"


def parse_nvidia_smi(output: str) -> tuple[int, int]:
    line = (output or "").strip().splitlines()[0]
    used_text, total_text = [part.strip() for part in line.split(",")]
    return int(used_text) * 1024**2, int(total_text) * 1024**2


def read_pcm_wav(path: Path) -> tuple[Any, int]:
    """PCM WAV без libsndfile: 8/16/32 бит, моно или стерео."""
    import numpy as np

    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    if width == 2:
        values = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        values = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    elif width == 1:
        values = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise RuntimeError(f"PCM WAV {width * 8} бит не поддерживается")
    if channels < 1:
        raise RuntimeError("В WAV нет каналов")
    return values.reshape(-1, channels), rate
