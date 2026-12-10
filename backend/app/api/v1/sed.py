"""Журнал СЭД для Оркестратора: задачи, карточка и решение по задаче."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import get_current_user
from app.clients.sed import SedClient, SedError
from app.core.jwt import AuthContext, create_access_token
from app.services.edo_url import session_web_url
from app.services.sed_today import build_today, search_documents

router = APIRouter(prefix="/sed", tags=["sed"])

_client = SedClient()


def _token(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def _call(method: str, path: str, request: Request, *, params: dict[str, str] | None = None, body: Any = None) -> Any:
    try:
        return _client.request(method, path, _token(request), params=params, json_body=body)
    except SedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _query(request: Request, names: tuple[str, ...]) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in names:
        value = request.query_params.get(name)
        if value:
            found[name] = value
    return found


@router.post("/session")
def sed_session(user: AuthContext = Depends(get_current_user)) -> dict[str, str]:
    """Сразу выпускает токен сотрудника и отдаёт защищённый адрес интерфейса СЭД."""
    web = session_web_url()
    if not web:
        raise HTTPException(status_code=503, detail="СЭД не настроена: задайте защищённый HTTPS_EDO")
    token = create_access_token(
        user_id=user.user_id,
        fio=user.fio or "",
        department=user.department or "",
        position=user.position or "",
        session_id=user.session_id,
        client=user.client,
    )
    return {"access_token": token, "web_url": web}


@router.get("/today")
def sed_today(request: Request, _: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    """Задачи, счётчики и уведомления СЭД текущего сотрудника. СЭД молчит — пустой ответ."""
    return build_today(_client, _token(request))


@router.get("/documents")
def sed_documents(request: Request, _: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    return search_documents(_client, _token(request), request.query_params.get("q") or "")


@router.get("/status")
def sed_status(_: AuthContext = Depends(get_current_user)) -> dict[str, Any]:
    if not _client.base_url:
        return {"ok": False, "detail": "СЭД не настроена: задайте SED_BASE_URL"}
    try:
        _client.request("GET", "/healthz", "")
    except SedError as exc:
        return {"ok": False, "detail": exc.message}
    return {"ok": True, "detail": ""}


@router.get("/tasks/summary")
def sed_summary(request: Request, _: AuthContext = Depends(get_current_user)) -> Any:
    return _call("GET", "/v1/tasks/summary", request)


@router.get("/tasks")
def sed_tasks(request: Request, _: AuthContext = Depends(get_current_user)) -> Any:
    return _call(
        "GET",
        "/v1/tasks",
        request,
        params=_query(request, ("tab", "urgent", "limit", "cursor", "include_completed")),
    )


@router.get("/documents/{document_id}")
def sed_document(document_id: str, request: Request, _: AuthContext = Depends(get_current_user)) -> Any:
    return _call("GET", f"/v1/documents/{_safe_id(document_id)}", request)


@router.post("/tasks/{task_id}/accept")
def sed_accept(task_id: str, request: Request, _: AuthContext = Depends(get_current_user)) -> Any:
    return _call("POST", f"/v1/tasks/{_safe_id(task_id)}/accept", request, body={})


@router.post("/tasks/{task_id}/confirm")
async def sed_confirm(task_id: str, request: Request, _: AuthContext = Depends(get_current_user)) -> Any:
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="некорректный JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="некорректный JSON")
    return _call("POST", f"/v1/tasks/{_safe_id(task_id)}/confirm", request, body=body)


@router.post("/tasks/{task_id}/decide")
async def sed_decide(task_id: str, request: Request, _: AuthContext = Depends(get_current_user)) -> Any:
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="некорректный JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="некорректный JSON")
    return _call("POST", f"/v1/tasks/{_safe_id(task_id)}/decide", request, body=body)


def _safe_id(value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise HTTPException(status_code=400, detail="некорректный идентификатор")
    return cleaned
