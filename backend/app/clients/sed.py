"""Клиент REST СЭД (/v1). Токен сотрудника уходит в СЭД как Bearer."""

from __future__ import annotations

from typing import Any

import httpx

from app.config import settings


class SedError(Exception):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class SedClient:
    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else settings.sed_base_url).rstrip("/")
        self.timeout = timeout if timeout is not None else settings.sed_timeout_sec
        self._transport = transport

    def request(
        self,
        method: str,
        path: str,
        token: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
    ) -> Any:
        if not self.base_url:
            raise SedError("СЭД не настроена: задайте SED_BASE_URL", 503)
        headers = {"Accept": "application/json"}
        bearer = (settings.sed_forward_token or token or "").strip()
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                response = client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=headers,
                    params=params or None,
                    json=json_body,
                )
        except httpx.HTTPError as exc:
            raise SedError("СЭД не отвечает", 503) from exc
        if response.status_code == 204:
            return None
        if response.status_code >= 400:
            raise SedError(_message(response), _status(response.status_code))
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise SedError("СЭД вернула не JSON", 502) from exc


def _status(code: int) -> int:
    if code in {400, 401, 403, 404, 409, 422}:
        return code
    if code >= 500:
        return 502
    return code


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        text = str(body.get("error") or body.get("detail") or "").strip()
        if text:
            return text
    return f"СЭД ответила {response.status_code}"
