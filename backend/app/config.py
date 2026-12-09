from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.net_env import install_direct_http

install_direct_http()

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = BACKEND_ROOT.parent.parent


class Settings(BaseSettings):
    # Только backend/.env для ERP/JWT/ODATA — не смешиваем с корневым .env репозитория (MY_*).
    # Переменные процесса (run_dev.bat) по-прежнему имеют приоритет.
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    erp_sql_server: str = "ii1"
    erp_sql_database: str = "erp_pm"
    erp_sql_driver: str = "ODBC Driver 18 for SQL Server"
    erp_sql_encrypt: str = "no"
    erp_sql_trusted_connection: bool = True
    erp_sql_user: str = ""
    erp_sql_password: str = ""
    erp_sql_timeout: int = 45

    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    # Temporary employee compensation PIN. Override in backend/.env for non-demo use.
    salary_pin: str = "1111"

    api_host: str = "0.0.0.0"
    api_port: int = 7812

    llm_provider: str = "stub"
    lm_studio_base_url: str = "http://192.168.1.157:1239"
    lm_studio_model: str = "ministral-3-14b-instruct-2512"
    lm_studio_ocr_model: str = "ministral-3-14b-instruct-2512"
    ocr_pages_per_batch: int = 3
    # cursor_sdk — страницы уходят в зрение локального Cursor SDK; lm_studio — старый VLM.
    ocr_provider: str = "cursor_sdk"
    # Пусто — берётся cursor_workflow_model.
    cursor_ocr_model: str = ""
    cursor_ocr_pages_per_batch: int = 2
    cursor_ocr_parallel: int = 3
    claude_api_key: str = ""
    claudehub_base_url: str = "https://api.claudehub.fun"
    claudehub_model: str = "claude-sonnet-4.6"
    claudehub_fallback_model: str = "claude-haiku-4-5-20251001"
    claudehub_external_fallback_model: str = "gpt-5.6-sol"
    claudehub_max_blocks_per_chunk: int = 120
    chad_api_key: str = Field(default="", validation_alias="CHAD_AI")
    chad_base_url: str = "https://ask.chadgpt.ru/api"
    chad_model: str = "grok-4.1-fast-with-web-search"
    cursor_api_key: str = Field(default="", validation_alias="CURSOR_API_KEY")
    cursor_api_base_url: str = "https://api.cursor.com"
    cursor_regulation_model: str = "composer-2.5"
    cursor_workflow_model: str = "grok-4.6"
    # Вариант модели: у grok-4.6 это Effort (low/medium/high/xhigh).
    cursor_workflow_model_effort: str = "high"
    cursor_regulation_creation_model: str = "grok-4.6"
    cursor_regulation_creation_effort: str = "xhigh"
    cursor_regulation_creation_question_effort: str = "low"

    # Анализ бизнес-процессов пользователя (страница «Создать»).
    bp_storage_dir: Path = BACKEND_ROOT / "storage" / "bp"
    bp_analyze_model: str = "grok-4.7"
    # Типы документов, процессы, пробелы, модель процесса, инструкция.
    bp_analyze_params: str = "reasoning_effort=medium, fast=true"
    # У grok-4.7 нет варианта без рассуждений: low — самый короткий.
    bp_passport_params: str = "reasoning_effort=low, fast=true"
    bp_parallel: int = 3
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    bp_gemini_live_model: str = "gemini-3.8-live"
    bp_gemini_reasoning_model: str = "gemini-3.8-flash"

    # «Видео экрана»: фрагменты записи по 30 секунд, их расшифровка Gemini и разбор на процессы.
    screen_watch_storage_dir: Path = BACKEND_ROOT / "storage" / "screen_watch"
    # Пусто — модель bp_gemini_reasoning_model.
    screen_watch_gemini_model: str = ""

    # App Postgres (users, avatars, future agent data). Not ERP.
    database_url: str = (
        "postgresql+psycopg://constructor:constructor@192.168.1.157:5435/constructor"
    )
    # Dev only: start without app Postgres (1C/erp_pm tools work, DB-backed routes fail).
    app_db_optional: bool = False
    redis_url: str = "redis://192.168.1.157:6382/0"
    rabbitmq_url: str = "amqp://constructor:constructor@127.0.0.1:5672/"
    chat_support_user_ids: str = ""
    chat_encryption_key: str = ""
    chat_storage_dir: Path = BACKEND_ROOT / "storage" / "chat"
    avatar_storage_dir: Path = BACKEND_ROOT / "storage" / "avatars"
    regulation_storage_dir: Path = BACKEND_ROOT / "storage" / "regulations"
    workflow_storage_dir: Path = BACKEND_ROOT / "storage" / "workflows"
    platform_task_storage_dir: Path = BACKEND_ROOT / "storage" / "platform_tasks"
    finance_storage_dir: Path = BACKEND_ROOT / "storage" / "finance"
    # Общая папка проводника «База знаний»: файлы лежат зашифрованными, ключи — в Postgres.
    explorer_root: Path = Path(r"\\192.168.1.198\Files\Электронный АРХИВ\Orchestrator")
    explorer_max_upload_mb: int = 200
    # Ознакомительные серии АВЦБ / ИЦЦБ / ГКЦБ во вкладке «Реестр поручений».
    psd_assignments_workbook: Path = Path(
        r"\\192.168.1.198\Files\24.Ревизионная комиссия\Отдел\10. Секретарь РК"
        r"\РЕЕСТР ПОРУЧЕНИЙ\ПОРУЧЕНИЯ и РЕШЕНИЯ от ПСД 2026.xlsx"
    )

    # IMAP (server-side tools only; desktop never executes imap.*)
    imap_host: str = ""
    imap_port: int = 993
    imap_username: str = ""
    imap_password: str = ""
    imap_mailbox: str = "INBOX"

    # Exchange (EWS): служебный ящик, от имени которого агенты создают совещания.
    outlook_email: str = ""
    outlook_password: str = ""
    outlook_server: str = ""
    outlook_mailbox: str = ""
    outlook_company_calendar: str = ""
    outlook_timezone: str = "Europe/Moscow"
    outlook_timeout_sec: float = 60.0
    outlook_smtp_host: str = ""
    outlook_smtp_port: int = 587
    outlook_smtp_tls: bool = True

    # TurboProject API (server-side tool turboproject; desktop only proxies)
    turboproject_api_base: str = ""
    turboproject_email: str = ""
    turboproject_password: str = ""
    turboproject_timeout_sec: float = 60.0
    my_name: str = Field(default="", validation_alias="MY_NAME")
    my_name_mail: str = Field(default="", validation_alias="MY_NAME_MAIL")
    my_password: str = Field(default="", validation_alias="MY_PASSWORD")

    # 1C OData (server-side tools onec.odata_*; desktop never executes onec.*)
    odata_base_url: str = ""
    odata_username: str = ""
    odata_password: str = ""
    odata_timeout_sec: float = 60.0
    odata_incoming_doc_entity: str = "Document_ТД_ВходящаяКорреспонденция"
    docflow_odata_base_url: str = ""
    docflow_odata_username: str = ""
    docflow_odata_password: str = ""
    # Отдельная 1С ИТЦ (сеть Radmin): из неё агенты вкладки «Зарплата» берут план, факт и кадры.
    itc_onec_odata_url: str = ""
    itc_onec_odata_user: str = ""
    itc_onec_odata_password: str = ""
    itc_onec_odata_timeout: float = 15.0
    dok_http_server: str = "192.168.2.229"
    dok_http_port: int = 81
    dok_http_user: str = ""
    dok_http_password: str = ""
    dok_http_timeout: float = 45.0
    dok_http_cache_ttl_sec: float = 1800.0
    dok_inbox_cache_dir: Path = BACKEND_ROOT / "storage" / "docflow_inbox"
    dok_http_base_path: str = "/doc"
    # Временная запись тел HTTP 5xx от публикации 1С и TurboProject.
    # Выключить: UPSTREAM_ERROR_LOG=0
    upstream_error_log: bool = True
    erp_login: str = ""
    erp_password: str = ""
    # When local ODBC to erp_pm fails (dev PC without VPN), delegate login to LAN gateway.
    auth_erp_gateway_url: str = ""
    # Temporary: issue JWT as ERP_LOGIN without querying erp_pm SQL.
    auth_skip_erp_sql: bool = False
    # Dev: do not compare JWT sid to Redis (LAN vs localhost BACKEND_URL mismatch).
    auth_skip_session_lock: bool = False
    auth_bypass_user_id: str = ""
    # Extra local logins while erp_pm is skipped: «ФИО|пароль|id;;ФИО2|пароль2|id2».
    auth_bypass_accounts: str = ""
    # TurboProject / Outlook slug when bypass skips erp_pm SQL (MY_NAME_MAIL in .env).
    my_name_mail: str = ""
    onec_sql_allowlist: str = ""
    onec_odata_entity_allowlist: str = ""
    # Before privileged OData, check the signed-in employee's BSP rights in erp_pm.
    onec_enforce_user_access: bool = True
    odata_local_catalog_path: Path = BACKEND_ROOT / "app" / "data" / "odata_document_structures.json"
    onec_artifact_storage_dir: Path = BACKEND_ROOT / "storage" / "onec_artifacts"
    # GPU speech-to-text on this server (asr-server). Empty keeps the in-process CPU path.
    # The model and CUDA stack stay in asr-server and are not packaged into desktop installers.
    asr_gpu_url: str = ""
    asr_gpu_model: str = "openai/whisper-large-v3"
    asr_gpu_timeout_sec: float = 3600.0

    # СЭД. Пустые адреса — вкладка Оркестратора отвечает «не настроена».
    https_edo: str = ""
    sed_base_url: str = ""
    sed_web_url: str = ""
    sed_forward_token: str = ""
    sed_timeout_sec: float = 20.0
    sed_organization_code: str = "ORG-01"
    # Локальный HTTP интерфейса СЭД. В проде выключено: остаётся только HTTPS_EDO.
    sed_allow_local_http: bool = False
    # Локальный сотрудник без 1С. Выключено по умолчанию, в прод-сборку не включается.
    orch_dev_auth: bool = False


