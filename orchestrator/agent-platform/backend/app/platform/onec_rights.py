"""Проверка прав текущего пользователя Оркестратора на задуманное действие в 1С.

Инструмент check_access. Сам данные не читает и не отрезает: агент спрашивает заранее,
можно ли читать или менять объект, и сам решает, выполнять ли запрос.
Профиль (роли через группы доступа и значения этих групп) отдаёт backend Constructor.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import settings
from app.tools.constructor_session import _given_token

logger = logging.getLogger(__name__)

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# Поля карточки, по которым форма решает, можно ли её открыть. Не привязано к одному документу.
_PARTICIPANT = re.compile(r"Ответствен|Исполнител|Проверяющ", re.IGNORECASE)
_STAMP_FIELD = "ГрифДоступа_Key"
_SECRET_STAMP = re.compile(r"конфиденц|секрет|тайн|дсп|служебного пользования", re.IGNORECASE)
_META = re.compile(
    r"(Документ|Справочник|РегистрСведений|РегистрНакопления|РегистрБухгалтерии|РегистрРасчета|"
    r"БизнесПроцесс|Задача|ПланВидовХарактеристик|ПланСчетов|ПланВидовРасчета|ПланОбмена|"
    r"Константа|ЖурналДокументов|Перечисление)\.([0-9A-Za-zА-Яа-яЁё_]+)"
)
_ODATA_TO_META = (
    ("DocumentJournal_", "ЖурналДокументов."),
    ("Document_", "Документ."),
    ("Catalog_", "Справочник."),
    ("InformationRegister_", "РегистрСведений."),
    ("AccumulationRegister_", "РегистрНакопления."),
    ("AccountingRegister_", "РегистрБухгалтерии."),
    ("CalculationRegister_", "РегистрРасчета."),
    ("BusinessProcess_", "БизнесПроцесс."),
    ("Task_", "Задача."),
    ("Constant_", "Константа."),
    ("ChartOfCharacteristicTypes_", "ПланВидовХарактеристик."),
    ("ChartOfAccounts_", "ПланСчетов."),
    ("ChartOfCalculationTypes_", "ПланВидовРасчета."),
    ("ExchangePlan_", "ПланОбмена."),
    ("Enum_", "Перечисление."),
)
_KIND_NAMES = frozenset(meta[:-1] for _prefix, meta in _ODATA_TO_META)


class RightsError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Rights:
    fio: str
    privileged: bool = False
    viewable: frozenset[str] = field(default_factory=frozenset)
    writable: frozenset[str] = field(default_factory=frozenset)
    rls_restricted: bool = False
    allowed_values: frozenset[str] = field(default_factory=frozenset)
    user_ref: str = ""
    person_ref: str = ""

    def allows(self, full_name: str, action: str) -> bool:
        if self.privileged:
            return True
        pool = self.writable if action == "write" else self.viewable
        return full_name in pool


_cache_lock = threading.Lock()
_cache: tuple[str, Rights] | None = None
_stamps: tuple[list[dict[str, str]], list[dict[str, str]]] | None = None


def clear_rights_cache() -> None:
    global _cache, _stamps
    with _cache_lock:
        _cache = None
        _stamps = None


def entity_candidates(resource: str) -> list[str]:
    """Имя набора OData → полные имена 1С. Табличная часть проверяется и сама, и через владельца."""
    name = str(resource or "").strip().lstrip("/").split("?", 1)[0]
    name = name.split("/", 1)[0].split("(", 1)[0]
    if not name:
        return []
    for prefix, meta in _ODATA_TO_META:
        if not name.startswith(prefix):
            continue
        rest = name[len(prefix) :]
        names = [f"{meta}{rest}"]
        if "_" in rest:
            parent, _child = rest.rsplit("_", 1)
            names.append(f"{meta}{parent}")
        return names
    return []


def metadata_names(query_text: str) -> list[str]:
    found: list[str] = []
    for kind, name in _META.findall(query_text or ""):
        full = f"{kind}.{name}"
        if full not in found:
            found.append(full)
    return found


def _object_group(object_name: str) -> tuple[str, list[str]]:
    """Подпись и имена метаданных, любое из которых даёт право на объект.

    Табличная часть разрешена и своей ролью, и ролью документа-владельца.
    """
    text = str(object_name or "").strip()
    kind, dot, rest = text.partition(".")
    if dot and kind in _KIND_NAMES and rest:
        return text, [f"{kind}.{rest.split('.')[0]}"]
    candidates = entity_candidates(text)
    if candidates:
        return text, candidates
    names = metadata_names(text)
    if names:
        return text, names
    return text, []


def intended_objects(object_name: str = "", query_text: str = "") -> list[tuple[str, list[str]]]:
    """Группы проверки: (что просил агент, какие имена 1С это покрывают)."""
    groups: list[tuple[str, list[str]]] = []
    if str(object_name or "").strip():
        groups.append(_object_group(object_name))
    for name in metadata_names(query_text):
        if not any(name in candidates for _label, candidates in groups):
            groups.append((name, [name]))
    return groups


def _rights_from_payload(payload: dict[str, Any]) -> Rights:
    def names(key: str) -> frozenset[str]:
        raw = payload.get(key)
        if not isinstance(raw, list):
            return frozenset()
        return frozenset(str(item).strip() for item in raw if str(item).strip())

    values = payload.get("allowed_values")
    allowed = (
        frozenset(str(item).strip().lower() for item in values if str(item).strip())
        if isinstance(values, list)
        else frozenset()
    )
    privileged = bool(payload.get("privileged"))
    return Rights(
        fio=str(payload.get("fio") or "").strip(),
        privileged=privileged,
        viewable=names("viewable"),
        writable=names("writable"),
        rls_restricted=bool(payload.get("rls_restricted")) and not privileged,
        allowed_values=allowed,
        user_ref=str(payload.get("user_ref") or "").strip(),
        person_ref=str(payload.get("person_ref") or "").strip(),
    )


def load_rights() -> Rights:
    """Профиль прав человека, чей JWT передал Оркестратор.

    Держится, пока этот человек сидит в Оркестраторе: новый вход меняет токен и профиль читается заново.
    """
    global _cache
    token = _given_token()
    if not token:
        raise RightsError("Нет сессии Оркестратора, поэтому права 1С проверить нельзя.")
    with _cache_lock:
        if _cache and _cache[0] == token:
            return _cache[1]
    base = settings.constructor_api_url.strip().rstrip("/")
    if not base:
        raise RightsError("Не задан адрес Constructor, поэтому права 1С проверить нельзя.")
    try:
        response = httpx.get(
            f"{base}/api/v1/auth/onec-access",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=60.0,
            trust_env=False,
        )
    except httpx.HTTPError as exc:
        raise RightsError("Не удалось получить права пользователя 1С.") from exc
    if response.status_code == 403:
        detail = ""
        try:
            detail = str(response.json().get("detail") or "")
        except ValueError:
            detail = ""
        raise RightsError(detail or "Нет прав на чтение данных 1С.")
    if response.status_code >= 400:
        raise RightsError("Не удалось получить права пользователя 1С.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RightsError("Не удалось получить права пользователя 1С.") from exc
    if not isinstance(payload, dict):
        raise RightsError("Не удалось получить права пользователя 1С.")
    rights = _rights_from_payload(payload)
    logger.info(
        "onec rights user=%s privileged=%s viewable=%s writable=%s rls=%s values=%s",
        rights.fio,
        rights.privileged,
        len(rights.viewable),
        len(rights.writable),
        rights.rls_restricted,
        len(rights.allowed_values),
    )
    with _cache_lock:
        _cache = (token, rights)
    return rights


def participant_fields(names: list[str]) -> list[str]:
    """Ссылки на человека, из-за которых форма может не открыть карточку."""
    found: list[str] = []
    for name in names:
        if name.endswith("_Key") and _PARTICIPANT.search(name) and name not in found:
            found.append(name)
    return found


def _actor_refs(rights: Rights) -> list[str]:
    found: list[str] = []
    for value in (rights.user_ref, rights.person_ref):
        text = str(value or "").strip().lower()
        if _GUID.match(text) and text not in found:
            found.append(text)
    return found


def _guid_values(payload: Any, fields: set[str]) -> set[str]:
    found: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                if key in fields and isinstance(value, str) and _GUID.match(value) and not value.startswith("00000000-"):
                    found.add(value.lower())
                elif isinstance(value, (dict, list)):
                    walk(value)
            return
        if isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(payload)
    return found


def _card_context(object_name: str, ref: str) -> tuple[list[str], set[str], bool]:
    """Поля-участники объекта и, если задан ref, их значения на этой карточке.

    Третий элемент — удалось ли прочитать карточку. Без ref чтение не нужно.
    """
    from urllib.parse import quote

    from app.platform.onec_odata import OneCODataError, _SAFE_PATH, _get, _timeout, base_url, describe

    try:
        info = describe(object_name)
    except OneCODataError:
        if ref:
            raise
        return [], set(), False
    entity = str(info.get("name") or "")
    sections: list[tuple[str, list[str]]] = [("", [item["name"] for item in info.get("fields") or []])]
    for related in info.get("related_sets") or []:
        if related.endswith("_RecordType"):
            continue
        try:
            child = describe(related)
        except OneCODataError:
            continue
        nav = related.removeprefix(f"{entity}_")
        sections.append((nav, [item["name"] for item in child.get("fields") or []]))
    fields: list[str] = []
    for _nav, names in sections:
        for name in participant_fields(names):
            if name not in fields:
                fields.append(name)
    if not fields or not ref:
        return fields, set(), not ref
    if not _GUID.match(ref):
        return fields, set(), False
    wanted = set(fields)
    values: set[str] = set()
    base = base_url()
    for nav, names in sections:
        if not participant_fields(names):
            continue
        path = f"{entity}(guid'{ref}')" + (f"/{nav}" if nav else "")
        url = f"{base}/{quote(path, safe=_SAFE_PATH)}?$format=json"
        response = _get(url, _timeout())
        if response.status_code >= 400:
            raise OneCODataError(f"OData не отдал карточку для проверки прав (HTTP {response.status_code}).")
        try:
            payload = response.json()
        except ValueError as exc:
            raise OneCODataError("OData вернул не JSON при проверке карточки.") from exc
        values |= _guid_values(payload, wanted)
    return fields, values, True


def _apply_card(verdict: dict[str, Any], rights: Rights, object_name: str, ref: str) -> dict[str, Any]:
    """Форма открывает карточку только участнику: ответственному, исполнителю или проверяющему."""
    if not verdict.get("allowed") or rights.privileged or not str(object_name or "").strip():
        return verdict
    try:
        fields, values, checked = _card_context(object_name, ref)
    except Exception:
        if str(ref or "").strip():
            verdict["allowed"] = False
            verdict["reason"] = "Не удалось проверить, можно ли открыть эту карточку."
        return verdict
    if not fields:
        return verdict
    actors = _actor_refs(rights)
    verdict["card_restricted"] = True
    verdict["card_fields"] = fields
    verdict["actor_refs"] = actors
    if not str(ref or "").strip():
        verdict["reason"] = (
            f"{verdict['reason']} Карточка открывается только если в полях {', '.join(fields)} "
            "указан текущий пользователь. Чужие карточки, их строки и файлы не читай; "
            "перед конкретной карточкой снова вызови check_access и передай её ref."
        ).strip()
        return verdict
    if not checked:
        verdict["allowed"] = False
        verdict["reason"] = "Не удалось проверить, можно ли открыть эту карточку."
        return verdict
    if not values:
        return verdict
    if not (set(actors) & values):
        verdict["allowed"] = False
        verdict["rls"] = False
        verdict["allowed_values"] = []
        verdict["reason"] = (
            "Карточку открыть нельзя: пользователь не указан ответственным, исполнителем или проверяющим. "
            "Строки и файлы этой карточки тоже не читай."
        )
        return verdict
    verdict["reason"] = "Карточку открыть можно: пользователь указан ответственным, исполнителем или проверяющим."
    return verdict


def _stamp_entity(object_name: str) -> str:
    """Набор, у которого есть гриф доступа: сам объект или документ-владелец табличной части."""
    from app.platform.onec_odata import OneCODataError, describe

    raw = str(object_name or "").strip().split("?", 1)[0].split("/", 1)[0].split("(", 1)[0]
    names = [raw]
    if raw.count("_") >= 2:
        names.append(raw.rsplit("_", 1)[0])
    for name in names:
        if not name:
            continue
        try:
            info = describe(name)
        except OneCODataError:
            continue
        fields = [item.get("name") for item in info.get("fields") or []]
        if _STAMP_FIELD in fields:
            return str(info.get("name") or name)
    return ""


def _access_stamps() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Грифы справочника: закрытые (конфиденциальные) и остальные."""
    global _stamps
    with _cache_lock:
        if _stamps is not None:
            return _stamps
    from app.platform.onec_odata import OneCODataError, query

    try:
        result = query("Catalog_ТД_ГрифыДоступа", select="Ref_Key,Description", max_rows=100)
    except OneCODataError as exc:
        raise RightsError("Не удалось проверить гриф доступа.") from exc
    columns = list(result.get("columns") or [])
    try:
        ref_at = columns.index("Ref_Key")
        name_at = columns.index("Description")
    except ValueError as exc:
        raise RightsError("Не удалось проверить гриф доступа.") from exc
    secret: list[dict[str, str]] = []
    visible: list[dict[str, str]] = []
    for row in result.get("rows") or []:
        ref = str(row[ref_at] or "").strip().lower()
        name = str(row[name_at] or "").strip()
        if not _GUID.match(ref) or not name:
            continue
        item = {"ref": ref, "name": name}
        if _SECRET_STAMP.search(name):
            secret.append(item)
        else:
            visible.append(item)
    loaded = (secret, visible)
    with _cache_lock:
        _stamps = loaded
    return loaded


