"""Небольшой клиент GitHub API для выкладки TEST и PROD."""

import json
import urllib.error
import urllib.request


class GitHubError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


def request(method, url, token, body=None, data=None, content_type=None, accept_status=()):
    if body is not None and data is not None:
        raise ValueError("body and data are mutually exclusive")
    payload = data
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        content_type = content_type or "application/json"
    api_request = urllib.request.Request(url, data=payload, method=method)
    api_request.add_header("Authorization", f"Bearer {token}")
    api_request.add_header("Accept", "application/vnd.github+json")
    api_request.add_header("X-GitHub-Api-Version", "2022-11-28")
    api_request.add_header("User-Agent", "orchestrator-release")
    if content_type:
        api_request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(api_request) as response:
            return _read(response.status, response)
    except urllib.error.HTTPError as error:
        if error.code in accept_status:
            return _read(error.code, error)
        raw = error.read()
        raise GitHubError(error.code, _message(raw)) from None


def paginate(url, token):
    items = []
    while url:
        status, payload, headers = request("GET", url, token)
        if not isinstance(payload, list):
            raise GitHubError(status, "ожидался список")
        items.extend(payload)
        url = _next_link(headers.get("link"))
    return items


def _read(status, response):
    raw = response.read()
    headers = {key.lower(): value for key, value in response.headers.items()}
    if not raw:
        return status, None, headers
    return status, json.loads(raw.decode("utf-8")), headers


def _message(raw):
    text = raw.decode("utf-8", errors="replace")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text[:500]
    if isinstance(payload, dict) and payload.get("message"):
        errors = payload.get("errors")
        if errors:
            return f"{payload['message']} {errors}"
        return str(payload["message"])
    return text[:500]


def _next_link(link):
    if not link:
        return None
    for part in link.split(","):
        if 'rel="next"' in part:
            return part.split(";", 1)[0].strip().strip("<>")
    return None
