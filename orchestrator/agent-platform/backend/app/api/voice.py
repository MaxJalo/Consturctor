"""Голосовой разговор вкладки «1С Чат-бот»: прокси к Gemini Live.

Ключ Gemini остаётся в платформе; окно приложения шлёт сюда setup и аудио, ответы Gemini
идут обратно как есть. Инструменты голоса (передать просьбу чат-боту, статус, остановка)
выполняет само окно через API сессий.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os

import httpx
from fastapi import APIRouter, HTTPException, WebSocket
from pydantic import BaseModel

from app import tool_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform/voice")

GOOGLE_LIVE = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
GOOGLE_GENERATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
# 30 секунд WAV 16 кГц моно — около 1 МБ, в base64 — около 1,3 МБ.
MAX_AUDIO_B64 = 2_000_000
TRANSCRIBE_TIMEOUT_S = 40
TRANSCRIBE_INSTRUCTION = (
    "Дословно запиши речь человека из аудио. Человек говорит по-русски: пиши кириллицей, "
    "латиницей — только названия вроде Excel или 1С, если они прозвучали. Ничего не добавляй, "
    "не переводи и не отвечай на сказанное. Если речи нет — верни пустую строку."
)
_WS_PROXY_SCHEMES = {"socks5h", "socks5", "socks4a", "socks4", "https", "http"}
_LOOPBACK_PROXY_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _value(key: str) -> str:
    tool_settings.ensure_applied()
    return os.environ.get(key, "").strip() or tool_settings.FIELDS[key].default


def gemini_proxy(proxies: dict[str, str], *, bypass: bool = False) -> str | None:
    """Прокси для Gemini в виде, который принимает websockets.

    Happ включает системный прокси ``socks=127.0.0.1:10808``. urllib читает его из
    реестра Windows как ``socks://127.0.0.1:10808``, а websockets такую схему
    отвергает. На этом локальном порту говорит SOCKS5, DNS решает сам прокси.
    """
    if bypass:
        return None
    for key in ("wss", "socks", "https"):
        raw = (proxies.get(key) or "").strip()
        if not raw:
            continue
        normalized = _normalize_ws_proxy(raw, socks_key=key == "socks")
        if normalized:
            return normalized
    return None


def _normalize_ws_proxy(raw: str, *, socks_key: bool) -> str | None:
    if "://" not in raw:
        raw = f"http://{raw}"
    scheme, rest = raw.split("://", 1)
    scheme = scheme.lower()
    if socks_key and scheme == "http":
        scheme = "socks5h"
    elif scheme == "socks" or (scheme in {"socks4", "socks4a"} and _loopback_proxy(rest)):
        scheme = "socks5h"
    if scheme not in _WS_PROXY_SCHEMES:
        return None
    return f"{scheme}://{rest}"


def _loopback_proxy(rest: str) -> bool:
    host = rest.rsplit("@", 1)[-1].split("/", 1)[0].strip().lower()
    if host.startswith("["):
        name = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        name = host.split(":", 1)[0]
    else:
        name = host
    return name in _LOOPBACK_PROXY_HOSTS


def _gemini_ws_proxy() -> str | None:
    import urllib.request

    try:
        bypass = bool(urllib.request.proxy_bypass("generativelanguage.googleapis.com:443"))
    except OSError:
        bypass = False
    try:
        proxies = urllib.request.getproxies()
    except OSError:
        proxies = {}
    return gemini_proxy(proxies, bypass=bypass)


def _gemini_httpx_proxy(proxy: str | None) -> str | None:
    if not proxy:
        return None
    if proxy.startswith(("http://", "https://")):
        return proxy
    try:
        import socksio  # noqa: F401
    except ImportError:
        return None
    return proxy


@router.get("")
def get_voice() -> dict[str, object]:
    ready = bool(_value("GEMINI_API_KEY"))
    return {
        "ready": ready,
        "model": _value("GEMINI_LIVE_MODEL"),
        "voice": _value("GEMINI_LIVE_VOICE"),
        "error": "" if ready else "Не задан ключ Gemini: Настройки → «Голос: Gemini Live»",
    }


class TranscribeRequest(BaseModel):
    # WAV, base64.
    audio: str


@router.post("/transcribe")
async def transcribe(body: TranscribeRequest) -> dict[str, str]:
    """Реплика человека по-русски. У Gemini API нельзя задать язык распознавания Live."""
    key = _value("GEMINI_API_KEY")
    if not key:
        raise HTTPException(status_code=400, detail="Не задан ключ Gemini")
    if len(body.audio) > MAX_AUDIO_B64:
        raise HTTPException(status_code=413, detail="Реплика слишком длинная")
    try:
        base64.b64decode(body.audio, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Аудио не в base64") from None
    model = _value("GEMINI_TRANSCRIBE_MODEL").removeprefix("models/")
    request = {
        "systemInstruction": {"parts": [{"text": TRANSCRIBE_INSTRUCTION}]},
        "contents": [{"role": "user", "parts": [{"inlineData": {"mimeType": "audio/wav", "data": body.audio}}]}],
        "generationConfig": {"temperature": 0, "thinkingConfig": {"thinkingLevel": "low"}},
    }
    try:
        async with httpx.AsyncClient(
            timeout=TRANSCRIBE_TIMEOUT_S,
            trust_env=False,
            proxy=_gemini_httpx_proxy(_gemini_ws_proxy()),
        ) as client:
            response = await client.post(
                GOOGLE_GENERATE.format(model=model), json=request, headers={"x-goog-api-key": key}
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Gemini недоступен: {type(exc).__name__}") from None
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Gemini {model}: HTTP {response.status_code}")
    try:
        parts = response.json()["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError, ValueError):
        return {"text": ""}
    text = "".join(str(part.get("text") or "") for part in parts if not part.get("thought"))
    return {"text": " ".join(text.split())}


@router.websocket("/live")
async def live_proxy(websocket: WebSocket) -> None:
    key = _value("GEMINI_API_KEY")
    if not key:
        await websocket.close(code=4400, reason="Не задан ключ Gemini")
        return
    await websocket.accept()
    import websockets
    from websockets import exceptions as ws_errors

    rejected = tuple(
        error
        for name in (
            "InvalidStatus",
            "InvalidStatusCode",
            "InvalidHandshake",
            "InvalidMessage",
            "NegotiationError",
        )
        if (error := getattr(ws_errors, name, None)) is not None
    ) or (OSError,)

    try:
        async with websockets.connect(
            f"{GOOGLE_LIVE}?key={key}",
            max_size=None,
            ping_interval=20,
            proxy=_gemini_ws_proxy(),
        ) as upstream:

            async def client_to_google() -> None:
                while True:
                    message = await websocket.receive()
                    if message.get("type") == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        await upstream.send(message["bytes"])
                    elif message.get("text") is not None:
                        await upstream.send(_normalize_live_client(message["text"]))

            async def google_to_client() -> None:
                async for message in upstream:
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)

            client_task = asyncio.create_task(client_to_google())
            google_task = asyncio.create_task(google_to_client())
            done, pending = await asyncio.wait(
                {client_task, google_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            failures = [
                f"{type(exc).__name__}: {exc}"
                for task in done
                if not task.cancelled() and (exc := task.exception()) is not None
            ]
            reason = _text(getattr(upstream, "close_reason", None))
            code = getattr(upstream, "close_code", None)
            detail = " ".join(part for part in (reason, "; ".join(failures)) if part)
            logger.warning("Gemini Live closed code=%s %s", code, detail)
            if detail or (code and code != 1000):
                client_code = 1011 if not code or code == 1000 else 4000 + int(code) % 1000
                await _close_live(websocket, client_code, detail or "Gemini закрыл сессию")
                return
    except rejected as exc:
        if isinstance(exc, OSError) and not hasattr(exc, "response") and not hasattr(exc, "status_code"):
            logger.warning("Gemini Live unreachable: %s", exc)
            await _close_live(websocket, 4503, f"Нет сети до Gemini: {exc}")
            return
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) or getattr(exc, "status_code", "?")
        detail = _google_error(getattr(response, "body", b"")) or _text(getattr(exc, "body", None)) or str(exc)
        logger.warning("Gemini Live handshake rejected: HTTP %s %s", status, detail)
        await _close_live(websocket, 4502, f"Gemini отказал: HTTP {status} {detail}".strip())
        return
    except asyncio.TimeoutError as exc:
        logger.warning("Gemini Live unreachable: %s", type(exc).__name__)
        await _close_live(websocket, 4503, "Нет сети до Gemini")
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gemini Live proxy closed", exc_info=True)
        await _close_live(websocket, 1011, f"{type(exc).__name__}: {exc}")
        return
    await _close_live(websocket, 1011, "Gemini закрыл сессию без причины")


def _normalize_live_client(text: str) -> str:
    """v1beta не знает responseModalities на корне setup: поле живёт в generationConfig.

    Руководство Gemini 3.8 Live кладёт его на корень, и сокет закрывается с
    «Unknown name responseModalities at setup». Аудиокадры не трогаем.
    """
    if "responseModalities" not in text:
        return text
    try:
        message = json.loads(text)
    except ValueError:
        return text
    setup = message.get("setup")
    if not isinstance(setup, dict) or "responseModalities" not in setup:
        return text
    modalities = setup.pop("responseModalities")
    generation = setup.get("generationConfig")
    if not isinstance(generation, dict):
        generation = {}
        setup["generationConfig"] = generation
    generation.setdefault("responseModalities", modalities)
    return json.dumps(message, ensure_ascii=False)


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="ignore").strip()
    return str(value).strip()


def _google_error(body: bytes | None) -> str:
    try:
        error = json.loads(body or b"{}").get("error") or {}
    except ValueError:
        return ""
    return str(error.get("message") or error.get("status") or "")


async def _close_live(websocket: WebSocket, code: int, reason: str) -> None:
    text = reason.encode()[:123].decode(errors="ignore")
    try:
        await websocket.close(code=code, reason=text)
    except Exception:  # noqa: BLE001
        pass
