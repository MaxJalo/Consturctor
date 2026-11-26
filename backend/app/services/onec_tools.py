"""Server-side 1C OData / SQL tools (ported from jalko platform-tool-onec).

Runs in-process inside the Constructor backend. Desktop must not execute onec.*.
When ODATA_BASE_URL + credentials are set → real OData; otherwise → stub.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote

import httpx

from app.config import settings
from app.services.docflow_tasks import (
    handle_docflow_tasks as _docflow_tasks,
    stub_docflow_tasks as _stub_docflow_tasks,
)
from app.services.docflow_task_action import (
    handle_docflow_rework as _docflow_rework,
    handle_docflow_task_action as _docflow_task_action,
    stub_docflow_rework as _stub_docflow_rework,
    stub_docflow_task_action as _stub_docflow_task_action,
)
from app.services.docflow_create import (
    handle_docflow_create as _docflow_create,
    stub_docflow_create as _stub_docflow_create,
)
from app.services.docflow_document_create import (
    DocumentCreateError,
    handle_docflow_document_create as _docflow_document_create,
    stub_docflow_document_create as _stub_docflow_document_create,
)
from app.services.docflow_assignments import (
    handle_docflow_assignment_card as _docflow_assignment_card,
    handle_docflow_assignments as _docflow_assignments,
)
from app.services.docflow_protocols import (
    handle_docflow_protocol_card as _docflow_protocol_card,
    handle_docflow_protocols as _docflow_protocols,
)
from app.services.docflow_memos import (
    handle_docflow_memo_card as _docflow_memo_card,
    handle_docflow_memos as _docflow_memos,
)
from app.services.docflow_payment_requests import (
    handle_docflow_payment_request_card as _docflow_payment_request_card,
    handle_docflow_payment_requests as _docflow_payment_requests,
)
from app.services.docflow_forwarding import (
    handle_docflow_forwarding as _docflow_forwarding,
    handle_docflow_forwarding_card as _docflow_forwarding_card,
)
from app.services.docflow_service_requests import (
    handle_docflow_service_requests as _docflow_service_requests,
)
from app.services.docflow_incentive_orders import (
    handle_docflow_incentive_order_card as _docflow_incentive_order_card,
    handle_docflow_incentive_orders as _docflow_incentive_orders,
)
from app.services.docflow_target_card import (
    handle_docflow_target_card as _docflow_target_card,
    stub_docflow_target_card as _stub_docflow_target_card,
)
from app.services.erp_assignments import (
    ASSIGNMENT_ENTITY,
    ASSIGNMENT_FILES_ENTITY,
    ASSIGNMENT_LINES_ENTITY,
    AssignmentError,
    handle_assignments as _erp_assignments,
    handle_assignments_write as _erp_assignments_write,
    stub_assignments as _stub_erp_assignments,
    stub_assignments_write as _stub_erp_assignments_write,
)
from app.services.erp_incoming import (
    IncomingCorrespondenceError,
    handle_incoming_correspondence as _erp_incoming_correspondence,
    handle_incoming_correspondence_write as _erp_incoming_correspondence_write,
    stub_incoming_correspondence as _stub_erp_incoming_correspondence,
    stub_incoming_correspondence_write as _stub_erp_incoming_correspondence_write,
)
from app.services.incoming_suggest import (
    handle_incoming_suggest as _erp_incoming_suggest,
)
from app.services.onec_artifacts import (
    ArtifactError,
    handle_download_artifact as _download_artifact,
    stub_download_artifact as _stub_download_artifact,
)
from app.services.onec_write_probe import (
    probe_onec_writes as _erp_write_probe,
    stub_write_probe as _stub_erp_write_probe,
)
from app.services.erp_tasks import (
    ErpTaskError,
    handle_current as _erp_tasks_current,
    handle_period as _erp_tasks_period,
    handle_subordinate_tasks as _erp_subordinate_tasks,
    stub_current as _stub_erp_tasks_current,
    stub_period as _stub_erp_tasks_period,
    stub_subordinate_tasks as _stub_erp_subordinate_tasks,
)
from app.services.erp_tasks_odata import (
    handle_odata_current as _erp_tasks_odata,
    stub_odata_current as _stub_erp_tasks_odata,
)
from app.services.odata_local_catalog import (
    compact_structure,
    entity_search_score,
    extra_entity_names,
    get_structure,
    load_snapshot,
    snapshot_available,
    snapshot_meta,
)
from app.services.meeting_protocol_write import (
    ProtocolWriteError,
    handle_protocol_write as _meeting_protocol_write,
    stub_protocol_write as _stub_meeting_protocol_write,
)
from app.services.meeting_protocols import (
    PROTOCOL_ENTITY,
    list_meeting_protocols as _list_meeting_protocols,
    stub_meeting_protocols as _stub_meeting_protocols,
)
from app.services.onec_security import (
    default_odata_entities,
    looks_like_odata_entity,
    odata_entity_allowlist,
    sql_table_allowlist,
    stub_odata_rows,
    validate_odata_entity,
    validate_odata_path,
    validate_sql_query,
)

_INCOMING_DOC_MARKERS = (
    "Document_ТД_ВходящаяКорреспонденция",
    "Document_ВходящаяКорреспонденция",
)
_TOP_RE = re.compile(r"\$top=(\d+)", re.IGNORECASE)
_SKIP_RE = re.compile(r"\$skip=(\d+)", re.IGNORECASE)
_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_ENTITYSET_NAME_RE = re.compile(r"<EntitySet\b[^>]*\bName=\"([^\"]+)\"", re.IGNORECASE)
_SUBJECT_KEYS = (
    "ТемаСлужебнойЗаписки",
    "Тема",
    "Subject",
    "Наименование",
    "Description",
    "ТемаСовещания",
    "Содержание",
    "Комментарий",
)
_ODATA_TYPE_PREFIX = "StandardODATA."
# Журнал приказов читает эти документы списком. Догрузка связей здесь не нужна.
_ORDER_LIST_ENTITIES = frozenset({"Document_ТД_Приказ", "Document_ТД_Распоряжение"})
_KIND_RANK = {"document": 0, "other": 1, "register": 2, "catalog": 3}
_PRIORITY_NAV_FIELDS = (
    "Руководитель",
    "Заказчик",
    "ОтветственноеЛицо",
    "Исполнитель",
    "Автор",
    "СекретарьРК",
    "КтоДоложитОЗавершенииМероприятий",
    "Организация",
    "ВладелецФайла",
)
_COLLECTION_HREF_RE = re.compile(r"<collection\b[^>]*\bhref=\"([^\"]+)\"", re.IGNORECASE)
_KIND_ALIASES = {
    "document": "document",
    "documents": "document",
    "документ": "document",
    "документы": "document",
    "catalog": "catalog",
    "catalogs": "catalog",
    "table": "catalog",
    "tables": "catalog",
    "таблица": "catalog",
    "таблицы": "catalog",
    "справочник": "catalog",
    "справочники": "catalog",
    "register": "register",
    "registers": "register",
    "регистр": "register",
    "регистры": "register",
    "other": "other",
    "прочее": "other",
}
_REGISTER_PREFIXES = (
    "InformationRegister_",
    "AccumulationRegister_",
    "AccountingRegister_",
    "CalculationRegister_",
)
_stub_counter = 0
_catalog_cache: list[dict[str, str]] | None = None
_STRUCTURE_MATCH_LIMIT = 12

ONEC_TOOLS = frozenset(
    {
        "onec.odata_catalog",
        "onec.odata_get",
        "onec.sql_query",
        "onec.erp_tasks_current",
        "onec.erp_tasks_odata",
        "onec.erp_tasks_period",
        "onec.erp_subordinate_tasks",
        "onec.erp_assignments",
        "onec.erp_assignments_write",
        "onec.incoming_correspondence",
        "onec.incoming_correspondence_write",
        "onec.incoming_suggest",
        "onec.download_artifact",
        "onec.erp_write_probe",
        "onec.docflow_tasks",
        "onec.docflow_task_action",
        "onec.docflow_rework",
        "onec.docflow_create",
        "onec.docflow_memos",
        "onec.docflow_memo_card",
        "onec.docflow_assignments",
        "onec.docflow_assignment_card",
        "onec.docflow_protocols",
        "onec.docflow_protocol_card",
        "onec.docflow_payment_requests",
        "onec.docflow_payment_request_card",
        "onec.docflow_forwarding",
        "onec.docflow_forwarding_card",
        "onec.docflow_service_requests",
        "onec.docflow_incentive_orders",
        "onec.docflow_incentive_order_card",
        "onec.docflow_target_card",
        "onec.meeting_protocols",
        "onec.meeting_protocol_write",
        "onec.position_holders",
        "onec.docflow_document_create",
    }
)
ONEC_ODATA_WRITE_TOOLS = frozenset(
    {
        "onec.odata_post",
        "onec.odata_patch",
        "onec.attach_file",
    }
)
ONEC_WRITE_TOOLS = ONEC_ODATA_WRITE_TOOLS | frozenset(
    {
        "onec.erp_assignments_write",
        "onec.incoming_correspondence_write",
        "onec.docflow_task_action",
        "onec.docflow_rework",
        "onec.docflow_create",
        "onec.meeting_protocol_write",
        "onec.docflow_document_create",
    }
)
_ERP_TASK_TOOLS = frozenset(
    {
        "onec.erp_tasks_current",
        "onec.erp_tasks_period",
        "onec.erp_subordinate_tasks",
    }
)
_JWT_ONEC_TOOLS = _ERP_TASK_TOOLS | {
    "onec.erp_tasks_odata",
    "onec.docflow_tasks",
    "onec.docflow_task_action",
    "onec.docflow_rework",
    "onec.docflow_create",
    "onec.erp_write_probe",
    "onec.erp_assignments_write",
    "onec.meeting_protocol_write",
    "onec.docflow_document_create",
}
_ACCESS_TOOLS = frozenset(
    {
        "onec.odata_get",
        "onec.odata_post",
        "onec.odata_patch",
        "onec.attach_file",
        "onec.sql_query",
        "onec.meeting_protocols",
    }
)


class OnecToolError(RuntimeError):
    pass


def _access_action(tool: str) -> str:
    if tool == "onec.sql_query":
        return "sql"
    if tool in ONEC_WRITE_TOOLS:
        return "write"
    return "read"


def _enforce_actor_access(
    tool: str,
    args: dict[str, Any],
    *,
    actor_user_id: str,
    actor_fio: str,
):
    from app.services.onec_access import (
        OnecAccessDenied,
        access_check_enabled,
        enforce_actor_access,
    )

    if not access_check_enabled():
        return None
    # Stub answers are not privileged OData; live SQL still needs a rights check.
    if tool != "onec.sql_query" and not odata_configured():
        return None
    if tool == "onec.sql_query" and not _erp_sql_ready() and not odata_configured():
        return None
    try:
        return enforce_actor_access(
            action=_access_action(tool),
            entity=_entity_from_args(args) if tool != "onec.sql_query" else "",
            user_id=actor_user_id,
            fio=actor_fio,
        )
    except OnecAccessDenied as exc:
        raise OnecToolError(str(exc)) from exc


def _odata_base_url(args: dict[str, Any] | None = None) -> str:
    payload = args or {}
    for key in ("odata_base_url", "ODATA_BASE_URL"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value.rstrip("/")
    return settings.odata_base_url.strip().rstrip("/")


def odata_configured(args: dict[str, Any] | None = None) -> bool:
    """True when OData URL + credentials exist in settings or invoke args."""
    payload = args or {}
    has_url = bool(_odata_base_url(payload))
    has_creds = _odata_auth(payload) is not None
    return has_url and has_creds


def _erp_sql_ready() -> bool:
    return bool(
        settings.erp_sql_server
        and (
            settings.erp_sql_trusted_connection
            or (settings.erp_sql_user and settings.erp_sql_password)
        )
    )


_ONEC_WRITE_DISABLED_MSG = (
    "Запись в 1С отключена для агентов Constructor. "
    "Используйте только read-only инструменты (onec.odata_get, onec.meeting_* и т.д.)."
)


def invoke_onec(
    tool: str,
    arguments: dict[str, Any] | None = None,
    *,
    actor_user_id: str = "",
    actor_fio: str = "",
) -> dict[str, Any]:
    from app.services.tool_names import resolve_tool_name

    args = arguments if isinstance(arguments, dict) else {}
    tool = resolve_tool_name(tool, ONEC_TOOLS | ONEC_WRITE_TOOLS) or (tool or "").strip()
    if tool in ONEC_ODATA_WRITE_TOOLS:
        raise OnecToolError(_ONEC_WRITE_DISABLED_MSG)
    handlers = REAL_HANDLERS if odata_configured() else STUB_HANDLERS
    # sql_query / задачи работают от ERP SQL даже без OData URL
    if _erp_sql_ready() and not odata_configured():
        extra = {"onec.sql_query": _sql_query}
        extra.update({name: REAL_HANDLERS[name] for name in _ERP_TASK_TOOLS})
        handlers = {**STUB_HANDLERS, **extra}
    elif _erp_sql_ready():
        handlers = {**handlers, **{name: REAL_HANDLERS[name] for name in _ERP_TASK_TOOLS}}
    from app.services.docflow_tasks import docflow_url_ready

    if docflow_url_ready():
        handlers = {
            **handlers,
            "onec.docflow_tasks": REAL_HANDLERS["onec.docflow_tasks"],
            "onec.docflow_task_action": REAL_HANDLERS["onec.docflow_task_action"],
            "onec.docflow_rework": REAL_HANDLERS["onec.docflow_rework"],
            "onec.docflow_create": REAL_HANDLERS["onec.docflow_create"],
            "onec.docflow_target_card": REAL_HANDLERS["onec.docflow_target_card"],
        }
    handler = handlers.get(tool)
    if handler is None:
        raise OnecToolError(f"Неизвестный 1С-инструмент: {tool}")
    try:
        access = None
        if tool in _ACCESS_TOOLS and handler is REAL_HANDLERS.get(tool):
            access_args = args
            if tool == "onec.meeting_protocols":
                access_args = {**args, "entity": PROTOCOL_ENTITY}
            access = _enforce_actor_access(
                tool,
                access_args,
                actor_user_id=actor_user_id,
                actor_fio=actor_fio,
            )
        if tool == "onec.meeting_protocols":
            result = handler(args, access=access)
        elif tool in _JWT_ONEC_TOOLS:
            result = handler(args, actor_fio=actor_fio, actor_user_id=actor_user_id)
        else:
            result = handler(args)
        if access is not None and tool == "onec.odata_get" and isinstance(result, dict):
            from app.services.onec_access import OnecAccessDenied, filter_odata_result

            # The PSD series is the board journal. Row confidentiality keeps only
            # cards where the operator is named (2 of 100) and drops the rest.
            if _is_psd_series_list(args):
                return result
            try:
                return filter_odata_result(result, access, _entity_from_args(args))
            except OnecAccessDenied as exc:
                raise OnecToolError(str(exc)) from exc
        return result
    except OnecToolError:
        raise
    except (
        ErpTaskError,
        AssignmentError,
        IncomingCorrespondenceError,
        ArtifactError,
        ProtocolWriteError,
        DocumentCreateError,
    ) as exc:
        raise OnecToolError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise OnecToolError(str(exc)) from exc


def _is_psd_series_list(args: dict[str, Any]) -> bool:
    """Full PSD protocol list, not one card. Those rows are the Action Tracker source."""
    from urllib.parse import unquote

    path = unquote(str(args.get("path") or ""))
    entity = _entity_from_args(args)
    head = path.split("?", 1)[0]
    if "Document_ТД_Протокол" not in head and entity != "Document_ТД_Протокол":
        return False
    if "(guid'" in head.casefold():
        return False
    folded = path.casefold()
    return "startswith(number,'псд')" in folded or 'startswith(number,"псд")' in folded


def _next_stub_id() -> int:
    global _stub_counter
    _stub_counter += 1
    return _stub_counter


def _is_incoming_correspondence_path(path: str) -> bool:
    return any(marker in path for marker in _INCOMING_DOC_MARKERS)


def _parse_top_limit(path: str, payload: dict[str, Any]) -> int:
    match = _TOP_RE.search(path)
    if match:
        return max(1, min(200, int(match.group(1))))
    raw_top = payload.get("top")
    if raw_top is not None:
        return max(1, min(200, int(raw_top)))
    entity = _entity_from_args(payload)
    if entity in {
        ASSIGNMENT_ENTITY,
        ASSIGNMENT_LINES_ENTITY,
        ASSIGNMENT_FILES_ENTITY,
        "Document_ТД_Протокол",
    }:
        return 40
    return 3


def _parse_skip(path: str, payload: dict[str, Any]) -> int:
    """OData $skip — смещение (сколько записей пропустить)."""
    match = _SKIP_RE.search(path or "")
    if match:
        return max(0, min(100_000, int(match.group(1))))
    raw_skip = payload.get("skip")
    if raw_skip is not None:
        return max(0, min(100_000, int(raw_skip)))
    return 0


def _entity_set_name(raw: str) -> str:
    head = str(raw or "").strip().lstrip("/").split("?", 1)[0]
    if "(" in head:
        head = head.split("(", 1)[0]
    return head.strip()


def _is_keyed_odata_path(path: str) -> bool:
    head = str(path or "").strip().lstrip("/").split("?", 1)[0]
    lowered = head.casefold()
    if "(guid'" in lowered:
        return True
    return "(" in head and ")" in head


def _entity_from_args(args: dict[str, Any]) -> str:
    entity = _entity_set_name(str(args.get("entity", "")).strip())
    if entity:
        return entity
    path = str(args.get("path", "")).strip().lstrip("/")
    if not path:
        return ""
    head = path.split("?", 1)[0]
    if _is_incoming_correspondence_path(head):
        return (
            settings.odata_incoming_doc_entity
            or "Document_ТД_ВходящаяКорреспонденция"
        ).strip()
    return _entity_set_name(head)


def _looks_like_odata_entity(entity: str) -> bool:
    return looks_like_odata_entity(entity)


def _odata_allowlist() -> set[str] | None:
    return odata_entity_allowlist(settings.onec_odata_entity_allowlist)


def _odata_extra_entities(*, autoload: bool = True) -> set[str]:
    return set(_cached_catalog_names(autoload=autoload))


def _sql_allowlist() -> set[str]:
    return sql_table_allowlist(settings.onec_sql_allowlist)


def _build_list_path(entity: str, top: int, *, skip: int = 0) -> str:
    entity = entity.strip().lstrip("/")
    path = f"{entity}?$format=json&$top={top}"
    if skip > 0:
        path = f"{path}&$skip={skip}"
    return path


def _is_tabular_document_entity(entity: str) -> bool:
    """True for OData tabular rows like Document_ТД_Протокол_Решения (no Date field)."""
    cleaned = str(entity or "").strip().lstrip("/").split("?", 1)[0].split("(", 1)[0]
    if not cleaned.startswith("Document_"):
        return False
    try:
        from app.services.odata_local_catalog import load_snapshot

        index = load_snapshot()
        if cleaned in index.get("tabular_names", set()):
            return True
        if cleaned in index.get("documents", {}):
            return False
    except Exception:  # noqa: BLE001
        pass
    # Document_<Main>_<TabularSection>. Приставка подсистемы (ТД_, РН_) частью имени
    # документа не считается: иначе Document_ТД_Приказ выглядел бы как табличная часть.
    tail = cleaned[len("Document_") :]
    head, _, rest = tail.partition("_")
    if rest and len(head) <= 4 and head.isupper():
        tail = rest
    return "_" in tail


def _ensure_odata_query(
    path: str,
    *,
    top: int | None = None,
    skip: int | None = None,
) -> str:
    """1C OData: $format=json; пагинация через $top (лимит) и $skip (смещение)."""
    normalized = path.strip().lstrip("/")
    if "$format" not in normalized.lower():
        normalized = f"{normalized}{'&' if '?' in normalized else '?'}$format=json"
    if top is not None and "$top" not in normalized.lower():
        normalized = f"{normalized}&$top={top}"
    if skip is not None and skip > 0 and "$skip" not in normalized.lower():
        normalized = f"{normalized}&$skip={skip}"
    return normalized


def _payload_credentials(payload: dict[str, Any]) -> tuple[str, str] | None:
    username = str(
        payload.get("odata_username")
        or payload.get("ODATA_USERNAME")
        or payload.get("username")
        or payload.get("erp_login")
        or payload.get("ERP_LOGIN")
        or payload.get("user")
        or payload.get("fio")
        or ""
    ).strip()
    password = str(
        payload.get("odata_password")
        or payload.get("ODATA_PASSWORD")
        or payload.get("password")
        or payload.get("erp_password")
        or payload.get("ERP_PASSWORD")
        or ""
    ).strip()
    if username and password:
        return username, password
    return None


def _odata_auth(args: dict[str, Any] | None = None) -> tuple[str, str] | None:
    payload = args or {}
    odata_user = str(
        payload.get("odata_username") or payload.get("ODATA_USERNAME") or ""
    ).strip()
    odata_password = str(
        payload.get("odata_password") or payload.get("ODATA_PASSWORD") or ""
    ).strip()
    if odata_user and odata_password:
        return odata_user, odata_password
    if settings.odata_username and settings.odata_password:
        return settings.odata_username, settings.odata_password
    explicit = _payload_credentials(payload)
    if explicit:
        return explicit
    if settings.erp_login and settings.erp_password:
        return settings.erp_login, settings.erp_password
    return None


def _parse_onec_http_error(response: httpx.Response) -> str:
    text = response.text.lstrip("\ufeff")
    try:
        data = json.loads(text)
        exc = data.get("exception")
        if isinstance(exc, dict):
            desc = str(exc.get("descr") or exc.get("desc") or "").strip()
            if desc:
                if response.status_code == 402:
                    return f"1C OData: неверный пользователь или пароль (HTTP 402). {desc}"
                return f"1C OData HTTP {response.status_code}: {desc}"
    except json.JSONDecodeError:
        pass
    if response.status_code == 402:
        return (
            "1C OData: неверный пользователь или пароль (HTTP 402). "
            "Укажите ERP_LOGIN/ERP_PASSWORD или ODATA_USERNAME/ODATA_PASSWORD в backend/.env."
        )
    return f"1C OData HTTP {response.status_code}: {text[:300]}"


def _nonempty_odata_value(value: Any) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    if text.startswith("00000000-0000-0000-0000-000000000000"):
        return False
    if text.startswith("0001-01-01"):
        return False
    return True


def _refresh_subject(row: dict[str, Any]) -> None:
    subject = _subject_from_row(row)
    if subject is not None:
        row["Subject"] = subject


def _catalog_entity_from_type(type_name: str) -> str:
    text = str(type_name or "").strip()
    if text.startswith(_ODATA_TYPE_PREFIX):
        text = text[len(_ODATA_TYPE_PREFIX) :]
    if looks_like_odata_entity(text):
        return text
    return ""


def _subject_from_row(row: dict[str, Any]) -> Any:
    fallback = None
    for key in _SUBJECT_KEYS:
        value = row.get(key)
        if not _nonempty_odata_value(value):
            continue
        if _GUID_RE.match(str(value).strip()):
            if fallback is None:
                fallback = value
            continue
        return value
    return fallback


def _odata_payload_rows(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    rows = data.get("value")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    if any(key in data for key in ("Ref_Key", "Number", "Date", "Posted", "Description")):
        return [data]
    return []


def _normalize_odata_row(row: dict[str, Any]) -> dict[str, Any]:
    extra = {
        key: value
        for key, value in row.items()
        if not str(key).startswith("odata.") and key not in {"odata.metadata"}
    }
    normalized = dict(extra)
    normalized["Ref_Key"] = row.get("Ref_Key")
    normalized["Number"] = row.get("Number") or row.get("Code")
    normalized["Date"] = row.get("Date") or row.get("Дата")
    normalized["Description"] = (
        row.get("Description")
        or row.get("Комментарий")
        or row.get("Наименование")
        or row.get("Содержание")
    )
    normalized["Posted"] = row.get("Posted")
    subject = _subject_from_row(row)
    if subject is not None:
        normalized["Subject"] = subject
    elif "Subject" not in normalized:
        normalized["Subject"] = None
    return normalized


def _normalize_odata_rows(data: Any) -> list[dict[str, Any]]:
    return [_normalize_odata_row(row) for row in _odata_payload_rows(data)]


def _append_odata_query(path: str, **params: str) -> str:
    cleaned = path.strip().lstrip("/")
    parts: list[str] = []
    for key, value in params.items():
        if not value:
            continue
        parts.append(f"{key}={value}")
    if not parts:
        return cleaned
    sep = "&" if "?" in cleaned else "?"
    return f"{cleaned}{sep}{'&'.join(parts)}"


def _fetch_related_tabular_parts(
    entity: str,
    ref_key: str,
    args: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    if not entity or not _GUID_RE.match(ref_key):
        return {}
    creds = {
        key: value
        for key, value in args.items()
        if key not in {"path", "entity", "top", "skip", "filter"}
    }
    parts: dict[str, list[dict[str, Any]]] = {}

    def _store_rows(label: str, payload: Any) -> None:
        rows = _normalize_odata_rows(payload)
        if rows and label not in parts:
            parts[label] = rows

    try:
        from app.services.odata_local_catalog import get_structure

        structure = get_structure(entity) or {}
        tabular = structure.get("tabular")
        if isinstance(tabular, dict):
            for section_name, section in tabular.items():
                if not isinstance(section, dict):
                    continue
                label = str(section.get("entity") or section_name).strip()
                nav_path = (
                    f"{entity}(guid'{ref_key}')/{section_name}?$format=json&$top=50"
                )
                try:
                    raw = _odata_get({"path": nav_path, **creds})
                    payload = raw.get("data") if isinstance(raw.get("data"), dict) else raw
                    _store_rows(label, payload)
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        pass

    prefix = f"{entity}_"
    names = [name for name in sorted(_cached_catalog_names()) if name.startswith(prefix)]
    filter_expr = quote(f"Ref_Key eq guid'{ref_key}'", safe="=,'")
    for name in names[:12]:
        if name in parts:
            continue
        try:
            path = _append_odata_query(name, **{"$format": "json", "$top": "50", "$filter": filter_expr})
            raw = _odata_get({"path": path, **creds})
            payload = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            _store_rows(name, payload)
        except Exception:  # noqa: BLE001
            continue
    return parts


def _navigation_display_name(data: dict[str, Any]) -> str:
    for key in ("Description", "Наименование", "FullName", "DescriptionFull", "Code"):
        value = data.get(key)
        if _nonempty_odata_value(value) and not _GUID_RE.match(str(value).strip()):
            return str(value).strip()
    return ""


def _resolve_navigation_names(row: dict[str, Any], args: dict[str, Any], *, budget: int = 8) -> None:
    """Подставить ФИО/названия вместо GUID по @navigationLinkUrl."""
    creds = {
        key: value
        for key, value in args.items()
        if key in {"username", "password", "erp_login", "erp_password", "user"}
    }
    remaining = budget

    def resolve_catalog_guid(obj: dict[str, Any], key: str, guid: str) -> None:
        nonlocal remaining
        if remaining <= 0:
            return
        entity_name = _catalog_entity_from_type(str(obj.get(f"{key}_Type") or ""))
        if not entity_name:
            return
        try:
            raw = _odata_get({"path": f"{entity_name}(guid'{guid}')", **creds})
        except Exception:  # noqa: BLE001
            remaining -= 1
            return
        remaining -= 1
        data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        if not isinstance(data, dict):
            return
        name = _navigation_display_name(data)
        if not name:
            return
        obj[key] = name
        obj[f"{key}_Name"] = name

    def _nav_sort_key(key: str) -> tuple[int, str]:
        head = key[: -len("@navigationLinkUrl")] if key.endswith("@navigationLinkUrl") else key
        try:
            rank = _PRIORITY_NAV_FIELDS.index(head)
        except ValueError:
            rank = 100
        return (rank, key)

    def resolve_obj(obj: dict[str, Any]) -> None:
        nonlocal remaining
        for key, value in sorted(list(obj.items()), key=lambda item: _nav_sort_key(item[0])):
            if remaining <= 0:
                return
            if str(key).endswith("_Type") or str(key).endswith("_Name"):
                continue
            text = str(value or "").strip()
            if (
                _GUID_RE.match(text)
                and obj.get(f"{key}_Type")
                and not str(key).endswith("_Key")
            ):
                resolve_catalog_guid(obj, key, text)
            if remaining <= 0:
                return
            if not str(key).endswith("@navigationLinkUrl"):
                continue
            field = key[: -len("@navigationLinkUrl")]
            existing = obj.get(field)
            if isinstance(existing, dict) and _navigation_display_name(existing):
                continue
            if _nonempty_odata_value(existing) and not _GUID_RE.match(str(existing).strip()):
                continue
            path = str(value or "").strip().lstrip("/")
            if not path:
                continue
            try:
                raw = _odata_get({"path": path, **creds})
            except Exception:  # noqa: BLE001
                remaining -= 1
                continue
            remaining -= 1
            data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
            if not isinstance(data, dict):
                continue
            name = _navigation_display_name(data)
            if not name:
                continue
            field = key[: -len("@navigationLinkUrl")]
            obj[field] = name
            obj[f"{field}_Name"] = name

    resolve_obj(row)
    for value in list(row.values()):
        if remaining <= 0:
            break
        if isinstance(value, list):
            for item in value[:10]:
                if isinstance(item, dict):
                    resolve_obj(item)
        elif isinstance(value, dict) and value is not row.get("tabular_parts"):
            resolve_obj(value)
    parts = row.get("tabular_parts")
    if isinstance(parts, dict):
        for part_rows in parts.values():
            if remaining <= 0:
                break
            if not isinstance(part_rows, list):
                continue
            for item in part_rows[:10]:
                if isinstance(item, dict):
                    resolve_obj(item)
    _refresh_subject(row)


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"1", "true", "yes"}:
        return True
    if text in {"0", "false", "no"}:
        return False
    return None


def _fetch_odata_list(args: dict[str, Any]) -> dict[str, Any]:
    path = str(args.get("path", "")).strip()
    entity = _entity_from_args(args)
    if not entity:
        raise OnecToolError("entity or path required")
    entity = validate_odata_entity(
        entity,
        allowlist=_odata_allowlist(),
        extra_allowed=_odata_extra_entities(),
    )
    ref_key = str(args.get("ref_key") or args.get("Ref_Key") or "").strip()
    number = str(args.get("number") or args.get("Number") or "").strip()
    extra_filter = str(args.get("filter") or "").strip()
    top = _parse_top_limit(path, args)
    skip = _parse_skip(path, args)
    cleaned_path = path.strip().lstrip("/")
    keyed = _is_keyed_odata_path(cleaned_path)
    if number and args.get("top") is None and "$top" not in cleaned_path.lower():
        top = max(top, 20)
    if ref_key and not _GUID_RE.match(ref_key):
        raise OnecToolError("ref_key must be a GUID")
    if ref_key and not keyed:
        cleaned_path = f"{entity}(guid'{ref_key}')"
        keyed = True
    elif not cleaned_path:
        cleaned_path = entity

    if keyed:
        odata_path = _ensure_odata_query(cleaned_path)
    else:
        if cleaned_path.split("?", 1)[0] == entity:
            odata_path = _ensure_odata_query(cleaned_path, top=top, skip=skip)
        else:
            odata_path = _build_list_path(entity, top, skip=skip)
        filters: list[str] = []
        if extra_filter:
            filters.append(extra_filter)
        elif number:
            safe_number = number.replace("'", "''")
            filters.append(f"Number eq '{safe_number}'")
        if filters and "$filter" not in odata_path.lower():
            odata_path = _append_odata_query(
                odata_path,
                **{"$filter": quote(" and ".join(filters), safe="=,'")},
            )
        orderby = str(args.get("orderby") or args.get("order_by") or args.get("$orderby") or "").strip()
        if orderby and "$orderby" not in odata_path.lower():
            odata_path = _append_odata_query(odata_path, **{"$orderby": quote(orderby, safe=",")})
        elif (
            (number or extra_filter)
            and entity.startswith("Document_")
            and not _is_tabular_document_entity(entity)
            and "$orderby" not in odata_path.lower()
        ):
            odata_path = _append_odata_query(odata_path, **{"$orderby": "Date%20desc"})
        expand = str(args.get("expand") or "").strip()
        if expand and "$expand" not in odata_path.lower():
            odata_path = _append_odata_query(
                odata_path, **{"$expand": quote(expand, safe="")}
            )
        select = str(args.get("select") or args.get("$select") or "").strip()
        if select and "$select" not in odata_path.lower():
            odata_path = _append_odata_query(
                odata_path, **{"$select": quote(select, safe=",")}
            )

    if not _odata_base_url(args):
        raise OnecToolError(
            "ODATA_BASE_URL не настроен. Добавьте ODATA_BASE_URL, "
            "ODATA_USERNAME/ODATA_PASSWORD (или ERP_LOGIN/ERP_PASSWORD) в backend/.env "
            "или передайте odata_base_url / odata_username / odata_password в invoke."
        )

    raw = _odata_get(
        {
            "path": odata_path,
            **{
                key: value
                for key, value in args.items()
                if key
                not in {
                    "path",
                    "entity",
                    "top",
                    "skip",
                    "filter",
                    "orderby",
                    "order_by",
                    "$orderby",
                    "ref_key",
                    "Ref_Key",
                    "number",
                    "Number",
                    "resolve_navigation",
                }
            },
        }
    )
    payload = raw.get("data") if isinstance(raw.get("data"), dict) else raw
    value = _normalize_odata_rows(payload)
    value.sort(key=lambda row: str(row.get("Date") or ""), reverse=True)
    tabular_parts: dict[str, list[dict[str, Any]]] = {}
    nav_suffix = cleaned_path.split(")", 1)[-1] if ")" in cleaned_path else ""
    is_navigation = keyed and nav_suffix.startswith("/")
    # Список приказа/распоряжения и явный resolve_navigation=false не должны
    # после страницы журнала ходить в каждую связь и табличную часть: эти
    # дополнительные GET упираются в таймаут, пока 1С занята выгрузкой задач.
    resolve_navigation = _as_bool(args.get("resolve_navigation"))
    light_list = entity in _ORDER_LIST_ENTITIES and not keyed and len(value) > 1
    if value and not is_navigation and resolve_navigation is not False and not light_list:
        # Journal list: erp_assignments resolves FIO in batches — skip N×M navigation GETs.
        if entity == "Document_ТД_Поручения" and len(value) > 1 and not keyed:
            nav_budget = 0
        else:
            nav_budget = 6 if entity == "Document_ТД_Поручения" else 2
        if nav_budget > 0:
            for row in value[:10]:
                _resolve_navigation_names(row, args, budget=nav_budget)
        card = value[0] if (keyed or number or extra_filter or len(value) == 1) else None
        if isinstance(card, dict):
            row_ref = str(card.get("Ref_Key") or ref_key or "").strip()
            tabular_parts = _fetch_related_tabular_parts(entity, row_ref, args)
            if tabular_parts:
                card["tabular_parts"] = tabular_parts
            _resolve_navigation_names(card, args, budget=8)
    numbers = [str(item.get("Number") or "") for item in value if item.get("Number")]
    summary = f"получено {len(value)} записей из 1С OData ({entity})"
    if numbers:
        summary += f": {', '.join(numbers)}"
    if tabular_parts:
        summary += f", табличные части: {', '.join(tabular_parts)}"
    result = {
        "summary": summary,
        "path": odata_path,
        "entity": entity,
        "count": len(value),
        "top": 1 if keyed else top,
        "skip": 0 if keyed else skip,
        "value": value,
        "source": "odata",
    }
    if tabular_parts:
        result["tabular_parts"] = tabular_parts
    return result


def _odata_get_dispatch(args: dict[str, Any]) -> dict[str, Any]:
    entity = _entity_from_args(args)
    path = str(args.get("path", ""))
    if (
        _is_incoming_correspondence_path(path)
        or _looks_like_odata_entity(entity)
        or entity in _odata_extra_entities()
    ):
        return _fetch_odata_list(args)
    return _odata_get(args)


def _stub_odata_get(args: dict[str, Any]) -> dict[str, Any]:
    entity = _entity_from_args(args)
    path = str(args.get("path", ""))
    if (
        _is_incoming_correspondence_path(path)
        or _looks_like_odata_entity(entity)
        or entity in _odata_extra_entities()
    ):
        if not entity:
            raise OnecToolError("entity or path required")
        entity = validate_odata_entity(
            entity,
            allowlist=_odata_allowlist(),
            extra_allowed=_odata_extra_entities(),
        )
        top = _parse_top_limit(path, args)
        return stub_odata_rows(entity, top)
    path_clean = path.strip().lstrip("/")
    if path_clean:
        validate_odata_path(
            path_clean,
            allowlist=_odata_allowlist(),
            extra_allowed=_odata_extra_entities(),
        )
    return {
        "summary": "stub odata get",
        "path": path,
        "value": [{"Ref_Key": "00000000-0000-0000-0000-000000000001"}],
        "source": "stub",
    }


def _stub_odata_post(args: dict[str, Any]) -> dict[str, Any]:
    n = _next_stub_id()
    return {
        "summary": f"stub document {n}",
        "erp_document_number": f"ВК-STUB-{n:06d}",
        "erp_document_id": f"11111111-1111-1111-1111-{n:012d}"[:36],
        "source": "stub",
    }


def _stub_odata_patch(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "summary": "stub patch ok",
        "updated": True,
        "ref_key": args.get("ref_key"),
        "source": "stub",
    }


def _stub_attach_file(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "summary": "stub attach",
        "ref_key": args.get("document_ref_key"),
        "filename": args.get("filename", "file.pdf"),
        "source": "stub",
    }


def _stub_sql_query(args: dict[str, Any]) -> dict[str, Any]:
    sql = validate_sql_query(str(args.get("sql", "")), allowlist=_sql_allowlist())
    return {
        "summary": "stub sql",
        "sql": sql,
        "rows": [{"id": 1, "name": "stub"}],
        "source": "stub",
    }


def _odata_url(path: str, args: dict[str, Any] | None = None) -> str:
    base = _odata_base_url(args)
    cleaned = path.lstrip("/")
    safe = "/()'=,:$"
    if "?" in cleaned:
        head, query = cleaned.split("?", 1)
        return f"{base}/{quote(head, safe=safe)}?{query}"
    return f"{base}/{quote(cleaned, safe=safe)}"


def _odata_get(args: dict[str, Any]) -> dict[str, Any]:
    raw_path = str(args.get("path", ""))
    path = validate_odata_path(
        raw_path,
        allowlist=_odata_allowlist(),
        extra_allowed=_odata_extra_entities(),
    )
    keyed = _is_keyed_odata_path(raw_path)
    top = None if keyed else (_parse_top_limit(raw_path, args) if raw_path else None)
    skip = None if keyed else (_parse_skip(raw_path, args) if raw_path else None)
    path = _ensure_odata_query(
        path,
        top=top if top is not None and "$top" not in path.lower() else None,
        skip=skip if skip and "$skip" not in path.lower() else None,
    )
    if not _odata_base_url(args):
        raise OnecToolError("ODATA_BASE_URL not configured")
    auth = _odata_auth(args)
    if not auth:
        raise OnecToolError(
            "OData credentials not configured: set ERP_LOGIN/ERP_PASSWORD "
            "или ODATA_USERNAME/ODATA_PASSWORD"
        )
    url = _odata_url(path, args)
    with httpx.Client(timeout=settings.odata_timeout_sec, auth=auth) as client:
        response = client.get(url, headers={"Accept": "application/json"})
        if response.status_code >= 400:
            raise OnecToolError(_parse_onec_http_error(response))
        data = response.json()
    return {"summary": "odata get ok", "path": path, "data": data, "source": "odata"}


def _odata_post(args: dict[str, Any]) -> dict[str, Any]:
    entity = validate_odata_entity(
        str(args.get("entity", "")),
        allowlist=_odata_allowlist(),
        extra_allowed=_odata_extra_entities(),
    )
    body = args.get("body") or {}
    if not settings.odata_base_url:
        raise OnecToolError("ODATA_BASE_URL not configured")
    auth = _odata_auth(args)
    if not auth:
        raise OnecToolError("OData credentials not configured")
    url = _odata_url(entity)
    with httpx.Client(timeout=settings.odata_timeout_sec, auth=auth) as client:
        response = client.post(url, json=body, headers={"Accept": "application/json"})
        if response.status_code >= 400:
            raise OnecToolError(_parse_onec_http_error(response))
        data = response.json()
    return {
        "summary": "odata post ok",
        "erp_document_id": data.get("Ref_Key") or data.get("ref_key"),
        "data": data,
        "source": "odata",
    }


def _odata_key_segment(args: dict[str, Any]) -> str:
    """`guid'…'` for objects; `Поле=guid'…',…` for register records keyed by dimensions."""
    key = args.get("key")
    if isinstance(key, dict) and key:
        parts = []
        for name, value in key.items():
            text = str(value or "").strip()
            literal = f"guid'{text}'" if _GUID_RE.match(text) else "'" + text.replace("'", "''") + "'"
            parts.append(f"{name}={literal}")
        return ",".join(parts)
    ref_key = str(args.get("ref_key", "")).strip()
    if not ref_key:
        raise OnecToolError("ref_key required")
    return f"guid'{ref_key}'"


def _odata_patch(args: dict[str, Any]) -> dict[str, Any]:
    entity = validate_odata_entity(
        str(args.get("entity", "")),
        allowlist=_odata_allowlist(),
        extra_allowed=_odata_extra_entities(),
    )
    ref_key = str(args.get("ref_key", "")).strip()
    body = args.get("body") or {}
    url = _odata_url(f"{entity}({_odata_key_segment(args)})")
    auth = _odata_auth(args)
    if not auth:
        raise OnecToolError("OData credentials not configured")
    with httpx.Client(timeout=settings.odata_timeout_sec, auth=auth) as client:
        response = client.patch(url, json=body, headers={"Accept": "application/json"})
        if response.status_code >= 400:
            raise OnecToolError(_parse_onec_http_error(response))
    return {"summary": "odata patch ok", "updated": True, "ref_key": ref_key, "source": "odata"}


def _odata_delete(args: dict[str, Any]) -> dict[str, Any]:
    entity = validate_odata_entity(
        str(args.get("entity", "")),
        allowlist=_odata_allowlist(),
        extra_allowed=_odata_extra_entities(),
    )
    ref_key = str(args.get("ref_key", "")).strip()
    url = _odata_url(f"{entity}({_odata_key_segment(args)})")
    auth = _odata_auth(args)
    if not auth:
        raise OnecToolError("OData credentials not configured")
    with httpx.Client(timeout=settings.odata_timeout_sec, auth=auth) as client:
        response = client.delete(
            url,
            headers={"Accept": "application/json", "If-Match": "*"},
        )
        if response.status_code == 404:
            return {
                "summary": "odata delete already gone",
                "deleted": True,
                "ref_key": ref_key,
                "source": "odata",
            }
        if response.status_code >= 400:
            raise OnecToolError(_parse_onec_http_error(response))
    return {
        "summary": "odata delete ok",
        "deleted": True,
        "ref_key": ref_key,
        "source": "odata",
    }


def _attach_file(_args: dict[str, Any]) -> dict[str, Any]:
    raise OnecToolError(
        "NOT_IMPLEMENTED: onec.attach_file требует OData file upload — пока недоступно. "
        "Используйте onec.odata_patch для метаданных или прикрепите файл вручную в 1С."
    )


def _build_connection_string() -> str:
    parts = [
        f"DRIVER={{{settings.erp_sql_driver}}}",
        f"SERVER={settings.erp_sql_server}",
        f"DATABASE={settings.erp_sql_database}",
        f"Encrypt={settings.erp_sql_encrypt}",
        "TrustServerCertificate=yes",
    ]
    if settings.erp_sql_trusted_connection:
        parts.append("Trusted_Connection=yes")
    else:
        parts.append(f"UID={settings.erp_sql_user}")
        parts.append(f"PWD={settings.erp_sql_password}")
    return ";".join(parts) + ";"


def _sql_query(args: dict[str, Any]) -> dict[str, Any]:
    try:
        import pyodbc
    except ImportError as exc:
        raise OnecToolError("pyodbc не установлен") from exc
    sql = validate_sql_query(str(args.get("sql", "")), allowlist=_sql_allowlist())
    conn = pyodbc.connect(_build_connection_string(), autocommit=True)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        columns = [col[0] for col in cur.description] if cur.description else []
        rows = []
        for row in cur.fetchmany(100):
            rows.append({columns[i]: row[i] for i in range(len(columns))})
    finally:
        conn.close()
    return {"summary": f"rows={len(rows)}", "rows": rows, "source": "sql"}


def _classify_odata_entity(name: str) -> str:
    if name.startswith("Document_"):
        return "document"
    if name.startswith("Catalog_"):
        return "catalog"
    if name.startswith(_REGISTER_PREFIXES):
        return "register"
    return "other"


def _entity_prefix(name: str) -> str:
    for prefix in (
        "InformationRegister_",
        "AccumulationRegister_",
        "AccountingRegister_",
        "CalculationRegister_",
        "ChartOfCharacteristicTypes_",
        "ChartOfAccounts_",
        "ChartOfCalculationTypes_",
        "BusinessProcess_",
        "ExchangePlan_",
        "Document_",
        "Catalog_",
        "Constant_",
        "Task_",
        "Enum_",
    ):
        if name.startswith(prefix):
            return prefix.rstrip("_")
    return ""


def _catalog_item(name: str) -> dict[str, str] | None:
    cleaned = str(name or "").strip().lstrip("/").split("?", 1)[0]
    cleaned = cleaned.split("(", 1)[0]
    if "/" in cleaned:
        cleaned = cleaned.rsplit("/", 1)[-1]
    if not cleaned or cleaned.startswith("$"):
        return None
    return {
        "name": cleaned,
        "kind": _classify_odata_entity(cleaned),
        "prefix": _entity_prefix(cleaned),
    }


def _stub_catalog_items() -> list[dict[str, str]]:
    names = list(default_odata_entities()) + [
        "Catalog_Контрагенты",
        "AccumulationRegister_Остатки",
        "InformationRegister_КурсыВалют",
    ]
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in names:
        item = _catalog_item(name)
        if item is None or item["name"] in seen:
            continue
        seen.add(item["name"])
        items.append(item)
    return items


def _names_from_service_document(data: Any) -> list[str]:
    names: list[str] = []
    if not isinstance(data, dict):
        return names
    value = data.get("value")
    if not isinstance(value, list):
        return names
    for item in value:
        if isinstance(item, dict):
            raw = str(item.get("name") or item.get("url") or "").strip()
        elif isinstance(item, str):
            raw = item.strip()
        else:
            continue
        if raw:
            names.append(raw)
    return names


def _names_from_metadata_xml(text: str) -> list[str]:
    names = [match.group(1) for match in _ENTITYSET_NAME_RE.finditer(text)]
    if names:
        return names
    return [match.group(1) for match in _COLLECTION_HREF_RE.finditer(text)]


def _items_from_names(names: list[str]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in names:
        item = _catalog_item(name)
        if item is None or item["name"] in seen:
            continue
        seen.add(item["name"])
        items.append(item)
    items.sort(key=lambda row: (_KIND_RANK.get(row["kind"], 9), row["name"]))
    return items


def reset_catalog_cache() -> None:
    global _catalog_cache
    _catalog_cache = None


def _local_catalog_items() -> list[dict[str, str]]:
    if not snapshot_available():
        return []
    try:
        names = list(load_snapshot()["documents"])
    except Exception:  # noqa: BLE001
        return []
    return _items_from_names(names)


def _cached_catalog_names(*, autoload: bool = True) -> set[str]:
    global _catalog_cache
    names: set[str] = set()
    if snapshot_available():
        try:
            names.update(extra_entity_names())
        except Exception:  # noqa: BLE001
            pass
    if _catalog_cache is None and autoload and not names:
        try:
            if odata_configured():
                _load_odata_catalog()
            else:
                _catalog_cache = _stub_catalog_items()
        except Exception:  # noqa: BLE001
            if not names:
                return set()
    if _catalog_cache:
        names.update(item["name"] for item in _catalog_cache)
    return names


def _load_odata_catalog(*, force: bool = False) -> list[dict[str, str]]:
    global _catalog_cache
    if _catalog_cache is not None and not force:
        return _catalog_cache
    if not settings.odata_base_url:
        raise OnecToolError("ODATA_BASE_URL not configured")
    auth = _odata_auth()
    if not auth:
        raise OnecToolError(
            "OData credentials not configured: set ERP_LOGIN/ERP_PASSWORD "
            "или ODATA_USERNAME/ODATA_PASSWORD"
        )
    names: list[str] = []
    with httpx.Client(timeout=settings.odata_timeout_sec, auth=auth) as client:
        service_url = settings.odata_base_url.rstrip("/")
        response = client.get(
            service_url,
            params={"$format": "json"},
            headers={"Accept": "application/json"},
        )
        if response.status_code < 400:
            try:
                names = _names_from_service_document(response.json())
            except json.JSONDecodeError:
                names = []
        if not names:
            meta = client.get(
                _odata_url("$metadata"),
                headers={"Accept": "application/xml"},
            )
            if meta.status_code >= 400:
                raise OnecToolError(_parse_onec_http_error(meta))
            names = _names_from_metadata_xml(meta.text)
    if not names:
        raise OnecToolError("1C OData: пустой каталог сущностей (service document / $metadata)")
    _catalog_cache = _items_from_names(names)
    return _catalog_cache


def _normalize_kind_filter(raw: str) -> str:
    return _KIND_ALIASES.get(raw.strip().casefold(), "")


def _catalog_search_text(args: dict[str, Any]) -> str:
    return str(
        args.get("search") or args.get("query") or args.get("entity") or ""
    ).strip()


def _wants_structure(args: dict[str, Any], search: str) -> bool:
    raw = args.get("include_structure")
    if raw is None:
        return bool(search)
    return bool(raw)


def _attach_structures(entities: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    remaining = max(0, limit)
    for item in entities:
        row = dict(item)
        if remaining > 0:
            structure = compact_structure(get_structure(str(row.get("name") or "")))
            if structure:
                row.update(structure)
                remaining -= 1
        enriched.append(row)
    return enriched


def _format_catalog(
    items: list[dict[str, str]],
    args: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    kind = _normalize_kind_filter(str(args.get("kind") or args.get("type") or ""))
    search = _catalog_search_text(args)
    search_folded = search.casefold()
    try:
        limit = int(args.get("limit") or 400)
    except (TypeError, ValueError):
        limit = 400
    limit = max(1, min(2000, limit))

    filtered = list(items)
    if kind:
        filtered = [item for item in filtered if item["kind"] == kind]
    if search:
        scored: list[tuple[int, dict[str, str]]] = []
        for item in filtered:
            score = entity_search_score(search, item["name"])
            if score <= 0 and search_folded in item["name"].casefold():
                score = 20
            if score > 0:
                scored.append((score, item))
        scored.sort(
            key=lambda row: (-row[0], _KIND_RANK.get(row[1]["kind"], 9), row[1]["name"])
        )
        filtered = [item for _, item in scored]
    else:
        filtered = sorted(filtered, key=lambda row: (_KIND_RANK.get(row["kind"], 9), row["name"]))
    truncated = [dict(item) for item in filtered[:limit]]
    if _wants_structure(args, search):
        truncated = _attach_structures(truncated, limit=_STRUCTURE_MATCH_LIMIT)

    documents = [item["name"] for item in truncated if item["kind"] == "document"]
    catalogs = [item["name"] for item in truncated if item["kind"] == "catalog"]
    registers = [item["name"] for item in truncated if item["kind"] == "register"]
    other = [item["name"] for item in truncated if item["kind"] == "other"]
    summary = (
        f"OData каталог: {len(documents)} документов, "
        f"{len(catalogs)} справочников/таблиц, {len(registers)} регистров"
    )
    if source == "local":
        summary = "Локальный снимок ERP. " + summary
    elif source == "odata":
        summary = "Живая 1С OData. " + summary
    if other and not kind:
        summary += f", {len(other)} прочих"
    if search or kind:
        summary += f" (показано {len(truncated)} из {len(filtered)})"
    return {
        "summary": summary,
        "source": source,
        "count": len(truncated),
        "total_matched": len(filtered),
        "kind": kind or "all",
        "search": search_folded,
        "documents": documents,
        "catalogs": catalogs,
        "registers": registers,
        "other": other,
        "entities": truncated,
    }


def _catalog_from_sources(args: dict[str, Any], *, allow_live: bool) -> dict[str, Any]:
    force = bool(args.get("refresh") or args.get("force"))
    search = _catalog_search_text(args)
    local_items = _local_catalog_items()
    meta = snapshot_meta() if local_items else {}

    if local_items and not force:
        result = _format_catalog(local_items, args, source="local")
        result.update(meta)
        result["live_fallback"] = False
        if result["total_matched"] > 0 or not search:
            return result

    if allow_live:
        try:
            items = _load_odata_catalog(force=True)
            result = _format_catalog(items, args, source="odata")
            if meta:
                result.update(meta)
            result["live_fallback"] = bool(local_items and search)
            result["local_missed"] = bool(local_items and search)
            return result
        except OnecToolError:
            if local_items:
                result = _format_catalog(local_items, args, source="local")
                result.update(meta)
                result["live_fallback"] = True
                result["live_error"] = True
                return result
            raise

    if local_items:
        result = _format_catalog(local_items, args, source="local")
        result.update(meta)
        result["live_fallback"] = False
        return result

    global _catalog_cache
    items = _stub_catalog_items()
    if _catalog_cache is None:
        _catalog_cache = items
    return _format_catalog(items, args, source="stub")


def _odata_catalog(args: dict[str, Any]) -> dict[str, Any]:
    return _catalog_from_sources(args, allow_live=True)


def _stub_odata_catalog(args: dict[str, Any]) -> dict[str, Any]:
    return _catalog_from_sources(args, allow_live=False)


def _position_holders(args: dict[str, Any]) -> dict[str, Any]:
    from app.tools.onec.position_holders import invoke_position_holders

    try:
        return invoke_position_holders(args)
    except ValueError as exc:
        raise OnecToolError(str(exc)) from exc


def _stub_position_holders(args: dict[str, Any]) -> dict[str, Any]:
    del args
    raise OnecToolError(
        "ODATA_BASE_URL не настроен. onec.position_holders читает, кто сейчас на должности."
    )


STUB_HANDLERS = {
    "onec.odata_catalog": _stub_odata_catalog,
    "onec.odata_get": _stub_odata_get,
    "onec.odata_post": _stub_odata_post,
    "onec.odata_patch": _stub_odata_patch,
    "onec.attach_file": _stub_attach_file,
    "onec.sql_query": _stub_sql_query,
    "onec.erp_tasks_current": _stub_erp_tasks_current,
    "onec.erp_tasks_odata": _stub_erp_tasks_odata,
    "onec.erp_tasks_period": _stub_erp_tasks_period,
    "onec.erp_subordinate_tasks": _stub_erp_subordinate_tasks,
    "onec.erp_assignments": _stub_erp_assignments,
    "onec.erp_assignments_write": _stub_erp_assignments_write,
    "onec.incoming_correspondence": _stub_erp_incoming_correspondence,
    "onec.incoming_correspondence_write": _stub_erp_incoming_correspondence_write,
    # Подсказка считается по локальным данным data/pochta — не требует OData.
    "onec.incoming_suggest": _erp_incoming_suggest,
    "onec.download_artifact": _stub_download_artifact,
    "onec.erp_write_probe": _stub_erp_write_probe,
    "onec.docflow_tasks": _stub_docflow_tasks,
    "onec.docflow_task_action": _stub_docflow_task_action,
    "onec.docflow_rework": _stub_docflow_rework,
    "onec.docflow_create": _stub_docflow_create,
    "onec.docflow_memos": _docflow_memos,
    "onec.docflow_memo_card": _docflow_memo_card,
    "onec.docflow_assignments": _docflow_assignments,
    "onec.docflow_assignment_card": _docflow_assignment_card,
    "onec.docflow_protocols": _docflow_protocols,
    "onec.docflow_protocol_card": _docflow_protocol_card,
    "onec.docflow_payment_requests": _docflow_payment_requests,
    "onec.docflow_payment_request_card": _docflow_payment_request_card,
    "onec.docflow_forwarding": _docflow_forwarding,
    "onec.docflow_forwarding_card": _docflow_forwarding_card,
    "onec.docflow_service_requests": _docflow_service_requests,
    "onec.docflow_incentive_orders": _docflow_incentive_orders,
    "onec.docflow_incentive_order_card": _docflow_incentive_order_card,
    "onec.docflow_target_card": _stub_docflow_target_card,
    "onec.meeting_protocols": _stub_meeting_protocols,
    "onec.meeting_protocol_write": _stub_meeting_protocol_write,
    "onec.position_holders": _stub_position_holders,
    "onec.docflow_document_create": _stub_docflow_document_create,
}

REAL_HANDLERS = {
    "onec.odata_catalog": _odata_catalog,
    "onec.odata_get": _odata_get_dispatch,
    "onec.odata_post": _odata_post,
    "onec.odata_patch": _odata_patch,
    "onec.attach_file": _attach_file,
    "onec.sql_query": _sql_query,
    "onec.erp_tasks_current": _erp_tasks_current,
    "onec.erp_tasks_odata": _erp_tasks_odata,
    "onec.erp_tasks_period": _erp_tasks_period,
    "onec.erp_subordinate_tasks": _erp_subordinate_tasks,
    "onec.erp_assignments": _erp_assignments,
    "onec.erp_assignments_write": _erp_assignments_write,
    "onec.incoming_correspondence": _erp_incoming_correspondence,
    "onec.incoming_correspondence_write": _erp_incoming_correspondence_write,
    "onec.incoming_suggest": _erp_incoming_suggest,
    "onec.download_artifact": _download_artifact,
    "onec.erp_write_probe": _erp_write_probe,
    "onec.docflow_tasks": _docflow_tasks,
    "onec.docflow_task_action": _docflow_task_action,
    "onec.docflow_rework": _docflow_rework,
    "onec.docflow_create": _docflow_create,
    "onec.docflow_memos": _docflow_memos,
    "onec.docflow_memo_card": _docflow_memo_card,
    "onec.docflow_assignments": _docflow_assignments,
    "onec.docflow_assignment_card": _docflow_assignment_card,
    "onec.docflow_protocols": _docflow_protocols,
    "onec.docflow_protocol_card": _docflow_protocol_card,
    "onec.docflow_payment_requests": _docflow_payment_requests,
    "onec.docflow_payment_request_card": _docflow_payment_request_card,
    "onec.docflow_forwarding": _docflow_forwarding,
    "onec.docflow_forwarding_card": _docflow_forwarding_card,
    "onec.docflow_service_requests": _docflow_service_requests,
    "onec.docflow_incentive_orders": _docflow_incentive_orders,
    "onec.docflow_incentive_order_card": _docflow_incentive_order_card,
    "onec.docflow_target_card": _docflow_target_card,
    "onec.meeting_protocols": _list_meeting_protocols,
    "onec.meeting_protocol_write": _meeting_protocol_write,
    "onec.position_holders": _position_holders,
    "onec.docflow_document_create": _docflow_document_create,
}
