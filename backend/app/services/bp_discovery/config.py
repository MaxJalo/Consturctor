"""Настройки анализа бизнес-процессов: ключи и модели берутся из backend/.env."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.config import settings

PROJECT_ROOT = Path(__file__).resolve().parents[4]
SDK_ROOT = PROJECT_ROOT / "desktop" / "sdk-agent"


def load() -> dict[str, Any]:
    return {
        "model": settings.bp_analyze_model,
        "model_params": settings.bp_analyze_params,
        "parallel": max(1, min(8, int(settings.bp_parallel or 3))),
        "gemini_model": settings.bp_gemini_live_model,
        "gemini_reasoning_model": settings.bp_gemini_reasoning_model,
    }


def api_key() -> str:
    from app.config import effective_cursor_api_key

    return effective_cursor_api_key() or os.environ.get("CURSOR_API_KEY", "").strip()


def gemini_key() -> str:
    return (
        (settings.gemini_api_key or "").strip()
        or os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )


def reasoning_model() -> str:
    return (settings.bp_gemini_reasoning_model or "").strip() or "gemini-3.8-flash"


def parse_model_params(raw: str) -> list[dict[str, str]]:
    """«reasoning_effort=medium, fast=true» → [{"id": "reasoning_effort", "value": "medium"}, ...]."""
    params = []
    for chunk in str(raw or "").replace(";", ",").split(","):
        if "=" in chunk:
            key, value = chunk.split("=", 1)
            if key.strip():
                params.append({"id": key.strip(), "value": value.strip()})
    return params


def format_model_params(params: list[dict[str, str]]) -> str:
    return ", ".join(f"{item['id']}={item['value']}" for item in params)


def model_params(raw: str | None = None) -> list[dict[str, str]]:
    if raw is None:
        raw = settings.bp_analyze_params
    return parse_model_params(raw)


def passport_model_params() -> list[dict[str, str]]:
    return parse_model_params(settings.bp_passport_params)


def vision_model_params() -> list[dict[str, str]]:
    params = [{"id": item["id"], "value": item["value"]} for item in model_params()]
    if not any(item["id"] == "reasoning_effort" for item in params):
        params.insert(0, {"id": "reasoning_effort", "value": "medium"})
    return params
