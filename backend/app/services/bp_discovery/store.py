"""Данные анализа процессов пользователя: строки в Postgres, файлы в storage/bp/<user_id>.

Конвейер и наблюдение работают со «снимком проекта» — словарём, как в исходном
приложении. Здесь этот словарь собирается из таблиц bp_* и после каждой правки
записывается обратно: меняются только строки, которые действительно изменились.
Роль проекта играет пользователь: project_id == user_id.
"""

from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import delete, select

from app.config import settings
from app.db.session import SessionLocal
from app.models.bp_discovery import BpDocument, BpProcess, BpRecording, BpWorkspace

from .schema import DOC_TYPES

LOG_MAX = 300

_DOC_COLUMNS = (
    "name", "text_file", "type", "type_auto", "title", "number", "summary", "chars",
    "pages", "vision", "status", "error", "analyzed", "extract_version",
)
_PROCESS_COLUMNS = (
    "code", "name", "category", "summary", "trigger", "result", "automation",
    "regulation_sections", "related_docs", "passport", "discovery",
)
_RECORDING_STATUS = {"recording": "recording", "done": "done"}


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _safe(user_id: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]+", "_", user_id)[:64] or "user"


def readable_name(name: str) -> str:
    """Имя из multipart иногда приходит как %D0%98… вместо кириллицы."""
    from urllib.parse import unquote

    text = Path(str(name or "")).name
    for _ in range(2):
        if "%" not in text:
            break
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    # Обрезанное посередине имя оставляет хвост из «�» и «%» перед расширением.
    path = Path(text)
    stem, suffix = path.stem, path.suffix
    stem = re.sub(r"[\ufffd%]+$", "", stem).rstrip(" _.-")
    return (stem + suffix) if stem else (text or "document")


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _release_discovery(disc: Any) -> bool:
    """После перезапуска: сеансы наблюдения и задания агента прерваны."""
    if not isinstance(disc, dict):
        return False
    changed = False
    for session in disc.get("sessions") or []:
        if session.get("status") == "recording":
            session["status"] = "interrupted"
            changed = True
    for question in disc.get("questions") or []:
        if question.get("status") in {"queued", "open", "asked", "demonstrating"}:
            pooled = question.get("status") == "asked" and question.get("kind") == "question"
            question["status"] = "waiting" if pooled else "skipped"
            question["skip_reason"] = "Сеанс прерван"
            changed = True
    for key, has in (
        ("gaps_status", disc.get("gaps")),
        ("model_status", disc.get("model")),
        ("instruction_status", disc.get("instruction")),
    ):
        if disc.get(key) == "running":
            disc[key] = "done" if has else ""
            changed = True
    return changed


