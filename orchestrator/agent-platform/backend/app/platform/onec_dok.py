"""HTTP документооборота для чат-бота 1С.

Сервис ДО отвечает под служебной учёткой. Один вход принимает любой объект и любой
читающий инструмент: сначала check_access для этого объекта, затем в ответе остаются
только строки, которые проверка пускает. Список видов документов здесь не ведётся.
Каталог присоединённых файлов берётся из объекта: связь *ПрисоединенныеФайлы или
соглашение 1С «{объект}ПрисоединенныеФайлы».
"""

from __future__ import annotations

import base64
import re
from typing import Any

import httpx

from app.config import settings
from app.tools.constructor_session import _given_token

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_WRITE_TOOL = re.compile(r"write|create|post|patch|delete|rework|update|probe|sql|attach|action", re.IGNORECASE)
_PERSON_KEY = re.compile(r"ответствен|исполнител|проверяющ|автор|подготовил|performer|author|executor", re.IGNORECASE)
_STAMP_KEY = re.compile(r"гриф|stamp", re.IGNORECASE)
_OWNER_KEY = re.compile(r"владелецфайла|ownerfile|fileowner", re.IGNORECASE)
_FILES_SUFFIX = "присоединенныефайлы"
_IDENTITY = frozenset(
    {
        "fio",
        "user_fio",
        "access_token",
        "jwt",
        "token",
        "password",
        "erp_password",
        "erp_login",
        "username",
        "login",
        "user_ref",
    }
)
_NOTE_KEPT = (
    "В ответе HTTP только то, что проверка прав оставляет этому пользователю: "
    "его карточки, его значения групп доступа и открытые грифы."
)
_NOTE_EMPTY = "Сервис не пометил строки этого пользователя, поэтому список не отдан."
_NOTE_OPEN = "Ограничения карточки и групп доступа на этот объект нет, ответ HTTP отдан целиком."


class DokError(RuntimeError):
    pass


def _person(value: str) -> str:
    return " ".join(str(value or "").lower().replace("ё", "е").split())


def _initials(key: str) -> tuple[str, list[str]] | None:
    parts = key.split()
    if len(parts) < 2 or "." not in " ".join(parts[1:]):
        return None
    letters = [chunk[0] for chunk in " ".join(parts[1:]).replace(".", " ").split() if chunk]
    if not letters:
        return None
    return parts[0], letters


def same_person(actor: str, candidate: str) -> bool:
    """ФИО целиком или с инициалами. Любой объект, где HTTP прислал имя человека."""
    left = _person(actor)
    right = _person(candidate)
    if not left or not right:
        return False
    if left == right:
        return True
    left_parts = left.split()
    right_parts = right.split()
    if len(left_parts) >= 2 and len(right_parts) >= 2 and left_parts[0] == right_parts[0] and left_parts[1] == right_parts[1]:
        return True
    for key, other in ((left, right_parts), (right, left_parts)):
        parsed = _initials(key)
        if not parsed or len(other) < 2 or parsed[0] != other[0]:
            continue
        names = other[1:]
        needed = min(len(parsed[1]), len(names))
        if needed and all(names[index].startswith(parsed[1][index]) for index in range(needed)):
            return True
    return False


def _cut_files_suffix(text: str) -> str:
    if not text.lower().endswith(_FILES_SUFFIX):
        return text
    return text[: len(text) - len(_FILES_SUFFIX)]


def card_object(object_name: str) -> str:
    """Документ, чью карточку проверяем. Каталог файлов сводится к своему владельцу."""
    text = " ".join(str(object_name or "").split())
    if not text.lower().endswith(_FILES_SUFFIX):
        return text
    stem = _cut_files_suffix(text)
    lowered = stem.lower()
    if lowered.startswith("catalog_"):
        return "Document_" + stem[len("Catalog_") :]
    if lowered.startswith("справочник."):
        return "Документ." + stem.split(".", 1)[1]
    return stem


