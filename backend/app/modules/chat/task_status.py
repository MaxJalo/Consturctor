"""Раз в десять минут сверяет поручения и задачи протоколов с 1С.

Опрашиваются только задачи, которые ещё не приняты. Отчёт исполнителя прячет
карточку в шапке и пишет в переписку зелёное «Выполнено» с его комментарием.
Возврат на доработку возвращает карточку в чат. Приёмка автора пишет карточку
«Принято» обоим и опрос прекращает. Та же сверка ставит на строке мероприятия
поручения «Отправлена», «Выполнена» и «Подтверждена»: форма 1С сама их не двигает.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.modules.chat.models import ChatMessage, ChatPeerTask
from app.modules.chat.peer_tasks import assignment_ref, iso_day, protocol_marker, protocol_ref, _push

logger = logging.getLogger(__name__)

FIRST_DELAY_S = 20
INTERVAL_S = 600
RETURNED_LABEL = "Возвращено на доработку"
_ACCEPTED = "принято проверяющим"
_REPORTED = {
    "исполнитель отчитался, ждёт проверки",
    "исполнитель отметил выполнение",
    "исполнитель отметил: не выполнено",
}
_DONE_LABELS = {
    "исполнитель отчитался, ждёт проверки",
    "исполнитель отметил выполнение",
}
_SENT_LABELS = _DONE_LABELS | {
    "исполнитель отметил: не выполнено",
    "возвращено на доработку",
    "у исполнителя, не выполнено",
    _ACCEPTED,
}
_LABEL_RANK = {
    _ACCEPTED: 5,
    "исполнитель отчитался, ждёт проверки": 4,
    "исполнитель отметил выполнение": 4,
    "исполнитель отметил: не выполнено": 3,
    "возвращено на доработку": 2,
    "у исполнителя, не выполнено": 1,
}
# Уже записанные в 1С флаги строки: (поручение, номер строки, отправлена, выполнена, подтверждена).
_reflected_measures: set[tuple[str, str, bool, bool, bool]] = set()


def chains_for_measure(chains: list[dict[str, Any]], fio: str, text: str) -> list[dict[str, Any]]:
    """Цепочки этого исполнителя по тексту мероприятия.

    Второе мероприятие того же поручения сюда не попадает: иначе отчёт по одной
    задаче становится «Выполнено» на другой, а общая открытая задача не даёт
    закрыть уже исполненную строку.
    """
    mine = performer_chains(chains, fio)
    matched = [chain for chain in mine if _measure_text(chain.get("text"), text)]
    if matched:
        return matched
    if len(mine) == 1:
        return mine
    return []


def performer_chains(chains: list[dict[str, Any]], fio: str) -> list[dict[str, Any]]:
    from app.tools.onec.dok_soap import person_names_match

    name = str(fio or "").strip()
    if not name:
        return []
    return [
        chain
        for chain in chains
        if person_names_match(name, str(chain.get("performer") or ""))
    ]


def classify_chains(chains: list[dict[str, Any]], fio: str) -> tuple[str, str]:
    """open / returned / reported / accepted / unknown и UID открытой задачи «Исполнить»."""
    from app.services.assignment_docflow_tasks import open_execution_id

    mine = performer_chains(chains, fio)
    if not mine:
        return "unknown", ""
    open_id = open_execution_id(mine, fio)
    if open_id:
        return "open", open_id
    labels = {str(chain.get("label") or "") for chain in mine}
    if "возвращено на доработку" in labels:
        return "returned", ""
    if labels and labels <= {_ACCEPTED}:
        return "accepted", ""
    if labels and labels <= _REPORTED:
        return "reported", ""
    return "unknown", ""


def apply_assignment_status(row: ChatPeerTask, chains: list[dict[str, Any]], fio: str) -> str:
    """Обновить строку чата. Пустая строка — видимых изменений нет."""
    action, task_id = classify_chains(chains, fio)
    if action == "unknown":
        return ""
    if action == "open":
        returned = any(int(chain.get("returns") or 0) > 0 for chain in performer_chains(chains, fio))
        label = RETURNED_LABEL if returned else ""
        changed = (
            not row.issued
            or row.done
            or row.closed
            or row.docflow_task_id != task_id
            or row.status_label != label
        )
        row.issued = True
        row.done = False
        row.closed = False
        row.docflow_task_id = task_id
        row.status_label = label
        for chain in performer_chains(chains, fio):
            due = iso_day(chain.get("due"))
            if chain.get("open_execute_task_id") and due and row.due != due:
                row.due = due
                changed = True
        return "open" if changed else ""
    if action == "returned":
        changed = row.done or row.closed or not row.issued or bool(row.docflow_task_id) or row.status_label != RETURNED_LABEL
        row.issued = True
        row.done = False
        row.closed = False
        row.docflow_task_id = ""
        row.status_label = RETURNED_LABEL
        return "returned" if changed else ""
    if action == "reported":
        changed = not row.done or not row.issued or bool(row.status_label)
        row.issued = True
        row.done = True
        row.status_label = ""
        return "reported" if changed else ""
    changed = not row.closed or not row.done
    row.closed = True
    row.done = True
    row.status_label = ""
    return "accepted" if changed else ""


def _fold_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def _text_match(left: Any, right: Any) -> bool:
    one, other = _fold_text(left), _fold_text(right)
    if not one or not other:
        return False
    if one == other:
        return True
    short, long = (one, other) if len(one) <= len(other) else (other, one)
    return len(short) >= 40 and long.startswith(short)


def chains_for_protocol_row(chains: list[dict[str, Any]], fio: str, text: str) -> list[dict[str, Any]]:
    """Цепочка пункта этого исполнителя. Чужой пункт того же протокола не подходит."""
    mine = performer_chains(chains, fio)
    matched = [chain for chain in mine if _text_match(chain.get("text"), text)]
    if matched:
        return matched
    if len(mine) == 1 and not _fold_text(mine[0].get("text")):
        return mine
    return []


def match_register(records: list[dict[str, Any]], source_key: str, text: str) -> dict[str, Any] | None:
    marker = protocol_marker(source_key)
    if marker:
        by_id = [
            record
            for record in records
            if str(record.get("id") or "").casefold() == marker.casefold()
        ]
        if by_id:
            return by_id[0]
        if marker.isdigit():
            by_point = [record for record in records if str(record.get("item") or "").strip() == marker]
            if len(by_point) == 1:
                return by_point[0]
    matched = [record for record in records if _text_match(record.get("text"), text)]
    return matched[0] if len(matched) == 1 else None


def apply_protocol_register(row: ChatPeerTask, record: dict[str, Any] | None) -> str:
    """Статус из регистра, когда в Документообороте этой задачи ещё нет."""
    if not record:
        return ""
    if record.get("confirmed"):
        changed = not row.closed or not row.done or bool(row.status_label)
        row.closed = True
        row.done = True
        row.status_label = ""
        return "accepted" if changed else ""
    if record.get("completed"):
        changed = not row.done or not row.issued or bool(row.status_label)
        row.issued = True
        row.done = True
        row.status_label = ""
        return "reported" if changed else ""
    label = RETURNED_LABEL if row.done or row.closed else ""
    changed = row.done or row.closed or not row.issued or (bool(label) and row.status_label != label)
    row.issued = True
    row.done = False
    row.closed = False
    if label:
        row.status_label = label
    if not changed:
        return ""
    return "returned" if label else "open"


def load_chains(refs: list[str]) -> tuple[dict[str, list[dict[str, Any]]], str]:
    from app.services.assignment_docflow_tasks import _session_rows, build_tasks

    by_ref, error = _session_rows({}, refs)
    if error:
        return {}, error
    return {ref: build_tasks(rows)[0] for ref, rows in by_ref.items()}, ""


def load_protocol_registers(refs: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Регистр задач протокола: выполнение и подтверждение, если процесса в ДО нет."""
    from app.services.meeting_protocol_write import read_task_register

    found: dict[str, list[dict[str, Any]]] = {}
    for ref in refs:
        try:
            rows = read_task_register(ref)
        except Exception as exc:  # noqa: BLE001
            logger.info("Регистр задач протокола %s не прочитан: %s", ref, str(exc)[:160])
            continue
        found[ref] = [
            {
                "id": str(row.get("ИдентификаторЗадачи") or "").strip(),
                "text": str(row.get("Задача") or "").strip(),
                "item": str(row.get("НомерПунктаПротокола") or "").strip(),
                "completed": row.get("Выполнена") is True,
                "confirmed": row.get("Подтверждена") is True,
            }
            for row in rows
            if isinstance(row, dict)
        ]
    return found


