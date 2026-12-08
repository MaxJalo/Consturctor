"""Лист «ИИ-агенты» открыт агенту, только если человек сам попросил вывести результат на вкладку «Сегодня».

Решение принимается по словам человека: задача агента, реплики в чате, ответы на вопросы, задача запуска и
уточнения, вписанные в инструкцию. План, составленный моделью, и служебные промпты платформы не в счёт.
Одно слово «сегодня» просьбой не считается: «задачи на сегодня» — это про дату, а не про вкладку.
"""

from __future__ import annotations

import re
from typing import Any

TOOL_PREFIX = "board."
REFUSAL = (
    "Человек не просил выводить результат на вкладку «Сегодня» — лист «ИИ-агенты» этому запуску закрыт. "
    "Отдай результат как обычно. Агент выводит его на лист, только когда человек сам попросит, например: "
    "«покажи на вкладке Сегодня»."
)

_RUN_TASK = "## Задача этого запуска"
_NOTES = "## Уточнения из диалога"
_QUOTES = str.maketrans({mark: " " for mark in "«»„“”\"'`"})
_ASKS = re.compile(
    r"(вкладк|страниц|экран|раздел|окн|лист)[а-я]*\s+сегодня\b"
    r"|\b(на|в|во)\s+[«„“\"']\s*сегодня\s*[»”\"']"
    r"|\bлист[а-я]*\s+(ии|ai)?[\s-]*агент"
    r"|\bплитк[а-я]*[^.!?\n]{0,60}\bсегодня\b"
    r"|\bсегодня\b[^.!?\n]{0,60}\bплитк"
)


def asks_for_today(text: str) -> bool:
    lowered = " ".join(text.lower().replace("ё", "е").split())
    return bool(_ASKS.search(lowered) or _ASKS.search(lowered.translate(_QUOTES)))


def _run_task(text: str) -> str:
    _, found, task = text.partition(_RUN_TASK)
    return task if found else ""


def _notes(instruction: str) -> str:
    _, found, notes = instruction.partition(_NOTES)
    return notes if found else ""


def human_texts(session: Any, agent: Any | None) -> list[str]:
    """Что написал сам человек: без плана модели и без промптов, собранных платформой."""
    from app.api.platform import LABEL_RERUN, LABEL_RUN

    composed = {LABEL_RUN, LABEL_RERUN}
    texts = [session.prompt, *session.clarifications]
    if agent is not None:
        texts += [agent.request, _notes(agent.instruction)]
    for event in session.events:
        if event.parent or event.type != "user":
            continue
        task = _run_task(event.text)
        if task:
            texts.append(task)
        elif event.label not in composed:
            texts.append(event.text)
    return [text for text in texts if text and text.strip()]


def requested(session_id: Any) -> bool:
    from app.platform.sessions import store

    session = store.get(str(session_id)) if session_id else None
    if session is None or not session.agent_id:
        return False
    agent = store.get_agent(session.agent_id) if session.source == "custom" else None
    return any(asks_for_today(text) for text in human_texts(session, agent))