def derived_files_catalog(object_name: str) -> str:
    """Соглашение 1С: к имени объекта дописывается ПрисоединенныеФайлы."""
    card = card_object(object_name)
    for prefix in ("Document_", "Catalog_", "Task_", "BusinessProcess_"):
        if card.startswith(prefix):
            stem = card[len(prefix) :]
            if stem.lower().endswith(_FILES_SUFFIX):
                return "Catalog_" + _cut_files_suffix(stem)
            return "Catalog_" + stem + "ПрисоединенныеФайлы"
    if "." in card:
        stem = card.split(".", 1)[1]
        if stem.lower().endswith(_FILES_SUFFIX):
            return "Catalog_" + _cut_files_suffix(stem)
        return "Catalog_" + stem + "ПрисоединенныеФайлы"
    return ""


def _describe_safe(name: str) -> dict[str, Any]:
    if not str(name or "").strip():
        return {}
    try:
        from app.platform.onec_odata import describe
    except Exception:
        return {}
    try:
        info = describe(name)
    except Exception:
        return {}
    return info if isinstance(info, dict) else {}


def files_catalog(object_name: str) -> str:
    """Каталог файлов объекта: связь в описании OData, иначе имя по соглашению 1С."""
    card = card_object(object_name)
    info = _describe_safe(card)
    for related in info.get("related_sets") or []:
        if _FILES_SUFFIX in str(related).lower():
            return str(related)
    named = str(info.get("name") or "")
    if _FILES_SUFFIX in named.lower():
        return named
    derived = derived_files_catalog(named or card or object_name)
    if not derived:
        raise DokError("У этого объекта не нашлось каталога присоединённых файлов.")
    return derived


def file_refusal(*, allowed: bool, reason: str, owner: str, ref: str) -> str:
    """Пустая строка — файл этой карточки можно отдать."""
    if not allowed:
        return reason or "Карточку открыть нельзя, файл тоже."
    if not _GUID.match(ref) or not _GUID.match(owner) or owner.lower() != ref.lower():
        return "Файл не принадлежит этой карточке."
    return ""


def _guid(value: str) -> str:
    text = str(value or "").strip()
    if _GUID.match(text) and not text.startswith("00000000-"):
        return text.lower()
    return ""


def _scalars(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, dict):
        found: list[str] = []
        for key in ("Ref_Key", "ref", "Description", "description", "Name", "name", "fio"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                found.append(item.strip())
        return found
    return []


def _person_keys(row: dict[str, Any], verdict: dict[str, Any]) -> list[str]:
    fields = [str(name) for name in (verdict.get("card_fields") or [])]
    keys: list[str] = []
    for key in fields + [str(name) for name in row]:
        if key in keys:
            continue
        if key in fields or _PERSON_KEY.search(key):
            keys.append(key)
    return keys


def _has_person(row: dict[str, Any], verdict: dict[str, Any] | None = None) -> bool:
    for key in _person_keys(row, verdict or {}):
        if key in row and _scalars(row.get(key)):
            return True
    return False


def _user_owns(row: dict[str, Any], verdict: dict[str, Any], fio: str) -> bool:
    actors = {_guid(str(item)) for item in (verdict.get("actor_refs") or [])}
    actors.discard("")
    for key in _person_keys(row, verdict):
        if key not in row:
            continue
        for text in _scalars(row.get(key)):
            found = _guid(text)
            if found and found in actors:
                return True
            if not found and fio and same_person(fio, text):
                return True
    return False


def _ref_of(row: dict[str, Any]) -> str:
    for key in ("Ref_Key", "ref", "id", "target_id"):
        found = _guid(str(row.get(key) or ""))
        if found:
            return found
    return ""


def _owner_ref(row: dict[str, Any]) -> str:
    for key, value in row.items():
        if not _OWNER_KEY.search(str(key)):
            continue
        for text in _scalars(value):
            found = _guid(text)
            if found:
                return found
    return ""


def _hidden_stamp(row: dict[str, Any], verdict: dict[str, Any]) -> bool:
    hidden = verdict.get("hidden_stamps") or []
    if not hidden:
        return False
    refs: set[str] = set()
    names: set[str] = set()
    for item in hidden:
        if isinstance(item, dict):
            refs.add(str(item.get("ref") or "").lower())
            names.add(str(item.get("name") or "").strip().lower())
        elif isinstance(item, str):
            refs.add(item.lower())
    refs.discard("")
    names.discard("")
    for key, value in row.items():
        if not _STAMP_KEY.search(str(key)):
            continue
        for text in _scalars(value):
            folded = text.lower()
            if folded in refs or folded in names:
                return True
    return False


def _all_guids(value: Any) -> set[str]:
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, str):
            guid = _guid(node)
            if guid:
                found.add(guid)
            return
        if isinstance(node, dict):
            for item in node.values():
                walk(item)
            return
        if isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return found


