"""Сводка СЭД для текущего пользователя. Данные читаются с живого сервера СЭД."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.clients.sed import SedClient, SedError

_EMPTY_SUMMARY = {
    "new_count": 0,
    "overdue_count": 0,
    "total_to_me": 0,
    "pending_confirm": 0,
    "on_control": 0,
    "from_me": 0,
}


def deadline_tone(value: str | None, now: datetime | None = None) -> str:
    """overdue — срок прошёл, soon — в ближайшие два дня, иначе normal."""
    if not value:
        return "normal"
    text = value.replace("Z", "+00:00")
    try:
        due = datetime.fromisoformat(text)
    except ValueError:
        return "normal"
    if due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    if due <= current:
        return "overdue"
    if due <= current + timedelta(days=2):
        return "soon"
    return "normal"


def _task(item: dict[str, Any], tab: str) -> dict[str, Any]:
    due = item.get("plan_due_at")
    due_text = str(due) if due else ""
    accepted = bool(item.get("accepted_at"))
    return {
        "id": str(item.get("id") or ""),
        "document_id": str(item.get("document_id") or ""),
        "title": str(item.get("title") or "Задача"),
        "kind": str(item.get("kind") or ""),
        "state": str(item.get("state") or ""),
        "tab": tab,
        "plan_due_at": due_text,
        "tone": deadline_tone(due_text or None),
        "can_accept": tab == "to_me" and not accepted,
    }


def _notes_from_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    for task in tasks:
        if task.get("tone") != "overdue" and task.get("tab") != "to_me":
            continue
        if task.get("tab") != "to_me":
            continue
        title = "Срок задачи прошёл" if task.get("tone") == "overdue" else "Задача вам"
        if task.get("tone") == "soon":
            title = "Срок задачи скоро"
        notes.append(
            {
                "id": f"sed:{task.get('id')}",
                "title": title,
                "body": str(task.get("title") or ""),
                "document_id": str(task.get("document_id") or ""),
                "unread": True,
            }
        )
    return notes


def _empty(detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "detail": detail,
        "summary": dict(_EMPTY_SUMMARY),
        "tasks": [],
        "notifications": [],
    }


def build_today(client: SedClient, token: str) -> dict[str, Any]:
    try:
        summary = client.request("GET", "/v1/tasks/summary", token) or {}
        to_me = client.request("GET", "/v1/tasks", token, params={"tab": "to_me", "limit": "20"}) or {}
        control = client.request("GET", "/v1/tasks", token, params={"tab": "on_control", "limit": "10"}) or {}
    except SedError as exc:
        return _empty(exc.message)
    tasks = [_task(item, "to_me") for item in (to_me.get("items") or []) if isinstance(item, dict)]
    tasks.extend(_task(item, "on_control") for item in (control.get("items") or []) if isinstance(item, dict))
    notifications = _notes_from_tasks(tasks)
    try:
        raw = client.request("GET", "/v1/notifications", token) or {}
        for item in raw.get("items") or []:
            if not isinstance(item, dict):
                continue
            notifications.append(
                {
                    "id": str(item.get("id") or ""),
                    "title": str(item.get("title") or "Уведомление"),
                    "body": str(item.get("body") or ""),
                    "document_id": str(item.get("source_document_id") or item.get("document_id") or ""),
                    "unread": not bool(item.get("read")),
                }
            )
    except SedError:
        pass
    counted = summary if isinstance(summary, dict) else {}
    return {
        "ok": True,
        "detail": "",
        "summary": {key: int(counted.get(key) or 0) for key in _EMPTY_SUMMARY},
        "tasks": [task for task in tasks if task["id"]],
        "notifications": [note for note in notifications if note["id"]],
    }


def _search_scope(client: SedClient, token: str) -> tuple[str, set[str]]:
    """Кто ищет и какие карточки у него в задачах. Пустой user_id — фильтр не включаем."""
    try:
        profile = client.request("GET", "/v1/profile", token) or {}
    except SedError:
        return "", set()
    user = profile.get("user") if isinstance(profile, dict) else None
    user_id = str(user.get("user_id") or "") if isinstance(user, dict) else ""
    if not user_id:
        return "", set()
    document_ids: set[str] = set()
    for tab in ("to_me", "on_control"):
        try:
            page = client.request("GET", "/v1/tasks", token, params={"tab": tab, "limit": "50"}) or {}
        except SedError:
            continue
        for item in page.get("items") or []:
            if isinstance(item, dict) and item.get("document_id"):
                document_ids.add(str(item["document_id"]))
    return user_id, document_ids


def _search_hit(doc: dict[str, Any]) -> dict[str, str]:
    return {
        "id": str(doc.get("id")),
        "title": str(doc.get("title") or "Документ"),
        "reg_number": str(doc.get("reg_number") or ""),
        "status": str(doc.get("status") or ""),
    }


def search_documents(client: SedClient, token: str, query: str) -> dict[str, Any]:
    text = (query or "").strip()
    if len(text) < 2:
        return {"ok": True, "detail": "", "items": []}
    try:
        data = client.request("GET", "/v1/documents", token, params={"q": text, "limit": "8"}) or {}
    except SedError as exc:
        return {"ok": False, "detail": exc.message, "items": []}
    user_id, task_documents = _search_scope(client, token)
    items: list[dict[str, str]] = []
    for doc in data.get("items") or []:
        if not isinstance(doc, dict) or not doc.get("id"):
            continue
        if user_id:
            party = {str(doc.get("author_user_id") or ""), str(doc.get("addressee_user_id") or "")}
            if user_id not in party and str(doc.get("id")) not in task_documents:
                continue
        items.append(_search_hit(doc))
    return {"ok": True, "detail": "", "items": items}