def _dotenv_value(path: Path, name: str) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    prefix = f"{name}="
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or not line.startswith(prefix):
            continue
        value = line[len(prefix) :].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        return value.strip()
    return ""


def effective_cursor_api_key() -> str:
    """Ключ Cursor из desktop/.env. Ключ в backend/.env этот API уже отклоняет."""
    desktop = _dotenv_value(BACKEND_ROOT.parent / "desktop" / ".env", "CURSOR_API_KEY")
    return desktop or (settings.cursor_api_key or "").strip()


settings = Settings()
settings.chat_storage_dir.mkdir(parents=True, exist_ok=True)
settings.avatar_storage_dir.mkdir(parents=True, exist_ok=True)
settings.regulation_storage_dir.mkdir(parents=True, exist_ok=True)
settings.workflow_storage_dir.mkdir(parents=True, exist_ok=True)
settings.platform_task_storage_dir.mkdir(parents=True, exist_ok=True)
settings.finance_storage_dir.mkdir(parents=True, exist_ok=True)
settings.onec_artifact_storage_dir.mkdir(parents=True, exist_ok=True)
settings.dok_inbox_cache_dir.mkdir(parents=True, exist_ok=True)
settings.screen_watch_storage_dir.mkdir(parents=True, exist_ok=True)
