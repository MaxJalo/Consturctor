"""Context-Aware Process Interviewer: диалогом управляет система, модели только оценивают и формулируют.

Очередь вопросов хранится в данных процесса, а не в контексте модели. Состояния вопроса:
ожидает контекста → готов к показу → задан → (ответ неполный | подтверждён); плюс пропущен и снят.

Question Orchestrator — обычный код, раз в секунду и сразу после значимых событий (переход в окно,
смена заголовка, Enter):
    S(q) = 0.35·R + 0.25·U + 0.20·I + 0.20·T − P
R — соответствие текущему этапу (оценка модели этапа, без ключа — по совпадению слов),
U — насколько существенно отсутствие информации, I — важность, T — удобно ли спросить сейчас
(пауза в действиях, устойчивый экран, оценка момента моделью), P — штраф за недавний вопрос,
повтор, ввод данных. Нет подходящего вопроса — молчим; сотрудник вводит данные — откладываем;
действие завершено и экран устойчив — формулируем вопрос в контексте и показываем.

Stage Tracker (Gemini Flash) по событиям и кадру определяет этап, удобство момента и актуальность
вопросов очереди, добавляет новые неопределённости. Вызывается по значимым событиям и периодически,
только если что-то изменилось.

Conversation Manager обрабатывает каждую реплику сотрудника: тип реплики (ответ, вопрос, команда,
пояснение, незаконченная мысль, посторонний разговор), полнота ответа, ответ в окне, уточнение,
подтверждение понятого.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import TYPE_CHECKING, Any

from . import config, gemini_text, knowledge
from .discovery_prompts import _steps_block
from .interviewer_prompts import (
    DEMO_SYSTEM,
    PHRASE_SYSTEM,
    REVIEW_SYSTEM,
    TRACKER_SYSTEM,
    TRIAGE_SYSTEM,
    TURN_SYSTEM,
    demo_prompt,
    phrase_prompt,
    review_prompt,
    tracker_prompt,
    triage_prompt,
    turn_prompt,
)
from .observer import describe_event
from .pipeline import PipelineError, _text
from .schema import GAP_KINDS
from .store import now_iso

if TYPE_CHECKING:
    from .discovery import Discovery, LiveSession

WAITING = "waiting"
READY = "ready"
ASKED = "asked"
DEMO = "demonstrating"
INCOMPLETE = "incomplete"
CONFIRMED = "confirmed"
SKIPPED = "skipped"
DROPPED = "dropped"
POOL = {WAITING, READY, INCOMPLETE}
OPEN = {ASKED, DEMO, "open"}

W_R, W_U, W_I, W_T = 0.35, 0.25, 0.20, 0.20
S_ASK = 0.55
T_MIN = 0.45
# Модель оценила момент для конкретного вопроса (timing); ниже порога вопрос актуален, но ждёт.
TIMING_MIN = 0.5
R_READY = 0.5
R_FADE = 0.25
# Оценка актуальности стареет: через RELEVANCE_TTL после оценки она равна нулю.
RELEVANCE_TTL_MS = 120_000
MIN_GAP_MS = 20_000
RECENT_MS = 60_000
TYPING_MS = 3_000
SETTLED_MS = 30_000
DEFER_MS = 60_000
TURN_QUIET_MS = 12_000
PAUSE_MS = 180_000
UNANSWERED_MS = 180_000
RELEVANCE_STALE_MS = 120_000
MAX_SESSION_QUESTIONS = 40
MAX_FOLLOW_UPS = 2
TRACK_MIN_MS = 6_000
TRACK_PERIOD_MS = 15_000
FRAME_FRESH_MS = 30_000
SIMILAR = 0.6
# Совпадение основ слов (первые 5 букв), при котором вопрос считается тем же без проверки моделью.
STEMS_SAME = 0.5
# Вопрос без ответа возвращается в очередь не раньше чем через 10 минут, после второго раза — пропущен.
UNANSWERED_COOLDOWN_MS = 600_000
MAX_UNANSWERED = 2
# При завершении дозадаём всю очередь этого сеанса, без ответа за 5 минут — следующий.
FINISH_UNANSWERED_MS = 300_000
TRIAGE_TIMEOUT_S = 15
REVIEW_TIMEOUT_S = 60
KNOWN_LIMIT = 40
MAX_OPTIONS = 5
MAX_OPTION_CHARS = 140
SIGNIFICANT = {"switch_window", "window_title", "double_click"}
OWN_WINDOWS = {"Наблюдение за процессом", "Паспорта бизнес-процессов"}

URGENCY = {"high": 1.0, "medium": 0.6, "low": 0.3}
IMPORTANCE = {"high": 5, "medium": 4, "low": 3}


def _ms() -> int:
    return int(time.time() * 1000)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"\w+", text.casefold()) if len(word) > 3}


def _stems(text: str) -> set[str]:
    return {word[:5] for word in _words(text)}


def similar(a: str, b: str) -> bool:
    left, right = _words(a), _words(b)
    if not left or not right:
        return False
    return len(left & right) / len(left | right) >= SIMILAR


def same_stems(a: str, b: str, threshold: float = STEMS_SAME) -> bool:
    left, right = _stems(a), _stems(b)
    if not left or not right:
        return False
    return len(left & right) / len(left | right) >= threshold


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def answer_options(raw: Any) -> list[dict[str, Any]]:
    """Варианты ответа от модели: 2–5 разных, рекомендованный — не больше одного."""
    options: list[dict[str, Any]] = []
    recommended = False
    for row in raw if isinstance(raw, list) else []:
        text = _short(_text(row.get("text")) if isinstance(row, dict) else _text(row), MAX_OPTION_CHARS)
        if not text or any(similar(text, o["text"]) or text.casefold() == o["text"].casefold() for o in options):
            continue
        best = bool(row.get("recommended")) if isinstance(row, dict) and not recommended else False
        recommended = recommended or best
        options.append({"text": text, "recommended": best})
        if len(options) == MAX_OPTIONS:
            break
    return options if len(options) >= 2 else []


def eligible(question: dict[str, Any], now: int) -> bool:
    """В очереди и не отложен после вопроса без ответа."""
    return question["status"] in POOL and int(question.get("not_before_ms") or 0) <= now


def convenience(now: int, *, last_action_ms: int, last_key_ms: int, screen_changed_ms: int, settled: bool) -> tuple[float, bool]:
    """T без учёта конкретного вопроса: пауза в действиях, устойчивый экран, оценка модели. Второе — идёт ввод."""
    if last_key_ms and now - last_key_ms < TYPING_MS:
        return 0.0, True
    idle = now - last_action_ms if last_action_ms else 10**9
    calm = _clamp((idle - 1_500) / 4_500)
    stable = _clamp((now - screen_changed_ms - 1_000) / 3_000) if screen_changed_ms else calm
    return 0.5 * calm + 0.3 * stable + 0.2 * (1.0 if settled else 0.0), False


def score(question: dict[str, Any], *, r: float, timing: float, t: float, typing: bool, now: int, last_question_ms: int, deferred: bool) -> dict[str, float]:
    u = _clamp(_num(question.get("urgency"), 0.5))
    i = _clamp(_num(question.get("importance"), 3) / 5)
    t_q = t * (0.5 + 0.5 * _clamp(timing))
    p = 0.0
    if last_question_ms:
        p += 0.3 * _clamp(1 - (now - last_question_ms) / RECENT_MS)
    p += 0.15 * int(question.get("times_asked") or 0)
    if typing:
        p += 0.5
    if deferred:
        p += 0.3
    s = W_R * r + W_U * u + W_I * i + W_T * t_q - p
    return {"S": round(s, 3), "R": round(r, 2), "U": round(u, 2), "I": round(i, 2), "T": round(t_q, 2), "P": round(p, 2)}


class Interviewer:
    def __init__(self, discovery: Discovery) -> None:
        self.d = discovery

    # ----- pool -----

    def add(
        self,
        disc: dict[str, Any],
        live: LiveSession | None,
        *,
        text: str,
        origin: str,
        kind: str = "question",
        reason: str = "",
        gap_id: str = "",
        item_id: str = "",
        parent_id: str = "",
        trigger: str = "",
        ask_when: str = "",
        step: str = "",
        importance: int = 3,
        urgency: float | None = None,
        status: str = WAITING,
        dedupe: bool = True,
        blocking: bool = False,
    ) -> dict[str, Any] | None:
        text = text.strip()
        if not text:
            return None
        if dedupe and self.duplicate(disc, text, kind) is not None:
            return None
        importance = max(1, min(5, int(_num(importance, 3))))
        question = {
            "id": self.d._next_id(disc, "Q"),
            "session": live.id if live else "",
            "kind": kind,
            "origin": origin,
            "gap_id": gap_id,
            "item_id": item_id,
            "parent_id": parent_id,
            "text": text,
            "asked_text": "",
            "reason": reason.strip(),
            "trigger": trigger.strip(),
            "ask_when": ask_when.strip(),
            "step": str(step or "").strip(),
            "importance": importance,
            "blocking": bool(blocking) or importance >= 5,
            "urgency": round(_clamp(urgency if urgency is not None else importance / 5), 2),
            "status": status,
            "created": now_iso(),
            "created_ms": _ms(),
            "ready_ms": _ms() if status == READY else 0,
            "asked": "",
            "asked_ms": 0,
            "times_asked": 0,
            "answer": None,
            "answers": [],
            "demo": None,
        }
        disc["questions"].append(question)
        return question

    @staticmethod
    def duplicate(disc: dict[str, Any], text: str, kind: str = "question") -> dict[str, Any] | None:
        """Тот же вопрос по словам среди всех, что когда-либо были, включая снятые: снятый тоже не задаём заново."""
        for question in disc["questions"]:
            if question["kind"] == "relevance" or question["status"] == "rejected":
                continue
            if (kind == "confirm") != (question["kind"] == "confirm"):
                continue
            for other in (question["text"], question.get("asked_text") or ""):
                if other and (similar(text, other) or same_stems(text, other)):
                    return question
        return None

    def knowledge(self, disc: dict[str, Any], limit: int = KNOWN_LIMIT) -> list[str]:
        """Что сотрудник уже ответил и пояснил за все сеансы — чтобы ни одна модель не спрашивала это снова."""
        rows: list[tuple[str, str]] = []
        for question in disc["questions"]:
            if question["kind"] == "relevance":
                continue
            asked = _short(question.get("asked_text") or question["text"], 200)
            answers = [_short(a.get("text"), 300) for a in question.get("answers") or [] if (a.get("text") or "").strip()]
            if answers:
                rows.append((question.get("asked") or question.get("created") or "", f"{question['id']} «{asked}» → {' / '.join(answers)}"))
            elif question.get("resolved"):
                rows.append((question.get("created") or "", f"{question['id']} «{asked}» → {_short(question['resolved'], 300)}"))
        for item in disc["items"]:
            if item["category"] == "explanation" and item["status"] != "rejected" and not item.get("question_id"):
                rows.append((item.get("time") or "", f"{item['id']} сотрудник сам пояснил: {_short(item['text'], 300)}"))
        for gap in disc["gaps"]:
            if gap["status"] in {"answered", "closed"} and gap.get("resolution"):
                rows.append((gap.get("resolved") or "", f"пробел {gap['id']} «{_short(gap.get('question'), 150)}» — {_short(gap['resolution'], 200)}"))
        rows.sort(key=lambda row: row[0])
        return [text for _, text in rows[-limit:]]

    def _question_lines(self, disc: dict[str, Any]) -> list[str]:
        labels = {WAITING: "в очереди", READY: "в очереди", INCOMPLETE: "ответ неполный", CONFIRMED: "есть ответ", SKIPPED: "пропущен", DROPPED: "снят"}
        lines = []
        for question in disc["questions"]:
            if question["kind"] == "relevance" or question["status"] == "rejected":
                continue
            label = labels.get(question["status"], "задан")
            lines.append(f"{question['id']} [{label}] {_short(question.get('asked_text') or question['text'], 200)}")
        return lines[-60:]

    def triage(self, disc: dict[str, Any], texts: list[str], extra_known: list[str] | None = None) -> list[dict[str, str]]:
        """Новый вопрос — повтор по смыслу или уже есть ответ? Вызывать вне блокировки хранилища: идёт запрос к модели."""
        verdicts: list[dict[str, str] | None] = []
        ask: list[int] = []
        for index, text in enumerate(texts):
            same = self.duplicate(disc, text, "confirm" if text.startswith("Правильно ли я понял") else "question")
            if same is not None:
                verdicts.append({"verdict": "duplicate", "id": same["id"], "note": ""})
            else:
                verdicts.append(None)
                ask.append(index)
        if ask and gemini_text.available():
            known = self.knowledge(disc) + list(extra_known or [])
            try:
                out = gemini_text.ask_json(
                    TRIAGE_SYSTEM,
                    triage_prompt([texts[i] for i in ask], self._question_lines(disc), known),
                    temperature=0.1,
                    timeout=TRIAGE_TIMEOUT_S,
                )
            except gemini_text.GeminiError:
                out = {}
            ids = {q["id"] for q in disc["questions"]} | {i["id"] for i in disc["items"]}
            for row in out.get("results") or []:
                if not isinstance(row, dict):
                    continue
                n = int(_num(row.get("n"), 0)) - 1
                verdict = _text(row.get("verdict")).lower()
                if not 0 <= n < len(ask) or verdict not in {"duplicate", "answered"}:
                    continue
                ref = _text(row.get("id"))
                if verdict == "duplicate" and ref not in ids:
                    continue
                verdicts[ask[n]] = {"verdict": verdict, "id": ref if ref in ids else "", "note": _text(row.get("note"))}
        return [v or {"verdict": "new", "id": "", "note": ""} for v in verdicts]

    def add_screened(self, live: LiveSession, rows: list[dict[str, Any]], origin: str) -> list[str]:
        """Вопросы от моделей: сначала проверка на повтор по смыслу, потом в очередь."""
        rows = [row for row in rows if isinstance(row, dict) and _text(row.get("text"))][:4]
        if not rows:
            return []
        _, disc = self._snapshot(live)
        verdicts = self.triage(disc, [_text(row.get("text")) for row in rows])
        now = _ms()
        added: list[str] = []
        notes: list[str] = []
        with self.d._edit(live.project_id, live.process_id) as (_, current):
            for row, verdict in zip(rows, verdicts):
                if verdict["verdict"] == "duplicate":
                    same = next((q for q in current["questions"] if q["id"] == verdict["id"]), None)
                    if same is not None and same["status"] in POOL:
                        live.scores[same["id"]] = (0.8, 0.6, now)
                    notes.append(f"повтор {verdict['id']}")
                    continue
                if verdict["verdict"] == "answered":
                    notes.append(f"уже есть ответ {verdict['id']}".strip())
                    continue
                question = self.add(
                    current,
                    live,
                    text=_text(row.get("text")),
                    origin=origin,
                    reason=_text(row.get("why")),
                    trigger=_text(row.get("trigger")),
                    ask_when=_text(row.get("ask_when")),
                    step=_text(row.get("step")),
                    importance=int(_num(row.get("importance"), 3)),
                    blocking=bool(row.get("blocking")) or int(_num(row.get("importance"), 3)) >= 5,
                )
                if question:
                    added.append(question["id"])
                    live.scores[question["id"]] = (0.6, 0.5, now)
        if notes:
            live.decision = "Новые вопросы не добавлены: " + ", ".join(notes)
        if added:
            self.d._publish(live.project_id)
        return added

    # ----- gaps closed by answers -----

    @staticmethod
    def _open_gaps(disc: dict[str, Any]) -> list[str]:
        return [
            f"{gap['id']} [{'частично' if gap['status'] == 'partial' else 'открыт'}] {_short(gap.get('question'), 200)}"
            for gap in disc["gaps"]
            if gap["status"] in {"open", "partial"}
        ][:25]

    @staticmethod
    def resolve_gaps(disc: dict[str, Any], rows: Any, source: str) -> list[str]:
        """Пробелы, которые закрыл ответ или показ: снимаем и вопросы по ним из очереди."""
        closed: list[str] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            gap = next((g for g in disc["gaps"] if g["id"] == _text(row.get("id"))), None)
            status = _text(row.get("status") or row.get("verdict")).lower()
            if gap is None or gap["status"] not in {"open", "partial"} or status not in {"answered", "not_applicable", "partial"}:
                continue
            note = _text(row.get("note"))
            if status == "partial":
                gap["status"] = "partial"
                if note:
                    gap["resolution"] = f"Частично: {note}"
                    gap["resolved"] = now_iso()
                continue
            gap["status"] = "answered" if status == "answered" else "closed"
            gap["resolution"] = (note or "Прояснилось в ответах") if status == "answered" else f"Неприменимо: {note or 'в работе сотрудника этого нет'}"
            gap["resolved"] = now_iso()
            gap["resolved_by"] = source
            closed.append(gap["id"])
            for question in disc["questions"]:
                if question.get("gap_id") == gap["id"] and question["status"] in POOL:
                    question["status"] = DROPPED
                    question["skip_reason"] = f"Пробел {gap['id']} закрыт: {gap['resolution']}"
                    question["resolved"] = gap["resolution"]
        return closed

    def review_pool(self, project_id: str, process_id: str, live: LiveSession | None = None) -> dict[str, int]:
        """Сверка очереди и пробелов с ответами всех сеансов: снимает уже отвеченное, неприменимое и повторы."""
        if live is not None:
            live.reviewing = True
        try:
            process = self.d._process(project_id, process_id)
            disc = process["discovery"]
            known = self.knowledge(disc)
            pool = [q for q in disc["questions"] if q["status"] in POOL and q["kind"] == "question"]
            gaps = self._open_gaps(disc)
            if not known or not (pool or gaps) or not gemini_text.available():
                return {"questions": 0, "gaps": 0}
            lines = [f"{q['id']}{' [пробел ' + q['gap_id'] + ']' if q.get('gap_id') else ''} {_short(q['text'], 220)}" for q in pool[:50]]
            try:
                out = gemini_text.ask_json(
                    REVIEW_SYSTEM,
                    review_prompt(f"{process.get('code', '')} {process.get('name', '')}".strip(), lines, gaps, known),
                    temperature=0.1,
                    timeout=REVIEW_TIMEOUT_S,
                )
            except gemini_text.GeminiError as exc:
                if live is not None:
                    live.decision = f"Сверка очереди не удалась: {exc}"
                return {"questions": 0, "gaps": 0}
            reasons = {"answered": "Уже есть ответ", "not_applicable": "Неприменимо", "duplicate": "Повтор"}
            dropped = 0
            with self.d._edit(project_id, process_id) as (_, current):
                closed = self.resolve_gaps(current, out.get("gaps"), "сверка очереди")
                by_id = {q["id"]: q for q in current["questions"]}
                for row in out.get("questions") or []:
                    if not isinstance(row, dict):
                        continue
                    question = by_id.get(_text(row.get("id")))
                    verdict = _text(row.get("verdict")).lower()
                    if question is None or question["status"] not in POOL or verdict not in reasons:
                        continue
                    other = by_id.get(_text(row.get("of")))
                    if verdict == "duplicate" and (other is None or other["id"] == question["id"] or other["status"] not in POOL):
                        continue
                    note = _text(row.get("note"))
                    question["status"] = DROPPED
                    question["skip_reason"] = f"{reasons[verdict]}: {note or (other or {}).get('id', '')}".strip(": ")
                    if verdict != "duplicate":
                        question["resolved"] = f"{reasons[verdict]}: {note}" if note else reasons[verdict]
                        if question.get("gap_id"):
                            closed += self.resolve_gaps(current, [{"id": question["gap_id"], "status": verdict, "note": note}], "сверка очереди")
                    dropped += 1
            if dropped or closed:
                self.d.pipeline._log(project_id, f"Сверка очереди с ответами: снято вопросов {dropped}, закрыто пробелов {len(closed)}")
                self.d._publish(project_id)
            return {"questions": dropped, "gaps": len(closed)}
        finally:
            if live is not None:
                live.reviewing = False

    def seed(self, disc: dict[str, Any], live: LiveSession | None = None) -> int:
        """Пробелы инструкции → вопросы в очереди «ожидает контекста»."""
        covered = {q["gap_id"] for q in disc["questions"] if q.get("gap_id") and q["status"] != "rejected"}
        added = 0
        for gap in disc["gaps"]:
            if gap["status"] not in {"open", "partial"} or gap["id"] in covered or not gap.get("question"):
                continue
            question = self.add(
                disc,
                live,
                text=gap["question"],
                origin="gap",
                reason=gap.get("problem") or "В инструкции этого нет",
                gap_id=gap["id"],
                trigger=gap.get("observe") or "",
                step=gap.get("step") or "",
                importance=IMPORTANCE.get(gap.get("priority"), 3),
                urgency=URGENCY.get(gap.get("priority"), 0.5),
            )
            added += question is not None
        return added

    # ----- context for the models -----

    def _snapshot(self, live: LiveSession) -> tuple[dict[str, Any], dict[str, Any]]:
        process = self.d._process(live.project_id, live.process_id)
        return process, process["discovery"]

    def context(self, live: LiveSession, process: dict[str, Any], disc: dict[str, Any], *, window_ms: int = 60_000) -> dict[str, Any]:
        now = _ms()
        events = live.observer.events_since(now - window_ms) if live.observer else []
        events = [event for event in events if (event.get("window") or "") not in OWN_WINDOWS][-40:]
        category = {"fact": "наблюдение", "explanation": "пояснение сотрудника", "hypothesis": "предположение", "rule": "правило"}
        items = [
            f"{item['id']} [{category.get(item['category'], item['category'])}] {item['text']}"
            for item in disc["items"]
            if item["status"] != "rejected" and (item.get("evidence") or {}).get("session") == live.id
        ][-10:]
        rules = [f"- {item['text']}" for item in disc["items"] if item["category"] == "rule" and item["status"] != "rejected"][-10:]
        dialog = [f"{'ИИ' if turn['who'] == 'ai' else 'Сотрудник'}: {turn['text']}" for turn in live.dialog[-10:]]
        observer = live.observer
        pause = []
        if observer and observer.last_action_ms:
            pause.append(f"Последний щелчок или ввод — {(now - observer.last_action_ms) // 1000} с назад")
        if live.screen_changed_ms:
            pause.append(f"экран не меняется {(now - live.screen_changed_ms) // 1000} с")
        return {
            "now": time.strftime("%H:%M:%S", time.localtime(now / 1000)),
            "pause": "; ".join(pause) + "." if pause else "",
            "process": f"{process.get('code', '')} {process.get('name', '')}".strip(),
            "steps": _steps_block(disc),
            "stage": live.stage,
            "events": [describe_event(event) for event in events],
            "items": items,
            "known": self.knowledge(disc),
            "rules": rules,
            "dialog": dialog,
            "gaps": self._open_gaps(disc),
            "library": knowledge.clip(live.library, knowledge.DIALOG_LIMIT),
        }

    def _frame(self, live: LiveSession) -> list[str]:
        return [live.frame] if live.frame and _ms() - live.frame_ms < FRAME_FRESH_MS else []

    @staticmethod
    def _pool_line(question: dict[str, Any]) -> str:
        labels = {WAITING: "ожидает контекста", READY: "готов к показу", INCOMPLETE: "ответ неполный"}
        parts = [labels.get(question["status"], question["status"])]
        if question.get("gap_id"):
            parts.append(f"пробел {question['gap_id']}")
        if question.get("kind") == "relevance":
            parts.append("относится ли действие к процессу")
        line = f"{question['id']} [{'; '.join(parts)}] {question['text']}"
        if question.get("trigger"):
            line += f" | Актуален, когда: {question['trigger']}"
        if question.get("ask_when"):
            line += f" | Удобно спросить: {question['ask_when']}"
        if question.get("step"):
            line += f" | Шаг: {question['step']}"
        return line

    # ----- orchestrator -----

    def loop(self, live: LiveSession) -> None:
        while not live.stop.wait(1.0):
            try:
                self.tick(live)
            except Exception as exc:  # noqa: BLE001
                live.decision = f"Ошибка диспетчера: {exc}"

    def tick(self, live: LiveSession) -> None:
        if live.stop.is_set():
            return
        now = _ms()
        self._maybe_track(live, now)
        if live.demo is not None or live.busy:
            return
        with self.d._lock:
            project = self.d.store.get(live.project_id)
            process = next((p for p in project["processes"] if p["id"] == live.process_id), None)
            if process is None:
                return
            disc = process.get("discovery") or {}
            questions = list(disc.get("questions") or [])
            context = ""
            if not gemini_text.available():
                recent = live.observer.events_since(now - 90_000) if live.observer else []
                context = " ".join(describe_event(event) for event in recent) + " " + " ".join(
                    i["text"] for i in (disc.get("items") or [])[-8:] if (i.get("evidence") or {}).get("session") == live.id
                )
        open_question = next((q for q in questions if q["status"] in OPEN and q.get("session") == live.id), None)
        if open_question is not None:
            limit = FINISH_UNANSWERED_MS if live.finishing else UNANSWERED_MS
            if open_question["status"] == ASKED and now - int(open_question.get("asked_ms") or now) > limit:
                self._unanswered(live, open_question["id"])
                return
            decision = f"Задан {open_question['id']} — жду ответа" if open_question["status"] != DEMO else f"Идёт показ по {open_question['id']}"
            if decision != live.decision:
                live.decision = decision
                self.d._emit({"event": "pool", "sessionId": live.id, "counts": live.pool_counts, "decision": decision})
            return
        if live.reviewing:
            decision = "Сверяю очередь вопросов с прежними ответами"
            if decision != live.decision:
                live.decision = decision
                self.d._emit({"event": "pool", "sessionId": live.id, "counts": live.pool_counts, "decision": decision})
            return
        if live.finishing:
            self._finish_tick(live, questions, now)
            return
        seen = _stems(context) if context else set()
        changes: dict[str, str] = {}
        candidates: list[tuple[dict[str, Any], float, float]] = []
        for question in questions:
            if not eligible(question, now):
                continue
            if question["kind"] == "relevance" and now - int(question.get("created_ms") or now) > RELEVANCE_STALE_MS:
                changes[question["id"]] = DROPPED
                continue
            r, timing = self._relevance(live, question, now, seen)
            if question["status"] == WAITING and r >= R_READY:
                changes[question["id"]] = READY
            elif question["status"] == READY and r < R_FADE:
                changes[question["id"]] = WAITING
            if r >= R_READY or (question["status"] == READY and r >= R_FADE):
                candidates.append((question, r, timing))
        if changes:
            self._set_status(live, changes)
        counts = self._counts(questions, changes)
        decision = self._decide(live, questions, candidates, now)
        if decision != live.decision or counts != live.pool_counts:
            live.decision, live.pool_counts = decision, counts
            self.d._emit({"event": "pool", "sessionId": live.id, "counts": counts, "decision": decision})

    def _relevance(self, live: LiveSession, question: dict[str, Any], now: int, seen: set[str]) -> tuple[float, float]:
        r, timing, at = live.scores.get(question["id"], (0.0, 0.0, 0))
        fade = _clamp(1 - (now - at) / RELEVANCE_TTL_MS) if at else 0.0
        r *= fade
        if seen:
            target = _stems(" ".join(str(question.get(key) or "") for key in ("trigger", "ask_when", "text", "step")))
            words = min(1.0, len(seen & target) / 4)
            if words > r:
                return words, 1.0
        return r, timing

    @staticmethod
    def _counts(questions: list[dict[str, Any]], changes: dict[str, str]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for question in questions:
            status = changes.get(question["id"], question["status"])
            counts[status] = counts.get(status, 0) + 1
        return counts

    def _decide(self, live: LiveSession, questions: list[dict[str, Any]], candidates: list[tuple[dict[str, Any], float, float]], now: int) -> str:
        live.awaiting_moment = False
        if not candidates:
            return "Подходящего вопроса нет — молчу"
        asked = sum(1 for q in questions if q.get("session") == live.id and q.get("asked_ms") and q["kind"] == "question")
        if asked >= MAX_SESSION_QUESTIONS:
            return f"Лимит вопросов за сеанс ({MAX_SESSION_QUESTIONS}) — дальше только фиксирую"
        if now < live.paused_until_ms:
            return "Сотрудник попросил не отвлекать — вопросы отложены"
        observer = live.observer
        t, typing = convenience(
            now,
            last_action_ms=observer.last_action_ms if observer else 0,
            last_key_ms=observer.last_key_ms if observer else 0,
            screen_changed_ms=live.screen_changed_ms,
            settled=bool(live.stage.get("settled")) and now - live.stage_ms < SETTLED_MS,
        )
        scored = []
        for question, r, timing in candidates:
            parts = score(
                question,
                r=r,
                timing=timing,
                t=t,
                typing=typing,
                now=now,
                last_question_ms=live.last_question_ms,
                deferred=live.deferred.get(question["id"], 0) > now,
            )
            scored.append((parts["S"], question, parts, timing))
        scored.sort(key=lambda row: -row[0])
        process_questions = [row for row in scored if row[1].get("kind") == "question"]
        if process_questions:
            scored = process_questions
        live.last_scores = {q["id"]: p for _, q, p, _ in scored[:5]}
        timely = [row for row in scored if row[3] >= TIMING_MIN and row[0] >= S_ASK]
        best_s, best, parts, timing = timely[0] if timely and scored[0][3] < TIMING_MIN else scored[0]
        label = f"{best['id']} (S={best_s:.2f}: R={parts['R']} U={parts['U']} I={parts['I']} T={parts['T']} P={parts['P']})"
        if typing:
            # Актуальность оцениваем так, будто момент удобный: иначе штраф за ввод маскирует готовый вопрос.
            ideal = max(
                (
                    score(question, r=r, timing=timing, t=1.0, typing=False, now=now, last_question_ms=live.last_question_ms, deferred=False)["S"],
                    question["id"],
                )
                for question, r, timing in candidates
            )
            if ideal[0] >= S_ASK:
                return f"Готов вопрос {ideal[1]} (S без ввода={ideal[0]:.2f}), но сотрудник вводит данные — откладываю"
        if best_s < S_ASK:
            return f"Вопрос {label} пока не настолько уместен — молчу"
        live.awaiting_moment = timing < TIMING_MIN
        if live.awaiting_moment:
            when = f" ({best['ask_when']})" if best.get("ask_when") else ""
            return f"Вопрос {label} актуален, но момент для него неудобный{when} — жду"
        if now - live.last_question_ms < MIN_GAP_MS or now - live.last_turn_ms < TURN_QUIET_MS:
            return f"Готов вопрос {label}, выдерживаю паузу после прошлого вопроса"
        if t < T_MIN:
            return f"Готов вопрос {label}, жду, когда сотрудник закончит действие"
        live.busy = "phrase"
        threading.Thread(target=self._ask, args=(live, best["id"]), name=f"ask-{live.id}", daemon=True).start()
        return f"Задаю {label}"

    @staticmethod
    def finish_pool(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """При завершении записи задаём все вопросы сеанса, которые ещё не прозвучали."""
        pool = [
            q
            for q in questions
            if q["status"] in POOL
            and q["kind"] == "question"
            and int(q.get("times_asked") or 0) < 2
            and int(q.get("unanswered") or 0) < MAX_UNANSWERED
        ]
        pool.sort(key=lambda q: (-int(q.get("importance") or 3), -_num(q.get("urgency"), 0.5), int(q.get("created_ms") or 0)))
        return pool

    def _finish_tick(self, live: LiveSession, questions: list[dict[str, Any]], now: int) -> None:
        """Сотрудник завершает: задаём оставшиеся вопросы подряд, затем сигналим о финализации."""
        pool = self.finish_pool(questions)
        if not pool:
            if not live.finalized:
                live.finalized = True
                self.d._emit({"event": "finalize", "sessionId": live.id})
            decision = "Все вопросы заданы — собираю предложения"
            if decision != live.decision:
                live.decision = decision
                self.d._emit({"event": "pool", "sessionId": live.id, "counts": self._counts(questions, {}), "decision": decision, "remaining": 0})
            return
        # Небольшая пауза, чтобы не задать следующий вопрос мгновенно после ответа на предыдущий.
        if live.busy or now - live.last_turn_ms < 2_500 or now - live.last_question_ms < 2_500:
            return
        best = pool[0]
        decision = f"Завершение: дозадаю {best['id']} (осталось {len(pool)})"
        if decision != live.decision:
            live.decision = decision
            self.d._emit(
                {"event": "pool", "sessionId": live.id, "counts": self._counts(questions, {}), "decision": decision, "remaining": len(pool)}
            )
        live.busy = "phrase"
        threading.Thread(target=self._ask, args=(live, best["id"]), kwargs={"force": True}, name=f"ask-{live.id}", daemon=True).start()

    def _set_status(self, live: LiveSession, changes: dict[str, str]) -> None:
        now = _ms()
        with self.d._edit(live.project_id, live.process_id) as (_, disc):
            for question in disc["questions"]:
                status = changes.get(question["id"])
                if not status or question["status"] not in POOL:
                    continue
                question["status"] = status
                if status == READY:
                    question["ready_ms"] = now
                elif status == DROPPED:
                    question["skip_reason"] = "Момент прошёл — сотрудник уже занят другим"
        self.d._publish(live.project_id)

    @staticmethod
    def shelve(question: dict[str, Any], now: int) -> bool:
        """Вопрос остался без ответа. True — вернётся в очередь позже, False — больше не задаём."""
        question["unanswered"] = int(question.get("unanswered") or 0) + 1
        if question["kind"] == "question" and question["unanswered"] < MAX_UNANSWERED:
            question["status"] = WAITING
            question["not_before_ms"] = now + UNANSWERED_COOLDOWN_MS
            question["skip_reason"] = "Остался без ответа — вернусь к нему не раньше чем через 10 минут"
            return True
        question["status"] = SKIPPED if question["kind"] == "question" else DROPPED
        question["skip_reason"] = "Дважды остался без ответа" if question["kind"] == "question" else "Остался без ответа"
        return False

    def _unanswered(self, live: LiveSession, question_id: str) -> None:
        with self.d._edit(live.project_id, live.process_id) as (_, disc):
            question = next((q for q in disc["questions"] if q["id"] == question_id), None)
            if question is None or question["status"] != ASKED:
                return
            later = self.shelve(question, _ms())
        live.scores.pop(question_id, None)
        reason = "Вопрос остался без ответа — вернусь к нему позже." if later else "Вопрос остался без ответа — больше не спрашиваю."
        self.d._emit({"event": "question_closed", "sessionId": live.id, "questionId": question_id, "reason": reason})
        self.d._publish(live.project_id)

    def _ask(self, live: LiveSession, question_id: str, force: bool = False) -> None:
        try:
            process, disc = self._snapshot(live)
            question = next((q for q in disc["questions"] if q["id"] == question_id), None)
            if question is None or question["status"] not in POOL:
                return
            text, reason = question["text"], question.get("reason", "")
            options: list[dict[str, Any]] = []
            if gemini_text.available():
                history = self._thread(disc, question)
                try:
                    out = gemini_text.ask_json(PHRASE_SYSTEM, phrase_prompt(self.context(live, process, disc), question, history), self._frame(live))
                except gemini_text.GeminiError as exc:
                    out = {"ask": True}
                    live.decision = f"Формулировка без модели: {exc}"
                if out.get("ask") is False and out.get("answered") is True:
                    self._already_known(live, question_id, _text(out.get("reason")))
                    return
                if not force and out.get("ask") is False:
                    live.deferred[question_id] = _ms() + DEFER_MS
                    live.decision = f"{question_id}: модель считает, что сейчас не к месту — {_text(out.get('reason'))}"
                    return
                text = _text(out.get("text")) or text
                reason = _text(out.get("reason")) or reason
                if question["kind"] == "question":
                    options = answer_options(out.get("options"))
            now = _ms()
            observer = live.observer
            if live.stop.is_set() or live.demo is not None or (not force and observer and now - observer.last_key_ms < TYPING_MS):
                live.deferred[question_id] = now + 8_000
                return
            with self.d._edit(live.project_id, live.process_id) as (_, current):
                if any(q["status"] in OPEN and q.get("session") == live.id for q in current["questions"]):
                    return
                question = next((q for q in current["questions"] if q["id"] == question_id), None)
                if question is None or question["status"] not in POOL:
                    return
                shown = self._open(live, current, question, text, reason, options)
            self.d._emit({"event": "question", "sessionId": live.id, "question": shown})
            self.d._publish(live.project_id)
        finally:
            live.busy = ""

    def _already_known(self, live: LiveSession, question_id: str, reason: str) -> None:
        with self.d._edit(live.project_id, live.process_id) as (_, disc):
            question = next((q for q in disc["questions"] if q["id"] == question_id), None)
            if question is None or question["status"] not in POOL:
                return
            question["status"] = DROPPED
            question["resolved"] = reason or "Ответ уже есть в прежних ответах"
            question["skip_reason"] = f"Уже есть ответ: {question['resolved']}"
            if question.get("gap_id"):
                self.resolve_gaps(disc, [{"id": question["gap_id"], "status": "answered", "note": question["resolved"]}], "память процесса")
        live.scores.pop(question_id, None)
        live.decision = f"{question_id}: ответ уже известен — не спрашиваю"
        self.d._publish(live.project_id)

    def _open(
        self,
        live: LiveSession,
        disc: dict[str, Any],
        question: dict[str, Any],
        text: str,
        reason: str,
        options: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        now = _ms()
        if live.finishing:
            live.finish_left -= 1
        question["status"] = ASKED
        question["session"] = live.id
        question["asked_text"] = text
        question["asked_reason"] = reason
        question["asked_options"] = list(options or [])
        question["asked"] = now_iso()
        question["asked_ms"] = now
        question["times_asked"] = int(question.get("times_asked") or 0) + 1
        live.last_question_ms = now
        live.deferred.pop(question["id"], None)
        shown = {
            "id": question["id"],
            "kind": question["kind"],
            "origin": question.get("origin", ""),
            "text": text,
            "reason": reason,
            "parent_id": question.get("parent_id", ""),
            "score": live.last_scores.get(question["id"]),
            "options": list(options or []),
        }
        gap = next((g for g in disc["gaps"] if g["id"] == question.get("gap_id")), None)
        if gap:
            shown["gap"] = {"id": gap["id"], "kind": GAP_KINDS.get(gap["kind"], gap["kind"]), "quote": gap.get("quote", "")}
        self.dialog(live, "ai", text, question_id=question["id"])
        return shown

    # ----- stage tracker -----

    def on_events(self, live: LiveSession, batch: list[dict[str, Any]]) -> None:
        for event in batch:
            if (event.get("window") or "") in OWN_WINDOWS:
                continue
            if event.get("action") in SIGNIFICANT or (event.get("action") == "key" and event.get("key") == "Enter"):
                live.significant_ms = int(event.get("ts") or _ms())

    def _maybe_track(self, live: LiveSession, now: int) -> None:
        if live.tracking or not gemini_text.available() or now - live.tracked_ms < TRACK_MIN_MS:
            return
        changed = live.events_count > live.events_at_track or live.screen_changed_ms > live.tracked_ms or live.awaiting_moment
        if not (live.significant_ms > live.tracked_ms or (now - live.tracked_ms >= TRACK_PERIOD_MS and changed)):
            return
        live.tracking = True
        live.tracked_ms = now
        live.events_at_track = live.events_count
        threading.Thread(target=self._track, args=(live,), name=f"stage-{live.id}", daemon=True).start()

    def _track(self, live: LiveSession) -> None:
        try:
            process, disc = self._snapshot(live)
            pool = [q for q in disc["questions"] if q["status"] in POOL]
            pool.sort(key=lambda q: (-_num(q.get("urgency"), 0.5), -int(q.get("importance") or 3), q["created_ms"]))
            try:
                out = gemini_text.ask_json(
                    TRACKER_SYSTEM,
                    tracker_prompt(self.context(live, process, disc), [self._pool_line(q) for q in pool[:30]]),
                    self._frame(live),
                    temperature=0.2,
                )
            except gemini_text.GeminiError as exc:
                live.decision = f"Этап не определён: {exc}"
                return
            now = _ms()
            live.stage = {
                "step": _text(out.get("step")),
                "stage": _text(out.get("stage")),
                "doing": _text(out.get("doing")),
                "activity": _text(out.get("activity")),
                "settled": bool(out.get("settled")),
            }
            live.stage_ms = now
            ids = {q["id"] for q in pool}
            for row in out.get("questions") or []:
                if isinstance(row, dict) and _text(row.get("id")) in ids:
                    live.scores[_text(row["id"])] = (_clamp(_num(row.get("relevance"))), _clamp(_num(row.get("timing"))), now)
            added = self.add_screened(live, list(out.get("new_questions") or []), "stage")
            self.d._emit({"event": "stage", "sessionId": live.id, "stage": live.stage, "newQuestions": added})
        finally:
            live.tracking = False

    # ----- conversation manager -----

    def dialog(self, live: LiveSession, who: str, text: str, **extra: Any) -> None:
        turn = {"who": who, "text": text, "time": now_iso(), **{k: v for k, v in extra.items() if v}}
        live.dialog.append(turn)
        del live.dialog[:-60]
        try:
            with open(live.folder / "dialog.jsonl", "a", encoding="utf-8") as handle:
                handle.write(json.dumps(turn, ensure_ascii=False) + "\n")
        except OSError:
            pass

    @staticmethod
    def _root(disc: dict[str, Any], question: dict[str, Any]) -> dict[str, Any]:
        seen = set()
        while question.get("parent_id") and question["id"] not in seen:
            seen.add(question["id"])
            parent = next((q for q in disc["questions"] if q["id"] == question["parent_id"]), None)
            if parent is None:
                break
            question = parent
        return question

    def _thread(self, disc: dict[str, Any], question: dict[str, Any]) -> list[str]:
        """Предыдущие вопросы и ответы по этой же теме."""
        root = self._root(disc, question)
        chain = [q for q in disc["questions"] if q["id"] == root["id"] or self._root(disc, q)["id"] == root["id"]]
        lines = []
        for item in chain:
            for answer in item.get("answers") or []:
                lines.append(f"Ранее спрашивали: {item.get('asked_text') or item['text']}\nОтвет сотрудника: {answer.get('text', '')}")
        return lines[-6:]

    def _follow_ups(self, disc: dict[str, Any], question: dict[str, Any]) -> int:
        root = self._root(disc, question)
        return sum(1 for q in disc["questions"] if q.get("parent_id") and self._root(disc, q)["id"] == root["id"] and q.get("origin") == "dialog")

    def utter(self, session_id: str, text: str, via: str = "text", question_id: str = "", final: bool = False) -> dict[str, Any]:
        live = self.d._session(session_id)
        text = text.strip()
        if not text:
            raise PipelineError("Пустая реплика")
        with live.turn_lock:
            live.busy = "turn"
            try:
                return self._turn(live, text, via, question_id, final)
            finally:
                live.busy = ""
                live.last_turn_ms = _ms()
                live.significant_ms = _ms()

    def _turn(self, live: LiveSession, text: str, via: str, question_id: str, final: bool) -> dict[str, Any]:
        process, disc = self._snapshot(live)
        question = next(
            (q for q in disc["questions"] if q["status"] in OPEN and q.get("session") == live.id and (not question_id or q["id"] == question_id)),
            None,
        )
        left = max(0, MAX_FOLLOW_UPS - self._follow_ups(disc, question)) if question else 0
        out: dict[str, Any] = {}
        error = ""
        if gemini_text.available():
            try:
                out = gemini_text.ask_json(
                    TURN_SYSTEM,
                    turn_prompt(self.context(live, process, disc), question, self._thread(disc, question) if question else [], left, text, via),
                    self._frame(live),
                )
            except gemini_text.GeminiError as exc:
                error = str(exc)
        kind = _text(out.get("type")).lower()
        if kind not in {"answer", "question", "command", "comment", "incomplete", "chatter"}:
            kind = "answer" if question else "comment"
        if kind == "incomplete" and not final:
            return {"type": "incomplete"}
        if kind == "incomplete":
            kind = "answer" if question else "comment"
        if kind == "chatter":
            self.dialog(live, "me", text, via=via, chatter=True)
            return {"type": "chatter"}
        self.dialog(live, "me", text, via=via, question_id=question["id"] if question else "")
        command = _text(out.get("command")).lower()
        command = command if kind == "command" and command in {"demo_start", "demo_end", "skip", "pause"} else ""
        status = _text(out.get("answer_status")).lower()
        if kind == "answer" and status == "off_topic":
            kind = "comment"
        verdict = _text(out.get("verdict")).lower()
        reply = _text(out.get("reply"))
        confirm = out.get("confirm") if isinstance(out.get("confirm"), dict) else None
        if confirm and _text(confirm.get("statement")) and kind in {"answer", "comment"}:
            confirm = self._worth_confirming(disc, confirm, question, text)
        shown = None
        author = self.d.store.author(live.project_id)
        with self.d._edit(live.project_id, live.process_id) as (_, current):
            open_q = next((q for q in current["questions"] if question and q["id"] == question["id"]), None)
            if kind in {"answer", "comment"}:
                item = self.d._add_item(
                    current,
                    "explanation",
                    text,
                    author=author,
                    via=via,
                    question_id=open_q["id"] if open_q and kind == "answer" else "",
                    gap_id=open_q.get("gap_id", "") if open_q and kind == "answer" else "",
                    unprompted=kind == "comment",
                    evidence=self.d._evidence(live, since_ms=open_q.get("asked_ms") if open_q and kind == "answer" else None),
                )
            else:
                item = None
            if open_q is not None and kind == "answer" and open_q["status"] in OPEN:
                if open_q["kind"] == "question":
                    complete = status != "incomplete" or not out
                    self._record_answer(current, open_q, text, via, author, item, complete)
                else:
                    choice = verdict if verdict in {"yes", "no"} else "fix"
                    self.d._apply_choice(live, current, open_q, choice, "" if choice == "yes" and len(text) < 25 else text, author)
                follow = _text(out.get("follow_up"))
                if open_q["kind"] == "question" and status == "incomplete" and follow and left > 0:
                    root = self._root(current, open_q)
                    child = self.add(
                        current,
                        live,
                        text=follow,
                        origin="dialog",
                        reason=_text(out.get("follow_up_reason")) or "Уточнение к вашему ответу",
                        gap_id=root.get("gap_id", ""),
                        parent_id=root["id"],
                        importance=int(root.get("importance") or 3),
                        status=READY,
                    )
                    if child:
                        shown = self._open(live, current, child, follow, child["reason"], answer_options(out.get("follow_up_options")))
            if command == "skip" and open_q is not None and open_q["status"] in OPEN:
                open_q["status"] = SKIPPED
                open_q["skip_reason"] = "Сотрудник попросил пропустить"
            if command == "pause":
                live.paused_until_ms = _ms() + PAUSE_MS
            if kind in {"answer", "comment"}:
                self.resolve_gaps(current, out.get("gaps"), item["id"] if item else "ответ сотрудника")
            if shown is None and confirm and kind in {"answer", "comment"}:
                shown = self._confirm(live, current, confirm, open_q, source=f"Слова сотрудника ({item['id']})" if item else "Слова сотрудника")
        new_questions = list(out.get("new_questions") or [])
        if new_questions:
            threading.Thread(target=self.add_screened, args=(live, new_questions, "dialog"), name=f"triage-{live.id}", daemon=True).start()
        if shown is not None and shown.get("kind") == "confirm" and len(reply) > 40:
            reply = "Понял."
        if not reply:
            reply = {
                "answer": "Записал ваш ответ.",
                "comment": "Записал ваше пояснение.",
                "question": "Не смог разобрать вопрос — повторите, пожалуйста.",
                "command": "Хорошо.",
            }.get(kind, "Понял.")
        if command == "pause":
            reply = reply or "Хорошо, не буду отвлекать несколько минут."
        self.dialog(live, "ai", reply)
        self.d._publish(live.project_id)
        return {
            "type": kind,
            "reply": reply,
            "command": command,
            "answerStatus": status if question else "",
            "questionId": question["id"] if question else "",
            "question": shown,
            "item": item["id"] if item else "",
            "error": error,
        }

    def _record_answer(
        self, disc: dict[str, Any], question: dict[str, Any], text: str, via: str, author: str, item: dict[str, Any] | None, complete: bool
    ) -> None:
        answer = {"text": text, "via": via, "author": author, "time": now_iso(), "item_id": item["id"] if item else "", "complete": complete}
        question["answer"] = answer
        question.setdefault("answers", []).append(answer)
        root = self._root(disc, question)
        for target in {question["id"]: question, root["id"]: root}.values():
            target["status"] = CONFIRMED if complete else INCOMPLETE
        gap_id = root.get("gap_id") or question.get("gap_id")
        for gap in disc["gaps"]:
            if gap["id"] == gap_id and gap["status"] in {"open", "partial"}:
                gap["status"] = "answered" if complete else "partial"

    def _worth_confirming(self, disc: dict[str, Any], confirm: dict[str, Any], question: dict[str, Any] | None, said: str) -> dict[str, Any] | None:
        """Подтверждаем только вывод шире сказанного: пересказ ясного ответа и уже подтверждённое не переспрашиваем."""
        statement = _text(confirm.get("statement")).rstrip("?. ")
        if not statement:
            return None
        asked = (question.get("asked_text") or question["text"]) if question else ""
        where = f" на вопрос «{_short(asked, 200)}»" if asked else ""
        verdict = self.triage(disc, [f"Правильно ли я понял, что {statement}?"], [f"Только что сотрудник{where} сказал: {_short(said, 400)}"])[0]
        return confirm if verdict["verdict"] == "new" else None

    def _confirm(self, live: LiveSession, disc: dict[str, Any], confirm: dict[str, Any], source_q: dict[str, Any] | None, *, source: str) -> dict[str, Any] | None:
        statement = _text(confirm.get("statement")).rstrip("?. ")
        if any(similar(statement, i["text"]) for i in disc["items"] if i["category"] in {"rule", "hypothesis"} and i["status"] != "rejected" and i.get("candidate_rule")):
            return None
        root = self._root(disc, source_q) if source_q else None
        # Одно подтверждение на тему вопроса: второе почти всегда пересказывает первое.
        if root and any(q["kind"] == "confirm" and q.get("parent_id") == root["id"] for q in disc["questions"]):
            return None
        if statement and self.duplicate(disc, f"Правильно ли я понял, что {statement[0].lower() + statement[1:]}?", "confirm"):
            return None
        item = self.d._add_item(
            disc,
            "hypothesis",
            statement,
            source="gemini",
            candidate_rule=True,
            condition=_text(confirm.get("condition")),
            decision_maker=_text(confirm.get("decision_maker")),
            based_on=source,
            question_id=source_q["id"] if source_q else "",
            gap_id=(root or {}).get("gap_id", ""),
            evidence=self.d._evidence(live, since_ms=(source_q or {}).get("asked_ms")),
        )
        text = f"Правильно ли я понял, что {statement[0].lower() + statement[1:] if statement else statement}?"
        question = self.add(
            disc,
            live,
            text=text,
            origin="dialog",
            kind="confirm",
            reason="Подтвердите — тогда это войдёт в модель процесса как правило" if confirm.get("is_rule", True) else "Подтвердите или поправьте, как я понял",
            gap_id=(root or {}).get("gap_id", ""),
            item_id=item["id"],
            parent_id=(root or {}).get("id", ""),
            status=READY,
        )
        if question is None:
            return None
        shown = self._open(live, disc, question, text, question["reason"])
        shown["rule"] = statement
        return shown

    def demo_turn(self, live: LiveSession, question_id: str, seconds: int, events: str, speech: str, frames: list[str]) -> dict[str, Any]:
        with live.turn_lock:
            live.busy = "turn"
            try:
                process, disc = self._snapshot(live)
                question = next((q for q in disc["questions"] if q["id"] == question_id), None)
                if question is None:
                    raise PipelineError("Вопрос не найден")
                out: dict[str, Any] = {}
                error = ""
                if gemini_text.available():
                    try:
                        out = gemini_text.ask_json(DEMO_SYSTEM, demo_prompt(self.context(live, process, disc), question, seconds, events, speech), frames[:2])
                    except gemini_text.GeminiError as exc:
                        error = str(exc)
                shown_text = _text(out.get("shown")) or "Сотрудник показал на экране (см. видео и журнал действий)"
                if speech:
                    shown_text += f"\nСотрудник пояснил: {speech}"
                confirm = out.get("confirm") if isinstance(out.get("confirm"), dict) else None
                if confirm and _text(confirm.get("statement")):
                    confirm = self._worth_confirming(disc, confirm, question, shown_text)
                author = self.d.store.author(live.project_id)
                shown = None
                with self.d._edit(live.project_id, live.process_id) as (_, current):
                    target = next((q for q in current["questions"] if q["id"] == question_id), None)
                    record = target.get("demo") or {}
                    evidence: dict[str, Any] = {"session": live.id, "time": now_iso(), "events": record.get("events", [])[-40:]}
                    for key in ("video_from_ms", "video_to_ms"):
                        if key in record:
                            evidence[key] = record[key]
                    if record.get("frames"):
                        evidence["frame"] = record["frames"][0]
                    item = self.d._add_item(
                        current,
                        "explanation",
                        shown_text,
                        author=author,
                        via="demo",
                        interpreted=True,
                        question_id=question_id,
                        gap_id=target.get("gap_id", ""),
                        evidence=evidence,
                    )
                    complete = _text(out.get("answer_status")).lower() != "incomplete"
                    self._record_answer(current, target, shown_text, "demo", author, item, complete)
                    self.resolve_gaps(current, out.get("gaps"), item["id"])
                    if confirm:
                        shown = self._confirm(live, current, confirm, target, source=f"Демонстрация ({item['id']})")
                    follow = _text(out.get("follow_up"))
                    if shown is None and not complete and follow and self._follow_ups(current, target) < MAX_FOLLOW_UPS:
                        root = self._root(current, target)
                        child = self.add(
                            current,
                            live,
                            text=follow,
                            origin="dialog",
                            reason=_text(out.get("follow_up_reason")) or "Уточнение к показу",
                            gap_id=root.get("gap_id", ""),
                            parent_id=root["id"],
                            importance=int(root.get("importance") or 3),
                            status=READY,
                        )
                        if child:
                            shown = self._open(live, current, child, follow, child["reason"], answer_options(out.get("follow_up_options")))
                reply = _text(out.get("reply")) or "Показ записан."
                self.dialog(live, "ai", reply)
                self.d._publish(live.project_id)
                return {"reply": reply, "shown": shown_text, "question": shown, "error": error}
            finally:
                live.busy = ""
                live.last_turn_ms = _ms()
