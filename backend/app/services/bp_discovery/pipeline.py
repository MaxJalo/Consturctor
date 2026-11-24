"""Конвейер: документы → регламент → бизнес-процессы → паспорта."""

from __future__ import annotations

import os
import shutil
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import config, knowledge
from .cursor_runner import AgentSession, CursorRunError, RunCancelled, check_ready, is_transient, run_agent
from .extract import (
    EXTRACT_VERSION,
    SUPPORTED_SUFFIXES,
    ExtractError,
    extract_document,
    safe_stem,
    vision_placeholder,
)
from .jsonparse import find_json, parse_vision_pages
from .prompts import (
    AGENT_SYSTEM_PROMPT,
    classify_prompt,
    merge_processes_prompt,
    passport_prompt,
    processes_prompt,
    repair_prompt,
    split_process_prompt,
    vision_prompt,
)
from .schema import BASIS, CATEGORIES, DOC_TYPES, FIELD_KEYS, MISSING_VALUE
from .store import Store, now_iso

Emit = Callable[[dict[str, Any]], None]

VISION_BATCH = 4
# Bump when processes_prompt changes how processes are split: «Далее» re-extracts them.
PROCESS_RULES_VERSION = 3
NOT_ANALYZED = {"extracting", "extracted", "analyzing"}


class PipelineError(RuntimeError):
    pass