def returned_execute_id(chain: dict[str, Any]) -> str:
    """Проверка, которая вернула задачу. Пусто, если возврат уже не актуален."""
    label = str(chain.get("label") or "")
    returned_now = label == "возвращено на доработку" or (
        bool(chain.get("open_execute_task_id")) and int(chain.get("returns") or 0) > 0
    )
    if not returned_now:
        return ""
    history = chain.get("history") or []
    checks = [
        step
        for step in history
        if step.get("kind") == "check"
        and step.get("executed")
        and step.get("mark") == "ExecutedNegative"
        and str(step.get("task_id") or "").strip()
    ]
    if checks:
        return str(checks[-1]["task_id"])
    executed = [
        step
        for step in history
        if step.get("kind") == "execute" and step.get("executed") and str(step.get("task_id") or "").strip()
    ]
    return str(executed[-1]["task_id"]) if executed else ""


def _comment_in_task(root: Any, task_id: str) -> str:
    """checkComment не прямой реквизит карточки проверки: 1С кладёт его во вложенную задачу исполнения."""
    texts: list[str] = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "checkComment":
            continue
        text = " ".join((node.text or "").split())
        if text:
            texts.append(text)
    del task_id
    return texts[-1] if texts else ""


def load_check_comments(task_ids: list[str]) -> dict[str, str]:
    """Комментарий проверяющего. Список задач ДО его не отдаёт, он есть в карточке."""
    ids = list(dict.fromkeys(str(item).strip() for item in task_ids if str(item).strip()))
    if not ids:
        return {}
    try:
        from app.services.assignment_docflow_tasks import _service_login
        from app.tools.onec.dok_soap import execute_dm, load_config, xml_escape

        user, password = _service_login()
        if not user or not password:
            logger.info("Комментарий возврата не прочитан: нет служебного входа в Документооборот")
            return {}
        config = load_config(username=user, password=password)
        found: dict[str, str] = {}
        for task_id in ids:
            ids_xml = (
                "<dm:objectIds>"
                f"<dm:id>{xml_escape(task_id)}</dm:id>"
                "<dm:type>DMBusinessProcessTask</dm:type>"
                "</dm:objectIds>"
            )
            root = execute_dm(
                config,
                f'<dm:request xsi:type="dm:DMRetrieveRequest">{ids_xml}</dm:request>',
                timeout=float(config.timeout),
            )
            comment = _comment_in_task(root, task_id)
            if comment:
                found[task_id] = comment
        return found
    except Exception as exc:  # noqa: BLE001
        logger.info("Комментарий возврата не прочитан: %s", str(exc)[:200])
        return {}


