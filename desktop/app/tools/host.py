"""Local tool host: executes agent tools on the user's machine."""

from __future__ import annotations

import base64
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from app.config import DESKTOP_ROOT, REPO_ROOT


class ToolHostError(RuntimeError):
    pass


def _tools_root() -> Path:
    candidates = [
        REPO_ROOT / "tools",
        DESKTOP_ROOT / "tools",
        DESKTOP_ROOT.parent / "tools",
    ]
    for path in candidates:
        if path.is_dir():
            return path
    return REPO_ROOT / "tools"


def _ensure_path(subdir: str) -> Path:
    root = _tools_root() / subdir
    path = str(root)
    if path not in sys.path:
        sys.path.insert(0, path)
    return root


_ONEC_WRITE_TOOLS = frozenset(
    {
        "onec.odata_post",
        "onec.odata_patch",
        "onec.attach_file",
    }
)


def invoke_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}

    if name in _ONEC_WRITE_TOOLS:
        raise ToolHostError(
            "Запись в 1С отключена для агентов Constructor. "
            "Доступны только read-only инструменты (onec.odata_get, onec.meeting_* и т.д.)."
        )

    # Server-executed tools (1C OData/SQL, IMAP, users, notify) are proxied to the
    # Constructor backend. Everything else runs on this desktop by default, so no
    # locally written tool can leak to the server.
    from app.tools.server_tools import (
        LOCAL_BACKEND_TOOL_NAMES,
        SERVER_TOOL_NAMES,
        canonical_server_tool_name,
    )

    name = canonical_server_tool_name(name)
    if name in LOCAL_BACKEND_TOOL_NAMES:
        return _invoke_local_backend_tool(name, args)
    if name in SERVER_TOOL_NAMES:
        return _invoke_server_tool(name, args)
    if name == "data.process":
        raise ToolHostError(
            "Инструмент data.process доступен только в серверном запуске, не на desktop."
        )

    # 1C document tools below run via OData proxy, not COM (see LOCAL_BACKEND_TOOL_NAMES).
    handler = _HANDLERS.get(name)
    if handler is not None:
        return handler(args)
    from app.tools.ac.dispatch import AcToolError, invoke_ac_tool

    try:
        return invoke_ac_tool(name, args)
    except AcToolError as exc:
        raise ToolHostError(str(exc)) from exc


def _server_tool_timeout(name: str) -> float:
    from app.tools.server_tools import server_tool_timeout_seconds

    extra = server_tool_timeout_seconds(name)
    return float(extra) if extra > 0 else 180.0


def _invoke_local_backend_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "onec.meeting_protocols":
            # One protocol card (ref_key), the board pair and the whole journal (any) are backend-only.
            kind = str(args.get("meeting_kind") or args.get("kind") or "").strip().casefold()
            pair = str(args.get("pair") or "").strip().casefold() in {"1", "true", "yes", "да"}
            if (
                args.get("ref_key")
                or pair
                or args.get("topic")
                or kind in {"any", "all", "все", "календарь", "calendar"}
            ):
                return _invoke_server_tool(name, args)
            from app.tools.meeting_protocols_local import invoke_meeting_protocols

            return invoke_meeting_protocols(args)
        if name == "onec.meeting_service_notes":
            from app.tools.onec_documents_odata_local import invoke_meeting_service_notes

            return invoke_meeting_service_notes(args)
        if name == "onec.search_documents":
            from app.tools.onec_documents_odata_local import invoke_search_documents

            return invoke_search_documents(args)
        if name == "onec.get_document_card":
            from app.tools.onec_documents_odata_local import invoke_get_document_card

            return invoke_get_document_card(args)
    except ValueError as exc:
        raise ToolHostError(str(exc)) from exc
    raise ToolHostError(f"Локальный backend-инструмент не реализован: {name}")


def _with_personal_mailbox(args: dict[str, Any]) -> dict[str, Any]:
    """Сервер читает почту только ящика вошедшего пользователя: логин почты + пароль сеанса."""
    import os

    from app.tools.ac.workers.onec_com_session import ENV_NAME_MAIL, ENV_PASSWORD

    out = dict(args)
    out["mail_login"] = os.environ.get(ENV_NAME_MAIL, "").strip()
    out["mail_password"] = os.environ.get(ENV_PASSWORD, "")
    return out