def record_visible(row: dict[str, Any], verdict: dict[str, Any], fio: str, *, ref: str = "") -> bool:
    """Строка HTTP остаётся, если проверка прав на объект её пускает.

    Поля человека ищутся по смыслу (ответственный, исполнитель, проверяющий, автор)
    и по card_fields вердикта. Чужая строка и строка без владельца при ограничении карточки не остаются.
    """
    if verdict.get("privileged"):
        return True
    if _hidden_stamp(row, verdict):
        return False
    asked = _guid(ref)
    own = _ref_of(row)
    owner = _owner_ref(row)
    if asked and (own == asked or owner == asked):
        return True
    if asked and own and own != asked and owner != asked:
        return False
    if _user_owns(row, verdict, fio):
        return True
    if str(row.get("role") or "").strip() == "delegate":
        return True
    if _has_person(row, verdict) or verdict.get("card_restricted"):
        return False
    if verdict.get("rls"):
        allowed = {_guid(str(item)) for item in (verdict.get("allowed_values") or [])}
        allowed.discard("")
        return bool(_all_guids(row) & allowed)
    return True


def _is_record_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _wrapper(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if not isinstance(value, (list, dict))}


def _top_records(payload: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    columns = [str(name) for name in payload.get("columns") or []] if isinstance(payload.get("columns"), list) else []
    for key, value in payload.items():
        if key == "columns" or not isinstance(value, list) or not value:
            continue
        if key == "rows" and columns:
            for row in value:
                record = _as_record(row, columns)
                if record is not None:
                    found.append(record)
            continue
        if all(isinstance(item, dict) for item in value):
            found.extend(value)
    return found


def _unscoped_dump(payload: dict[str, Any], ref: str) -> bool:
    """Список чужих ссылок без владельца: сервис не сузил ответ до запрошенной карточки."""
    asked = _guid(ref)
    rows = _top_records(payload)
    if not asked or not rows:
        return False
    linked = 0
    foreign = 0
    for row in rows:
        own = _ref_of(row)
        owner = _owner_ref(row)
        if owner == asked or own == asked:
            linked += 1
        elif own and own != asked:
            foreign += 1
    return foreign > 0 and linked == 0


def _rows_are_cards(payload: dict[str, Any], verdict: dict[str, Any]) -> bool:
    for key, value in payload.items():
        if key == "columns" or not isinstance(value, list) or not value:
            continue
        if not all(isinstance(item, dict) for item in value):
            continue
        if any(_has_person(item, verdict) or _ref_of(item) for item in value):
            return True
    rows = payload.get("rows")
    columns = payload.get("columns")
    if isinstance(columns, list) and isinstance(rows, list) and rows:
        names = [str(name) for name in columns]
        for row in rows:
            record = row if isinstance(row, dict) else {}
            if isinstance(row, list):
                record = {names[index]: row[index] if index < len(row) else "" for index in range(len(names))}
            if _has_person(record, verdict) or _ref_of(record):
                return True
    return False


def _strip_bytes(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_bytes(item) for key, item in value.items() if key != "content_base64"}
    if isinstance(value, list):
        return [_strip_bytes(item) for item in value]
    return value


def _drop_child(item: dict[str, Any], verdict: dict[str, Any], fio: str, parent: str) -> bool:
    """Внутри уже открытой карточки убираем чужой гриф, чужой файл и чужую вложенную карточку."""
    if verdict.get("privileged"):
        return False
    if _hidden_stamp(item, verdict):
        return True
    owner = _owner_ref(item)
    if owner and parent and owner != parent:
        return True
    if _has_person(item, verdict) and not record_visible(item, verdict, fio, ref=parent):
        return True
    return False


def _prune_card(value: Any, verdict: dict[str, Any], fio: str, parent: str) -> Any:
    if isinstance(value, list):
        if value and all(isinstance(item, dict) for item in value):
            kept = [
                _prune_card(item, verdict, fio, parent)
                for item in value
                if not _drop_child(item, verdict, fio, parent)
            ]
            return kept
        return [_prune_card(item, verdict, fio, parent) for item in value]
    if isinstance(value, dict):
        return {key: _prune_card(item, verdict, fio, parent) for key, item in value.items() if key != "content_base64"}
    return value


def _as_record(row: Any, columns: list[str]) -> dict[str, Any] | None:
    if isinstance(row, dict):
        return row
    if isinstance(row, list):
        return {columns[index]: row[index] if index < len(row) else "" for index in range(len(columns))}
    return None


def _keep_row(
    row: dict[str, Any],
    verdict: dict[str, Any],
    fio: str,
    *,
    ref: str,
    names_people: bool,
) -> bool:
    if not record_visible(row, verdict, fio, ref=ref):
        return False
    if (
        names_people
        and not _has_person(row, verdict)
        and not verdict.get("privileged")
        and not verdict.get("rls")
        and not verdict.get("card_restricted")
    ):
        asked = _guid(ref)
        return bool(asked) and (_ref_of(row) == asked or _owner_ref(row) == asked)
    return True


def _filter_records(
    rows: list[Any],
    verdict: dict[str, Any],
    fio: str,
    *,
    ref: str,
    columns: list[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    records = [record for row in rows if (record := _as_record(row, columns or [])) is not None]
    names_people = any(_has_person(row, verdict) for row in records)
    visible: list[dict[str, Any]] = []
    for row in records:
        if _keep_row(row, verdict, fio, ref=ref, names_people=names_people):
            visible.append(row)
    return visible, len(records) - len(visible)


def _table(records: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    columns: list[str] = []
    for row in records:
        for key, value in row.items():
            if key in columns or isinstance(value, (dict, list)):
                continue
            columns.append(str(key))
    rows: list[list[Any]] = []
    for row in records:
        rows.append(["" if isinstance(row.get(column), (dict, list)) or row.get(column) is None else row.get(column, "") for column in columns])
    return columns, rows


def _note(verdict: dict[str, Any], *, kept: int, withheld: int) -> str:
    if withheld and not kept:
        return _NOTE_EMPTY
    if withheld or verdict.get("card_restricted") or verdict.get("rls") or verdict.get("confidential"):
        return _NOTE_KEPT
    return _NOTE_OPEN


def _restricted(verdict: dict[str, Any]) -> bool:
    return bool(verdict.get("card_restricted") or verdict.get("rls"))


def _apply(payload: dict[str, Any], verdict: dict[str, Any], *, ref: str) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    fio = str(verdict.get("user") or "")
    wrapper = _wrapper(payload)
    own = _ref_of(wrapper)
    asked = _guid(ref)
    if asked and own and own != asked:
        return {"withheld": True}, [], 1
    card = not _unscoped_dump(payload, ref) and bool(
        own or _has_person(wrapper, verdict) or (asked and not _rows_are_cards(payload, verdict))
    )
    if card:
        if _hidden_stamp(wrapper, verdict) and not verdict.get("privileged"):
            return {"withheld": True}, [], 1
        if _has_person(wrapper, verdict) and not record_visible(wrapper, verdict, fio, ref=ref):
            return {"withheld": True}, [], 1
        if not asked and verdict.get("card_restricted") and not record_visible(wrapper, verdict, fio, ref=ref):
            return {"withheld": True}, [], 1
        parent = asked or own
        return _prune_card(payload, verdict, fio, parent), [wrapper], 0

    filtered: dict[str, Any] = {}
    kept: list[dict[str, Any]] = []
    withheld = 0
    primary = False
    columns = [str(name) for name in payload.get("columns") or []] if isinstance(payload.get("columns"), list) else []
    for key, value in payload.items():
        if key == "content_base64":
            continue
        if key == "columns":
            continue
        if key == "rows" and columns and isinstance(value, list):
            visible, dropped = _filter_records(value, verdict, fio, ref=ref, columns=columns)
            filtered["columns"] = columns
            filtered["rows"] = [[row.get(column, "") for column in columns] for row in visible]
            withheld += dropped
            if not primary or len(visible) > len(kept):
                kept = visible
                primary = True
            continue
        if _is_record_list(value):
            visible, dropped = _filter_records(value, verdict, fio, ref=ref)
            filtered[key] = [_strip_bytes(row) for row in visible]
            withheld += dropped
            if not primary or len(visible) > len(kept):
                kept = visible
                primary = True
            continue
        if _restricted(verdict) and isinstance(value, list):
            withheld += len(value)
            filtered[key] = []
            continue
        filtered[key] = value
    if isinstance(filtered.get("count"), int):
        filtered["count"] = len(kept)
    return filtered, kept, withheld


def _denied(verdict: dict[str, Any], fallback: str) -> dict[str, Any]:
    return {
        "allowed": False,
        "user": str(verdict.get("user") or ""),
        "reason": str(verdict.get("reason") or fallback),
        "columns": [],
        "rows": [],
        "count": 0,
        "result": {},
    }


def _tool_refusal(tool: str) -> str:
    if not tool.startswith("onec."):
        return "Читается только инструмент onec.*. Новое чтение передаётся его именем."
    if _WRITE_TOOL.search(tool):
        return "Запись, SQL и действия через чтение документооборота не выполняются."
    return ""


def _clean_arguments(arguments: dict[str, Any] | None) -> dict[str, Any]:
    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items() if str(key).lower() not in _IDENTITY}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    return walk(arguments or {})


def _invoke(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    token = _given_token()
    if not token:
        raise DokError("Нет сессии Оркестратора, поэтому документооборот недоступен.")
    base = settings.constructor_api_url.strip().rstrip("/")
    if not base:
        raise DokError("Не задан адрес Constructor, поэтому документооборот недоступен.")
    try:
        response = httpx.post(
            f"{base}/api/v1/tools/invoke",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            json={"tool": tool, "arguments": arguments},
            timeout=840.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise DokError("Документооборот не ответил.") from exc
    if response.status_code >= 400:
        detail = ""
        try:
            detail = str(response.json().get("detail") or "")
        except ValueError:
            detail = response.text[:300]
        raise DokError(detail or f"Документооборот ответил HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise DokError("Документооборот вернул не JSON.") from exc
    result = payload.get("result") if isinstance(payload, dict) else None
    if isinstance(result, list):
        return {"items": result}
    if not isinstance(result, dict):
        raise DokError("Документооборот вернул пустой ответ.")
    return result


def _answered(verdict: dict[str, Any], *, object_name: str, payload: dict[str, Any], ref: str) -> dict[str, Any]:
    filtered, records, withheld = _apply(payload, verdict, ref=ref)
    columns, rows = _table(records)
    kept = len(records)
    return {
        "allowed": True,
        "user": str(verdict.get("user") or ""),
        "object": object_name,
        "count": kept,
        "withheld": withheld,
        "note": _note(verdict, kept=kept, withheld=withheld),
        "result": filtered,
        "columns": columns,
        "rows": rows,
    }


def _file_owner(catalog: str, file_id: str) -> str:
    from app.platform.onec_odata import OneCODataError, query

    try:
        result = query(catalog, filter=f"Ref_Key eq guid'{file_id}'", select="ВладелецФайла_Key", max_rows=1)
    except OneCODataError as exc:
        raise DokError("Не удалось проверить, какому документу принадлежит файл.") from exc
    columns = [str(name) for name in result.get("columns") or []]
    found = result.get("rows") or []
    if not found or "ВладелецФайла_Key" not in columns:
        return ""
    return _guid(str(found[0][columns.index("ВладелецФайла_Key")] or ""))


def _file_bytes(file_id: str, filename: str, encoded: str) -> tuple[str, str]:
    if encoded:
        return filename or "file.bin", encoded
    token = _given_token()
    base = settings.constructor_api_url.strip().rstrip("/")
    try:
        response = httpx.get(
            f"{base}/api/v1/tools/onec-artifacts/{file_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=180.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise DokError("Не удалось скачать файл документооборота.") from exc
    if response.status_code >= 400 or not response.content:
        raise DokError("Не удалось скачать файл документооборота.")
    name = filename or response.headers.get("X-Constructor-Filename") or "file.bin"
    return name, base64.b64encode(response.content).decode("ascii")


def _read_file(verdict: dict[str, Any], *, object_name: str, ref: str, file_id: str) -> dict[str, Any]:
    card = str(ref or "").strip()
    attached = str(file_id or "").strip()
    if not _GUID.match(card) or not _GUID.match(attached):
        return _denied(verdict, "Нужны ref карточки и file_id файла, оба — GUID.")
    catalog = files_catalog(object_name)
    owner = _file_owner(catalog, attached)
    reason = file_refusal(allowed=True, reason=str(verdict.get("reason") or ""), owner=owner, ref=card)
    if reason:
        return _denied(verdict, reason) | {"reason": reason}
    downloaded = _invoke("onec.download_artifact", {"file_id": attached, "entity": catalog})
    filename, encoded = _file_bytes(attached, str(downloaded.get("filename") or ""), str(downloaded.get("content_base64") or ""))
    return {
        "allowed": True,
        "user": str(verdict.get("user") or ""),
        "object": card_object(object_name) or object_name,
        "catalog": catalog,
        "ref": card.lower(),
        "file_id": attached.lower(),
        "filename": filename,
        "content_base64": encoded,
    }


def http_read(
    *,
    object_name: str,
    ref: str = "",
    file_id: str = "",
    tool: str = "",
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Прочитать ДО по HTTP и оставить только то, что check_access пускает для object."""
    from app.platform.onec_rights import check_access

    tool_name = str(tool or "").strip()
    attached = str(file_id or "").strip()
    if tool_name:
        refusal = _tool_refusal(tool_name)
        if refusal:
            return _denied({}, refusal)
    if tool_name == "onec.download_artifact" and not _GUID.match(attached):
        return _denied({}, "Файл скачивается так: object, ref карточки и file_id.")
    if not tool_name and not attached:
        return _denied({}, "Нужен tool — читающий инструмент onec.* — или file_id файла этой карточки.")
    card = card_object(object_name)
    verdict = check_access(object_name=card, ref=str(ref or "").strip(), action="read")
    if not verdict.get("allowed"):
        return _denied(verdict, "Нет права на этот объект.")
    if attached:
        return _read_file(verdict, object_name=object_name, ref=str(ref or ""), file_id=attached)
    raw = _invoke(tool_name, _clean_arguments(arguments))
    return _answered(verdict, object_name=card or object_name, payload=raw, ref=str(ref or ""))
