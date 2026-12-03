"""Download attached 1C files.

Bytes come from HTTP hs/dtw/files/{id}. If that service does not know the
catalog (it was wired for assignment and protocol files), the same bytes are
read from the attached-file catalog in OData. Listing cards may use OData too.
"""

from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from app.config import BACKEND_ROOT, settings

ASSIGNMENT_FILES_ENTITY = "Catalog_ТД_ПорученияПрисоединенныеФайлы"
PROTOCOL_FILES_ENTITY = "Catalog_ТД_ПротоколПрисоединенныеФайлы"
# Справочники присоединённых файлов, куда пишет форма документа. HTTP-сервис
# hs/dtw/files знает не каждый из них — тогда байты читаем из OData.
_ATTACHED_FILE_CATALOGS = (
    ASSIGNMENT_FILES_ENTITY,
    PROTOCOL_FILES_ENTITY,
    "Catalog_ТД_ВходящаяКорреспонденцияПрисоединенныеФайлы",
    "Catalog_ТД_ИсходящаяКорреспонденцияПрисоединенныеФайлы",
    "Catalog_ТД_СлужебнаяЗапискаПрисоединенныеФайлы",
    "Catalog_ТД_ПриказПрисоединенныеФайлы",
    "Catalog_ТД_РаспоряжениеПрисоединенныеФайлы",
    "Catalog_ЗаявкаНаРасходованиеДенежныхСредствПрисоединенныеФайлы",
    "Catalog_ПоручениеЭкспедиторуПрисоединенныеФайлы",
    "Catalog_ТД_ЗаявкаВСлужбуСопровожденияПрисоединенныеФайлы",
    "Catalog_ТД_ЗаявкаВ_АХОПрисоединенныеФайлы",
    "Catalog_ТД_ЗаявкаВСлужбуРазвитияПрисоединенныеФайлы",
    "Catalog_ТД_ЗаявкаНаСозданиеНоменклатурыПрисоединенныеФайлы",
    "Catalog_ТД_ЗаявкаОПотребностиРынкаПрисоединенныеФайлы",
    "Catalog_ТД_ЗаявкаВСекторРекламыИPRПрисоединенныеФайлы",
)
_FILE_CATALOG_RE = re.compile(r"^Catalog_[\w]+ПрисоединенныеФайлы$")
_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_INLINE_BASE64_LIMIT = 256 * 1024
_FILE_HTTP_TIMEOUT = 90.0
_FILENAME_HEADER_RE = re.compile(
    r"filename\*?=(?:UTF-8''|\"?)([^\";]+)",
    re.IGNORECASE,
)


class ArtifactError(RuntimeError):
    pass


@dataclass(frozen=True)
class ArtifactDownload:
    file_id: str
    filename: str
    content_type: str
    content: bytes
    source_entity: str
    method: str
    saved_path: str = ""


def artifact_cache_dir() -> Path:
    configured = getattr(settings, "onec_artifact_storage_dir", None)
    path = Path(configured) if configured else BACKEND_ROOT / "storage" / "onec_artifacts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def artifact_object_name(file_id: str, filename: str) -> str:
    safe_name = Path(filename or file_id or "artifact.bin").name
    return f"{file_id}/{safe_name}"


def _guess_content_type(extension: str, filename: str) -> str:
    ext = extension.strip().lstrip(".").lower()
    if ext:
        guessed = mimetypes.guess_type(f"file.{ext}", strict=False)[0]
        if guessed:
            return guessed
    guessed = mimetypes.guess_type(filename or "", strict=False)[0]
    return guessed or "application/octet-stream"


def _decode_base64_bytes(value: object) -> bytes | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return base64.b64decode("".join(value.split()), validate=True)
    except (ValueError, binascii.Error):
        return None


def _filename_from_header(disposition: str) -> str:
    match = _FILENAME_HEADER_RE.search(disposition or "")
    if not match:
        return ""
    return Path(unquote(match.group(1).strip().strip('"'))).name


