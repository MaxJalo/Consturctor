"""Метка файла на задачу документооборота.

У присоединённого файла поручения и протокола нет ссылки на задачу.
Идентификатор задачи пишется в наименование: «Отчёт [t:<id>].pdf».
При чтении метка снимается с показа, а файл кладётся на эту задачу.
"""

from __future__ import annotations

import re
from pathlib import Path

# Наименование присоединённого файла в 1С — строка 150.
_MAX_DESCRIPTION = 150
_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
_MARK_RE = re.compile(r" \[t:([0-9A-Za-z_-]{1,64})\]$")


def task_mark_id(value: str) -> str:
    text = str(value or "").strip()
    return text if _ID_RE.fullmatch(text) else ""


def stamp_filename(filename: str, task_id: str) -> str:
    """Дописать идентификатор задачи в имя. Расширение не трогает."""
    task_id = task_mark_id(task_id)
    if not task_id:
        return filename
    path = Path(str(filename or "").strip())
    suffix = path.suffix
    stem = _MARK_RE.sub("", path.stem).rstrip() or "file"
    mark = f" [t:{task_id}]"
    room = _MAX_DESCRIPTION - len(mark)
    if room < 1:
        stem = "file"
    elif len(stem) > room:
        stem = stem[:room].rstrip() or "file"
    return f"{stem}{mark}{suffix}"


def split_task_mark(name: str) -> tuple[str, str]:
    """Имя для человека и идентификатор задачи. Без метки идентификатор пустой."""
    text = str(name or "").strip()
    match = _MARK_RE.search(text)
    if not match:
        return text, ""
    clean = text[: match.start()].rstrip() or "file"
    return clean, match.group(1)
