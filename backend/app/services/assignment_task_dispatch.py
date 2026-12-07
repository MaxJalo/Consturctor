"""Задачи «Исполнить» по мероприятиям нового поручения.

Карточка АСТ00 пишется в ERP. Исполнитель строки сам задачу в Документообороте
не получает: её выпускает процесс «Исполнение» по внутреннему документу.
Документ ДО создаётся до записи ERP с заранее выбранным GUID: поручение
получает тот же идентификатор, а «Связан с» (externalObject) пишется сразу при
создании — позже DMUpdate это поле не сохраняет. После записи карточка получает
номер, дату регистрации и DMAddObjectLink: вкладка «Документооборот» показывает
задачи. То же повторяется при отправке задач, в том числе из правки.
Если ДО отвечает «объект не найден», ищем карточку по номеру или создаём её и
связываем с поручением, иначе вкладка останется пустой при уже отправленных задачах.
Здесь — одна задача на мероприятие. Проверяющий берётся из строки:
от его имени уходит задача, и он же проверяет исполнение.
Пустой проверяющий оставляет прежнее: автор — вошедший, проверяет руководитель.
Ошибка отправки не отменяет уже записанную карточку. Проба CONSTRUCTOR_PROBE молчит.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

_PROCESS = "DMBusinessProcessPerformance"
_TARGET_TYPE = "DMInternalDocument"
_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_EMPTY_GUID = "00000000-0000-0000-0000-000000000000"
_LOOKUP_TIMEOUT = 60.0
_LAUNCH_TIMEOUT = 90.0


def _day(value: Any) -> str:
    text = str(value or "").strip()[:10]
    if len(text) < 10 or text.startswith("0001"):
        return ""
    return text


def task_priority(raw: Any) -> str:
    folded = str(raw or "").casefold().replace("ё", "е")
    if "крит" in folded or "высок" in folded:
        return "high"
    if "низк" in folded:
        return "low"
    return "normal"


def task_title(text: str, topic: str) -> str:
    first = (text or "").strip().split("\n", 1)[0].strip() or (topic or "").strip()
    return first[:150]


def _clip(value: Any, size: int = 180) -> str:
    text = " ".join(str(value or "").split())
    return text[:size].rstrip() + "…" if len(text) > size else text


def _guid(value: Any) -> str:
    key = str(value or "").strip()
    if not _GUID_RE.match(key) or key.casefold() == _EMPTY_GUID:
        return ""
    return key


def _line_person(raw: dict[str, Any], key_name: str, name_name: str) -> tuple[str, str]:
    """Ссылка на сотрудника и ФИО, если в поле уже имя, а не GUID."""
    key = _guid(raw.get(key_name))
    if key:
        return key, ""
    named = str(raw.get(name_name) or "").strip()
    raw_key = str(raw.get(key_name) or "").strip()
    if raw_key and raw_key.casefold() != _EMPTY_GUID and not _GUID_RE.match(raw_key):
        return "", named or raw_key
    return "", named


def _measures(body: dict[str, Any]) -> tuple[list[dict[str, str]], int]:
    """Строки с исполнителем и число мероприятий, где исполнитель не выбран."""
    topic = str(body.get("ОЧем") or "").strip()
    header_due = _day(body.get("СрокПолногоУстраненияНарушений"))
    ready: list[dict[str, str]] = []
    without = 0
    for raw in body.get("Поручения") or []:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("Мероприятие") or "").strip()
        if not text:
            continue
        key, fio = _line_person(raw, "ОтветственноеЛицо_Key", "executor")
        checker_key, checker_fio = _line_person(raw, "Проверяющий_Key", "checker")
        if not key and not fio:
            without += 1
            continue
        ready.append(
            {
                "line": str(raw.get("LineNumber") or "").strip(),
                "text": text,
                "key": key,
                "fio": fio,
                "checker_key": checker_key,
                "checker_fio": checker_fio,
                "due": _day(raw.get("СрокИсполнения")) or header_due,
                "priority": task_priority(raw.get("Приоритет")),
                "title": task_title(text, topic),
            }
        )
    return ready, without


def _password(args: dict[str, Any]) -> str:
    from app.services.docflow_task_action import _session_credentials

    return _session_credentials(args or {})[1]


def _open_config(args: dict[str, Any], actor_fio: str):
    from app.services.docflow_create import _config

    _actor, config = _config(args, actor_fio)
    return config


def _names(keys: list[str]) -> dict[str, str]:
    from app.services.erp_assignments import _user_names_by_keys

    return _user_names_by_keys(keys)


def _do_user(config: Any, fio: str) -> dict[str, str]:
    from app.services.docflow_create import _resolve_user

    return _resolve_user(config, fio)


def _participant_template(config: Any):
    from app.tools.onec.dok_create import open_task_ids_by_step, sample_performer

    ids = open_task_ids_by_step(r"^исполнить$")
    return sample_performer(config, _PROCESS, ids, timeout=_LOOKUP_TIMEOUT)


def _subject_opens(config: Any, ref_key: str) -> bool:
    """ДО открывает этот внутренний документ. Битая ссылка даёт «Объект не найден» и роняет Старт."""
    from app.tools.onec.dok_create import new_business_process, process_target_missing

    if not str(ref_key or "").strip():
        return False
    node = new_business_process(
        config,
        _PROCESS,
        {"id": ref_key, "type": _TARGET_TYPE},
        timeout=_LOOKUP_TIMEOUT,
    )
    return not process_target_missing(node)


def _stamp(when: str) -> str:
    text = (when or "").strip()
    if len(text) >= 19 and text[4] == "-" and "T" in text[:19]:
        try:
            return datetime.fromisoformat(text[:19]).strftime("%d.%m.%Y %H:%M:%S")
        except ValueError:
            pass
    from app.services.moscow_time import moscow_now

    return moscow_now().strftime("%d.%m.%Y %H:%M:%S")


def _card_title(number: str, topic: str, when: str = "") -> str:
    """Как у карточки, которую 1С показывает на вкладке «Документооборот»."""
    number = number.strip()
    if number:
        return f"Поручения (ТД) {number} от {_stamp(when)}"[:150]
    return topic.strip() or "Поручение"


def share_assignment_document(body: dict[str, Any], *, actor_fio: str, args: dict[str, Any] | None) -> str:
    """Карточка ДО до записи поручения. Её id становится Ref_Key, и 1С открывает форму поручения.

    GUID выбираем сами и сразу пишем «Связан с» на этот же id: после создания
    поле через SOAP уже не обновляется. Пустая строка — проба, нет пароля сеанса
    или ДО недоступен. Тогда поручение записывается как раньше, своим id.
    """
    from app.services.erp_assignments import is_probe_topic

    topic = str(body.get("ОЧем") or "")
    basis = str(body.get("Основание") or "")
    if is_probe_topic(topic) or is_probe_topic(basis):
        return ""
    if not _password(args or {}):
        return ""
    document_id = str(uuid.uuid1())
    try:
        config = _open_config(args or {}, actor_fio)
        from app.tools.onec.dok_create import create_internal_document

        created = create_internal_document(
            config,
            title=_card_title("", topic),
            summary=topic.strip() or "Поручение",
            timeout=_LOOKUP_TIMEOUT,
            document_id=document_id,
            assignment_id=document_id,
            assignment_title=_card_title("", topic),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Общая карточка поручения в ДО не создана: %s", exc)
        return ""
    actual_id = str(created.get("id") or "").strip()
    if not _GUID_RE.match(actual_id):
        logger.warning("ДО вернул не идентификатор карточки поручения: %s", actual_id)
        return ""
    if actual_id.casefold() != document_id.casefold():
        logger.warning(
            "ДО записал карточку %s вместо запрошенного %s — Ref_Key поручения может не совпасть",
            actual_id,
            document_id,
        )
    return actual_id


def settle_shared_assignment_document(
    document_id: str,
    *,
    actual_ref: str,
    number: str,
    topic: str,
    when: str = "",
    actor_fio: str,
    args: dict[str, Any] | None,
) -> None:
    """Подписывает карточку номером АСТ00 либо убирает её, если ERP сохранила другой id."""
    shared = str(document_id or "").strip()
    actual = str(actual_ref or "").strip()
    if not shared:
        return
    if actual.casefold() != shared.casefold():
        logger.error(
            "Поручение записано с идентификатором %s, карточка ДО %s останется помеченной на удаление",
            actual or "—",
            shared,
        )
        release_shared_assignment_document(shared, actor_fio=actor_fio, args=args)
        return
    if not number.strip():
        return
    try:
        config = _open_config(args or {}, actor_fio)
        _publish_assignment_card(
            config,
            shared,
            assignment_id=shared,
            number=number,
            topic=topic,
            when=when,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Поручение %s не связано с карточкой документооборота: %s", number, exc)


def release_shared_assignment_document(
    document_id: str,
    *,
    actor_fio: str,
    args: dict[str, Any] | None,
) -> None:
    shared = str(document_id or "").strip()
    if not shared:
        return
    try:
        config = _open_config(args or {}, actor_fio)
        from app.tools.onec.dok_create import discard_internal_document

        discard_internal_document(config, shared, timeout=_LOOKUP_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Лишняя карточка ДО %s не помечена на удаление: %s", shared, exc)


def _publish_assignment_card(
    config: Any,
    document_id: str,
    *,
    assignment_id: str,
    number: str,
    topic: str,
    when: str,
) -> None:
    """Карточка ДО после записи поручения: номер, дата и связь для вкладки.

    «Связан с» уже записан при создании карточки. Здесь — номер/дата и
    DMAddObjectLink для вкладки «Документооборот». Нужно при создании и при
    повторной отправке задач.
    """
    from app.tools.onec.dok_create import link_assignment_document, rename_internal_document

    shared = document_id.strip()
    owner = assignment_id.strip()
    if not shared or not owner:
        return
    title = _card_title(number, topic, when) if number.strip() and _registration_known(when) else ""
    try:
        rename_internal_document(
            config,
            shared,
            title=title,
            reg_number=number.strip(),
            timeout=_LOOKUP_TIMEOUT,
            assignment_id=owner,
            registered_at=when,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Карточка %s не подписана номером поручения %s: %s", shared, number or owner, exc)
    try:
        link_assignment_document(
            config,
            owner,
            shared,
            title=title or _card_title(number, topic, when),
            timeout=_LOOKUP_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Поручение %s не связано с карточкой %s: %s", number or owner, shared, exc)


def _registration_known(when: str) -> bool:
    text = (when or "").strip()
    return len(text) >= 19 and text[4] == "-" and ("T" in text[:19] or " " in text[:19])


def _remember_link(config: Any, assignment_id: str, document_id: str, title: str) -> None:
    from app.tools.onec.dok_create import link_assignment_document

    try:
        link_assignment_document(
            config,
            assignment_id,
            document_id,
            title=title,
            timeout=_LOOKUP_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Поручение %s не связано с карточкой ДО %s: %s",
            assignment_id,
            document_id,
            exc,
        )


def _subject_id(config: Any, ref_key: str, number: str, topic: str) -> str:
    """Предмет процесса: живая карточка ДО. Ссылку, которую ДО уже не открывает, не используем."""
    from app.tools.onec.dok_create import create_internal_document, find_internal_document

    if _subject_opens(config, ref_key):
        return ref_key
    title = _card_title(number, topic)
    found = find_internal_document(config, number.strip(), timeout=_LOOKUP_TIMEOUT) if number.strip() else None
    found_id = str((found or {}).get("id") or "").strip()
    if found_id and found_id.casefold() != ref_key.casefold() and _subject_opens(config, found_id):
        logger.info("Поручение %s: предмет ДО уже есть %s", number or ref_key, found_id)
        _remember_link(config, ref_key, found_id, title)
        return found_id
    created = create_internal_document(
        config,
        title=title,
        summary=topic.strip() or title,
        timeout=_LOOKUP_TIMEOUT,
        reg_number=number.strip(),
        assignment_id=ref_key.strip(),
        assignment_title=title,
    )
    created_id = str(created["id"])
    if not _subject_opens(config, created_id):
        raise RuntimeError("Документооборот не записал карточку поручения, процесс «Исполнение» не запущен")
    logger.info("Поручение %s: создан внутренний документ ДО %s", number or ref_key, created_id)
    _remember_link(config, ref_key, created_id, title)
    return created_id


def launch_measure(
    config: Any,
    *,
    ref_key: str,
    title: str,
    description: str,
    due: str,
    performer: dict[str, str],
    verifier: dict[str, str],
    template: Any,
    priority: str,
    author: dict[str, str] | None = None,
) -> dict[str, str]:
    """Один процесс «Исполнение» по поручению. Предмет — документ ДО, который ещё открывается."""
    from app.tools.onec.dok_create import (
        fill_process,
        launch_business_process,
        new_business_process,
        parse_due,
        process_target_missing,
    )

    due_at: datetime | None = parse_due(due) if due else None
    node = new_business_process(
        config,
        _PROCESS,
        {"id": ref_key, "type": _TARGET_TYPE},
        timeout=_LOOKUP_TIMEOUT,
    )
    if process_target_missing(node):
        raise RuntimeError("В Документообороте нет карточки поручения, процесс «Исполнение» не запущен")
    fill_process(
        node,
        _PROCESS,
        title=title,
        description=description,
        due=due_at,
        performers=[{"user": performer, "due": due_at, "note": description}],
        verifier=verifier,
        author=author,
        performer_template=template,
        priority=priority,
    )
    return launch_business_process(config, node, timeout=_LAUNCH_TIMEOUT)


def _summary(sent: list[str], failed: list[dict[str, str]], without: int) -> str:
    parts: list[str] = []
    if sent:
        parts.append("Задачи отправлены исполнителям: " + ", ".join(sent))
    if failed:
        bits = [f"{item.get('who') or 'мероприятие'} — {item.get('error') or 'ошибка'}" for item in failed]
        parts.append("Не отправлены: " + "; ".join(bits))
    if without and (sent or failed):
        parts.append(f"Без исполнителя: {without}")
    return ". ".join(parts)


def _empty() -> dict[str, Any]:
    return {"sent": [], "failed": [], "summary": "", "execution": []}


def dispatch_assignment_tasks(
    body: dict[str, Any],
    *,
    ref_key: str,
    number: str = "",
    actor_fio: str = "",
    args: dict[str, Any] | None = None,
    avoid_duplicates: bool = False,
) -> dict[str, Any]:
    """Запускает задачу ДО на каждое мероприятие с исполнителем. Карточку не меняет.

    avoid_duplicates — для повторной записи черновика: мероприятие, по которому
    у этого исполнителя уже есть задача с тем же текстом, второй раз не уходит.
    """
    try:
        return _dispatch(
            body,
            ref_key=ref_key,
            number=number,
            actor_fio=actor_fio,
            args=args or {},
            avoid_duplicates=avoid_duplicates,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Задачи по мероприятиям поручения не отправлены")
        return {
            "sent": [],
            "failed": [{"who": "", "error": _clip(exc)}],
            "summary": f"Задачи исполнителям не отправлены: {_clip(exc)}",
            "execution": [],
        }


def _fold_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def _bind_processes(ref_key: str, launched: list[dict[str, str]]) -> None:
    """Номер процесса на строке поручения: без него вкладка «Документооборот» пустая."""
    bindings = [
        {"line": item.get("line") or "", "text": item.get("text") or "", "process_id": item.get("process_id") or ""}
        for item in launched
        if item.get("process_id")
    ]
    if not bindings:
        return
    try:
        from app.services.erp_assignments import bind_measure_processes

        written = bind_measure_processes(ref_key, bindings)
        if written:
            logger.info("Поручение %s: в карточку записано процессов %s", ref_key, written)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Процесс не записан в карточку поручения %s: %s", ref_key, exc)


def _attach_task_ids(config: Any, subject_id: str, launched: list[dict[str, str]]) -> None:
    """Пока сессия запуска ещё жива, запомнить UID задачи «Исполнить»."""
    if not launched:
        return
    try:
        from app.tools.onec.dok_soap import open_tasks_for_target, person_names_match

        rows = open_tasks_for_target(config, subject_id, _TARGET_TYPE, timeout=_LOOKUP_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        logger.info("UID задач исполнения не прочитан: %s", exc)
        return
    used: set[str] = set()
    for item in launched:
        needle = _fold_text(item.get("text"))
        for row in rows:
            row_id = str(row.get("id") or "").strip()
            if not row_id or row_id in used or row.get("executed"):
                continue
            if "исполн" not in _fold_text(f"{row.get('step') or ''} {row.get('name') or ''}"):
                continue
            if not person_names_match(str(item.get("fio") or ""), str(row.get("performer") or "")):
                continue
            blob = _fold_text(f"{row.get('name') or ''} {row.get('description') or ''}")
            if needle and needle not in blob:
                continue
            item["task_id"] = row_id
            used.add(row_id)
            break


def _already_sent(existing: list[dict[str, Any]] | None, fio: str, text: str) -> bool:
    if not existing:
        return False
    from app.tools.onec.dok_soap import person_names_match

    needle = " ".join(text.casefold().replace("ё", "е").split())
    if not needle:
        return False
    for task in existing:
        if not person_names_match(fio, str(task.get("performer") or "")):
            continue
        blob = " ".join(str(task.get("text") or "").casefold().replace("ё", "е").split())
        if needle == blob or (len(needle) >= 12 and needle in blob):
            return True
    return False


def _existing_tasks(args: dict[str, Any], ref_key: str, number: str = "") -> list[dict[str, Any]] | None:
    from app.services.assignment_docflow_tasks import _session_rows, build_tasks, task_subject_refs

    subjects = task_subject_refs(ref_key, number)
    by_ref, error = _session_rows(
        {"fio": str(args.get("fio") or ""), "password": _password(args)},
        subjects,
    )
    if error:
        logger.info("Уже отправленные задачи %s не прочитаны: %s", ref_key, error[:200])
        return None
    tasks: list[dict[str, Any]] = []
    for subject in subjects:
        found, _other = build_tasks(by_ref.get(subject) or [])
        tasks.extend(found)
    return tasks


def _dispatch(
    body: dict[str, Any],
    *,
    ref_key: str,
    number: str,
    actor_fio: str,
    args: dict[str, Any],
    avoid_duplicates: bool,
) -> dict[str, Any]:
    from app.services.docflow_tasks import DocflowError
    from app.services.erp_assignments import is_probe_topic

    topic = str(body.get("ОЧем") or "")
    basis = str(body.get("Основание") or "")
    if is_probe_topic(topic) or is_probe_topic(basis):
        return _empty()
    measures, without = _measures(body)
    if not measures:
        return _empty()
    if not _GUID_RE.match(str(ref_key or "").strip()):
        return {
            "sent": [],
            "failed": [{"who": "", "error": "нет ссылки на поручение"}],
            "summary": "Задачи исполнителям не отправлены: 1С не вернула ссылку на поручение",
            "execution": [],
        }
    if not _password(args):
        return {
            "sent": [],
            "failed": [{"who": "", "error": "нет пароля сеанса 1С"}],
            "summary": "Задачи исполнителям не отправлены: нет пароля сеанса 1С",
            "execution": [],
        }
    try:
        config = _open_config(args, actor_fio)
    except (DocflowError, RuntimeError, ValueError, OSError) as exc:
        return {
            "sent": [],
            "failed": [{"who": "", "error": _clip(exc)}],
            "summary": f"Задачи исполнителям не отправлены: {_clip(exc)}",
            "execution": [],
        }
    keys = [item["key"] for item in measures if item["key"]]
    keys.extend(item["checker_key"] for item in measures if item["checker_key"])
    customer_key = _guid(body.get("Руководитель_Key"))
    if customer_key:
        keys.append(customer_key)
    try:
        names = _names(keys) if keys else {}
    except Exception as exc:  # noqa: BLE001
        logger.exception("ФИО исполнителей поручения не прочитаны")
        return {
            "sent": [],
            "failed": [{"who": "", "error": _clip(exc)}],
            "summary": f"Задачи исполнителям не отправлены: {_clip(exc)}",
            "execution": [],
        }
    for item in measures:
        if not item["fio"] and item["key"]:
            item["fio"] = str(names.get(item["key"]) or "").strip()
        if not item["checker_fio"] and item["checker_key"]:
            item["checker_fio"] = str(names.get(item["checker_key"]) or "").strip()
    fallback_fio = str(names.get(customer_key) or "").strip() or actor_fio.strip()
    users = _users(config, fallback_fio, measures)
    template = None
    try:
        template = _participant_template(config)
    except (DocflowError, RuntimeError, ValueError, OSError) as exc:
        logger.info("Образец участника исполнения не прочитан: %s", exc)
    actor = actor_fio.strip()
    fallback = users.get(fallback_fio)
    if fallback is None and actor and actor != fallback_fio:
        try:
            fallback = _do_user(config, actor)
            users[actor] = fallback
        except (DocflowError, RuntimeError, ValueError, OSError) as exc:
            logger.info("Проверяющий %s не найден в ДО: %s", actor, exc)
            fallback = None
    try:
        subject_id = _subject_id(config, ref_key.strip(), number, topic)
    except (DocflowError, RuntimeError, ValueError, OSError) as exc:
        logger.warning("Предмет поручения в ДО не подготовлен: %s", exc)
        return {
            "sent": [],
            "failed": [{"who": "", "error": _clip(exc)}],
            "summary": f"Задачи исполнителям не отправлены: {_clip(exc)}",
            "execution": [],
        }
    _publish_assignment_card(
        config,
        subject_id,
        assignment_id=ref_key.strip(),
        number=number,
        topic=topic,
        when=str(body.get("Date") or ""),
    )
    sent: list[str] = []
    failed: list[dict[str, str]] = []
    launched: list[dict[str, str]] = []
    existing = _existing_tasks(args, ref_key.strip(), number) if avoid_duplicates else None
    from app.tools.onec.dok_soap import person_names_match

    head = " ".join(part for part in (number.strip(), topic.strip()) if part)
    for item in measures:
        fio = item["fio"]
        if not fio:
            failed.append({"who": item["text"][:80], "error": "у исполнителя нет ФИО в 1С"})
            continue
        performer = users.get(fio)
        if performer is None:
            failed.append({"who": fio, "error": "исполнитель не найден в документообороте"})
            continue
        if _already_sent(existing, fio, item["text"]):
            continue
        own_checker = item["checker_fio"]
        if item["checker_key"] and not own_checker:
            failed.append({"who": item["text"][:80], "error": "у проверяющего нет ФИО в 1С"})
            continue
        verifier = users.get(own_checker) if own_checker else fallback
        if verifier is None:
            failed.append(
                {
                    "who": own_checker or fallback_fio or fio,
                    "error": "проверяющий не найден в документообороте",
                }
            )
            continue
        description = item["text"]
        if head and head not in description:
            description = f"{description}\n\nПоручение {head}"
        try:
            started = launch_measure(
                config,
                ref_key=subject_id,
                title=item["title"],
                description=description,
                due=item["due"],
                performer=performer,
                verifier=verifier,
                template=template,
                priority=item["priority"],
                author=verifier if own_checker and not person_names_match(own_checker, actor) else None,
            )
        except (DocflowError, RuntimeError, ValueError, OSError) as exc:
            logger.warning("Задача мероприятия не запущена (%s): %s", fio, exc)
            failed.append({"who": fio, "error": _clip(exc)})
            continue
        if fio not in sent:
            sent.append(fio)
        launched.append(
            {
                "fio": fio,
                "text": item["text"],
                "line": item["line"],
                "process_id": str(started.get("id") or "").strip(),
                "task_id": "",
            }
        )
    _attach_task_ids(config, subject_id, launched)
    _bind_processes(ref_key, launched)
    if sent:
        logger.info("Поручение %s: задачи отправлены %s", number or topic, ", ".join(sent))
    return {
        "sent": sent,
        "failed": failed,
        "summary": _summary(sent, failed, without),
        "execution": launched,
    }


def _users(config: Any, verifier_fio: str, measures: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    from app.services.docflow_tasks import DocflowError

    found: dict[str, dict[str, str]] = {}
    names = [
        verifier_fio,
        *[item["fio"] for item in measures if item["fio"]],
        *[item["checker_fio"] for item in measures if item.get("checker_fio")],
    ]
    for fio in dict.fromkeys(name for name in names if name):
        try:
            found[fio] = _do_user(config, fio)
        except (DocflowError, RuntimeError, ValueError, OSError) as exc:
            logger.info("Сотрудник %s не найден в ДО: %s", fio, exc)
    return found


def release_assignment_task_cache(ref_key: str) -> None:
    from app.services.assignment_docflow_tasks import forget_execution_tasks

    forget_execution_tasks(ref_key)
