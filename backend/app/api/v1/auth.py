from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from app.api.deps import get_current_user
from app.core.jwt import AuthContext
from app.schemas.auth import (
    DepartmentListResponse,
    DesktopHandoffRedeemRequest,
    DesktopHandoffResponse,
    LoginRequest,
    LoginResponse,
    OrgMapResponse,
    UpdateDepartmentRequest,
    UserDirectoryResponse,
    UserFioListResponse,
    UserOut,
)
from app.services import app_users, auth_service
from app.services.sed_principal import apply_directory, apply_user

router = APIRouter(prefix="/auth", tags=["auth"])


def _trace(message: str) -> None:
    try:
        print(message, flush=True)
    except OSError:
        pass


@router.get("/users", response_model=UserFioListResponse)
async def list_users(
    search: str | None = None,
    limit: int = Query(default=200, ge=1, le=20000),
    only_shown: bool = Query(default=False),
) -> UserFioListResponse:
    try:
        items = await auth_service.list_user_fios(search, limit=limit, only_shown=only_shown)
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return UserFioListResponse(items=items)


@router.get("/directory", response_model=UserDirectoryResponse)
async def user_directory(
    search: str | None = None,
    _: AuthContext = Depends(get_current_user),
) -> UserDirectoryResponse:
    try:
        items = await auth_service.list_user_directory(search)
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return UserDirectoryResponse(items=[apply_directory(item) for item in items])


@router.get("/org-map", response_model=OrgMapResponse)
async def org_map(_: AuthContext = Depends(get_current_user)) -> OrgMapResponse:
    """Дерево подразделений для СЭД. Без базы 1С берётся справочник сотрудников."""
    return await auth_service.org_map_for_sed()


@router.get("/departments", response_model=DepartmentListResponse)
async def departments(_: AuthContext = Depends(get_current_user)) -> DepartmentListResponse:
    try:
        items = await auth_service.list_department_names()
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return DepartmentListResponse(items=items)


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest) -> LoginResponse:
    try:
        _trace(f"Auth API /login request fio={body.fio}")
        result = await auth_service.login(body.fio, body.password, client=body.client)
        from app.services.notifications.hub import hub
        from app.services.sessions import normalize_client

        await hub.kick_user(result.user.id, client=normalize_client(body.client))
        _trace(f"Auth API /login ok fio={body.fio} user_id={result.user.id} client={body.client}")
        return result
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.patch("/me/activity", response_model=dict)
async def update_my_activity(
    body: dict,
    auth: AuthContext = Depends(get_current_user),
) -> dict:
    from app.modules.chat.bus.producer import enqueue_command

    status = str((body or {}).get("status") or "")
    client_id = enqueue_command({"type": "set_activity", "user_id": auth.user_id, "status": status})
    return {"accepted": True, "client_id": client_id}


@router.post("/desktop-handoff", response_model=DesktopHandoffResponse)
async def create_desktop_handoff(auth: AuthContext = Depends(get_current_user)) -> DesktopHandoffResponse:
    from app.services.desktop_handoff import HandoffError, create_handoff, handoff_url

    try:
        code = create_handoff(auth)
    except HandoffError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return DesktopHandoffResponse(code=code, url=handoff_url(code))


@router.post("/desktop-handoff/redeem", response_model=LoginResponse)
async def redeem_desktop_handoff(body: DesktopHandoffRedeemRequest) -> LoginResponse:
    from app.services.desktop_handoff import HandoffError, redeem_handoff

    try:
        return await redeem_handoff(body.code)
    except HandoffError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get("/me", response_model=UserOut)
async def me(auth: AuthContext = Depends(get_current_user)) -> UserOut:
    try:
        return apply_user(await auth_service.get_current_user_profile(auth.user_id, auth.fio))
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.patch("/me/department", response_model=UserOut)
async def update_my_department(
    body: UpdateDepartmentRequest,
    auth: AuthContext = Depends(get_current_user),
) -> UserOut:
    try:
        app_user = app_users.update_user_department(
            user_id=auth.user_id,
            department=body.department,
        )
    except app_users.DepartmentError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return app_users.to_user_out(app_user)


@router.get("/users/{user_id}/avatar")
async def get_user_avatar(user_id: str) -> FileResponse:
    path = app_users.resolve_avatar_file(user_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Аватар не найден")
    return FileResponse(path)


@router.get("/onec-access")
def get_onec_access(auth: AuthContext = Depends(get_current_user)) -> dict[str, object]:
    """Роли и ограничения текущего пользователя. Читает только инструмент check_access чат-бота 1С."""
    from app.services.onec_access import OnecAccessDenied, load_access_profile, public_profile

    try:
        profile = load_access_profile(user_id=auth.user_id, fio=auth.fio or "")
    except OnecAccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return public_profile(profile)


@router.post("/me/avatar", response_model=UserOut)
async def upload_my_avatar(
    auth: AuthContext = Depends(get_current_user),
    file: UploadFile = File(...),
) -> UserOut:
    data = await file.read()
    try:
        app_user = app_users.save_user_avatar(
            user_id=auth.user_id,
            data=data,
            filename=file.filename or "avatar.png",
        )
    except app_users.AvatarError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc
    return app_users.to_user_out(app_user)
