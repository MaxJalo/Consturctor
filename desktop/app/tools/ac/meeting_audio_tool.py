"""Запись микрофона совещания в WAV. Инструмент агента на этом компьютере."""

from __future__ import annotations

import ctypes
import os
import re
import threading
import time
import uuid
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from app.tools.ac.base import BaseTool
from app.tools.ac.registry import ToolRegistry
from app.tools.ac.tooling import (
    ToolCallResult,
    ToolDefinition,
    ToolExecutionMode,
    ToolSideEffectLevel,
)

TOOL_NAME = "audio.record"
_SAMPLE_RATES = (48000, 44100, 16000)
_BUFFER_MS = 200
_BUFFER_COUNT = 4
_WAVE_MAPPER = 0xFFFFFFFF
_CALLBACK_FUNCTION = 0x00030000
_WIM_DATA = 0x3C0
_MMSYSERR = {
    2: "Микрофон не найден.",
    4: "Микрофон занят другим приложением.",
    6: "Нет драйвера микрофона.",
    11: "Не удалось открыть микрофон.",
    32: "Микрофон не поддерживает этот формат.",
}

_winmm = ctypes.WinDLL("winmm", use_last_error=True)
_WAVE_CALLBACK = None
_ACTIVE: "_Session | None" = None
_LOCK = threading.Lock()


class _WaveFormat(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHdr(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_void_p),
    ]


_winmm.waveInOpen.argtypes = [
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.UINT,
    ctypes.POINTER(_WaveFormat),
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_winmm.waveInOpen.restype = wintypes.UINT
_winmm.waveInPrepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WaveHdr), wintypes.UINT]
_winmm.waveInPrepareHeader.restype = wintypes.UINT
_winmm.waveInAddBuffer.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
_winmm.waveInAddBuffer.restype = wintypes.UINT
_winmm.waveInStart.argtypes = [ctypes.c_void_p]
_winmm.waveInStart.restype = wintypes.UINT
_winmm.waveInReset.argtypes = [ctypes.c_void_p]
_winmm.waveInReset.restype = wintypes.UINT
_winmm.waveInStop.argtypes = [ctypes.c_void_p]
_winmm.waveInStop.restype = wintypes.UINT
_winmm.waveInUnprepareHeader.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WaveHdr), wintypes.UINT]
_winmm.waveInUnprepareHeader.restype = wintypes.UINT
_winmm.waveInClose.argtypes = [ctypes.c_void_p]
_winmm.waveInClose.restype = wintypes.UINT


class _Guid(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_byte * 16)]


def documents_dir() -> Path:
    """Папка «Документы» Windows, та же, что у кнопки в карточке совещания."""
    try:
        known = uuid.UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}").bytes_le
        folder_id = _Guid((ctypes.c_byte * 16).from_buffer_copy(known))
        buf = ctypes.c_wchar_p()
        result = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(folder_id), 0, None, ctypes.byref(buf)
        )
        if result == 0 and buf.value:
            path = Path(buf.value)
            ctypes.windll.ole32.CoTaskMemFree(buf)
            return path
    except (OSError, AttributeError):
        pass
    return Path(os.environ.get("USERPROFILE") or Path.home()) / "Documents"


def meetings_dir() -> Path:
    return documents_dir() / "Оркестратор" / "Совещания"


