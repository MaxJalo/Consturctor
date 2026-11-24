"""Успешные запуски агентов текущего пользователя: конструктор и платформа, любая конфигурация.

Тот же источник, что история Turbo-tester по сотруднику: public.agent_runs и turbotest.runs.
В список попадают только завершённые запуски с результатом, без ошибок и пропусков слота.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.services.agent_runs import effective_run_status

_PREVIEW = 500
_LIMIT = 40
_INTERNAL = re.compile(
    r"^(session\.json|\.?env|state\.json|run\.json|debug\.json|trace\.json|events\.json)$",
    re.IGNORECASE,
)

_CONSTRUCTOR = text(
    """
    SELECT
        r.id,
        r.workflow_id,
        coalesce(nullif(w.title, ''), 'ИИ-агент') AS agent_title,
        r.status,
        left(coalesce(r.answer, ''), :preview) AS answer,
        r.finished_at,
        r.started_at
    FROM agent_runs r
    LEFT JOIN workflows w ON w.id = r.workflow_id
    WHERE r.user_id = :user_id
      AND r.finished_at IS NOT NULL
    ORDER BY r.finished_at DESC
    LIMIT :limit
    """
)

_PLATFORM = text(
    """
    SELECT
        p.id::text AS id,
        coalesce(pw.id, '') AS workflow_id,
        coalesce(nullif(p.agent_title, ''), nullif(p.config_title, ''), 'ИИ-агент') AS agent_title,
        p.status,
        left(coalesce((
            SELECT e.body
            FROM turbotest.run_events e
            WHERE e.run_id = p.id AND e.type IN ('assistant', 'result', 'done') AND btrim(e.body) <> ''
            ORDER BY e.seq DESC
            LIMIT 1
        ), ''), :preview) AS answer,
        p.finished_at,
        p.created_at AS started_at
    FROM turbotest.runs p
    LEFT JOIN workflows pw ON pw.id = p.agent_id
    JOIN users u ON u.id = :user_id
    WHERE p.status = 'finished'
      AND coalesce(p.error, '') = ''
      AND (
        pw.user_id = :user_id
        OR lower(btrim(p.author)) = lower(btrim(u.fio))
      )
    ORDER BY p.finished_at DESC NULLS LAST
    LIMIT :limit
    """
)

_CONSTRUCTOR_FILES = text(
    """
    SELECT id, workflow_id, run_id, filename
    FROM workflow_files
    WHERE source = 'agent'
      AND run_id IN :run_ids
      AND coalesce(filename, '') <> ''
    ORDER BY created_at DESC
    """
).bindparams(bindparam("run_ids", expanding=True))

_PLATFORM_FILES = text(
    """
    SELECT run_id::text AS run_id, path
    FROM turbotest.run_files
    WHERE run_id::text IN :run_ids
      AND coalesce(skipped_reason, '') = ''
      AND body IS NOT NULL
      AND size_bytes > 0
    """
).bindparams(bindparam("run_ids", expanding=True))

_PLATFORM_FILE = text(
    """
    SELECT f.path, f.body
    FROM turbotest.run_files f
    JOIN turbotest.runs p ON p.id = f.run_id
    LEFT JOIN workflows pw ON pw.id = p.agent_id
    JOIN users u ON u.id = :user_id
    WHERE f.run_id = CAST(:run_id AS uuid)
      AND f.path = :path
      AND f.body IS NOT NULL
      AND (
        pw.user_id = :user_id
        OR lower(btrim(p.author)) = lower(btrim(u.fio))
      )
    """
)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or "")


def _visible_name(name: str) -> bool:
    base = (name or "").strip().replace("\\", "/").split("/")[-1]
    if not base or _INTERNAL.match(base):
        return False
    lower = base.lower()
    return bool(re.search(r"\.(docx|xlsx|xls|pdf|pptx|csv|md|txt|zip|html|htm|png|jpg|jpeg)$", lower))


def _preview(answer: str) -> str:
    text_value = " ".join((answer or "").split())
    if len(text_value) <= 220:
        return text_value
    return text_value[:220].rstrip() + "…"


def list_successful_results(db: Session, *, user_id: str) -> list[dict[str, Any]]:
    params = {"user_id": user_id, "preview": _PREVIEW, "limit": _LIMIT}
    constructor = [dict(row) for row in db.execute(_CONSTRUCTOR, params).mappings()]
    try:
        platform = [dict(row) for row in db.execute(_PLATFORM, params).mappings()]
    except Exception:
        db.rollback()
        platform = []

    items: list[dict[str, Any]] = []
    constructor_ids: list[str] = []
    platform_ids: list[str] = []
    for row in constructor:
        answer = str(row.get("answer") or "")
        if effective_run_status(str(row.get("status") or ""), answer) != "ok":
            continue
        run_id = str(row["id"])
        constructor_ids.append(run_id)
        items.append(
            {
                "id": run_id,
                "source": "constructor",
                "workflow_id": str(row.get("workflow_id") or ""),
                "agent_title": str(row.get("agent_title") or "ИИ-агент"),
                "result": _preview(answer),
                "finished_at": _iso(row.get("finished_at") or row.get("started_at")),
                "files": [],
            }
        )
    for row in platform:
        answer = str(row.get("answer") or "")
        if effective_run_status("ok", answer) != "ok":
            continue
        run_id = str(row["id"])
        platform_ids.append(run_id)
        items.append(
            {
                "id": run_id,
                "source": "platform",
                "workflow_id": str(row.get("workflow_id") or ""),
                "agent_title": str(row.get("agent_title") or "ИИ-агент"),
                "result": _preview(answer),
                "finished_at": _iso(row.get("finished_at") or row.get("started_at")),
                "files": [],
            }
        )

    files_by_run: dict[str, list[dict[str, str]]] = {}
    if constructor_ids:
        for row in db.execute(_CONSTRUCTOR_FILES, {"run_ids": constructor_ids}).mappings():
            name = str(row.get("filename") or "")
            if not _visible_name(name):
                continue
            run_id = str(row["run_id"])
            workflow_id = str(row["workflow_id"])
            file_id = str(row["id"])
            files_by_run.setdefault(run_id, []).append(
                {
                    "id": file_id,
                    "name": name,
                    "download_url": f"/api/v1/workflows/{workflow_id}/files/{file_id}/download",
                }
            )
    if platform_ids:
        try:
            for row in db.execute(_PLATFORM_FILES, {"run_ids": platform_ids}).mappings():
                path = str(row.get("path") or "")
                if not _visible_name(path):
                    continue
                run_id = str(row["run_id"])
                files_by_run.setdefault(run_id, []).append(
                    {
                        "id": path,
                        "name": path.replace("\\", "/").split("/")[-1],
                        "download_url": (
                            f"/api/v1/workflows/agent-results/platform/{run_id}/file"
                            f"?path={quote(path, safe='')}"
                        ),
                    }
                )
        except Exception:
            db.rollback()

    for item in items:
        item["files"] = files_by_run.get(item["id"], [])[:4]
    items.sort(key=lambda item: item["finished_at"], reverse=True)
    return items[:_LIMIT]


def platform_result_file(db: Session, *, user_id: str, run_id: str, path: str) -> tuple[str, bytes]:
    row = db.execute(_PLATFORM_FILE, {"user_id": user_id, "run_id": run_id, "path": path}).mappings().first()
    if row is None or not row.get("body"):
        raise LookupError("Файл не найден")
    name = str(row["path"]).replace("\\", "/").split("/")[-1] or "file"
    body = row["body"]
    return name, bytes(body)