class Pipeline:
    def __init__(self, store: Store, emit: Emit) -> None:
        self.store = store
        self._emit = emit
        self._lock = threading.Lock()
        self._busy: dict[str, str] = {}
        self._stops: dict[str, threading.Event] = {}
        # Процессы, которые сотрудник убрал, пока шло чтение документов.
        # Итог анализа не возвращает их обратно.
        self._removed: dict[str, set[tuple[str, str]]] = {}

    # ----- state for the UI -----

    def snapshot(self, project_id: str) -> dict[str, Any]:
        project = self.store.snapshot(project_id)
        project["busy"] = self._busy.get(project_id, "")
        project["processes_outdated"] = _processes_outdated(project)
        return project

    def _publish(self, project_id: str) -> None:
        self._emit({"event": "project", "project": self.snapshot(project_id)})

    def _log(self, project_id: str, text: str, level: str = "info") -> None:
        entry = self.store.add_log(project_id, text, level)
        self._emit({"event": "log", "projectId": project_id, "entry": entry})

    def _activity(self, project_id: str, text: str, process_id: str = "") -> None:
        self._emit({"event": "activity", "projectId": project_id, "processId": process_id, "text": text})

    def _begin(self, project_id: str, kind: str) -> threading.Event:
        check_ready(project_id)
        with self._lock:
            if self._busy.get(project_id):
                raise PipelineError("Документы уже анализируются — дождитесь окончания или остановите")
            self._busy[project_id] = kind
            stop = threading.Event()
            self._stops[project_id] = stop
        self._set_stage(project_id, "analyzing", kind)
        return stop

    def _set_busy(self, project_id: str, kind: str) -> None:
        with self._lock:
            if project_id in self._busy:
                self._busy[project_id] = kind
        self._set_stage(project_id, "analyzing", kind)

    def _end(self, project_id: str, error: str = "") -> None:
        with self._lock:
            self._busy.pop(project_id, None)
            self._stops.pop(project_id, None)
        self._set_stage(project_id, "error" if error else "idle", "", error)

    def _set_stage(self, project_id: str, status: str, stage: str, error: str = "") -> None:
        with self.store.edit(project_id) as project:
            project["status"] = status
            project["stage"] = stage
            project["error"] = error
        self._publish(project_id)

    def is_busy(self, project_id: str) -> bool:
        return bool(self._busy.get(project_id))

    def stop(self, project_id: str) -> None:
        stop = self._stops.get(project_id)
        if stop is not None:
            stop.set()
            self._log(project_id, "Остановка по запросу пользователя", "warn")

    # ----- documents -----

    def add_documents(self, project_id: str, paths: list[str]) -> dict[str, Any]:
        files = [Path(p) for p in paths if Path(p).is_file()]
        skipped = [p.name for p in files if p.suffix.lower() not in SUPPORTED_SUFFIXES]
        files = [p for p in files if p.suffix.lower() in SUPPORTED_SUFFIXES]
        for name in skipped:
            self._log(project_id, f"Пропущен {name}: формат не поддерживается", "warn")
        if not files:
            return self.snapshot(project_id)

        new_docs: list[dict[str, Any]] = []
        with self.store.edit(project_id) as project:
            number = len(project["documents"])
            for path in files:
                number += 1
                doc_id = uuid.uuid4().hex[:10]
                original = self.store.originals_dir(project_id) / f"{doc_id}{path.suffix.lower()}"
                shutil.copy2(path, original)
                doc = {
                    "id": doc_id,
                    "name": path.name,
                    "original": str(original),
                    "text_file": f"docs/{number:02d}_{safe_stem(path.name)}.md",
                    "type": "",
                    "type_auto": True,
                    "title": "",
                    "number": "",
                    "summary": "",
                    "chars": 0,
                    "pages": None,
                    "vision": [],
                    "extract_version": 0,
                    "analyzed": False,
                    "status": "extracting",
                    "error": "",
                    "added": now_iso(),
                }
                project["documents"].append(doc)
                new_docs.append(dict(doc))
        self._publish(project_id)
        with ThreadPoolExecutor(max_workers=min(4, len(new_docs))) as pool:
            list(pool.map(lambda doc: self._extract_one(project_id, doc["id"]), new_docs))
        self.store.write_index(project_id)
        self._publish(project_id)
        return self.snapshot(project_id)

    def _extract_one(self, project_id: str, doc_id: str) -> None:
        doc = next(d for d in self.store.snapshot(project_id)["documents"] if d["id"] == doc_id)
        workspace = self.store.workspace_dir(project_id)
        vision_dir = workspace / "vision"
        for old in vision_dir.glob(f"{doc_id}_*"):
            old.unlink(missing_ok=True)
        try:
            extracted = extract_document(Path(doc["original"]), vision_dir, doc_id)
            (workspace / doc["text_file"]).write_text(f"# {doc['name']}\n\n{extracted.text}", encoding="utf-8")
            update = {
                "status": "extracted",
                "error": "",
                "chars": len(extracted.text),
                "pages": extracted.pages,
                "vision": extracted.vision,
                "extract_version": EXTRACT_VERSION,
                "analyzed": False,
            }
            images = f", изображений для распознавания: {len(extracted.vision)}" if extracted.vision else ""
            self._log(project_id, f"Загружен {doc['name']}: {len(extracted.text):,} симв.{images}".replace(",", " ", 1))
        except Exception as exc:  # noqa: BLE001
            update = {"status": "error", "error": str(exc)}
            self._log(project_id, f"Не удалось прочитать {doc['name']}: {exc}", "error")
        with self.store.edit(project_id) as project:
            for item in project["documents"]:
                if item["id"] == doc_id:
                    item.update(update)
        self._publish(project_id)

    # ----- stage 0: document analysis -----

    def start_analysis(self, project_id: str, position: str = "") -> dict[str, Any]:
        """«Далее»: проверяет, что анализ можно начать, и запускает его в фоне."""
        position = _job_title(position) or _job_title(self.store.get(project_id).get("position"))
        if not position:
            raise PipelineError("В профиле не указана должность — процессы выделяются для неё")
        project = self.store.get(project_id)
        if self._busy.get(project_id):
            return self.snapshot(project_id)
        if any(doc["status"] == "extracting" for doc in project["documents"]):
            raise PipelineError("Дождитесь окончания загрузки документов")
        if not any(doc["status"] in {"extracted", "ready"} for doc in project["documents"]):
            raise PipelineError("Нет загруженных документов")
        check_ready(project_id)
        self._set_stage(project_id, "analyzing", "analysis")

        def run() -> None:
            try:
                self.analyze_documents(project_id, position=position)
            except Exception as exc:  # noqa: BLE001
                if not self.is_busy(project_id) and self.store.get(project_id).get("status") == "analyzing":
                    self._set_stage(project_id, "error", "", str(exc))
            else:
                if not self.is_busy(project_id) and self.store.get(project_id).get("status") == "analyzing":
                    self._set_stage(project_id, "idle", "")

        threading.Thread(target=run, name=f"bp-analyze-{project_id}", daemon=True).start()
        return self.snapshot(project_id)

    def analyze_documents(self, project_id: str, force: bool = False, position: str = "") -> dict[str, Any]:
        """Агент 1 определяет типы документов, агент 2 в той же беседе выделяет процессы."""
        position = _job_title(position)
        if not position:
            raise PipelineError("Укажите должность, для которой выделяются процессы")
        project = self.store.get(project_id)
        if any(doc["status"] == "extracting" for doc in project["documents"]):
            raise PipelineError("Дождитесь окончания загрузки документов")
        targets = [doc["id"] for doc in project["documents"] if doc["status"] in {"extracted", "ready"}]
        if not targets:
            raise PipelineError("Нет загруженных документов")
        role_changed = bool(project.get("processes")) and _job_title(project.get("processes_position")).casefold() != position.casefold()
        with self.store.edit(project_id) as editable:
            editable["position"] = position
        self._log(project_id, f"Должность для выделения процессов: {position}")
        needs_analysis = force or _unread_vision(project) or any(
            doc["id"] in targets and (not doc.get("analyzed") or doc.get("extract_version") != EXTRACT_VERSION)
            for doc in project["documents"]
        )
        docs_changed = _documents_signature(project) != project.get("processes_docs")
        if not (needs_analysis or docs_changed or role_changed or not project["processes"] or _processes_outdated(project)):
            return self.snapshot(project_id)
        stop = self._begin(project_id, "analysis" if needs_analysis else "processes")
        ctx = {"process_id": ""}
        session: AgentSession | None = None
        failure = ""
        try:
            if needs_analysis:
                outdated = [
                    doc["id"]
                    for doc in project["documents"]
                    if doc["id"] in targets and doc.get("extract_version") != EXTRACT_VERSION
                ]
                for doc_id in outdated:
                    self._activity(project_id, "Обновляю извлечённый текст…")
                    self._extract_one(project_id, doc_id)
                with self.store.edit(project_id) as project:
                    for doc in project["documents"]:
                        if doc["id"] in targets and doc["status"] != "error":
                            doc["status"] = "analyzing"
                self._publish(project_id)
                self._recognize_images(project_id, stop)
                if stop.is_set():
                    raise RunCancelled("Остановлено пользователем")
            session = self._open_session(project_id, stop, ctx)
            followed = False
            if needs_analysis:
                self._classify_documents(project_id, stop, session)
                followed = True
            if stop.is_set():
                raise RunCancelled("Остановлено пользователем")
            current = self.store.snapshot(project_id)
            if needs_analysis or docs_changed or role_changed or not current["processes"] or _processes_outdated(current):
                self._set_busy(project_id, "processes")
                try:
                    self._extract_with_session(project_id, stop, session, continuation=followed)
                except CursorRunError as exc:
                    if isinstance(exc, RunCancelled) or not is_transient(exc) or stop.is_set():
                        raise
                    self._log(project_id, f"Сбой Cursor SDK ({exc}). Повторяю выделение процессов в новой сессии.", "warn")
                    session.close()
                    session = self._open_session(project_id, stop, ctx)
                    self._extract_with_session(project_id, stop, session, continuation=False)
        except RunCancelled:
            self._log(project_id, "Обработка остановлена", "warn")
        except (CursorRunError, PipelineError) as exc:
            failure = str(exc)
            self._log(project_id, f"Ошибка обработки: {exc}", "error")
            raise
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
            self._log(project_id, f"Ошибка обработки: {failure}", "error")
            raise
        finally:
            if session is not None:
                session.close()
            with self.store.edit(project_id) as project:
                for doc in project["documents"]:
                    if doc["status"] == "analyzing":
                        doc["status"] = "ready" if doc.get("analyzed") else "extracted"
                _release_running(project)
            self.store.write_index(project_id)
            self._end(project_id, failure)
        return self.snapshot(project_id)

    def _recognize_images(self, project_id: str, stop: threading.Event) -> None:
        project = self.store.snapshot(project_id)
        batches: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
        for doc in project["documents"]:
            if doc["status"] != "analyzing":
                continue
            pending = [item for item in doc.get("vision") or [] if not item.get("done")]
            for start in range(0, len(pending), VISION_BATCH):
                batches.append((doc, pending[start : start + VISION_BATCH]))
        if not batches:
            return
        total = sum(len(items) for _, items in batches)
        self._log(project_id, f"Распознаю изображения, сканы и схемы: {total} шт.")
        results: dict[str, dict[str, str]] = {}
        failed: list[str] = []
        lock = threading.Lock()

        def work(batch: tuple[dict[str, Any], list[dict[str, Any]]]) -> None:
            doc, items = batch
            if stop.is_set():
                return
            try:
                got = self._read_vision(project_id, doc, items, stop)
                missing = [item for item in items if item["id"] not in got]
                if missing and len(items) > 1 and not stop.is_set():
                    labels = ", ".join(_vision_label(item) for item in missing)
                    self._log(project_id, f"{doc['name']}: повторяю по одной странице: {labels}", "warn")
                    for item in missing:
                        if stop.is_set():
                            return
                        got.update(self._read_vision(project_id, doc, [item], stop))
            except RunCancelled:
                return
            with lock:
                bucket = results.setdefault(doc["id"], {})
                for item in items:
                    if item["id"] in got:
                        bucket[item["id"]] = got[item["id"]]
                    elif not stop.is_set():
                        failed.append(f"{doc['name']}, стр. {_vision_label(item)}")

        parallel = int(config.load().get("parallel") or 3)
        with ThreadPoolExecutor(max_workers=max(1, min(parallel, len(batches)))) as pool:
            list(pool.map(work, batches))
        self._apply_vision(project_id, results)
        done = sum(len(bucket) for bucket in results.values())
        self._log(project_id, f"Распознано изображений: {done} из {total}")
        if failed and not stop.is_set():
            pages = "; ".join(failed)
            raise PipelineError(
                f"Не распознаны страницы: {pages}. Анализ остановлен, чтобы процессы не собрались по неполному тексту. Запустите анализ ещё раз."
            )

    def _apply_vision(self, project_id: str, results: dict[str, dict[str, str]]) -> None:
        workspace = self.store.workspace_dir(project_id)
        with self.store.edit(project_id) as project:
            for doc in project["documents"]:
                recognized = results.get(doc["id"])
                if not recognized:
                    continue
                path = workspace / doc["text_file"]
                text = path.read_text(encoding="utf-8")
                for item in doc.get("vision") or []:
                    if item["id"] not in recognized:
                        continue
                    body = recognized[item["id"]].strip()
                    page = f", стр. {item['page']}" if item.get("page") else ""
                    block = (
                        f"[Распознано с изображения{page}]\n{body}\n[Конец распознанного фрагмента]"
                        if body
                        else ""
                    )
                    text = text.replace(vision_placeholder(item["id"]), block)
                    item["done"] = True
                path.write_text(text, encoding="utf-8")
                doc["chars"] = len(text)
        self._publish(project_id)

    def _classify_documents(self, project_id: str, stop: threading.Event, session: AgentSession) -> None:
        project = self.store.snapshot(project_id)
        docs = [d for d in project["documents"] if d["status"] in {"analyzing", "ready"}]
        if not docs:
            return
        self.store.write_index(project_id)
        self._log(project_id, "Определяю по содержанию типы документов и регламент")
        self._activity(project_id, "Агент читает документы…")
        data = self._ask_json(
            project_id,
            classify_prompt([d["text_file"] for d in docs]),
            lambda obj: isinstance(obj.get("documents"), list) and bool(obj["documents"]),
            'Формат: {"documents": [{"file", "type", "title", "number", "summary", "reason"}]}',
            stop,
            session=session,
            title="Определение типов документов",
        )
        by_file = {
            os.path.basename(_text(row.get("file")).replace("\\", "/")): row
            for row in data["documents"]
            if isinstance(row, dict)
        }
        ids = {d["id"] for d in docs}
        with self.store.edit(project_id) as project:
            for doc in project["documents"]:
                if doc["id"] not in ids:
                    continue
                row = by_file.get(os.path.basename(doc["text_file"]))
                if row is not None:
                    doc_type = _text(row.get("type")).casefold()
                    if doc.get("type_auto", True):
                        doc["type"] = doc_type if doc_type in DOC_TYPES else "other"
                    doc["title"] = _text(row.get("title"))
                    doc["number"] = _text(row.get("number"))
                    doc["summary"] = _text(row.get("summary"))
                    doc["reason"] = _text(row.get("reason"))
                elif not doc.get("type"):
                    doc["type"] = "other"
                doc["analyzed"] = True
                doc["status"] = "ready"
            documents = [dict(d) for d in project["documents"] if d["id"] in ids]
        for doc in documents:
            label = " ".join(part for part in (doc.get("number"), doc.get("title")) if part) or doc["name"]
            self._log(project_id, f"{DOC_TYPES.get(doc['type'], doc['type'])}: {label}")

    def set_document_type(self, project_id: str, doc_id: str, doc_type: str) -> dict[str, Any]:
        if doc_type not in DOC_TYPES:
            raise PipelineError(f"Неизвестный тип документа: {doc_type}")
        with self.store.edit(project_id) as project:
            for doc in project["documents"]:
                if doc["id"] == doc_id:
                    doc["type"] = doc_type
                    doc["type_auto"] = False
        self.store.write_index(project_id)
        return self.snapshot(project_id)

    def remove_document(self, project_id: str, doc_id: str) -> dict[str, Any]:
        workspace = self.store.workspace_dir(project_id)
        with self.store.edit(project_id) as project:
            for doc in [d for d in project["documents"] if d["id"] == doc_id]:
                images = [Path(item["image"]) for item in doc.get("vision") or []]
                for path in (Path(doc["original"]), workspace / doc["text_file"], *images):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            project["documents"] = [d for d in project["documents"] if d["id"] != doc_id]
        self.store.write_index(project_id)
        return self.snapshot(project_id)

    # ----- agent helpers -----

    def _trace(self, project_id: str, process_id: str, entry: dict[str, Any]) -> None:
        self._emit({"event": "trace", "projectId": project_id, "processId": process_id, "entry": entry})

    def _on_agent_event(self, project_id: str, process_id: str = "") -> Callable[[dict[str, Any]], None]:
        def handle(event: dict[str, Any]) -> None:
            kind = event.get("type")
            turn = str(event.get("id") or "")
            if kind == "system":
                self._trace(
                    project_id,
                    process_id,
                    {
                        "kind": "setup",
                        "turn": turn,
                        "tools": [str(name) for name in (event.get("tools") or [])],
                        "model": str(event.get("model") or ""),
                    },
                )
            elif kind == "user":
                self._trace(project_id, process_id, {"kind": "delivered", "turn": turn, "text": str(event.get("text") or "")})
            elif kind == "thinking":
                self._trace(project_id, process_id, {"kind": "thinking", "turn": turn, "text": str(event.get("text") or ""), "ms": event.get("ms")})
                self._activity(project_id, "Рассуждает", process_id)
            elif kind == "text":
                self._trace(project_id, process_id, {"kind": "text", "turn": turn, "text": str(event.get("text") or "")})
                self._activity(project_id, "Пишет ответ", process_id)
            elif kind == "accepted":
                self._trace(
                    project_id,
                    process_id,
                    {"kind": "step", "text": "Ответ получен и принят — ход остановлен, чтобы модель не переписывала готовый ответ"},
                )
                self._activity(project_id, "Ответ получен", process_id)
            elif kind == "tool_call":
                tool = str(event.get("tool") or "")
                args = event.get("args") or {}
                status = str(event.get("status") or "")
                self._trace(
                    project_id,
                    process_id,
                    {
                        "kind": "tool",
                        "turn": turn,
                        "callId": str(event.get("callId") or ""),
                        "tool": tool,
                        "status": status,
                        "title": _describe_tool(tool, args) or tool,
                        "args": args,
                        "result": str(event.get("result") or ""),
                    },
                )
                if status == "completed":
                    self._activity(project_id, "Рассуждает над результатом", process_id)
                else:
                    self._activity(project_id, _describe_tool(tool, args) or f"Вызывает {tool}", process_id)

        return handle

    def _with_knowledge(self, project_id: str, prompt: str) -> str:
        """Включённые сотрудником записи библиотеки — файлом в рабочей папке и строкой в задании."""
        items = knowledge.enabled(project_id)
        if not knowledge.sync_file(self.store.workspace_dir(project_id), items):
            return prompt
        return f"{prompt}\n\n{knowledge.prompt_note()}"

    def _open_session(self, project_id: str, stop: threading.Event, ctx: dict[str, str]) -> AgentSession:
        self._log(project_id, "Агент Cursor запускается в Constructor на этом компьютере")
        session = AgentSession(
            self.store.workspace_dir(project_id),
            on_event=lambda event: self._on_agent_event(project_id, ctx["process_id"])(event),
            should_stop=stop.is_set,
            user_id=project_id,
        )
        session.open()
        return session

    def _ask_json(
        self,
        project_id: str,
        prompt: str,
        accept: Callable[[dict[str, Any]], bool],
        expected: str,
        stop: threading.Event,
        process_id: str = "",
        *,
        read_files: bool = True,
        images: list[str] | None = None,
        session: AgentSession | None = None,
        title: str = "",
        model_params: list[dict[str, str]] | None = None,
        local_sdk: bool = True,
    ) -> dict[str, Any]:
        cwd = self.store.workspace_dir(project_id)
        used_params = model_params if model_params is not None else config.model_params()
        params_label = config.format_model_params(used_params) or "без параметров"

        def complete(text: str, *, files: bool, pictures: list[str] | None = None, step: str = "") -> str:
            settings = config.load()
            turn_id = str(uuid.uuid4())
            self._trace(
                project_id,
                process_id,
                {
                    "kind": "step",
                    "turn": turn_id,
                    "text": step or title or "Задание агенту",
                    "model": f"{settings.get('model')} · {params_label}",
                    "systemPrompt": AGENT_SYSTEM_PROMPT,
                    "prompt": text,
                    "tools": [] if not files else None,
                    "time": now_iso(),
                },
            )
            if session is not None:
                return session.send(text, accept=lambda answer: find_json(answer, accept) is not None, turn_id=turn_id)
            return run_agent(
                text,
                cwd=cwd,
                read_files=files,
                images=pictures,
                on_event=self._on_agent_event(project_id, process_id),
                should_stop=stop.is_set,
                turn_id=turn_id,
                accept=lambda answer: find_json(answer, accept) is not None,
                model_params=used_params,
                user_id=project_id if local_sdk else "",
            )

        if read_files:
            prompt = self._with_knowledge(project_id, prompt)
        answer = complete(prompt, files=read_files, pictures=images)
        data = find_json(answer, accept)
        if data is not None:
            return data
        self._activity(project_id, "Ответ не в формате JSON — переформатирую", process_id)
        fixed = complete(repair_prompt(answer, expected), files=False, step="Исправление формата ответа")
        data = find_json(fixed, accept)
        if data is None:
            raise PipelineError("Агент вернул ответ не в формате JSON")
        return data

    def _read_vision(
        self,
        project_id: str,
        doc: dict[str, Any],
        items: list[dict[str, Any]],
        stop: threading.Event,
    ) -> dict[str, str]:
        """Распознаёт страницы. Пустая строка — страница прочитана и на ней нет текста."""
        if stop.is_set() or not items:
            return {}
        pages = ", ".join(_vision_label(item) for item in items)
        ids = [str(item["id"]) for item in items]
        self._activity(project_id, f"Распознаёт {doc['name']}, стр. {pages}")
        title = f"Распознавание: {doc['name']}, стр. {pages}"
        try:
            answer = self._run_turn(
                project_id,
                vision_prompt(doc["name"], items),
                stop,
                read_files=False,
                images=[item["image"] for item in items],
                title=title,
                model_params=config.vision_model_params(),
                accept_text=lambda text: set(ids) <= set(parse_vision_pages(text, ids, final=False)),
            )
        except RunCancelled:
            raise
        except (CursorRunError, PipelineError) as exc:
            self._log(project_id, f"{doc['name']}: не распознаны стр. {pages}: {exc}", "warn")
            return {}
        return parse_vision_pages(answer, ids)

    def _run_turn(
        self,
        project_id: str,
        prompt: str,
        stop: threading.Event,
        process_id: str = "",
        *,
        read_files: bool = True,
        images: list[str] | None = None,
        session: AgentSession | None = None,
        title: str = "",
        step: str = "",
        model_params: list[dict[str, str]] | None = None,
        accept_text: Callable[[str], bool] | None = None,
        local_sdk: bool = True,
    ) -> str:
        cwd = self.store.workspace_dir(project_id)
        if read_files:
            prompt = self._with_knowledge(project_id, prompt)
        used_params = model_params if model_params is not None else config.model_params()
        params_label = config.format_model_params(used_params) or "без параметров"
        settings = config.load()
        turn_id = str(uuid.uuid4())
        self._trace(
            project_id,
            process_id,
            {
                "kind": "step",
                "turn": turn_id,
                "text": step or title or "Задание агенту",
                "model": f"{settings.get('model')} · {params_label}",
                "systemPrompt": AGENT_SYSTEM_PROMPT,
                "prompt": prompt,
                "tools": [] if not read_files else None,
                "time": now_iso(),
            },
        )

        def ready(answer: str) -> bool:
            return bool(accept_text and accept_text(answer))

        if session is not None:
            return session.send(prompt, accept=ready if accept_text else None, turn_id=turn_id)
        return run_agent(
            prompt,
            cwd=cwd,
            read_files=read_files,
            images=images,
            on_event=self._on_agent_event(project_id, process_id),
            should_stop=stop.is_set,
            turn_id=turn_id,
            accept=ready if accept_text else None,
            model_params=used_params,
            user_id=project_id if local_sdk else "",
        )

    # ----- stage 1: processes -----

    def extract_processes(self, project_id: str) -> dict[str, Any]:
        project = self.store.get(project_id)
        if any(doc["status"] in NOT_ANALYZED for doc in project["documents"]):
            raise PipelineError("Сначала нажмите «Далее»: документы ещё не проанализированы")
        if not any(doc["type"] == "regulation" and doc["status"] == "ready" for doc in project["documents"]):
            raise PipelineError("Нет регламента. Загрузите его или отметьте главный документ типом «Регламент».")
        if not _job_title(project.get("position")):
            raise PipelineError("Укажите должность на шаге «Далее» — процессы выделяются для неё")
        stop = self._begin(project_id, "processes")
        ctx = {"process_id": ""}
        session: AgentSession | None = None
        try:
            session = self._open_session(project_id, stop, ctx)
            self._extract_with_session(project_id, stop, session, continuation=False)
            if stop.is_set():
                raise RunCancelled("Остановлено пользователем")
            current = self.store.snapshot(project_id)
            targets = [item["id"] for item in current["processes"]]
            self._set_busy(project_id, "passports")
            self._fill_with_session(project_id, stop, session, targets, ctx, continuation=True)
        except RunCancelled:
            self._log(project_id, "Обработка остановлена", "warn")
        except (CursorRunError, PipelineError) as exc:
            self._log(project_id, f"Ошибка обработки: {exc}", "error")
            raise
        finally:
            if session is not None:
                session.close()
            with self.store.edit(project_id) as project:
                _release_running(project)
            self._end(project_id)
        return self.snapshot(project_id)

    def _extract_with_session(
        self,
        project_id: str,
        stop: threading.Event,
        session: AgentSession,
        *,
        continuation: bool,
    ) -> None:
        project = self.store.snapshot(project_id)
        sources = [doc for doc in project["documents"] if doc["status"] == "ready"]
        if not sources:
            raise PipelineError("Нет проанализированных документов")
        sources.sort(key=lambda doc: (doc.get("type") != "regulation", doc["name"].casefold()))
        self.store.write_index(project_id)
        names = ", ".join(doc["name"] for doc in sources)
        position = _job_title(project.get("position"))
        if not position:
            raise PipelineError("Укажите должность, для которой выделяются процессы")
        self._log(project_id, f"Выделяю бизнес-процессы для должности «{position}» из документов: {names}")
        self._activity(project_id, f"Агент выделяет процессы для должности «{position}»…")
        data = self._ask_json(
            project_id,
            processes_prompt([doc["text_file"] for doc in sources], position, continuation=continuation),
            lambda obj: isinstance(obj.get("processes"), list) and (bool(obj["processes"]) or bool(str(obj.get("reason") or "").strip())),
            'Формат: {"reason": "", "processes": [{"code", "name", "category", "summary", "trigger", "result", "automation", "regulation_sections", "related_docs"}]}',
            stop,
            session=session,
            title="Выделение бизнес-процессов",
        )
        processes = [_normalize_process(item, index) for index, item in enumerate(data["processes"], start=1)]
        processes = [item for item in processes if item["name"]]
        removed = self._removed.get(project_id) or set()
        if removed:
            processes = [item for item in processes if _process_key(item) not in removed]
        if not processes:
            reason = str(data.get("reason") or "").strip()
            raise PipelineError(
                f"В документах нет процессов для должности «{position}».\n{reason}".strip()
                if reason
                else "Агент не выделил ни одного бизнес-процесса"
            )
        with self.store.edit(project_id) as project:
            kept = merge_processes(project["processes"], processes)
            project["processes"] = processes
            project["processes_version"] = PROCESS_RULES_VERSION
            project["processes_position"] = _job_title(project.get("position"))
            project["processes_docs"] = _documents_signature(project)
        if kept:
            self._log(project_id, f"Паспорта и наблюдения сохранены у процессов, выделенных повторно: {kept}")
        self._log(project_id, f"Выделено бизнес-процессов: {len(processes)}")
        for item in processes:
            self._log(project_id, f"{item['code']} {item['name']} ({item['category']})")
        self._publish(project_id)

    # ----- stage 2: passports -----

    def fill_passports(self, project_id: str, process_ids: list[str] | None = None) -> dict[str, Any]:
        project = self.store.get(project_id)
        if not project["processes"]:
            raise PipelineError("Сначала нажмите «Далее» — процессы ещё не выделены")
        if _processes_outdated(project):
            raise PipelineError("Процессы выделены по старому правилу. Нажмите «Далее» на вкладке «Документы» — агент выделит их заново.")
        if process_ids:
            targets = [p["id"] for p in project["processes"] if p["id"] in process_ids]
        else:
            targets = [p["id"] for p in project["processes"] if p["passport"]["status"] != "done"]
        if not targets:
            raise PipelineError("Все паспорта уже заполнены. Чтобы перезаполнить, выберите процесс.")
        stop = self._begin(project_id, "passports")
        ctx = {"process_id": ""}
        session: AgentSession | None = None
        try:
            session = self._open_session(project_id, stop, ctx)
            self._fill_with_session(project_id, stop, session, targets, ctx, continuation=False)
        except RunCancelled:
            self._log(project_id, "Заполнение паспортов остановлено", "warn")
        except (CursorRunError, PipelineError) as exc:
            self._log(project_id, f"Ошибка заполнения паспортов: {exc}", "error")
            raise
        finally:
            if session is not None:
                session.close()
            with self.store.edit(project_id) as project:
                _release_running(project)
            self._end(project_id)
        return self.snapshot(project_id)

    def _fill_with_session(
        self,
        project_id: str,
        stop: threading.Event,
        session: AgentSession,
        targets: list[str],
        ctx: dict[str, str],
        *,
        continuation: bool,
    ) -> None:
        if not targets:
            return
        with self.store.edit(project_id) as project:
            for process in project["processes"]:
                if process["id"] in targets:
                    process["passport"]["status"] = "queued"
                    process["passport"]["error"] = ""
        self._publish(project_id)
        self._log(project_id, f"Заполняю паспорта: {len(targets)} шт.")
        for index, process_id in enumerate(targets):
            if stop.is_set():
                break
            ctx["process_id"] = process_id
            self._fill_one(project_id, process_id, stop, session, continuation=continuation or index > 0)
        ctx["process_id"] = ""
        done = sum(
            1
            for process in self.store.get(project_id)["processes"]
            if process["id"] in targets and process["passport"]["status"] == "done"
        )
        self._log(project_id, f"Паспортов заполнено: {done} из {len(targets)}")

    def _fill_one(
        self,
        project_id: str,
        process_id: str,
        stop: threading.Event,
        session: AgentSession,
        *,
        continuation: bool,
    ) -> None:
        if stop.is_set():
            return
        project = self.store.snapshot(project_id)
        process = next((item for item in project["processes"] if item["id"] == process_id), None)
        if process is None:
            return
        self._set_passport(project_id, process_id, status="running")
        label = f"{process['code']} {process['name']}"
        self._activity(project_id, "Агент заполняет паспорт…", process_id)
        try:
            data = self._ask_json(
                project_id,
                passport_prompt(process, project["processes"], _job_title(project.get("position")), continuation=continuation),
                lambda obj: isinstance(obj.get("fields"), dict) and len(obj["fields"]) >= 20,
                'Формат: {"code": "...", "fields": {"<key>": {"value": "...", "basis": "doc|inferred|missing", "source": "..."}}}',
                stop,
                process_id,
                session=session,
                title=f"Паспорт {label}",
            )
            fields = _normalize_fields(data["fields"])
            self._set_passport(project_id, process_id, status="done", fields=fields)
            filled = sum(1 for field in fields.values() if field["basis"] != "missing")
            self._log(project_id, f"Паспорт {label}: заполнено {filled} из {len(FIELD_KEYS)} полей")
        except RunCancelled:
            self._set_passport(project_id, process_id, status="done" if process["passport"]["fields"] else "empty")
            raise
        except (CursorRunError, PipelineError) as exc:
            self._set_passport(project_id, process_id, status="error", error=str(exc))
            self._log(project_id, f"Паспорт {label}: {exc}", "error")

    def fill_passport(self, project_id: str, process_id: str, stop: threading.Event) -> bool:
        """Паспорт одной карточки отдельным запуском с минимальными рассуждениями."""
        project = self.store.snapshot(project_id)
        process = next((item for item in project["processes"] if item["id"] == process_id), None)
        if process is None:
            raise PipelineError("Процесс не найден")
        self.store.write_index(project_id)
        self._set_passport(project_id, process_id, status="running")
        label = f"{process['code']} {process['name']}"
        self._log(project_id, f"Заполняю паспорт: {label}")
        self._activity(project_id, "Агент заполняет паспорт…", process_id)
        try:
            data = self._ask_json(
                project_id,
                passport_prompt(process, project["processes"], _job_title(project.get("position"))),
                lambda obj: isinstance(obj.get("fields"), dict) and len(obj["fields"]) >= 20,
                'Формат: {"code": "...", "fields": {"<key>": {"value": "...", "basis": "doc|inferred|missing", "source": "..."}}}',
                stop,
                process_id,
                title=f"Паспорт {label}",
                model_params=config.passport_model_params(),
            )
        except RunCancelled:
            self._set_passport(project_id, process_id, status="done" if process["passport"].get("fields") else "empty")
            raise
        except (CursorRunError, PipelineError) as exc:
            self._set_passport(project_id, process_id, status="error", error=str(exc))
            self._log(project_id, f"Паспорт {label}: {exc}", "error")
            return False
        fields = _normalize_fields(data["fields"])
        self._set_passport(project_id, process_id, status="done", fields=fields)
        filled = sum(1 for field in fields.values() if field["basis"] != "missing")
        self._log(project_id, f"Паспорт {label}: заполнено {filled} из {len(FIELD_KEYS)} полей")
        return True

    def _set_passport(
        self,
        project_id: str,
        process_id: str,
        *,
        status: str,
        fields: dict[str, Any] | None = None,
        error: str = "",
    ) -> None:
        with self.store.edit(project_id) as project:
            for process in project["processes"]:
                if process["id"] != process_id:
                    continue
                passport = process["passport"]
                passport["status"] = status
                passport["error"] = error
                if fields is not None:
                    passport["fields"] = fields
                    passport["updated"] = now_iso()
                    _sync_process_meta(process)
        self._publish(project_id)

    # ----- manual edits -----

    def update_field(self, project_id: str, process_id: str, key: str, value: str) -> dict[str, Any]:
        if key not in FIELD_KEYS:
            raise PipelineError(f"Неизвестное поле: {key}")
        with self.store.edit(project_id) as project:
            for process in project["processes"]:
                if process["id"] != process_id:
                    continue
                fields = process["passport"]["fields"]
                old = fields.get(key) or {}
                if (old.get("value") or "") == value:
                    break
                fields[key] = {"value": value, "basis": "manual", "source": old.get("source", "")}
                if process["passport"]["status"] == "empty":
                    process["passport"]["status"] = "done"
                process["passport"]["updated"] = now_iso()
                _sync_process_meta(process)
        return self.snapshot(project_id)

    def start_reshape(self, project_id: str, merges: list[dict[str, Any]], splits: list[str]) -> dict[str, Any]:
        """Собрать перетащенные процессы в один и разрезать отмеченные. Запуск в фоне."""
        project = self.store.get(project_id)
        plan = reshape_plan(
            project.get("processes") or [],
            merges,
            splits,
            position=str(project.get("position") or ""),
        )
        if self._busy.get(project_id):
            raise PipelineError("Дождитесь окончания обработки")
        check_ready(project_id)
        self._set_stage(project_id, "analyzing", "processes")

        def run() -> None:
            try:
                self._reshape(project_id, plan)
            except Exception as exc:  # noqa: BLE001
                if not self.is_busy(project_id) and self.store.get(project_id).get("status") == "analyzing":
                    self._set_stage(project_id, "error", "", str(exc))

        threading.Thread(target=run, name=f"bp-reshape-{project_id}", daemon=True).start()
        return self.snapshot(project_id)

    def _reshape(self, project_id: str, plan: dict[str, Any]) -> None:
        stop = self._begin(project_id, "processes")
        ctx = {"process_id": ""}
        session: AgentSession | None = None
        failure = ""
        try:
            session = self._open_session(project_id, stop, ctx)
            merges_done: list[dict[str, Any]] = []
            splits_done: list[dict[str, Any]] = []
            errors: list[str] = []
            cancelled = False
            self._log(
                project_id,
                f"Формирую: объединений {len(plan['merges'])}, разделений {len(plan['splits'])}",
            )
            for group in plan["merges"]:
                if stop.is_set():
                    cancelled = True
                    break
                names = ", ".join(item.get("name") or item.get("code") or "" for item in group["processes"])
                self._activity(project_id, f"Объединяю: {names}")
                self._log(project_id, f"Объединяю процессы: {names}")
                try:
                    data = self._ask_json(
                        project_id,
                        merge_processes_prompt(group["processes"], plan["position"]),
                        _accept_one_process,
                        'Формат: {"processes": [один процесс]}',
                        stop,
                        session=session,
                        title="Объединение процессов",
                    )
                except RunCancelled:
                    cancelled = True
                    break
                except (CursorRunError, PipelineError) as exc:
                    errors.append(f"объединение «{names}»: {exc}")
                    self._log(project_id, f"Не удалось объединить «{names}»: {exc}", "error")
                    continue
                created = _normalize_process(data["processes"][0], 1)
                created["id"] = group["into"]
                merges_done.append({"into": group["into"], "ids": group["ids"], "processes": [created]})
                self._log(project_id, f"Собран один процесс: {created['code']} {created['name']}")
            for process in plan["splits"]:
                if cancelled or stop.is_set():
                    cancelled = True
                    break
                title = process.get("name") or process.get("code") or ""
                self._activity(project_id, f"Разделяю: {title}")
                self._log(project_id, f"Разделяю процесс: {title}")
                try:
                    data = self._ask_json(
                        project_id,
                        split_process_prompt(process, plan["position"]),
                        _accept_several_processes,
                        'Формат: {"processes": [два или больше процессов]}',
                        stop,
                        session=session,
                        title="Разделение процесса",
                    )
                except RunCancelled:
                    cancelled = True
                    break
                except (CursorRunError, PipelineError) as exc:
                    errors.append(f"разделение «{title}»: {exc}")
                    self._log(project_id, f"Не удалось разделить «{title}»: {exc}", "error")
                    continue
                created = [
                    _normalize_process(item, index)
                    for index, item in enumerate(data["processes"], start=1)
                    if isinstance(item, dict)
                ]
                created = [item for item in created if item["name"]]
                if len(created) < 2:
                    message = f"Агент не разделил «{title}» на несколько процессов"
                    errors.append(message)
                    self._log(project_id, message, "error")
                    continue
                splits_done.append({"id": process["id"], "processes": created})
                self._log(project_id, "Выделено: " + ", ".join(f"{item['code']} {item['name']}" for item in created))
            if merges_done or splits_done:
                with self.store.edit(project_id) as project:
                    project["processes"] = apply_reshape(
                        project["processes"], merges=merges_done, splits=splits_done
                    )
                    project["processes_version"] = PROCESS_RULES_VERSION
                self._publish(project_id)
            if cancelled:
                self._log(project_id, "Формирование остановлено", "warn")
            if errors and not merges_done and not splits_done:
                failure = "; ".join(errors)
            elif errors:
                self._log(project_id, "Часть карточек не сформирована: " + "; ".join(errors), "warn")
        except (CursorRunError, PipelineError) as exc:
            failure = str(exc)
            self._log(project_id, f"Ошибка формирования: {exc}", "error")
        except Exception as exc:  # noqa: BLE001
            failure = f"{type(exc).__name__}: {exc}"
            self._log(project_id, f"Ошибка формирования: {failure}", "error")
        finally:
            if session is not None:
                session.close()
            self._end(project_id, failure)

    def delete_process(self, project_id: str, process_id: str) -> dict[str, Any]:
        with self.store.edit(project_id) as project:
            process = next((item for item in project["processes"] if item["id"] == process_id), None)
            if process is None:
                raise PipelineError("Процесс не найден")
            self._removed.setdefault(project_id, set()).add(_process_key(process))
            project["processes"] = [item for item in project["processes"] if item["id"] != process_id]
        self._publish(project_id)
        return self.snapshot(project_id)


