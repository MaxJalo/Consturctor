"""Данные 1С для чат-бота: OData и сеанс COM под пользователем Оркестратора.

Вызывает MCP-сервер конфигурации onec-chat. Только чтение: GET к стандартному OData (/odata/*),
а через COM — Query.Execute и описание метаданных.
"""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.platform import onec_odata
from app.platform.onec_com import MAX_ROWS, OneCError, session, status

router = APIRouter(prefix="/platform/onec")

METADATA_LIMIT = 300


class QueryRequest(BaseModel):
    query: str
    params: dict[str, Any] = Field(default_factory=dict)
    max_rows: int = Field(default=100, ge=1, le=MAX_ROWS)


def _fail(exc: OneCError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/status")
def get_status() -> dict[str, object]:
    return status()


@router.post("/query")
def post_query(body: QueryRequest) -> dict[str, object]:
    try:
        return session.query(body.query, body.params, body.max_rows)
    except OneCError as exc:
        raise _fail(exc) from exc


@router.get("/metadata")
def get_metadata(kind: str = "", search: str = "", limit: int = 50) -> dict[str, object]:
    """Объекты базы: kind — вид («Документ», «РегистрНакопления»…), search — подстрока имени или синонима."""
    try:
        items = session.metadata()
    except OneCError as exc:
        raise _fail(exc) from exc
    kinds = sorted({item["kind"] for item in items})
    wanted = kind.strip().casefold()
    words = search.casefold().split()
    found = [
        item
        for item in items
        if (not wanted or item["kind"].casefold() == wanted)
        and all(word in f"{item['name']} {item['synonym']}".casefold() for word in words)
    ]
    limit = max(1, min(limit, METADATA_LIMIT))
    return {
        "total": len(found),
        "items": [
            {"name": f"{item['kind']}.{item['name']}", "synonym": item["synonym"]} for item in found[:limit]
        ],
        "kinds": kinds,
    }


@router.get("/describe")
def get_describe(name: str) -> dict[str, object]:
    try:
        return session.describe(name)
    except OneCError as exc:
        raise _fail(exc) from exc


class ODataQueryRequest(BaseModel):
    resource: str
    filter: str = ""
    select: str = ""
    expand: str = ""
    orderby: str = ""
    skip: int = Field(default=0, ge=0)
    max_rows: int = Field(default=100, ge=1, le=onec_odata.MAX_ROWS)


def _odata_fail(exc: onec_odata.OneCODataError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/odata/status")
def get_odata_status() -> dict[str, object]:
    return onec_odata.status()


@router.get("/odata/entities")
def get_odata_entities(search: str = "", kind: str = "", limit: int = 50) -> dict[str, object]:
    try:
        return onec_odata.entities(search, kind, limit)
    except onec_odata.OneCODataError as exc:
        raise _odata_fail(exc) from exc


@router.get("/odata/describe")
def get_odata_describe(name: str) -> dict[str, object]:
    try:
        return onec_odata.describe(name)
    except onec_odata.OneCODataError as exc:
        raise _odata_fail(exc) from exc


class AccessCheckRequest(BaseModel):
    object: str = ""
    query: str = ""
    action: str = "read"
    ref: str = ""


@router.post("/access")
def post_access(body: AccessCheckRequest) -> dict[str, object]:
    """Можно ли текущему пользователю сделать это в 1С. Данные не читает."""
    from app.platform.onec_rights import check_access

    return check_access(object_name=body.object, query_text=body.query, action=body.action, ref=body.ref)


class DokHttpRequest(BaseModel):
    object: str = ""
    ref: str = ""
    file_id: str = ""
    tool: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)


def _dok_fail(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.post("/dok/http")
def post_dok_http(body: DokHttpRequest) -> dict[str, object]:
    """Любое чтение документооборота по HTTP: права проверяются для переданного объекта."""
    from app.platform.onec_dok import DokError, http_read

    try:
        return http_read(
            object_name=body.object,
            ref=body.ref,
            file_id=body.file_id,
            tool=body.tool,
            arguments=body.arguments,
        )
    except DokError as exc:
        raise _dok_fail(exc) from exc


@router.post("/odata/query")
def post_odata_query(body: ODataQueryRequest) -> dict[str, object]:
    try:
        return onec_odata.query(
            body.resource,
            filter=body.filter,
            select=body.select,
            expand=body.expand,
            orderby=body.orderby,
            skip=body.skip,
            max_rows=body.max_rows,
        )
    except onec_odata.OneCODataError as exc:
        raise _odata_fail(exc) from exc