def _with_docflow_session(args: dict[str, Any]) -> dict[str, Any]:
    """Задачи ДО читаются только под пользователем: служебную учётку Документооборот отклоняет.

    Журнал ждёт docflow_login/docflow_password, карточка поручения — session_login и password.
    Оба имени заполняются из сеанса Оркестратора, агент пароль не передаёт.
    """
    import os

    from app.tools.ac.workers.onec_com_session import ENV_LOGIN, ENV_NAME_MAIL, ENV_PASSWORD

    out = dict(args)
    login = os.environ.get(ENV_LOGIN, "").strip()
    password = os.environ.get(ENV_PASSWORD, "")
    name_mail = os.environ.get(ENV_NAME_MAIL, "").strip()
    if login:
        out["docflow_login"] = login
        out["session_login"] = login
        out.setdefault("fio", login)
    if password:
        out["docflow_password"] = password
        out["password"] = password
    if name_mail and not str(out.get("username") or "").strip():
        out["username"] = name_mail
    return out


def _invoke_server_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Proxy a server-executed tool to the Constructor backend.

    Prefers POST /api/v1/tools/invoke with the tool name in the JSON body so
    dotted names like onec.download_artifact are not lost in the URL path.
    """
    from app.tools import runtime_api

    if name == "kpi.publish_position_result":
        args = _attach_kpi_reports(args)
    timeout = _server_tool_timeout(name)
    if name.startswith("imap."):
        args = _with_personal_mailbox(args)
    if name == "onec.docflow_assignment_card" or (
        name == "onec.erp_assignments" and args.get("include_tasks")
    ):
        args = _with_docflow_session(args)
    try:
        data = runtime_api.request(
            "POST",
            "/api/v1/tools/invoke",
            json={"tool": name, "arguments": args},
            timeout=timeout,
        )
    except RuntimeError as exc:
        raise ToolHostError(str(exc)) from exc
    if isinstance(data, dict) and "result" in data:
        result = data.get("result")
        payload = result if isinstance(result, dict) else {"result": result}
        return _materialize_downloaded_artifact(_narrow_assignment_due(name, args, payload))
    payload = data if isinstance(data, dict) else {"result": data}
    if isinstance(data, dict):
        payload = _narrow_assignment_due(name, args, payload)
        return _materialize_downloaded_artifact(payload)
    return payload


def _narrow_assignment_due(name: str, args: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "list").strip().casefold()
    due = str(args.get("due") or "").strip()
    if name != "onec.erp_assignments" or action not in {"", "list"} or not due:
        return payload
    if not isinstance(payload, dict):
        return payload
    from app.tools.assignment_due import narrow_assignments_due

    try:
        return narrow_assignments_due(payload, due)
    except ValueError:
        return payload


_KPI_REPORT_MAX_BYTES = 10 * 1024 * 1024


def _attach_kpi_reports(args: dict[str, Any]) -> dict[str, Any]:
    """Отчёт ИЦПП лежит на этом компьютере: сервер получает его содержимое, не путь."""
    people = args.get("people")
    if not isinstance(people, list):
        return args
    out: list[Any] = []
    for person in people:
        if not isinstance(person, dict):
            out.append(person)
            continue
        item = dict(person)
        raw_path = str(item.pop("report_path", "") or "").strip()
        if raw_path and not item.get("report_base64"):
            path = Path(raw_path).expanduser()
            if not path.is_file():
                raise ToolHostError(f"Отчёт не найден: {raw_path}")
            if path.suffix.lower() not in {".xlsx", ".xlsm"}:
                raise ToolHostError(f"Отчёт должен быть xlsx: {raw_path}")
            if path.stat().st_size > _KPI_REPORT_MAX_BYTES:
                raise ToolHostError(f"Отчёт больше 10 МБ: {raw_path}")
            item["report_base64"] = base64.b64encode(path.read_bytes()).decode("ascii")
            item.setdefault("report_filename", path.name)
        out.append(item)
    return {**args, "people": out}


def _write_artifact_bytes(name: str, content: bytes, result: dict[str, Any]) -> dict[str, Any]:
    dest_dir = Path(tempfile.gettempdir()) / "constructor-onec-artifacts"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / Path(name).name
    if not dest.suffix:
        from app.tools.ac.readable_files import suffix_from_bytes

        dest = dest.with_name(dest.name + suffix_from_bytes(content))
    dest.write_bytes(content)
    out = dict(result)
    out.pop("content_base64", None)
    out["file"] = str(dest)
    out["path"] = str(dest)
    out["saved_path"] = str(dest)
    out["result_file"] = str(dest)
    out["filename"] = dest.name
    from app.tools.ac.readable_files import read_tool_for_suffix

    reader = read_tool_for_suffix(dest.suffix)
    if reader:
        out["read_with"] = reader
        out["next_step"] = (
            f"Прочитай файл через {reader} (filename={dest.name!r} или saved_path). "
            "Встроенные Read и Grep для Word/PDF/Excel/картинок не вызывай — они зависают."
        )
    return out


def _fetch_artifact_bytes(result: dict[str, Any]) -> bytes | None:
    from app.tools import runtime_api

    url = str(result.get("content_url") or "").strip()
    file_id = str(result.get("file_id") or "").strip()
    path = url if url.startswith("/") else ""
    if not path and file_id:
        path = f"/api/v1/tools/onec-artifacts/{file_id}"
    if not path:
        return None
    try:
        return runtime_api.request_bytes("GET", path, timeout=300.0)
    except Exception:  # noqa: BLE001
        return None


def _materialize_downloaded_artifact(result: dict[str, Any]) -> dict[str, Any]:
    raw = result.get("content_base64")
    name = str(result.get("filename") or "").strip()
    content: bytes | None = None
    if raw and name:
        try:
            content = base64.b64decode(str(raw), validate=True)
        except Exception:
            content = None
    if content is None:
        content = _fetch_artifact_bytes(result)
        if not name:
            name = str(result.get("filename") or "artifact.bin").strip() or "artifact.bin"
    if not content or not name:
        return result
    return _write_artifact_bytes(name, content, result)


def _web_search(arguments: dict[str, Any]) -> dict[str, Any]:
    query = str(arguments.get("query") or "").strip()
    if not query:
        raise ToolHostError("Пустой query")
    _ensure_path("web_search_tool")
    try:
        from websearch.engine import search, search_and_extract  # type: ignore
    except ImportError as exc:
        raise ToolHostError(f"web_search_tool не найден: {exc}") from exc

    max_results = int(arguments.get("max_results") or 5)
    fetch_top = bool(arguments.get("fetch_top"))
    try:
        if fetch_top:
            payload = search_and_extract(query, max_results=max_results)
            raw_results = list(payload.get("results") or [])
            extracted = str(payload.get("text") or payload.get("extracted_text") or "")
            engine = str(payload.get("engine") or "")
        else:
            raw_results, engine = search(query, max_results=max_results)
            extracted = ""
    except Exception as exc:  # noqa: BLE001
        raise ToolHostError(f"Ошибка web_search: {exc}") from exc

    results: list[dict[str, str]] = []
    for item in raw_results:
        if hasattr(item, "title"):
            results.append(
                {
                    "title": str(item.title or ""),
                    "url": str(item.url or ""),
                    "snippet": str(getattr(item, "snippet", "") or ""),
                }
            )
        elif isinstance(item, dict):
            results.append(
                {
                    "title": str(item.get("title") or ""),
                    "url": str(item.get("url") or ""),
                    "snippet": str(item.get("snippet") or ""),
                }
            )
    return {
        "query": query,
        "engine": engine,
        "results": results,
        "extracted_text": extracted or "",
    }


def _site_browser(arguments: dict[str, Any]) -> dict[str, Any]:
    url = str(arguments.get("url") or "").strip()
    if not url:
        raise ToolHostError("Пустой url")
    _ensure_path("site_browser_tool")
    try:
        from sitebrowser.browser import SiteBrowserError, browse  # type: ignore
    except ImportError as exc:
        raise ToolHostError(
            f"site_browser_tool не найден: {exc}. "
            "Установите: pip install -r tools/site_browser_tool/requirements.txt "
            "&& python -m playwright install chromium"
        ) from exc

    action = str(arguments.get("action") or "open").strip().lower() or "open"
    try:
        return browse(
            action=action,
            url=url,
            query=str(arguments.get("query") or ""),
            headless=True,
            wait_ms=int(arguments.get("wait_ms") or 0),
            wait_selector=str(arguments.get("wait_selector") or "") or None,
            input_selector=str(arguments.get("input_selector") or "") or None,
            submit_selector=str(arguments.get("submit_selector") or "") or None,
            item_selector=str(arguments.get("item_selector") or "") or None,
            title_selector=str(arguments.get("title_selector") or "") or None,
            link_selector=str(arguments.get("link_selector") or "") or None,
            max_items=int(arguments.get("max_items") or 30),
        )
    except SiteBrowserError as exc:
        raise ToolHostError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise ToolHostError(f"Ошибка site_browser: {exc}") from exc
_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "web_search": _web_search,
    "site_browser": _site_browser,
}