class Store:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root or settings.bp_storage_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache: dict[str, dict[str, Any]] = {}
        # Последнее записанное состояние строк: пишем только изменившиеся.
        self._saved: dict[str, dict[str, str]] = {}

    # ----- paths -----

    def project_dir(self, project_id: str) -> Path:
        path = self.root / _safe(project_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def workspace_dir(self, project_id: str) -> Path:
        path = self.project_dir(project_id) / "workspace"
        (path / "docs").mkdir(parents=True, exist_ok=True)
        return path

    def originals_dir(self, project_id: str) -> Path:
        path = self.project_dir(project_id) / "originals"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def output_dir(self, project_id: str) -> Path:
        path = self.project_dir(project_id) / "output"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def recordings_dir(self, project_id: str) -> Path:
        path = self.project_dir(project_id) / "recordings"
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ----- profile of the signed-in user -----

    def set_profile(self, project_id: str, fio: str, position: str) -> None:
        fio = " ".join(str(fio or "").split())
        position = " ".join(str(position or "").split())
        with self.edit(project_id) as project:
            if fio:
                project["fio"] = fio
            if position:
                project["position"] = position

    def author(self, project_id: str) -> str:
        return str(self.get(project_id).get("fio") or "").strip() or "Сотрудник"

    # ----- load / save -----

    def get(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            if project_id not in self._cache:
                project = self._load(project_id)
                changed = False
                for doc in project["documents"]:
                    fixed = readable_name(doc.get("name") or "")
                    if fixed != (doc.get("name") or ""):
                        self._retitle(project_id, doc, fixed)
                        doc["name"] = fixed
                        changed = True
                    if doc.get("status") in {"analyzing", "extracting"}:
                        doc["status"] = "ready" if doc.get("analyzed") else ("extracted" if doc.get("chars") else "error")
                        if doc["status"] == "error":
                            doc["error"] = "Загрузка прервана перезапуском сервера"
                        changed = True
                for process in project["processes"]:
                    passport = process.get("passport") or {}
                    if passport.get("status") in {"running", "queued"}:
                        passport["status"] = "done" if passport.get("fields") else "empty"
                        changed = True
                    changed = _release_discovery(process.get("discovery")) or changed
                if project.get("status") == "analyzing":
                    project["status"] = "idle"
                    project["stage"] = ""
                    changed = True
                self._cache[project_id] = project
                if changed:
                    self._save(project)
            return self._cache[project_id]

    def _retitle(self, project_id: str, doc: dict[str, Any], name: str) -> None:
        path = self.workspace_dir(project_id) / str(doc.get("text_file") or "")
        if not path.is_file():
            return
        try:
            text = path.read_text(encoding="utf-8")
            head, sep, tail = text.partition("\n")
            if head.startswith("# "):
                path.write_text(f"# {name}\n{tail}" if sep else f"# {name}\n", encoding="utf-8")
        except OSError:
            return

    def snapshot(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self.get(project_id), ensure_ascii=False, default=str))

    @contextmanager
    def edit(self, project_id: str) -> Iterator[dict[str, Any]]:
        with self._lock:
            project = self.get(project_id)
            yield project
            self._save(project)

    def add_log(self, project_id: str, text: str, level: str = "info") -> dict[str, Any]:
        entry = {"time": now_iso(), "level": level, "text": text}
        with self.edit(project_id) as project:
            project["log"].append(entry)
            del project["log"][:-LOG_MAX]
        return entry

    def _load(self, project_id: str) -> dict[str, Any]:
        saved: dict[str, str] = {}
        with SessionLocal() as db:
            ws = db.get(BpWorkspace, project_id)
            docs = db.scalars(select(BpDocument).where(BpDocument.user_id == project_id).order_by(BpDocument.sort)).all()
            procs = db.scalars(select(BpProcess).where(BpProcess.user_id == project_id).order_by(BpProcess.sort)).all()
            project: dict[str, Any] = {
                "id": project_id,
                "name": "",
                "fio": ws.fio if ws else "",
                "position": ws.position if ws else "",
                "processes_position": ws.processes_position if ws else "",
                "processes_version": ws.processes_version if ws else 0,
                "processes_docs": ws.processes_docs if ws else "",
                "status": ws.status if ws else "idle",
                "stage": ws.stage if ws else "",
                "error": ws.error if ws else "",
                "log": list(ws.log or []) if ws else [],
                "documents": [],
                "processes": [],
            }
            if ws is not None:
                saved["ws"] = _dump(self._workspace_row(project))
            for row in docs:
                doc = {
                    "id": row.id,
                    "original": row.original_path,
                    **{key: getattr(row, key) for key in _DOC_COLUMNS},
                    **(row.extra or {}),
                }
                project["documents"].append(doc)
                saved[f"d:{row.id}"] = _dump(self._doc_row(doc, len(project["documents"]) - 1))
            for row in procs:
                process = {"id": row.id, **{key: getattr(row, key) for key in _PROCESS_COLUMNS}, **(row.extra or {})}
                process["passport"] = process.get("passport") or {"status": "empty", "fields": {}, "error": "", "updated": ""}
                project["processes"].append(process)
                saved[f"p:{row.id}"] = _dump(self._process_row(process, len(project["processes"]) - 1))
            for row in db.scalars(select(BpRecording).where(BpRecording.user_id == project_id)).all():
                saved[f"r:{row.id}"] = _dump(self._recording_columns(row))
        self._saved[project_id] = saved
        return project

    @staticmethod
    def _workspace_row(project: dict[str, Any]) -> dict[str, Any]:
        return {
            "fio": str(project.get("fio") or "")[:512],
            "position": str(project.get("position") or "")[:512],
            "processes_position": str(project.get("processes_position") or "")[:512],
            "processes_version": int(project.get("processes_version") or 0),
            "processes_docs": str(project.get("processes_docs") or ""),
            "status": str(project.get("status") or "idle"),
            "stage": str(project.get("stage") or ""),
            "error": str(project.get("error") or ""),
            "log": list(project.get("log") or [])[-LOG_MAX:],
        }

    @staticmethod
    def _doc_row(doc: dict[str, Any], sort: int) -> dict[str, Any]:
        row = {key: doc.get(key) for key in _DOC_COLUMNS}
        row.update(
            sort=sort,
            original_path=str(doc.get("original") or ""),
            name=str(doc.get("name") or "")[:512],
            text_file=str(doc.get("text_file") or ""),
            type=str(doc.get("type") or ""),
            type_auto=bool(doc.get("type_auto", True)),
            title=str(doc.get("title") or ""),
            number=str(doc.get("number") or "")[:256],
            summary=str(doc.get("summary") or ""),
            chars=int(doc.get("chars") or 0),
            vision=list(doc.get("vision") or []),
            status=str(doc.get("status") or ""),
            error=str(doc.get("error") or ""),
            analyzed=bool(doc.get("analyzed")),
            extract_version=int(doc.get("extract_version") or 0),
            extra={k: v for k, v in doc.items() if k not in {*_DOC_COLUMNS, "id", "original"}},
        )
        return row

    @staticmethod
    def _process_row(process: dict[str, Any], sort: int) -> dict[str, Any]:
        row = {key: process.get(key) for key in _PROCESS_COLUMNS}
        for key in ("code", "name", "category", "summary", "trigger", "result", "automation", "regulation_sections"):
            row[key] = str(row.get(key) or "")
        row["code"] = row["code"][:128]
        row["category"] = row["category"][:128]
        row["related_docs"] = list(row.get("related_docs") or [])
        row["passport"] = dict(row.get("passport") or {})
        row["discovery"] = dict(row.get("discovery") or {})
        row["sort"] = sort
        row["extra"] = {k: v for k, v in process.items() if k not in {*_PROCESS_COLUMNS, "id"}}
        return row

    @staticmethod
    def _recording_columns(row: BpRecording) -> dict[str, Any]:
        return {
            "process_id": row.process_id,
            "video_path": row.video_path,
            "status": row.status,
            "author": row.author,
            "started_at": row.started_at,
            "ended_at": row.ended_at,
            "duration_ms": row.duration_ms,
            "bytes": row.bytes,
            "dialog": row.dialog or [],
        }

    def _recordings(self, project: dict[str, Any]) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for process in project["processes"]:
            for session in (process.get("discovery") or {}).get("sessions") or []:
                if not session.get("id"):
                    continue
                folder = self.recordings_dir(project["id"]) / str(session["id"])
                video = folder / "screen.webm"
                status = _RECORDING_STATUS.get(str(session.get("status") or ""), "aborted")
                try:
                    size = video.stat().st_size
                except OSError:
                    size = 0
                dialog: list[Any] = []
                if status != "recording":
                    dialog = _read_jsonl(folder / "dialog.jsonl")
                rows[str(session["id"])] = {
                    "process_id": process["id"],
                    "video_path": str(video) if size else "",
                    "status": status,
                    "author": str(session.get("author") or "")[:512],
                    "started_at": str(session.get("started") or ""),
                    "ended_at": str(session.get("ended") or ""),
                    "duration_ms": int(session.get("duration_s") or 0) * 1000,
                    "bytes": size,
                    "dialog": dialog,
                }
        return rows

    def _save(self, project: dict[str, Any]) -> None:
        user_id = project["id"]
        saved = self._saved.setdefault(user_id, {})
        wanted: dict[str, tuple[str, dict[str, Any]]] = {}
        ws = self._workspace_row(project)
        wanted["ws"] = (_dump(ws), ws)
        for index, doc in enumerate(project["documents"]):
            row = self._doc_row(doc, index)
            wanted[f"d:{doc['id']}"] = (_dump(row), row)
        for index, process in enumerate(project["processes"]):
            row = self._process_row(process, index)
            wanted[f"p:{process['id']}"] = (_dump(row), row)
        for rec_id, row in self._recordings(project).items():
            wanted[f"r:{rec_id}"] = (_dump(row), row)

        changed = {key: value for key, value in wanted.items() if saved.get(key) != value[0]}
        removed_docs = [key[2:] for key in saved if key.startswith("d:") and key not in wanted]
        removed_procs = [key[2:] for key in saved if key.startswith("p:") and key not in wanted]
        if not changed and not removed_docs and not removed_procs:
            return
        with SessionLocal() as db:
            for key, (_, row) in changed.items():
                if key == "ws":
                    current = db.get(BpWorkspace, user_id) or BpWorkspace(user_id=user_id)
                    model, values = current, row
                elif key.startswith("d:"):
                    model = db.get(BpDocument, key[2:]) or BpDocument(id=key[2:], user_id=user_id)
                    values = row
                elif key.startswith("p:"):
                    model = db.get(BpProcess, key[2:]) or BpProcess(id=key[2:], user_id=user_id)
                    values = row
                else:
                    model = db.get(BpRecording, key[2:]) or BpRecording(id=key[2:], user_id=user_id)
                    values = row
                for name, value in values.items():
                    setattr(model, name, value)
                db.add(model)
            if removed_docs:
                db.execute(delete(BpDocument).where(BpDocument.user_id == user_id, BpDocument.id.in_(removed_docs)))
            if removed_procs:
                db.execute(delete(BpProcess).where(BpProcess.user_id == user_id, BpProcess.id.in_(removed_procs)))
            db.commit()
        for key, (dumped, _) in changed.items():
            saved[key] = dumped
        for key in [*(f"d:{i}" for i in removed_docs), *(f"p:{i}" for i in removed_procs)]:
            saved.pop(key, None)

    def recording(self, project_id: str, recording_id: str) -> BpRecording | None:
        with SessionLocal() as db:
            row = db.get(BpRecording, recording_id)
            if row is None or row.user_id != project_id:
                return None
            db.expunge(row)
            return row

    def recordings(self, project_id: str, process_id: str) -> list[dict[str, Any]]:
        with SessionLocal() as db:
            rows = db.scalars(
                select(BpRecording)
                .where(BpRecording.user_id == project_id, BpRecording.process_id == process_id)
                .order_by(BpRecording.started_at.desc())
            ).all()
            return [
                {
                    "id": row.id,
                    "status": row.status,
                    "author": row.author,
                    "started": row.started_at,
                    "ended": row.ended_at,
                    "durationMs": row.duration_ms,
                    "bytes": row.bytes,
                    "hasVideo": bool(row.video_path),
                    "dialog": row.dialog or [],
                }
                for row in rows
            ]

    # ----- workspace index for the agent -----

    def write_index(self, project_id: str) -> None:
        project = self.get(project_id)
        lines = [
            "# Документы сотрудника",
            "",
            "Это все документы, которые сотрудник загрузил о своей работе: регламенты, СТО, инструкции, положения, приказы и прочее.",
            "Регламент, если он есть, — главный источник порядка работы; остальные документы его разъясняют и дополняют.",
            "",
        ]
        position = " ".join(str(project.get("position") or "").split())
        if position:
            lines.append(f"Процессы выделяются для должности: {position}.")
            lines.append("")
        lines += [
            "| Файл | Исходный документ | Тип | Символов |",
            "|---|---|---|---|",
        ]
        ready = [doc for doc in project["documents"] if doc.get("status") in {"extracted", "analyzing", "ready"}]
        ready.sort(key=lambda doc: (doc.get("type") != "regulation", doc["name"].casefold()))
        for doc in ready:
            doc_type = DOC_TYPES.get(doc.get("type") or "", "не определён") if doc.get("analyzed") else "не определён"
            title = " ".join(part for part in (doc.get("number"), doc.get("title")) if part) or doc["name"]
            lines.append(f"| {doc['text_file']} | {title} | {doc_type} | {doc.get('chars', 0)} |")
        (self.workspace_dir(project_id) / "INDEX.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read_jsonl(path: Path) -> list[Any]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-200:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows
