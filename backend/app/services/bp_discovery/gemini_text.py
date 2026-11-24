"""Gemini (generateContent) для ролей, которым не нужен живой поток: этап процесса, разбор реплики, формулировка вопроса."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import config

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT_S = 40


class GeminiError(RuntimeError):
    pass


def available() -> bool:
    return bool(config.gemini_key())


def _image_part(image: str | bytes) -> dict[str, Any] | None:
    if not image:
        return None
    if isinstance(image, bytes):
        data = base64.b64encode(image).decode()
    elif len(image) < 600 and Path(image).is_file():
        data = base64.b64encode(Path(image).read_bytes()).decode()
    else:
        data = image
    return {"inlineData": {"mimeType": "image/jpeg", "data": data}}


def _post(model: str, body: dict[str, Any], timeout: float = TIMEOUT_S) -> dict[str, Any]:
    request = urllib.request.Request(
        URL.format(model=model.removeprefix("models/")),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"x-goog-api-key": config.gemini_key(), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _parse(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise GeminiError("Модель ответила не в формате JSON") from None
        value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise GeminiError("Модель ответила не объектом JSON")
    return value


def ask_json(
    system: str, prompt: str, images: list[str | bytes] | None = None, *, temperature: float = 0.3, timeout: float = TIMEOUT_S
) -> dict[str, Any]:
    if not available():
        raise GeminiError("Ключ Gemini не задан")
    model = config.reasoning_model()
    parts: list[dict[str, Any]] = [{"text": prompt}]
    parts += [part for part in (_image_part(image) for image in images or []) if part]
    body: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": temperature,
            "thinkingConfig": {"thinkingLevel": "low"},
        },
    }
    try:
        data = _post(model, body, timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        if exc.code != 400 or "hinking" not in detail:
            raise GeminiError(f"Gemini {model}: HTTP {exc.code} {detail[:300]}") from None
        # Older models do not accept thinking levels.
        body["generationConfig"].pop("thinkingConfig")
        try:
            data = _post(model, body, timeout)
        except urllib.error.HTTPError as retry:
            raise GeminiError(f"Gemini {model}: HTTP {retry.code} {retry.read().decode('utf-8', 'replace')[:300]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GeminiError(f"Gemini {model} недоступен: {exc}") from None
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        reason = (data.get("promptFeedback") or {}).get("blockReason") or "пустой ответ"
        raise GeminiError(f"Gemini {model}: {reason}") from None
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    return _parse(text)