def _stamp_of_card(entity: str, ref: str) -> str:
    """Гриф одной карточки. Пустая строка — гриф не заполнен."""
    from urllib.parse import quote

    from app.platform.onec_odata import OneCODataError, _SAFE_PATH, _get, _timeout, base_url

    if not _GUID.match(ref):
        raise RightsError("Не удалось проверить гриф доступа этой карточки.")
    base = base_url()
    if not base:
        raise RightsError("Не удалось проверить гриф доступа этой карточки.")
    url = f"{base}/{quote(entity, safe=_SAFE_PATH)}(guid'{ref}')?$format=json&$select={_STAMP_FIELD}"
    try:
        response = _get(url, _timeout())
    except OneCODataError as exc:
        raise RightsError("Не удалось проверить гриф доступа этой карточки.") from exc
    if response.status_code >= 400:
        raise RightsError("Не удалось проверить гриф доступа этой карточки.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RightsError("Не удалось проверить гриф доступа этой карточки.") from exc
    value = str((payload or {}).get(_STAMP_FIELD) or "").strip().lower()
    if _GUID.match(value) and not value.startswith("00000000-"):
        return value
    return ""


def _apply_confidentiality(
    verdict: dict[str, Any],
    rights: Rights,
    object_name: str,
    ref: str,
) -> dict[str, Any]:
    """Гриф «конфиденциально» форма не открывает без отдельного права. Полные права это обходят."""
    if not verdict.get("allowed") or rights.privileged:
        return verdict
    entity = _stamp_entity(object_name)
    if not entity:
        return verdict
    try:
        secret, visible = _access_stamps()
    except RightsError as exc:
        verdict["allowed"] = False
        verdict["reason"] = str(exc)
        return verdict
    if not secret:
        return verdict
    verdict["confidential"] = True
    verdict["hidden_stamps"] = secret
    verdict["visible_stamps"] = visible
    names = ", ".join(item["name"] for item in secret)
    secret_refs = {item["ref"] for item in secret}
    if not str(ref or "").strip():
        if not visible:
            verdict["allowed"] = False
            verdict["reason"] = f"Гриф «{names}» этому пользователю закрыт. Читать эти данные нельзя."
            return verdict
        keys = " or ".join(f"ГрифДоступа_Key eq guid'{item['ref']}'" for item in visible)
        verdict["reason"] = (
            f"{verdict['reason']} Гриф «{names}» этому пользователю закрыт. "
            f"В $filter оставь только открытые грифы: {keys}. "
            "Строки с закрытым грифом, их карточки и файлы не читай. "
            "Перед конкретной карточкой снова вызови check_access и передай ref."
        ).strip()
        return verdict
    try:
        stamp = _stamp_of_card(entity, ref)
    except RightsError as exc:
        verdict["allowed"] = False
        verdict["reason"] = str(exc)
        return verdict
    if stamp in secret_refs:
        verdict["allowed"] = False
        verdict["rls"] = False
        verdict["allowed_values"] = []
        verdict["reason"] = (
            f"Карточку открыть нельзя: гриф «{names}», у пользователя нет права на конфиденциальные данные. "
            "Строки и файлы этой карточки тоже не читай."
        )
    return verdict


def check_access(*, object_name: str = "", query_text: str = "", action: str = "read", ref: str = "") -> dict[str, Any]:
    """Можно ли текущему пользователю сделать это с объектом 1С.

    object_name — набор OData (Document_Х) или полное имя (Документ.Х).
    query_text — запрос 1С: проверяется каждый объект в тексте.
    ref — GUID конкретной карточки: тогда проверяется, указан ли пользователь
    ответственным, исполнителем или проверяющим.
    action — read или write.
    """
    action = (action or "read").strip().lower()
    if action not in {"read", "write"}:
        action = "read"
    groups = intended_objects(object_name, query_text)
    base = {
        "user": "",
        "action": action,
        "objects": [candidates[0] if candidates else label for label, candidates in groups],
        "allowed": False,
        "rls": False,
        "allowed_values": [],
        "reason": "",
    }
    if not groups:
        base["reason"] = (
            "Не указан объект 1С. Передай object (Document_Х или Документ.Х) или query с текстом запроса."
        )
        return base
    unknown = [label for label, candidates in groups if not candidates]
    if unknown:
        base["reason"] = f"Не удалось понять объект «{unknown[0]}». Укажи набор OData или полное имя 1С."
        return base
    try:
        rights = load_rights()
    except RightsError as exc:
        base["reason"] = str(exc)
        return base
    base["user"] = rights.fio
    verb = "изменения" if action == "write" else "чтения"
    denied = [label for label, candidates in groups if not any(rights.allows(name, action) for name in candidates)]
    if denied:
        base["reason"] = f"Нет права {verb} {denied[0]}."
        return base
    if rights.privileged:
        base["allowed"] = True
        base["privileged"] = True
        base["reason"] = "У пользователя полные права, ограничение по данным не действует."
        return base
    if rights.rls_restricted:
        values = sorted(rights.allowed_values)
        if not values:
            base["reason"] = (
                f"Право {verb} есть, но у групп доступа нет разрешённых значений: записи читать нельзя."
            )
            return base
        base["allowed"] = True
        base["rls"] = True
        base["allowed_values"] = values
        base["reason"] = (
            "Право есть только внутри значений групп доступа. "
            "В запрос добавь отбор по этим ссылкам и не показывай строки вне списка."
        )
        return _apply_confidentiality(_apply_card(base, rights, object_name, ref), rights, object_name, ref)
    base["allowed"] = True
    base["reason"] = f"Право {verb} есть, ограничение по значениям групп доступа не задано."
    return _apply_confidentiality(_apply_card(base, rights, object_name, ref), rights, object_name, ref)