def _suffix_from_bytes(content: bytes) -> str:
    if content.startswith(b"%PDF"):
        return ".pdf"
    if content[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if content.startswith(b"\x89PNG"):
        return ".png"
    if content[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tif"
    if content[:2] == b"PK":
        head = content[:4096]
        if b"word/" in head:
            return ".docx"
        if b"xl/" in head:
            return ".xlsx"
        if b"ppt/" in head:
            return ".pptx"
        return ".zip"
    if content.startswith(b"\xd0\xcf\x11\xe0"):
        return ".doc"
    return ""


def _filename_from_bytes(file_id: str, content: bytes, hinted: str) -> str:
    """1C often returns the card Description without extension; readers pick the parser by suffix."""
    name = Path(hinted).name if hinted else ""
    if name and Path(name).suffix:
        return name
    return f"{name or file_id}{_suffix_from_bytes(content) or '.bin'}"


def _parse_dtw_response(
    content: bytes,
    *,
    disposition: str = "",
) -> tuple[bytes | None, str]:
    hinted = _filename_from_header(disposition)
    stripped = content.lstrip()
    if stripped.startswith(b"{"):
        try:
            payload = json.loads(stripped.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if (
            isinstance(payload, dict)
            and "contentBase64" in payload
            and "fileName" in payload
        ):
            body = _decode_base64_bytes(payload.get("contentBase64"))
            name = Path(str(payload.get("fileName") or hinted)).name
            return body, name
    return content if content else None, hinted


def _http_auth() -> tuple[str, str] | None:
    from app.services.onec_tools import _odata_auth as _auth

    return _auth()


def _dtw_base_url() -> str:
    base = str(getattr(settings, "odata_base_url", "") or "").rstrip("/")
    if not base:
        raise ArtifactError("ODATA_BASE_URL not configured")
    marker = "/odata/standard.odata"
    if marker in base:
        return base.split(marker, 1)[0]
    if base.endswith("/odata"):
        return base[: -len("/odata")]
    return base


def http_bytes(url: str, timeout: float | None = None) -> tuple[int, bytes, str]:
    auth = _http_auth()
    if not auth:
        raise ArtifactError("1C HTTP credentials not configured")
    wait = float(timeout) if timeout is not None else _FILE_HTTP_TIMEOUT
    try:
        with httpx.Client(timeout=wait, auth=auth) as client:
            response = client.get(url)
    except httpx.TimeoutException as exc:
        raise ArtifactError(f"1C HTTP: нет ответа за {int(wait)} с") from exc
    disposition = str(response.headers.get("content-disposition") or "")
    return response.status_code, response.content or b"", disposition


def _cache_path(file_id: str, filename: str) -> Path:
    return artifact_cache_dir() / file_id / Path(filename).name


def cached_artifact_download(file_id: str) -> ArtifactDownload | None:
    normalized = str(file_id or "").strip()
    if not normalized or not _GUID_RE.match(normalized):
        return None
    folder = artifact_cache_dir() / normalized
    if not folder.is_dir():
        return None
    files = sorted(path for path in folder.iterdir() if path.is_file())
    if not files:
        return None
    path = files[0]
    try:
        content = path.read_bytes()
    except OSError:
        return None
    if not path.suffix:
        fixed = path.with_name(_filename_from_bytes(normalized, content, path.name))
        try:
            path = path.replace(fixed)
        except OSError:
            path = fixed if fixed.exists() else path
    return ArtifactDownload(
        file_id=normalized,
        filename=path.name,
        content_type=_guess_content_type(path.suffix, path.name),
        content=content,
        source_entity="",
        method="cache",
        saved_path=str(path),
    )


def _write_cached_bytes(file_id: str, filename: str, content: bytes) -> Path:
    path = _cache_path(file_id, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _onec_error_text(raw: bytes | None) -> str:
    text = (raw or b"")[:2000].decode("utf-8", errors="replace").lstrip("\ufeff")
    text = re.sub(r"^\{[^}]*\}:\s*", "", text.strip())
    return " ".join(text.split())[:300]


def _is_purged_file_error(raw: bytes | None) -> bool:
    return "помечен на удаление" in _onec_error_text(raw).casefold()


def _catalogs_to_try(hint: str) -> list[str]:
    name = str(hint or "").strip()
    catalogs = list(_ATTACHED_FILE_CATALOGS)
    if _FILE_CATALOG_RE.match(name):
        if name in catalogs:
            catalogs.remove(name)
        catalogs.insert(0, name)
    return catalogs


def _odata_attached_bytes(file_id: str, entity: str) -> tuple[bytes, str, str] | None:
    """Байты из справочника присоединённых файлов, если hs/dtw/files их не отдал."""
    from app.services.onec_tools import _odata_url

    if not str(getattr(settings, "odata_base_url", "") or "").strip():
        return None
    select = "Description,Расширение,ФайлХранилище_Base64Data"
    for catalog in _catalogs_to_try(entity):
        path = f"{catalog}(guid'{file_id}')?$format=json&$select={select}"
        try:
            status, raw, _disposition = http_bytes(_odata_url(path))
        except ArtifactError:
            return None
        if status != 200 or not raw:
            continue
        try:
            row = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(row, dict):
            continue
        content = _decode_base64_bytes(row.get("ФайлХранилище_Base64Data"))
        if not content:
            continue
        name = str(row.get("Description") or "").strip()
        extension = str(row.get("Расширение") or "").strip().lstrip(".")
        hinted = name
        if name and extension and not name.casefold().endswith(f".{extension.casefold()}"):
            hinted = f"{name}.{extension}"
        return content, hinted, catalog
    return None


def download_artifact_file(file_id: str, *, entity: str = "") -> ArtifactDownload:
    normalized = str(file_id or "").strip()
    if not normalized:
        raise ArtifactError("file_id required")
    if not _GUID_RE.match(normalized):
        raise ArtifactError("file_id must be a GUID")

    cached_hit = cached_artifact_download(normalized)
    if cached_hit is not None:
        return cached_hit

    url = f"{_dtw_base_url()}/hs/dtw/files/{normalized}"
    status, raw, disposition = http_bytes(url, timeout=_FILE_HTTP_TIMEOUT)
    if status >= 500 and not _is_purged_file_error(raw):
        time.sleep(1)
        status, raw, disposition = http_bytes(url, timeout=_FILE_HTTP_TIMEOUT)
    if status in {401, 402, 403}:
        raise ArtifactError(f"1C HTTP {status}: access denied")
    if status >= 500 and _is_purged_file_error(raw):
        raise ArtifactError(
            f"Файл удалён в 1С (помечен на удаление и очищен), скачать нельзя: {normalized}"
        )

    content: bytes | None = None
    hinted = ""
    method = "http"
    source_entity = ""
    http_error: ArtifactError | None = None
    if status == 404 or not raw:
        http_error = ArtifactError(f"1C file not found: {normalized}")
    elif status != 200:
        reason = _onec_error_text(raw)
        suffix = f" — {reason}" if reason else ""
        http_error = ArtifactError(f"1C HTTP {status}: could not download {normalized}{suffix}")
    else:
        content, hinted = _parse_dtw_response(raw, disposition=disposition)
        if content is None:
            http_error = ArtifactError(f"Could not read 1C file bytes: {normalized}")

    if content is None:
        stored = _odata_attached_bytes(normalized, entity)
        if stored is None:
            raise http_error or ArtifactError(f"Could not read 1C file bytes: {normalized}")
        content, hinted, source_entity = stored
        method = "odata"

    filename = _filename_from_bytes(normalized, content, hinted)
    content_type = _guess_content_type(Path(filename).suffix, filename)
    saved = _write_cached_bytes(normalized, filename, content)
    return ArtifactDownload(
        file_id=normalized,
        filename=filename,
        content_type=content_type,
        content=content,
        source_entity=source_entity,
        method=method,
        saved_path=str(saved),
    )


def load_artifact_file(file_id: str, *, entity: str = "") -> ArtifactDownload:
    cached = cached_artifact_download(file_id)
    if cached is not None:
        return cached
    return download_artifact_file(file_id, entity=entity)


def _payload_from_download(artifact: ArtifactDownload) -> dict[str, Any]:
    size = len(artifact.content)
    result: dict[str, Any] = {
        "summary": (
            f"1C file downloaded: {artifact.filename} ({size} bytes, {artifact.method})"
        ),
        "file_id": artifact.file_id,
        "filename": artifact.filename,
        "content_type": artifact.content_type,
        "size": size,
        "source_entity": artifact.source_entity,
        "method": artifact.method,
        "saved_path": artifact.saved_path,
        "file": artifact.saved_path,
        "path": artifact.saved_path,
        "source": "http",
    }
    if size <= _INLINE_BASE64_LIMIT:
        result["content_base64"] = base64.b64encode(artifact.content).decode("ascii")
    else:
        result["content_omitted"] = True
        result["summary"] += " (inline bytes omitted, see saved_path)"
    return result


def handle_download_artifact(args: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = args if isinstance(args, dict) else {}
    file_id = str(
        payload.get("file_id")
        or payload.get("file_ref_key")
        or payload.get("Ref_Key")
        or ""
    ).strip()
    if not file_id:
        raise ArtifactError("file_id required (GUID from action=files)")
    artifact = load_artifact_file(
        file_id,
        entity=str(payload.get("entity") or "").strip(),
    )
    return _payload_from_download(artifact)


def stub_download_artifact(args: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = args if isinstance(args, dict) else {}
    file_id = str(payload.get("file_id") or payload.get("file_ref_key") or "").strip()
    name = str(payload.get("filename") or "stub-artifact.txt")
    content = b"stub 1C attachment"
    fake_id = file_id or "00000000-0000-0000-0000-000000000001"
    saved = _write_cached_bytes(fake_id, name, content)
    artifact = ArtifactDownload(
        file_id=fake_id,
        filename=name,
        content_type="text/plain",
        content=content,
        source_entity=ASSIGNMENT_FILES_ENTITY,
        method="stub",
        saved_path=str(saved),
    )
    result = _payload_from_download(artifact)
    result["source"] = "stub"
    result["summary"] = f"stub 1C file: {name}"
    return result
