"""Защищённый адрес документооборота из HTTPS_EDO.

Файлы документа проходят шифрование только в этом веб-клиенте, поэтому
навигационные ссылки собираются отсюда, а не с открытого HTTP публикации.
"""

from __future__ import annotations

from urllib.parse import quote, urlparse

from app.config import settings
from app.tools.onec.docflow_task_kinds import web_client_task_url

_TASK_METADATA = "Задача.ЗадачаИсполнителя"


def https_edo() -> str:
    raw = (settings.https_edo or "").strip()
    if not raw.lower().startswith("https://"):
        return ""
    return raw.split("#", 1)[0].rstrip("/")


def _local_sed_http(raw: str) -> bool:
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in {"127.0.0.1", "localhost"}:
        return False
    return parsed.port in {8000, 8010}


def session_web_url() -> str:
    """Адрес интерфейса СЭД для вкладки Оркестратора.

    Боевой адрес берётся только из HTTPS_EDO. HTTP на 127.0.0.1 или localhost
    (порты 8000 и 8010) отдаётся, когда включён SED_ALLOW_LOCAL_HTTP.
    """
    secure = https_edo()
    if secure:
        return secure
    if not settings.sed_allow_local_http:
        return ""
    raw = (settings.sed_web_url or "").strip().rstrip("/")
    return raw if _local_sed_http(raw) else ""


def _ref(ref_key: str) -> str:
    parts = str(ref_key or "").strip().lower().split("-")
    if len(parts) != 5 or any(not part for part in parts):
        return ""
    return parts[3] + parts[4] + parts[2] + parts[1] + parts[0]


def edo_navigation_url(metadata: str, ref_key: str) -> str:
    base = https_edo()
    ref = _ref(ref_key)
    name = (metadata or "").strip()
    if not base or not ref or not name:
        return ""
    return f"{base}/#e1cib/data/{quote(name)}?ref={ref}"


def task_web_url(task_id: str, server: str, port: int, base_path: str) -> str:
    linked = edo_navigation_url(_TASK_METADATA, task_id)
    if linked:
        return linked
    return web_client_task_url(server, port, base_path, task_id)
