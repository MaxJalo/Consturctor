"""Локальные карточки СЭД через её API и запуск маршрута.

Сырой SQL не создаёт документы и задачи: он только убирает прежние строки,
которые были вставлены мимо модели маршрута, и ставит срок уже открытой задаче.
Срок маршрута всегда в будущем рабочем дне, поэтому для цветов на «Сегодня»
дата уже назначенной задачи сдвигается отдельно.
"""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
import urllib.error
import urllib.request

CONSTRUCTOR = "http://127.0.0.1:7812"
SED = "http://127.0.0.1:8080"
PETR = "A11ADEA24A5000000000000000000002"
ANNA = "A11ADEA24A5000000000000000000001"

CLEANUP = """
DELETE FROM step_tasks WHERE document_id IS NOT NULL;
DELETE FROM due_extension_requests;
DELETE FROM document_links;
DELETE FROM comments_reviews;
DELETE FROM paper_movements;
DELETE FROM document_tags;
DELETE FROM user_bookmarks;
DELETE FROM document_grants;
DELETE FROM files WHERE document_id IS NOT NULL;
DELETE FROM document_versions;
DELETE FROM route_steps WHERE route_id IN (SELECT id FROM routes WHERE document_id IS NOT NULL);
DELETE FROM routes WHERE document_id IS NOT NULL;
DELETE FROM outbox_events;
DELETE FROM control_reminders;
DELETE FROM acknowledgments;
DELETE FROM active_document_links;
DELETE FROM active_documents;
DELETE FROM material_stimulation_items;
DELETE FROM hr_people WHERE document_id IS NOT NULL;
UPDATE calendar_events SET protocol_document_id = NULL WHERE protocol_document_id IS NOT NULL;
DELETE FROM documents;
"""


def login(fio: str, password: str) -> str:
    body = json.dumps({"fio": fio, "password": password, "client": "orchestrator"}).encode()
    request = urllib.request.Request(
        f"{CONSTRUCTOR}/api/v1/auth/login",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.load(response)
    return str(payload["access_token"])


def call(method: str, url: str, token: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
        headers["Idempotency-Key"] = str(uuid.uuid4())
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()
        raise SystemExit(f"{method} {url} -> {exc.code} {detail}") from exc


def cleanup() -> None:
    subprocess.run(
        ["sudo", "-u", "postgres", "psql", "-d", "sed_db", "-v", "ON_ERROR_STOP=1"],
        input=CLEANUP,
        text=True,
        check=True,
    )


def shift_due(document_id: str, interval: str) -> None:
    sql = (
        "UPDATE step_tasks SET plan_due_at = now() + interval "
        f"'{interval}' WHERE document_id = '{document_id}'::uuid AND state = 'назначена';"
    )
    subprocess.run(
        ["sudo", "-u", "postgres", "psql", "-d", "sed_db", "-v", "ON_ERROR_STOP=1", "-c", sql],
        check=True,
        text=True,
    )


def create_and_start(token: str, payload: dict, assignee: str) -> str:
    document = call("POST", f"{SED}/v1/documents", token, payload)
    document_id = str(document["id"])
    steps = document.get("route_path") or []
    usable = [step for step in steps if step.get("condition_rule") != "skip_no_manager"]
    if not usable:
        raise SystemExit(f"у {payload['title']} нет шага без пропуска")
    chosen = usable[0]
    edited = call(
        "PUT",
        f"{SED}/v1/documents/{document_id}/route/steps",
        token,
        {
            "steps": [
                {
                    "step_id": chosen["step_id"],
                    "order_no": 1,
                    "kind": "approval",
                    "caption": "Согласование",
                    "due_days": chosen.get("due_days") or 2,
                    "assignee_role": "approver",
                    "assignee_user_id": assignee,
                    "is_blocking": True,
                }
            ]
        },
    )
    path = edited.get("route_path") or []
    if len(path) != 1 or path[0].get("assignee_user_id") != assignee:
        raise SystemExit(f"маршрут {payload['title']} не назначен: {path}")
    started = call("POST", f"{SED}/v1/documents/{document_id}/route", token, {"action": "start"})
    current = [step for step in started.get("route_path") or [] if step.get("stage_state") == "текущий"]
    if len(current) != 1 or current[0].get("assignee_user_id") != assignee:
        raise SystemExit(f"текущий шаг {payload['title']} не открыт: {started.get('route_path')}")
    return document_id


def main() -> None:
    cleanup()
    anna = login("Анна Де Армас", "anna")
    petr_docs = [
        (
            {
                "type_code": "договор",
                "title": "Согласовать договор поставки",
                "body": "Поставка металла для цеха.",
                "counterparty_name": "ООО МеталлСнаб",
                "counterparty_inn": "5001007329",
                "external_number": "Д-104",
                "external_date": "2026-12-01",
                "amount": 150000,
                "addressee_user_id": PETR,
                "addressee_department_code": "Продажи",
                "business_domain": "общий",
            },
            "-2 days",
        ),
        (
            {
                "type_code": "служебная_записка",
                "title": "Согласовать служебную записку",
                "body": "Прошу согласовать закупку комплектующих.",
                "addressee_user_id": PETR,
                "addressee_department_code": "Продажи",
                "business_domain": "общий",
            },
            "-1 days",
        ),
        (
            {
                "type_code": "приказ",
                "title": "Согласовать приказ",
                "body": "Приказ о графике отпусков отдела продаж.",
                "addressee_user_id": PETR,
                "addressee_department_code": "Продажи",
                "business_domain": "общий",
            },
            "10 days",
        ),
    ]
    for payload, interval in petr_docs:
        document_id = create_and_start(anna, payload, PETR)
        shift_due(document_id, interval)
        print("petr", payload["type_code"], document_id, interval)
    control_id = create_and_start(
        anna,
        {
            "type_code": "договор",
            "title": "Договор на обслуживание",
            "body": "Обслуживание оборудования склада.",
            "counterparty_name": "ООО СервисПлюс",
            "counterparty_inn": "7701234560",
            "external_number": "Д-220",
            "external_date": "2026-12-02",
            "amount": 48000,
            "addressee_user_id": PETR,
            "addressee_department_code": "Продажи",
            "business_domain": "общий",
        },
        ANNA,
    )
    shift_due(control_id, "10 days")
    print("control", control_id)
    petr = login("Пётр Соколов", "petr")
    for who, token in (("petr", petr), ("anna", anna)):
        today = call("GET", f"{CONSTRUCTOR}/api/v1/sed/today", token)
        summary = today.get("summary") or {}
        print(who, "ok", today.get("ok"), "me", summary.get("total_to_me"), "overdue", summary.get("overdue_count"), "control", summary.get("on_control"))
        for task in today.get("tasks") or []:
            if task.get("tab") == "to_me":
                print(" ", task.get("tone"), task.get("title"), task.get("plan_due_at"))


if __name__ == "__main__":
    try:
        main()
    except urllib.error.URLError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(1) from exc
