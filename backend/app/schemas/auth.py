from datetime import datetime

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    fio: str = Field(..., min_length=1, description="ФИО пользователя из 1С")
    password: str = Field(..., min_length=1)
    client: str = Field(default="constructor", description="constructor или orchestrator")


class UserOut(BaseModel):
    id: str
    fio: str
    department: str = ""
    position: str = ""
    role: str = "user"
    is_admin: bool = False
    admin_panel: str | None = None
    admin_pages: list[str] = Field(default_factory=list)
    """Логин 1С (v8users.Name) для почты Outlook: {name_mail}@turbo-don.ru"""
    name_mail: str = ""
    avatar_url: str | None = None
    can_change_department: bool = True
    department_change_available_at: datetime | None = None
    activity_status: str = "online"
    is_support: bool = False
    # Поля, которые СЭД читает из /api/v1/auth/me. Заполняет apply_user.
    user_id: str = ""
    full_name: str = ""
    organization_code: str = ""
    department_code: str = ""
    department_name: str = ""
    department_parent_code: str = ""
    manager_id: str = ""
    top_manager_id: str = ""
    roles: list[str] = Field(default_factory=list)
    has_power_of_attorney: bool = False


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class DesktopHandoffResponse(BaseModel):
    code: str
    url: str


class DesktopHandoffRedeemRequest(BaseModel):
    code: str = Field(..., min_length=16, max_length=128)


class UserFioListResponse(BaseModel):
    items: list[str]


class UserDirectoryItem(BaseModel):
    id: str
    fio: str
    position: str = ""
    department: str = ""
    # Те же поля профиля, что СЭД ждёт в /api/v1/auth/directory. Заполняет apply_directory.
    user_id: str = ""
    full_name: str = ""
    organization_code: str = ""
    department_code: str = ""
    department_name: str = ""
    department_parent_code: str = ""
    manager_id: str = ""
    top_manager_id: str = ""
    roles: list[str] = Field(default_factory=list)
    has_power_of_attorney: bool = False


class UserDirectoryResponse(BaseModel):
    items: list[UserDirectoryItem] = Field(default_factory=list)


class DepartmentListResponse(BaseModel):
    items: list[str]


class OrgMapUnit(BaseModel):
    id: str
    name: str
    parent_id: str = ""
    head_fio: str = ""


class OrgMapMember(BaseModel):
    user_id: str = ""
    fio: str = ""
    position: str = ""
    unit_id: str = ""


class OrgMapResponse(BaseModel):
    units: list[OrgMapUnit] = Field(default_factory=list)
    members: list[OrgMapMember] = Field(default_factory=list)


class UpdateDepartmentRequest(BaseModel):
    department: str = Field(..., min_length=1, max_length=512)