def _quote_label(row: ChatPeerTask) -> str:
    title = "Протокол" if row.kind == "protocol" else "Поручение"
    number = f" {row.number}" if row.number else ""
    due = row.due or ""
    if len(due) >= 10 and due[4] == "-" and due[7] == "-":
        due_text = f"до {due[8:10]}.{due[5:7]}.{due[0:4]}"
    else:
        due_text = "без срока"
    return f"{title}{number} · {due_text}"[:160]


def reported_execute_step(chain: dict[str, Any]) -> dict[str, Any] | None:
    """Последний закрытый шаг «Исполнить», если исполнитель уже отчитался."""
    if str(chain.get("label") or "") not in _REPORTED:
        return None
    executed = [
        step
        for step in chain.get("history") or []
        if step.get("kind") == "execute"
        and step.get("executed")
        and str(step.get("task_id") or "").strip()
    ]
    return executed[-1] if executed else None


def _report_text(step: dict[str, Any], chain: dict[str, Any]) -> str:
    """Комментарий исполнения целиком. В шапке цепочки он обрезан до 600 знаков."""
    full = str(step.get("comment") or "").strip()
    if full:
        return full
    short = str(step.get("report") or chain.get("executor_report") or "").strip()
    return short or "Задача исполнена"


def _message_event(message: Any, row: ChatPeerTask) -> dict[str, Any]:
    from app.modules.chat.crypto import decrypt_text

    return {
        "type": "chat_message",
        "user_ids": [row.sender_user_id, row.recipient_user_id],
        "thread_id": message.thread_id,
        "message": {
            "id": message.id,
            "thread_id": message.thread_id,
            "sender_id": message.sender_id,
            "text": decrypt_text(message.text or ""),
            "client_id": message.client_id,
            "created_at": message.created_at.isoformat(),
            "reply_label": message.reply_label,
            "reply_text": message.reply_text,
            "reply_kind": message.reply_kind,
        },
    }