def _unread_vision(project: dict[str, Any]) -> bool:
    return any(
        not item.get("done")
        for doc in project.get("documents") or []
        if doc.get("status") in {"extracted", "ready", "analyzing"}
        for item in doc.get("vision") or []
    )


def _vision_label(item: dict[str, Any]) -> str:
    return str(item.get("page") or item.get("id") or "")


def _job_title(value: Any) -> str:
    return " ".join(str(value or "").split())


def _process_key(process: dict[str, Any]) -> tuple[str, str]:
    return (
        " ".join(str(process.get("code") or "").split()).casefold(),
        " ".join(str(process.get("name") or "").split()).casefold(),
    )


def reshape_plan(
    processes: list[dict[str, Any]], merges: list[dict[str, Any]], splits: list[str], position: str = ""
) -> dict[str, Any]:
    """Проверяет, какие карточки сложить в одну и какие разрезать. Один процесс — только в одной операции."""
    by_id = {str(item.get("id") or ""): item for item in processes}
    seen: set[str] = set()
    split_ids: list[str] = []
    for raw in splits:
        process_id = str(raw or "").strip()
        if not process_id:
            continue
        if process_id not in by_id:
            raise PipelineError("Процесс для разделения не найден")
        if process_id in seen:
            raise PipelineError("Один процесс нельзя и объединить, и разделить")
        seen.add(process_id)
        split_ids.append(process_id)
    groups: list[dict[str, Any]] = []
    for item in merges:
        into = str((item or {}).get("into") or "").strip()
        ids = []
        for raw in (item or {}).get("ids") or []:
            process_id = str(raw or "").strip()
            if process_id and process_id != into and process_id not in ids:
                ids.append(process_id)
        if not into or not ids:
            continue
        if into not in by_id or any(process_id not in by_id for process_id in ids):
            raise PipelineError("Процесс для объединения не найден")
        involved = [into, *ids]
        if any(process_id in seen for process_id in involved):
            raise PipelineError("Один процесс указан в двух операциях")
        seen.update(involved)
        groups.append({"into": into, "ids": ids, "processes": [by_id[process_id] for process_id in involved]})
    if not groups and not split_ids:
        raise PipelineError("Нечего формировать: перетащите процессы друг на друга или отметьте процесс для разделения")
    return {
        "position": _job_title(position),
        "merges": groups,
        "splits": [by_id[process_id] for process_id in split_ids],
    }


