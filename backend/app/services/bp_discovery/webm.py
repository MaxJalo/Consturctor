"""Длительность в WebM, который пишет MediaRecorder.

Chrome не кладёт Duration в заголовок. Без этого поля плеер считает ролик
бесконечным: ползунок уезжает в конец, а прошедшее время остаётся у нуля.
"""

from __future__ import annotations

import struct
import threading
from pathlib import Path

_CLUSTER = b"\x1f\x43\xb6\x75"
_INFO = 0x1549A966
_DURATION = 0x4489
_TIMECODE = 0xE7
_SEGMENT = 0x18538067

_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def _file_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def _id(data: bytes, index: int) -> tuple[int, int] | None:
    if index >= len(data):
        return None
    first = data[index]
    length = 1 if first & 0x80 else 2 if first & 0x40 else 3 if first & 0x20 else 4 if first & 0x10 else 0
    if not length or index + length > len(data):
        return None
    return int.from_bytes(data[index : index + length], "big"), index + length


def _size(data: bytes, index: int) -> tuple[int | None, int, int] | None:
    """Значение, индекс после поля, ширина поля. None в значении — размер неизвестен."""
    if index >= len(data):
        return None
    first = data[index]
    length = (
        1
        if first & 0x80
        else 2
        if first & 0x40
        else 3
        if first & 0x20
        else 4
        if first & 0x10
        else 5
        if first & 0x08
        else 6
        if first & 0x04
        else 7
        if first & 0x02
        else 8
        if first & 0x01
        else 0
    )
    if not length or index + length > len(data):
        return None
    raw = int.from_bytes(data[index : index + length], "big")
    mask = (1 << (7 * length)) - 1
    value = raw & mask
    return (None if value == mask else value), index + length, length


def _info(data: bytes) -> tuple[int, int, int] | None:
    """Смещение байта размера Info, сам размер и конец элемента. None, если Duration уже есть."""
    index = 0
    while index + 2 < len(data):
        parsed = _id(data, index)
        if parsed is None:
            return None
        element, after_id = parsed
        sized = _size(data, after_id)
        if sized is None:
            return None
        size, payload, _width = sized
        if element == _SEGMENT:
            return _info_in(data, payload, len(data) if size is None else payload + size)
        if size is None:
            return None
        index = payload + size
    return None


def _info_in(data: bytes, start: int, end: int) -> tuple[int, int, int] | None:
    index = start
    while index + 2 < end:
        parsed = _id(data, index)
        if parsed is None:
            return None
        element, after_id = parsed
        sized = _size(data, after_id)
        if sized is None:
            return None
        size, payload, width = sized
        if element == _INFO and size is not None and width == 1:
            body_end = payload + size
            if _contains(data, payload, body_end, _DURATION):
                return None
            return after_id, size, body_end
        if size is None:
            return None
        nxt = payload + size
        if nxt <= index:
            return None
        index = nxt
    return None


def _contains(data: bytes, start: int, end: int, element_id: int) -> bool:
    index = start
    while index + 2 < end:
        parsed = _id(data, index)
        if parsed is None:
            return False
        element, after_id = parsed
        sized = _size(data, after_id)
        if sized is None:
            return False
        size, payload, _width = sized
        if element == element_id:
            return True
        if size is None:
            return False
        nxt = payload + size
        if nxt <= index:
            return False
        index = nxt
    return False


def _last_timecode_ms(path: Path) -> int:
    """Конец ролика: последний кадр плюс длина его куска, чтобы шкала доходила до конца."""
    stamps: list[int] = []
    tail = b""
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            data = tail + chunk
            start = 0
            while True:
                found = data.find(_CLUSTER, start)
                if found < 0:
                    break
                parsed = _id(data, found)
                sized = _size(data, parsed[1]) if parsed else None
                if sized is not None:
                    _cluster_size, payload, _width = sized
                    timecode = _timecode(data, payload, min(len(data), payload + 16))
                    if timecode is not None and timecode < 24 * 60 * 60 * 1000 and (not stamps or timecode >= stamps[-1]):
                        stamps.append(timecode)
                start = found + 4
            tail = data[-64:]
    if not stamps:
        return 0
    if len(stamps) >= 2:
        step = stamps[-1] - stamps[-2]
        if 0 < step <= 15_000:
            return stamps[-1] + step
    return stamps[-1]


def _timecode(data: bytes, start: int, end: int) -> int | None:
    index = start
    while index + 2 < end:
        parsed = _id(data, index)
        if parsed is None:
            return None
        element, after_id = parsed
        sized = _size(data, after_id)
        if sized is None:
            return None
        size, payload, _width = sized
        if element == _TIMECODE and size is not None and 1 <= size <= 8 and payload + size <= len(data):
            return int.from_bytes(data[payload : payload + size], "big")
        if size is None:
            return None
        index = payload + size
    return None


def _segment_size_field(data: bytes) -> tuple[int, int] | None:
    """Смещение и ширина поля размера Segment."""
    index = 0
    while index + 2 < len(data):
        parsed = _id(data, index)
        if parsed is None:
            return None
        element, after_id = parsed
        sized = _size(data, after_id)
        if sized is None:
            return None
        size, payload, width = sized
        if element == _SEGMENT:
            return after_id, width
        if size is None:
            return None
        index = payload + size
    return None


def _write_segment_size(path: Path) -> bool:
    """Неизвестный размер Segment Chrome читает как прямой эфир: перемотка не работает."""
    with path.open("rb") as handle:
        head = handle.read(4096)
    found = _segment_size_field(head)
    if found is None:
        return False
    at, width = found
    if width != 8:
        return False
    payload = at + width
    length = path.stat().st_size - payload
    if length <= 0 or length >= (1 << 56):
        return False
    current = int.from_bytes(head[at : at + width], "big") & ((1 << 56) - 1)
    if current == length:
        return False
    with path.open("r+b") as handle:
        handle.seek(at)
        handle.write((length | (1 << 56)).to_bytes(8, "big"))
    return True


def ensure_duration(path: Path) -> bool:
    """Вписывает Duration по последнему кадру и закрывает размер Segment. Повторный вызов файл не трогает."""
    if not path.is_file() or path.stat().st_size < 64:
        return False
    with _file_lock(path):
        inserted = _insert_duration(path)
        sized = _write_segment_size(path)
        return inserted or sized


def _insert_duration(path: Path) -> bool:
    with path.open("rb") as handle:
        head = handle.read(256 * 1024)
    info = _info(head)
    if info is None:
        return False
    size_at, size, body_end = info
    duration_ms = _last_timecode_ms(path)
    if duration_ms <= 0:
        return False
    element = b"\x44\x89\x88" + struct.pack(">d", float(duration_ms))
    new_size = size + len(element)
    if new_size >= 0x7F:
        return False
    temporary = path.with_suffix(".webm.fixing")
    try:
        with path.open("rb") as source, temporary.open("wb") as dest:
            dest.write(source.read(size_at))
            source.read(1)
            dest.write(bytes([0x80 | new_size]))
            dest.write(source.read(body_end - (size_at + 1)))
            dest.write(element)
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                dest.write(chunk)
        temporary.replace(path)
    except OSError:
        temporary.unlink(missing_ok=True)
        return False
    return True