def safe_subject(subject: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", subject or "")
    clean = re.sub(r"\s+", " ", clean).strip().rstrip(". ")[:60].strip()
    return clean or "Совещание"


def wav_file_name(subject: str, when: datetime | None = None) -> str:
    moment = when or datetime.now()
    stamp = moment.strftime("%Y-%m-%d_%H-%M")
    return f"{stamp} {safe_subject(subject)}.wav"


def wav_header(data_bytes: int, sample_rate: int) -> bytes:
    block_align = 2
    return b"".join(
        (
            b"RIFF",
            (36 + data_bytes).to_bytes(4, "little"),
            b"WAVEfmt ",
            (16).to_bytes(4, "little"),
            (1).to_bytes(2, "little"),
            (1).to_bytes(2, "little"),
            int(sample_rate).to_bytes(4, "little"),
            (sample_rate * block_align).to_bytes(4, "little"),
            block_align.to_bytes(2, "little"),
            (16).to_bytes(2, "little"),
            b"data",
            int(data_bytes).to_bytes(4, "little"),
        )
    )


def _unique_path(directory: Path, file_name: str) -> Path:
    candidate = directory / file_name
    stem = Path(file_name).stem
    suffix = Path(file_name).suffix or ".wav"
    index = 2
    while candidate.exists():
        candidate = directory / f"{stem} ({index}){suffix}"
        index += 1
    return candidate


def _open_error(code: int) -> str:
    return _MMSYSERR.get(code, "Не удалось открыть микрофон.")


class _Session:
    def __init__(self, path: Path, sample_rate: int, handle: int) -> None:
        self.path = path
        self.sample_rate = sample_rate
        self.handle = handle
        self.started = time.monotonic()
        self.data_bytes = 0
        self.file = path.open("w+b")
        self.file.write(wav_header(0, sample_rate))
        self.file.flush()
        self.headers: list[_WaveHdr] = []
        self.blocks: list[ctypes.Array] = []
        self.closing = False
        self._patched = 0.0

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def write(self, payload: bytes) -> None:
        if not payload or self.file.closed:
            return
        self.file.write(payload)
        self.data_bytes += len(payload)
        now = time.monotonic()
        if now - self._patched >= 2:
            self.patch()
            self._patched = now

    def patch(self) -> None:
        if self.file.closed:
            return
        self.file.seek(0)
        self.file.write(wav_header(self.data_bytes, self.sample_rate))
        self.file.seek(0, os.SEEK_END)
        self.file.flush()

    def close_file(self) -> None:
        if self.file.closed:
            return
        self.patch()
        self.file.close()


def _callback(_handle, message, _instance, header, _unused) -> None:
    if message != _WIM_DATA:
        return
    session = _ACTIVE
    if session is None:
        return
    address = ctypes.cast(header, ctypes.c_void_p).value or 0
    if not address:
        return
    wave = _WaveHdr.from_address(address)
    size = int(wave.dwBytesRecorded or 0)
    if size and wave.lpData:
        chunk = ctypes.string_at(wave.lpData, size)
        with _LOCK:
            if _ACTIVE is session:
                session.write(chunk)
    if not session.closing:
        _winmm.waveInAddBuffer(session.handle, address, ctypes.sizeof(_WaveHdr))


def _ensure_callback():
    global _WAVE_CALLBACK
    if _WAVE_CALLBACK is None:
        prototype = ctypes.WINFUNCTYPE(
            None,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        _WAVE_CALLBACK = prototype(_callback)
    return _WAVE_CALLBACK


def _open_microphone() -> tuple[int, int]:
    callback = _ensure_callback()
    handle = wintypes.HANDLE()
    last = 11
    for rate in _SAMPLE_RATES:
        fmt = _WaveFormat(1, 1, rate, rate * 2, 2, 16, 0)
        last = int(
            _winmm.waveInOpen(
                ctypes.byref(handle),
                _WAVE_MAPPER,
                ctypes.byref(fmt),
                ctypes.cast(callback, ctypes.c_void_p),
                None,
                _CALLBACK_FUNCTION,
            )
        )
        if last == 0:
            return int(ctypes.cast(handle, ctypes.c_void_p).value or 0), rate
    raise OSError(_open_error(last))


def _queue_buffers(session: _Session) -> None:
    size = max(2, int(session.sample_rate * 2 * _BUFFER_MS / 1000))
    for _ in range(_BUFFER_COUNT):
        block = ctypes.create_string_buffer(size)
        header = _WaveHdr()
        header.lpData = ctypes.cast(block, ctypes.c_void_p)
        header.dwBufferLength = size
        prepared = int(_winmm.waveInPrepareHeader(session.handle, ctypes.byref(header), ctypes.sizeof(header)))
        if prepared != 0:
            raise OSError(_open_error(prepared))
        added = int(
            _winmm.waveInAddBuffer(
                session.handle,
                ctypes.cast(ctypes.byref(header), ctypes.c_void_p),
                ctypes.sizeof(header),
            )
        )
        if added != 0:
            raise OSError(_open_error(added))
        session.headers.append(header)
        session.blocks.append(block)


def _release_device(session: _Session) -> None:
    session.closing = True
    if session.handle:
        _winmm.waveInReset(session.handle)
        _winmm.waveInStop(session.handle)
        for header in session.headers:
            _winmm.waveInUnprepareHeader(session.handle, ctypes.byref(header), ctypes.sizeof(header))
        _winmm.waveInClose(session.handle)
        session.handle = 0
    session.headers.clear()
    session.blocks.clear()


def _snapshot(session: _Session | None) -> dict:
    if session is None:
        return {"phase": "idle", "path": "", "dir": str(meetings_dir()), "elapsed_ms": 0, "sample_rate": 0}
    return {
        "phase": "recording",
        "path": str(session.path),
        "dir": str(session.path.parent),
        "elapsed_ms": session.elapsed_ms(),
        "sample_rate": session.sample_rate,
    }


class MeetingAudioRecorder:
    """Одна запись микрофона. Повторный start не открывает второй поток."""

    def status(self) -> dict:
        with _LOCK:
            return _snapshot(_ACTIVE)

    def start(self, subject: str) -> dict:
        global _ACTIVE
        with _LOCK:
            if _ACTIVE is not None:
                raise RuntimeError("Запись уже идёт. Сначала вызови audio.record с action=stop.")
        directory = meetings_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = _unique_path(directory, wav_file_name(subject))
        handle, rate = _open_microphone()
        session = _Session(path, rate, handle)
        try:
            _queue_buffers(session)
            started = int(_winmm.waveInStart(handle))
            if started != 0:
                raise OSError(_open_error(started))
        except Exception:
            _release_device(session)
            session.close_file()
            path.unlink(missing_ok=True)
            raise
        with _LOCK:
            busy = _ACTIVE is not None
            if not busy:
                _ACTIVE = session
                snapshot = _snapshot(session)
        if busy:
            _release_device(session)
            session.close_file()
            path.unlink(missing_ok=True)
            raise RuntimeError("Запись уже идёт. Сначала вызови audio.record с action=stop.")
        return snapshot

    def stop(self) -> dict:
        global _ACTIVE
        with _LOCK:
            session = _ACTIVE
            if session is None:
                raise RuntimeError("Запись не идёт.")
            _ACTIVE = None
        _release_device(session)
        with _LOCK:
            session.close_file()
            return {
                "phase": "idle",
                "path": str(session.path),
                "dir": str(session.path.parent),
                "elapsed_ms": session.elapsed_ms(),
                "sample_rate": session.sample_rate,
            }


RECORDER = MeetingAudioRecorder()


class MeetingAudioTool(BaseTool):
    def __init__(self) -> None:
        super().__init__(
            ToolDefinition(
                name=TOOL_NAME,
                title="Запись аудио совещания",
                description=(
                    "Пишет микрофон этого компьютера в WAV в Документы\\Оркестратор\\Совещания. "
                    "action=start начинает запись и сразу возвращает путь к файлу. "
                    "action=stop закрывает файл. action=status показывает, идёт ли запись. "
                    "Одновременно только одна запись. Это микрофон у компьютера, "
                    "не звук совещания из наушников."
                ),
                side_effect_level=ToolSideEffectLevel.WRITE,
                execution_mode=ToolExecutionMode.LOCAL,
                requires_human_approval=True,
                timeout_seconds=20,
                max_retries=0,
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["start", "stop", "status"],
                            "description": "start — начать, stop — закончить и сохранить, status — состояние",
                        },
                        "subject": {
                            "type": "string",
                            "description": "Тема совещания для имени файла. Нужна при start.",
                        },
                    },
                    "required": ["action"],
                },
                output_schema={
                    "type": "object",
                    "properties": {
                        "phase": {"type": "string"},
                        "path": {"type": "string"},
                        "dir": {"type": "string"},
                        "elapsed_ms": {"type": "integer"},
                        "sample_rate": {"type": "integer"},
                    },
                },
            )
        )

    def execute(self, input_data: dict) -> ToolCallResult:
        action = str(input_data.get("action") or "").strip().lower()
        subject = str(input_data.get("subject") or input_data.get("meeting_subject") or "").strip()
        try:
            if action in {"status", "state"}:
                output = RECORDER.status()
            elif action in {"start", "begin"}:
                output = RECORDER.start(subject)
            elif action in {"stop", "finish"}:
                output = RECORDER.stop()
            else:
                return ToolCallResult(
                    ok=False,
                    tool_name=self.definition.name,
                    error_type="BAD_ACTION",
                    error_message="Укажи action: start, stop или status.",
                )
        except Exception as exc:  # noqa: BLE001
            return ToolCallResult(
                ok=False,
                tool_name=self.definition.name,
                error_type="AUDIO_RECORD_FAILED",
                error_message=str(exc),
            )
        return ToolCallResult(ok=True, tool_name=self.definition.name, output_data=output)


def register_meeting_audio_tool(registry: ToolRegistry, *, skip_existing: bool = False) -> None:
    tool = MeetingAudioTool()
    if skip_existing and registry.has_tool(tool.definition.name):
        return
    registry.register(tool)