def _same_done_text(db: Session, row: ChatPeerTask, text: str) -> bool:
    """Карточка из чата уже содержит этот комментарий — вторую не пишем."""
    from app.modules.chat.crypto import decrypt_text
    from app.modules.chat.domain.threads import find_dm

    thread = find_dm(db, row.sender_user_id, row.recipient_user_id)
    if thread is None:
        return False
    folded = " ".join(text.casefold().split())
    if not folded:
        return False
    found = db.execute(
        select(ChatMessage).where(
            ChatMessage.thread_id == thread.id,
            ChatMessage.sender_id == row.recipient_user_id,
            ChatMessage.reply_kind == "done",
            ChatMessage.deleted_at.is_(None),
        )
    ).scalars()
    for message in found:
        if " ".join(decrypt_text(message.text or "").casefold().split()) == folded:
            return True
    return False


def post_done_messages(db: Session, row: ChatPeerTask, chains: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Исполнение в 1С — карточка «Выполнено» от исполнителя. Повтор того же шага не пишется.

    Тот же client_id ставит чат, когда задачу закрывают из переписки. Такой же
    текст в уже отправленной карточке тоже не дублируется.
    """
    from app.modules.chat.domain.messages import add_message, existing_by_client
    from app.modules.chat.domain.threads import find_dm, open_dm

    pending: list[tuple[str, str, str]] = []
    for chain in chains:
        step = reported_execute_step(chain)
        if not step:
            continue
        task_id = str(step["task_id"])
        client_id = f"done-{task_id}"[:64]
        if existing_by_client(db, client_id) is not None:
            continue
        comment = _report_text(step, chain)
        if _same_done_text(db, row, comment):
            continue
        pending.append((task_id, client_id, comment))
    if not pending or not row.sender_user_id or not row.recipient_user_id:
        return []
    thread = find_dm(db, row.sender_user_id, row.recipient_user_id) or open_dm(
        db, row.sender_user_id, row.recipient_user_id
    )
    events: list[dict[str, Any]] = []
    for _task_id, client_id, comment in pending:
        if existing_by_client(db, client_id) is not None:
            continue
        message = add_message(
            db,
            thread=thread,
            sender_id=row.recipient_user_id,
            text=comment,
            client_id=client_id,
            reply_label=_quote_label(row),
            reply_text=row.text,
            reply_kind="done",
        )
        events.append(_message_event(message, row))
    return events


def accepted_check_id(chain: dict[str, Any]) -> str:
    """Шаг проверки, которым автор принял исполнение. Пусто, если приёмки нет."""
    if str(chain.get("label") or "") != _ACCEPTED:
        return ""
    checks = [
        step
        for step in chain.get("history") or []
        if step.get("kind") == "check"
        and step.get("executed")
        and str(step.get("mark") or "") != "ExecutedNegative"
        and str(step.get("task_id") or "").strip()
    ]
    return str(checks[-1]["task_id"]) if checks else ""


def _acceptance_posted(db: Session, row: ChatPeerTask) -> bool:
    from app.modules.chat.domain.threads import find_dm

    thread = find_dm(db, row.sender_user_id, row.recipient_user_id)
    if thread is None:
        return False
    found = db.execute(
        select(ChatMessage).where(
            ChatMessage.thread_id == thread.id,
            ChatMessage.sender_id == row.sender_user_id,
            ChatMessage.reply_kind == "accepted",
            ChatMessage.reply_text == row.text,
            ChatMessage.deleted_at.is_(None),
        )
    ).scalars()
    number = (row.number or "").strip()
    for message in found:
        if number and number not in (message.reply_label or ""):
            continue
        return True
    return False


def post_accepted_messages(db: Session, row: ChatPeerTask, chains: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Приёмка автора — карточка «Принято» в переписке. Её видят оба, повтор не пишется."""
    from app.modules.chat.domain.messages import add_message, existing_by_client
    from app.modules.chat.domain.threads import find_dm, open_dm

    if not row.sender_user_id or not row.recipient_user_id or _acceptance_posted(db, row):
        return []
    ids = [accepted_check_id(chain) for chain in chains]
    ids = [item for item in ids if item] or [f"row-{row.id}"]
    pending = []
    for task_id in ids:
        client_id = f"accepted-{task_id}"[:64]
        if existing_by_client(db, client_id) is None:
            pending.append(client_id)
    if not pending:
        return []
    thread = find_dm(db, row.sender_user_id, row.recipient_user_id) or open_dm(
        db, row.sender_user_id, row.recipient_user_id
    )
    events: list[dict[str, Any]] = []
    for client_id in pending:
        if existing_by_client(db, client_id) is not None:
            continue
        message = add_message(
            db,
            thread=thread,
            sender_id=row.sender_user_id,
            text="Исполнение принято",
            client_id=client_id,
            reply_label=_quote_label(row),
            reply_text=row.text,
            reply_kind="accepted",
        )
        events.append(_message_event(message, row))
        break
    return events


def announce_recent_acceptances(db: Session) -> list[dict[str, Any]]:
    """Закрытые в прошлых сверках задачи: карточка «Принято», если в чате её ещё нет.

    Берём только те, по которым в последние две недели уже была карточка «Выполнено»,
    чтобы старые приёмки не высыпались в переписку пачкой.
    """
    from datetime import datetime, timedelta, timezone

    from app.modules.chat.domain.threads import find_dm

    cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    rows = list(
        db.execute(
            select(ChatPeerTask).where(
                ChatPeerTask.kind.in_(("assignment", "protocol")),
                ChatPeerTask.issued.is_(True),
                ChatPeerTask.closed.is_(True),
            )
        ).scalars().all()
    )
    events: list[dict[str, Any]] = []
    for row in rows:
        if _acceptance_posted(db, row):
            continue
        thread = find_dm(db, row.sender_user_id, row.recipient_user_id)
        if thread is None:
            continue
        done = db.execute(
            select(ChatMessage).where(
                ChatMessage.thread_id == thread.id,
                ChatMessage.reply_kind == "done",
                ChatMessage.reply_text == row.text,
                ChatMessage.deleted_at.is_(None),
                ChatMessage.created_at >= cutoff,
            )
        ).scalars().first()
        if done is None:
            continue
        if row.number and row.number not in (done.reply_label or ""):
            continue
        events.extend(post_accepted_messages(db, row, []))
    return events


def _author_ids(db: Session, author_user_id: str) -> set[str]:
    author_user_id = (author_user_id or "").strip()
    if not author_user_id:
        return set()
    found = {author_user_id}
    from app.models.user import AppUser

    user = db.get(AppUser, author_user_id)
    fio = str(getattr(user, "fio", "") or "").strip()
    if not fio:
        return found
    same = db.scalars(select(AppUser.id).where(AppUser.fio == fio)).all()
    found.update(str(item) for item in same if item)
    return found


def _statement_match(task_text: str, statement: str) -> bool:
    if _text_match(task_text, statement):
        return True
    one, other = _fold_text(task_text), _fold_text(statement)
    if not one or not other:
        return False
    short, long = (one, other) if len(one) <= len(other) else (other, one)
    return len(short) >= 12 and short in long


def _returned_peer_task(
    db: Session, author_ids: set[str], statement: str, performer_fio: str
) -> ChatPeerTask | None:
    if not author_ids:
        return None
    rows = list(
        db.scalars(
            select(ChatPeerTask).where(
                ChatPeerTask.sender_user_id.in_(author_ids),
                ChatPeerTask.closed.is_(False),
                ChatPeerTask.kind.in_(("assignment", "protocol")),
            )
        ).all()
    )
    folded = _fold_text(performer_fio)
    if folded and rows:
        from app.models.user import AppUser

        names = {
            user.id: str(user.fio or "")
            for user in db.scalars(
                select(AppUser).where(AppUser.id.in_({row.recipient_user_id for row in rows}))
            ).all()
        }
        narrowed = [
            row
            for row in rows
            if (name := _fold_text(names.get(row.recipient_user_id, "")))
            and (name == folded or name in folded or folded in name)
        ]
        if narrowed:
            rows = narrowed
    matched = [row for row in rows if _statement_match(row.text, statement)]
    if len(matched) == 1:
        return matched[0]
    done = [row for row in matched if row.done]
    if len(done) == 1:
        return done[0]
    if len(rows) == 1 and not _fold_text(statement):
        return rows[0]
    return None


def record_chat_return(
    db: Session,
    *,
    author_user_id: str,
    comment: str,
    check_task_id: str,
    statement: str = "",
    performer_fio: str = "",
    new_task_id: str = "",
    due: str = "",
) -> tuple[list[dict[str, Any]], tuple[str, str] | None]:
    """Карточка «Возврат» сразу после кнопки, не дожидаясь сверки с Документооборотом."""
    comment = " ".join((comment or "").split())
    check_task_id = (check_task_id or "").strip()
    if not comment or not check_task_id:
        return [], None
    row = _returned_peer_task(db, _author_ids(db, author_user_id), statement, performer_fio)
    if row is None:
        logger.info("Возврат %s не привязан к задаче чата", check_task_id)
        return [], None
    due_day = iso_day(due)
    if due_day:
        row.due = due_day
    row.issued = True
    row.done = False
    row.closed = False
    row.status_label = RETURNED_LABEL
    row.docflow_task_id = (new_task_id or "").strip()
    from app.modules.chat.domain.messages import add_message, existing_by_client
    from app.modules.chat.domain.threads import find_dm, open_dm

    client_id = f"rework-{check_task_id}"[:64]
    thread = find_dm(db, row.sender_user_id, row.recipient_user_id) or open_dm(
        db, row.sender_user_id, row.recipient_user_id
    )
    events: list[dict[str, Any]] = []
    if existing_by_client(db, client_id) is None:
        message = add_message(
            db,
            thread=thread,
            sender_id=row.sender_user_id,
            text=comment,
            client_id=client_id,
            reply_label=_quote_label(row),
            reply_text=row.text,
            reply_kind="return",
        )
        events.append(_message_event(message, row))
    return events, (row.recipient_user_id, row.sender_user_id)


def announce_chat_return(
    *,
    author_user_id: str,
    comment: str,
    check_task_id: str,
    statement: str = "",
    performer_fio: str = "",
    new_task_id: str = "",
    due: str = "",
) -> None:
    db = SessionLocal()
    try:
        events, users = record_chat_return(
            db,
            author_user_id=author_user_id,
            comment=comment,
            check_task_id=check_task_id,
            statement=statement,
            performer_fio=performer_fio,
            new_task_id=new_task_id,
            due=due,
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Возврат %s не записан в чат", check_task_id)
        return
    finally:
        db.close()
    if users:
        _push(*users)
    if not events:
        return
    from app.modules.chat.realtime import dispatch_event

    for event in events:
        dispatch_event(event)


def post_rework_messages(db: Session, row: ChatPeerTask, chains: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Возврат на доработку — сообщение автора в чат. Повтор той же проверки не пишется."""
    from app.modules.chat.crypto import decrypt_text
    from app.modules.chat.domain.messages import add_message, existing_by_client
    from app.modules.chat.domain.threads import find_dm, open_dm

    pending: list[tuple[str, str]] = []
    for chain in chains:
        task_id = returned_execute_id(chain)
        if not task_id:
            continue
        client_id = f"rework-{task_id}"[:64]
        if existing_by_client(db, client_id) is not None:
            continue
        pending.append((task_id, client_id))
    if not pending or not row.sender_user_id or not row.recipient_user_id:
        return []
    comments = load_check_comments([task_id for task_id, _client_id in pending])
    thread = find_dm(db, row.sender_user_id, row.recipient_user_id) or open_dm(
        db, row.sender_user_id, row.recipient_user_id
    )
    events: list[dict[str, Any]] = []
    for task_id, client_id in pending:
        comment = comments.get(task_id) or ""
        if not comment or existing_by_client(db, client_id) is not None:
            continue
        message = add_message(
            db,
            thread=thread,
            sender_id=row.sender_user_id,
            text=comment,
            client_id=client_id,
            reply_label=_quote_label(row),
            reply_text=row.text,
            reply_kind="return",
        )
        events.append(
            {
                "type": "chat_message",
                "user_ids": [row.sender_user_id, row.recipient_user_id],
                "thread_id": thread.id,
                "message": {
                    "id": message.id,
                    "thread_id": thread.id,
                    "sender_id": message.sender_id,
                    "text": decrypt_text(message.text or ""),
                    "client_id": message.client_id,
                    "created_at": message.created_at.isoformat(),
                    "reply_label": message.reply_label,
                    "reply_text": message.reply_text,
                    "reply_kind": message.reply_kind,
                },
            }
        )
    return events


def measure_line_no(source_key: str) -> str:
    parts = str(source_key or "").split(":")
    if len(parts) < 3 or parts[0] != "assignment":
        return ""
    number = parts[-1].strip()
    return number if number.isdigit() else ""


def measure_progress(label: str) -> dict[str, bool] | None:
    """Флаги строки мероприятия по стадии задачи в Документообороте."""
    if label not in _SENT_LABELS:
        return None
    return {
        "sent": True,
        "completed": label in _DONE_LABELS or label == _ACCEPTED,
        "confirmed": label == _ACCEPTED,
    }


def _measure_text(left: Any, right: Any) -> bool:
    one, other = _fold_text(left), _fold_text(right)
    if not one or not other:
        return False
    if one == other:
        return True
    short, long = (one, other) if len(one) <= len(other) else (other, one)
    return len(short) >= 20 and (long.startswith(short) or short in long)


def progress_for_measure(
    chains: list[dict[str, Any]], fio: str, text: str
) -> tuple[dict[str, bool] | None, str]:
    """Стадия мероприятия этого исполнителя и дата выполнения."""
    mine = performer_chains(chains, fio)
    matched = [chain for chain in mine if _measure_text(chain.get("text"), text)]
    chosen = matched or (mine if len(mine) == 1 else [])
    if not chosen:
        return None, ""
    chain = max(chosen, key=lambda item: _LABEL_RANK.get(str(item.get("label") or ""), 0))
    flags = measure_progress(str(chain.get("label") or ""))
    if flags is None:
        return None, ""
    day = str(chain.get("accepted_at") or "")[:10]
    if len(day) < 10:
        for step in reversed(chain.get("history") or []):
            if step.get("kind") == "execute" and step.get("executed") and step.get("end"):
                day = str(step.get("end") or "")[:10]
                break
    if len(day) < 10:
        from app.services.moscow_time import moscow_day

        day = moscow_day()
    return flags, day


def _queue_measure(
    batches: dict[str, list[dict[str, Any]]],
    ref: str,
    line: str,
    flags: dict[str, bool],
    done_on: str,
) -> None:
    signature = (ref, line, flags["sent"], flags["completed"], flags["confirmed"])
    if signature in _reflected_measures:
        return
    bucket = batches.setdefault(ref, [])
    bucket[:] = [item for item in bucket if item.get("line") != line]
    bucket.append({"line": line, "done_on": done_on, **flags, "_sig": signature})


def _reflect_measures(batches: dict[str, list[dict[str, Any]]]) -> None:
    if not batches:
        return
    from app.services.erp_assignments import apply_measure_flags

    for ref, changes in batches.items():
        try:
            apply_measure_flags(ref, changes)
        except Exception:  # noqa: BLE001
            logger.exception("Флаги мероприятия не записаны, поручение %s", ref)
            continue
        for change in changes:
            signature = change.get("_sig")
            if isinstance(signature, tuple):
                _reflected_measures.add(signature)


def _closed_assignment_flags(session: Session, batches: dict[str, list[dict[str, Any]]]) -> None:
    """Уже принятые в чате поручения тоже дописывают строку, если сверка закрыла её раньше записи флагов."""
    from app.services.moscow_time import moscow_day

    since = datetime.now(timezone.utc) - timedelta(days=14)
    rows = list(
        session.execute(
            select(ChatPeerTask)
            .where(ChatPeerTask.kind == "assignment", ChatPeerTask.closed.is_(True))
            .order_by(ChatPeerTask.created_at.desc())
            .limit(200)
        ).scalars().all()
    )
    today = moscow_day()
    queued = {(ref, str(item.get("line") or "")) for ref, items in batches.items() for item in items}
    for row in rows:
        created = row.created_at
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created < since:
                continue
        ref = assignment_ref(row.source_key)
        line = measure_line_no(row.source_key)
        if not ref or not line or (ref, line) in queued:
            continue
        _queue_measure(
            batches,
            ref,
            line,
            {"sent": True, "completed": True, "confirmed": True},
            today,
        )


def _row_ref(row: ChatPeerTask) -> str:
    if row.kind == "protocol":
        return protocol_ref(row.source_key)
    if row.kind == "assignment":
        return assignment_ref(row.source_key)
    return ""


def sync_open_assignment_tasks(db: Session | None = None) -> dict[str, int]:
    """Сверить незакрытые поручения и задачи протоколов. Принятые в 1С не опрашиваются."""
    own = db is None
    session = db or SessionLocal()
    stats = {"checked": 0, "open": 0, "returned": 0, "reported": 0, "accepted": 0}
    try:
        rows = list(
            session.execute(
                select(ChatPeerTask).where(
                    ChatPeerTask.kind.in_(("assignment", "protocol")),
                    ChatPeerTask.closed.is_(False),
                )
            ).scalars().all()
        )
        grouped: dict[str, list[ChatPeerTask]] = {}
        for row in rows:
            ref = _row_ref(row)
            if ref:
                grouped.setdefault(ref, []).append(row)
        if not grouped:
            closed_batches: dict[str, list[dict[str, Any]]] = {}
            _closed_assignment_flags(session, closed_batches)
            _reflect_measures(closed_batches)
            events = announce_recent_acceptances(session)
            if events:
                if own:
                    session.commit()
                else:
                    session.flush()
                from app.modules.chat.realtime import dispatch_event

                for event in events:
                    dispatch_event(event)
            elif own:
                session.rollback()
            return stats
        from app.models.user import AppUser

        user_ids = {row.recipient_user_id for bucket in grouped.values() for row in bucket}
        names = {
            user.id: str(user.fio or "").strip()
            for user in session.execute(select(AppUser).where(AppUser.id.in_(user_ids))).scalars().all()
        }
        query_refs = list(grouped)
        document_of: dict[str, str] = {}
        from app.services.assignment_docflow_tasks import task_subject_refs

        for ref, bucket in grouped.items():
            if not any(row.kind == "assignment" for row in bucket):
                continue
            number = next((str(row.number or "").strip() for row in bucket if str(row.number or "").strip()), "")
            for subject in task_subject_refs(ref, number):
                if subject.casefold() == ref.casefold():
                    continue
                document_of[subject] = ref
                query_refs.append(subject)
        chains_by_ref, error = load_chains(query_refs)
        for document, ref in document_of.items():
            extra = chains_by_ref.pop(document, [])
            if extra:
                chains_by_ref.setdefault(ref, []).extend(extra)
        if error:
            logger.info("Статусы задач чата не сверены: %s", error[:200])
            closed_batches = {}
            _closed_assignment_flags(session, closed_batches)
            _reflect_measures(closed_batches)
            events = announce_recent_acceptances(session)
            if events:
                if own:
                    session.commit()
                else:
                    session.flush()
                from app.modules.chat.realtime import dispatch_event

                for event in events:
                    dispatch_event(event)
            elif own:
                session.rollback()
            return stats
        protocol_refs = [
            ref
            for ref, bucket in grouped.items()
            if any(row.kind == "protocol" for row in bucket)
        ]
        registers = load_protocol_registers(protocol_refs) if protocol_refs else {}
        from app.services.assignment_docflow_tasks import remember_execution_task

        touched: set[tuple[str, str]] = set()
        events: list[dict[str, Any]] = []
        flag_batches: dict[str, list[dict[str, Any]]] = {}
        for ref, bucket in grouped.items():
            chains = chains_by_ref.get(ref) or []
            seen_assignments: set[str] = set()
            for row in bucket:
                fio = names.get(row.recipient_user_id, "")
                if row.kind == "assignment":
                    if fio and fio.casefold() not in seen_assignments:
                        seen_assignments.add(fio.casefold())
                        cached, task_id = classify_chains(chains, fio)
                        if cached != "unknown":
                            remember_execution_task(ref, fio, task_id if cached == "open" else "")
                    note_chains = chains_for_measure(chains, fio, row.text)
                    action = apply_assignment_status(row, note_chains, fio)
                    flags, done_on = progress_for_measure(note_chains, fio, row.text)
                    line_no = measure_line_no(row.source_key)
                    if flags and line_no:
                        _queue_measure(flag_batches, ref, line_no, flags, done_on)
                else:
                    matched = chains_for_protocol_row(chains, fio, row.text)
                    if matched:
                        action = apply_assignment_status(row, matched, fio)
                    else:
                        action = apply_protocol_register(
                            row, match_register(registers.get(ref) or [], row.source_key, row.text)
                        )
                    note_chains = matched
                events.extend(post_rework_messages(session, row, note_chains))
                events.extend(post_done_messages(session, row, note_chains))
                if action == "accepted":
                    events.extend(post_accepted_messages(session, row, note_chains))
                stats["checked"] += 1
                if not action:
                    continue
                stats[action] = stats.get(action, 0) + 1
                touched.add((row.recipient_user_id, row.sender_user_id))
        _closed_assignment_flags(session, flag_batches)
        _reflect_measures(flag_batches)
        events.extend(announce_recent_acceptances(session))
        if touched or events:
            if own:
                session.commit()
            else:
                session.flush()
            for recipient, sender in touched:
                _push(recipient, sender)
            if events:
                from app.modules.chat.realtime import dispatch_event

                for event in events:
                    dispatch_event(event)
        elif own:
            session.rollback()
        logger.info(
            "Задачи чата: проверено %s, снова открыто %s, на доработке %s, принято %s",
            stats["checked"],
            stats["open"] + stats["returned"],
            stats["returned"],
            stats["accepted"],
        )
        return stats
    except Exception:
        session.rollback()
        logger.exception("Статусы задач чата не сверены")
        return stats
    finally:
        if own:
            session.close()