def apply_reshape(
    processes: list[dict[str, Any]],
    *,
    merges: list[dict[str, Any]],
    splits: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Подменяет сложенные карточки одним процессом, а отмеченные — несколькими. Остальные не трогает."""
    skip = {process_id for group in merges for process_id in group.get("ids") or []}
    replace = {group["into"]: list(group["processes"]) for group in merges}
    replace.update({group["id"]: list(group["processes"]) for group in splits})
    result: list[dict[str, Any]] = []
    for process in processes:
        process_id = process.get("id")
        if process_id in skip:
            continue
        result.extend(replace.get(process_id, [process]))
    return result


def _accept_one_process(obj: dict[str, Any]) -> bool:
    items = obj.get("processes")
    return (
        isinstance(items, list)
        and len(items) == 1
        and isinstance(items[0], dict)
        and bool(_text(items[0].get("name")))
    )


def _accept_several_processes(obj: dict[str, Any]) -> bool:
    items = obj.get("processes")
    if not isinstance(items, list) or len(items) < 2:
        return False
    return all(isinstance(item, dict) and _text(item.get("name")) for item in items)


def merge_processes(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> int:
    """Повторный анализ не должен терять паспорта, пробелы и записи: совпавший по коду
    и названию (или только по названию) процесс получает прежние id, паспорт и наблюдения."""
    by_key = {_process_key(item): item for item in old}
    by_name = {_process_key(item)[1]: item for item in old if _process_key(item)[1]}
    used: set[str] = set()
    kept = 0
    for process in new:
        key = _process_key(process)
        match = by_key.get(key) or by_name.get(key[1])
        if match is None or match["id"] in used:
            continue
        used.add(match["id"])
        process["id"] = match["id"]
        passport = match.get("passport") or {}
        if passport.get("fields"):
            process["passport"] = passport
        if match.get("discovery"):
            process["discovery"] = match["discovery"]
        kept += 1
    return kept


def _documents_signature(project: dict[str, Any]) -> str:
    return ",".join(sorted(doc["id"] for doc in project.get("documents") or [] if doc.get("status") in {"extracted", "ready"}))


def _processes_outdated(project: dict[str, Any]) -> bool:
    return bool(project.get("processes")) and project.get("processes_version") != PROCESS_RULES_VERSION


def _release_running(project: dict[str, Any]) -> None:
    for process in project.get("processes") or []:
        passport = process.get("passport") or {}
        if passport.get("status") in {"queued", "running"}:
            passport["status"] = "done" if passport.get("fields") else "empty"


def _describe_tool(tool: str, args: dict[str, Any]) -> str:
    name = tool.casefold()
    path = str(args.get("path") or args.get("file_path") or args.get("target_file") or "")
    short = os.path.basename(path.replace("\\", "/")) if path else ""
    if name in {"read", "read_file"}:
        return f"Читает {short}" if short else "Читает документ"
    if name in {"grep", "search"}:
        pattern = str(args.get("pattern") or args.get("query") or "")
        return f"Ищет «{pattern[:60]}»" if pattern else "Ищет по документам"
    if name in {"glob", "ls", "list_dir"}:
        return "Смотрит список документов"
    if name in {"shell"}:
        command = str(args.get("command") or "")
        return f"Команда: {command[:80]}" if command else "Выполняет команду"
    if name in {"edit", "strreplace", "applyagentdiff"}:
        return f"Правит {short}" if short else "Правит файл"
    if name in {"delete"}:
        return f"Удаляет {short}" if short else "Удаляет файл"
    if name in {"semsearch", "semanticsearch"}:
        query = str(args.get("query") or args.get("search") or "")
        return f"Смысловой поиск «{query[:60]}»" if query else "Смысловой поиск"
    if name in {"websearch"}:
        query = str(args.get("query") or args.get("search_term") or "")
        return f"Ищет в сети «{query[:60]}»" if query else "Ищет в сети"
    if name in {"webfetch"}:
        return "Открывает страницу"
    if name in {"task"}:
        return "Запускает подагента"
    if name in {"mcp"}:
        return "Вызывает MCP"
    if name in {"updatetodos", "readtodos"}:
        return "Ведёт список задач"
    return ""


def source_files(process: dict[str, Any], documents: list[dict[str, Any]]) -> list[str]:
    """Имена загруженных файлов, которые агент указал в related_docs этого процесса."""
    related = process.get("related_docs") or []
    if isinstance(related, str):
        related = [related]
    blobs = [str(item or "").replace("\\", "/").casefold() for item in related if str(item or "").strip()]
    names: list[str] = []
    for doc in documents:
        name = str(doc.get("name") or "").strip()
        if not name:
            continue
        text_file = str(doc.get("text_file") or "").replace("\\", "/").casefold()
        base = os.path.basename(text_file)
        stem = Path(name).stem.casefold()
        needles = [item for item in (text_file, base, name.casefold(), stem if len(stem) >= 8 else "") if item]
        if any(needle in blob for blob in blobs for needle in needles) and name not in names:
            names.append(name)
    return names


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value if _text(item))
    if isinstance(value, dict):
        return "; ".join(f"{k}: {_text(v)}" for k, v in value.items())
    return str(value).strip()


def _normalize_process(item: dict[str, Any], index: int) -> dict[str, Any]:
    category = _text(item.get("category"))
    match = next((c for c in CATEGORIES if c.casefold()[:6] in category.casefold()), "")
    related = item.get("related_docs") or []
    if isinstance(related, str):
        related = [line for line in related.splitlines() if line.strip()]
    return {
        "id": uuid.uuid4().hex[:10],
        "code": _text(item.get("code")) or f"П-{index:02d}",
        "name": _text(item.get("name")),
        "category": match or category or "Основной",
        "summary": _text(item.get("summary")),
        "trigger": _text(item.get("trigger")),
        "result": _text(item.get("result")),
        "automation": _text(item.get("automation")),
        "regulation_sections": _text(item.get("regulation_sections")),
        "related_docs": [_text(doc) for doc in related if _text(doc)],
        "passport": {"status": "empty", "fields": {}, "error": "", "updated": ""},
    }


def _normalize_fields(raw: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key in FIELD_KEYS:
        item = raw.get(key)
        if not isinstance(item, dict):
            item = {"value": item} if item else {}
        value = _text(item.get("value"))
        basis = str(item.get("basis") or "").strip().casefold()
        if basis not in BASIS or basis in {"manual", "observed"}:
            basis = "doc" if value else "missing"
        if not value or value == MISSING_VALUE:
            value, basis = MISSING_VALUE, "missing"
        fields[key] = {"value": value, "basis": basis, "source": _text(item.get("source"))}
    return fields


def _sync_process_meta(process: dict[str, Any]) -> None:
    fields = process["passport"]["fields"]
    for key in ("code", "name", "category"):
        field = fields.get(key) or {}
        if field.get("basis") != "missing" and field.get("value"):
            process[key] = field["value"].splitlines()[0][:200]
