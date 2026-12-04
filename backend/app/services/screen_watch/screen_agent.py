"""«Создать ИИ-агента» → «Видео экрана»: запись одного процесса, вопросы сотруднику, инструкция для агента.

Сотрудник показывает на экране, как он выполняет процесс, и сам останавливает запись. Gemini расшифровывает
фрагменты по ходу записи, как в наблюдении для регламента. После остановки и расшифровки хвоста агент
конфигурации 2 (тот же runner, что у разбора наблюдения) понимает, что это за процесс — на записи всегда один, —
и в чате задаёт открытые вопросы по одному. После каждого ответа он пересобирает список открытых вопросов:
закрытое ответом убирает, новое добавляет, и задаёт следующий самый важный. Когда вопросов нет,
он пишет инструкцию, и страница отправляет её вместо текста задачи в создание ИИ-агента.

Ход разбора — процесс, вопросы, ответы, инструкция, созданный агент — хранится в screen_watch_campaigns.agent,
расшифровки — в screen_watch_fragments, каждый ход агента — в истории серверных агентов.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.screen_watch import ScreenWatchCampaign, ScreenWatchFragment
from app.services.screen_watch import analyst, campaigns, documents
from app.services.server_agents import access_advisor

logger = logging.getLogger(__name__)

AGENT_TITLE = "Видео экрана: ИИ-агент по записи"
HISTORY_AGENT_ID = "server-screen-watch-agent"
TRANSCRIBING, THINKING, QUESTIONS, READY, CREATING, DONE, EMPTY, ERROR = (
    "transcribing",
    "thinking",
    "questions",
    "ready",
    "creating",
    "done",
    "empty",
    "error",
)
# Вопросы задаются по одному: после каждого ответа агент пересобирает список открытых.
# После стольких вопросов агент пишет инструкцию по тому, что есть.
MAX_ROUNDS = 8
MAX_QUESTIONS = 5
# Промежутков ленты после сжатия (простой убран, фрагменты одного процесса склеены).
MAX_TIMELINE = 240
ANSWER_LIMIT = 4000
REPLY_LIMIT = 1500
NO_ANSWER = "Не знаю"
# Последние фрагменты доходят с компьютера уже после остановки.
TAIL_WAIT = timedelta(seconds=40)
# Gemini так и не расшифровал часть фрагментов — разбираем по тому, что расшифровано.
TRANSCRIBE_LIMIT = timedelta(minutes=20)
POLL_S = 10
# Ход агента длится до documents.TURN_TIMEOUT_S; дольше — ход потерян (перезапуск сервера), начинаем заново.
RUN_LEASE = documents.RUN_LEASE
# Страница взяла инструкцию, но не сообщила о созданном агенте — инструкцию можно взять снова.
CLAIM_LEASE = timedelta(minutes=3)
WORK_ROOT = analyst.WORK_ROOT / "agent"
# Ходы идут потоками процесса API: ход, начатый до перезапуска, уже не закончится.
BOOT = uuid.uuid4().hex
# Ход, прерванный столько раз подряд (перезапуск, out of memory), сам больше не начинается.
MAX_RESTARTS = 2

_busy: set[str] = set()
_busy_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _at(value: Any) -> datetime | None:
    try:
        return analyst._utc(datetime.fromisoformat(str(value))) if value else None
    except ValueError:
        return None


def _state(row: ScreenWatchCampaign) -> dict[str, Any]:
    return dict(row.agent or {}) if isinstance(row.agent, dict) else {}


def _save(row: ScreenWatchCampaign, **changes: Any) -> dict[str, Any]:
    # JSON-колонка не отслеживает правку на месте — только новое значение целиком.
    state = {**_state(row), **changes}
    row.agent = state
    return state


def _agent_campaign(db: Session, campaign_id: str, *, lock: bool = False) -> ScreenWatchCampaign | None:
    row = db.get(ScreenWatchCampaign, campaign_id, with_for_update=lock)
    return row if row is not None and row.purpose == campaigns.AGENT else None


def recorded(row: ScreenWatchCampaign) -> None:
    """Сотрудник остановил запись. Коммитит вызывающий."""
    _save(row, stage=TRANSCRIBING, error="")


# ---------- что делать дальше ----------


def _counts(db: Session, campaign_id: str) -> tuple[int, int]:
    """Сколько фрагментов ещё ждут Gemini и сколько расшифровано."""
    rows = dict(
        db.execute(
            select(ScreenWatchFragment.status, func.count())
            .where(ScreenWatchFragment.campaign_id == campaign_id)
            .group_by(ScreenWatchFragment.status)
        ).all()
    )
    waiting = sum(int(rows.get(name, 0)) for name in ("pending", "processing", "error"))
    return waiting, int(rows.get("done", 0))


def _run_lost(state: dict[str, Any]) -> bool:
    started = _at(state.get("runStartedAt"))
    return started is None or state.get("runBoot") != BOOT or started < _now() - RUN_LEASE


def _due(row: ScreenWatchCampaign) -> bool:
    state = _state(row)
    stage = state.get("stage")
    return stage == TRANSCRIBING or (stage == THINKING and _run_lost(state))


def _advance(db: Session, row: ScreenWatchCampaign) -> str:
    """Следующий шаг: wait — ждём расшифровку, run — ход агента взят в работу, пусто — делать нечего."""
    state = _state(row)
    stage = state.get("stage")
    now = _now()
    if stage == TRANSCRIBING:
        finished = analyst._utc(row.finished_at) or now
        waiting, done = _counts(db, row.id)
        if now < finished + TAIL_WAIT or (waiting and now < finished + TRANSCRIBE_LIMIT):
            return "wait"
        if not done:
            _save(row, stage=EMPTY, error="Gemini не расшифровал ни одного фрагмента записи — запишите процесс ещё раз")
            return ""
        _save(row, stage=THINKING, runStartedAt=now.isoformat(), runBoot=BOOT, error="")
        return "run"
    if stage == THINKING and _run_lost(state):
        restarts = int(state.get("restarts") or 0) + (1 if state.get("runStartedAt") else 0)
        if restarts > MAX_RESTARTS:
            _save(row, stage=ERROR, runStartedAt="", restarts=0, error="Ход ИИ несколько раз подряд прерывался — нажмите «Повторить»")
            return ""
        _save(row, runStartedAt=now.isoformat(), runBoot=BOOT, restarts=restarts, error="")
        return "run"
    return ""


def _step(campaign_id: str) -> str:
    db = SessionLocal()
    try:
        row = _agent_campaign(db, campaign_id, lock=True)
        if row is None:
            return ""
        action = _advance(db, row)
        db.commit()
        return action
    finally:
        db.close()


def settle(db: Session, row: ScreenWatchCampaign) -> None:
    """Со страницы: ход, потерянный при перезапуске сервера, или инструкция, которую страница не донесла до агента."""
    state = _state(row)
    if state.get("stage") == CREATING:
        claimed = _at(state.get("claimedAt"))
        if claimed is None or claimed < _now() - CLAIM_LEASE:
            _save(row, stage=READY)
            db.commit()
    if _due(row):
        kick(row.id)


def resume() -> None:
    """Из тика: записи, остановленные из трея, пока страница закрыта, и ходы, прерванные перезапуском."""
    if access_advisor.runner_problem():
        return
    db = SessionLocal()
    try:
        rows = db.scalars(
            select(ScreenWatchCampaign).where(
                ScreenWatchCampaign.purpose == campaigns.AGENT,
                ScreenWatchCampaign.status == campaigns.FINISHED,
            )
        ).all()
        waiting = [row.id for row in rows if _due(row)]
    finally:
        db.close()
    for campaign_id in waiting:
        kick(campaign_id)


def kick(campaign_id: str) -> None:
    with _busy_lock:
        if campaign_id in _busy:
            return
    threading.Thread(target=run, args=(campaign_id,), name="screen-watch-agent", daemon=True).start()


def run(campaign_id: str) -> None:
    with _busy_lock:
        if campaign_id in _busy:
            return
        _busy.add(campaign_id)
    try:
        deadline = time.monotonic() + TRANSCRIBE_LIMIT.total_seconds() + 120
        while True:
            action = _step(campaign_id)
            if action == "run":
                _round(campaign_id)
                return
            if action != "wait" or time.monotonic() > deadline:
                return
            time.sleep(POLL_S)
    except Exception:
        logger.exception("screen watch agent %s failed", campaign_id)
    finally:
        with _busy_lock:
            _busy.discard(campaign_id)


# ---------- ход агента ----------


def _employee(row: ScreenWatchCampaign) -> str:
    who = row.fio or "сотрудник"
    return f"{who}, {row.position}" if row.position else who


def _timeline(db: Session, campaign_id: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(ScreenWatchFragment)
        .where(ScreenWatchFragment.campaign_id == campaign_id, ScreenWatchFragment.status == "done")
        .order_by(ScreenWatchFragment.started_at.asc())
    ).all()
    return documents._evenly(analyst.compact([analyst._timeline_item(item) for item in rows]), MAX_TIMELINE)


def _round(campaign_id: str) -> None:
    db = SessionLocal()
    try:
        row = _agent_campaign(db, campaign_id)
        if row is None:
            return
        state = _state(row)
        timeline = _timeline(db, campaign_id)
        who = _employee(row)
    finally:
        db.close()
    if not timeline:
        _finish_empty(campaign_id)
        return
    number = len(state.get("rounds") or []) + 1
    final = number >= MAX_ROUNDS or bool(state.get("enough"))
    run_id = str(uuid.uuid4())
    workspace = WORK_ROOT / campaign_id / f"round-{number}"
    prompt, events = "", []
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        # «Повторить» идёт в тот же каталог: ответ прошлой попытки не должен сойти за новый.
        for name in ("result.json", "instruction.md"):
            (workspace / name).unlink(missing_ok=True)
        _write(workspace / "timeline.json", timeline)
        _write(workspace / "pauses.json", analyst._pauses(campaign_id))
        _write(workspace / "answers.json", _answers_for_agent(state))
        _write(workspace / "previous.json", _previous(state))
        prompt = _prompt(workspace, who, final=final)
        try:
            events = analyst.run_agent(
                run_id,
                workspace,
                prompt,
                AGENT_TITLE,
                model_params=documents.MODEL_PARAMS,
                timeout_s=documents.TURN_TIMEOUT_S,
            )
        except TimeoutError as exc:
            # Агент мог успеть сохранить ход — его не выбрасываем.
            try:
                result = _result(workspace, number, final=final)
            except Exception:
                raise exc from None
            logger.warning("screen watch agent round %s for %s: %s, сохранённый ход принят", number, campaign_id, exc)
        else:
            result = _result(workspace, number, final=final)
    except Exception as exc:
        logger.exception("screen watch agent round %s failed for %s", number, campaign_id)
        _finish_round(campaign_id, run_id, number, error=str(exc) or exc.__class__.__name__)
        _history(run_id, prompt, events, error=str(exc))
        return
    _finish_round(campaign_id, run_id, number, result=result)
    _history(run_id, prompt, events)
    logger.info(
        "screen watch agent %s: campaign=%s round=%s questions=%s",
        run_id,
        campaign_id,
        number,
        len(result["questions"]),
    )


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _answers_for_agent(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"round": item.get("round"), "questions": list(item.get("questions") or []), "answer": item.get("answer") or NO_ANSWER}
        for item in state.get("answers") or []
        if isinstance(item, dict)
    ]


def _previous(state: dict[str, Any]) -> dict[str, Any]:
    rounds = [item for item in state.get("rounds") or [] if isinstance(item, dict)]
    if not rounds:
        return {}
    last = rounds[-1]
    asked = [_question(item)["text"] for item in last.get("questions") or []]
    return {"process": state.get("process") or {}, "openQuestions": asked + list(last.get("open") or [])}


def _question(item: Any) -> dict[str, str]:
    if isinstance(item, dict):
        return {"text": str(item.get("text") or ""), "why": str(item.get("why") or "")}
    return {"text": str(item), "why": ""}


def _chat(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Лента чата по кругам: ход ИИ (реплика и вопросы), затем сообщение сотрудника."""
    answers = {item.get("round"): item for item in state.get("answers") or [] if isinstance(item, dict)}
    messages: list[dict[str, Any]] = []
    for turn in state.get("rounds") or []:
        if not isinstance(turn, dict):
            continue
        questions = [_question(item) for item in turn.get("questions") or []]
        messages.append({"role": "ai", "text": str(turn.get("reply") or ""), "questions": questions})
        given = answers.get(turn.get("round"))
        if given is None:
            continue
        if given.get("answer"):
            messages.append({"role": "user", "text": str(given["answer"]), "questions": []})
        if given.get("enough"):
            messages.append({"role": "note", "text": "Вы попросили сформировать агента — ИИ пишет инструкцию", "questions": []})
    return messages


def _strings(value: Any, limit: int, size: int = 300) -> list[str]:
    return [str(item).strip()[:size] for item in value if str(item).strip()][:limit] if isinstance(value, list) else []


def _result(workspace: Path, number: int, *, final: bool) -> dict[str, Any]:
    written = access_advisor._load_json(workspace / "result.json", "{}")
    raw = written.get("process") if isinstance(written.get("process"), dict) else {}
    name = str(raw.get("name") or "").strip()[:200]
    if not name:
        raise RuntimeError("агент не определил процесс: в result.json нет process.name")
    process = {
        "name": name,
        "description": str(raw.get("description") or "").strip()[:4000],
        "apps": _strings(raw.get("apps"), 12),
        "steps": _strings(raw.get("steps"), 30),
    }
    questions = []
    if not final:
        for index, item in enumerate(written.get("questions") or [], start=1):
            text = str((item.get("text") if isinstance(item, dict) else item) or "").strip()
            if text:
                why = str(item.get("why") or "").strip() if isinstance(item, dict) else ""
                questions.append({"id": f"q{number}-{index}", "text": text[:600], "why": why[:400]})
        questions = questions[:MAX_QUESTIONS]
    instruction = "" if questions else documents._read_markdown(workspace / "instruction.md", "instruction.md")
    reply = str(written.get("reply") or "").strip()[:REPLY_LIMIT]
    return {"process": process, "questions": questions, "instruction": instruction, "reply": reply}


def _finish_empty(campaign_id: str) -> None:
    db = SessionLocal()
    try:
        row = _agent_campaign(db, campaign_id, lock=True)
        if row is not None:
            _save(row, stage=EMPTY, runStartedAt="", restarts=0, error="На записи не видно работы — запишите процесс ещё раз")
            db.commit()
    finally:
        db.close()


def _finish_round(
    campaign_id: str, run_id: str, number: int, *, result: dict[str, Any] | None = None, error: str = ""
) -> None:
    db = SessionLocal()
    try:
        row = _agent_campaign(db, campaign_id, lock=True)
        if row is None:
            return
        rounds = list(_state(row).get("rounds") or [])
        if result is None:
            _save(row, stage=ERROR, error=error[:2000], runStartedAt="", restarts=0)
        else:
            rounds.append(
                {
                    "round": number,
                    "runId": run_id,
                    "at": _now().isoformat(),
                    # Сотруднику задаётся только первый вопрос; остальные — список, который агент пересоберёт после ответа.
                    "questions": [{"text": item["text"], "why": item["why"]} for item in result["questions"][:1]],
                    "open": [item["text"] for item in result["questions"][1:]],
                    "reply": result["reply"],
                }
            )
            _save(
                row,
                stage=QUESTIONS if result["questions"] else READY,
                process=result["process"],
                questions=result["questions"],
                instruction=result["instruction"],
                rounds=rounds,
                runStartedAt="",
                restarts=0,
                error="",
            )
        db.commit()
    finally:
        db.close()


def _history(run_id: str, prompt: str, events: list[dict[str, Any]], *, error: str = "") -> None:
    access_advisor._remember_history(
        run_id=run_id,
        prompt=prompt,
        plan="",
        status="error" if error else "finished",
        error=error[:2000],
        sdk_agent_id=access_advisor._agent_id(events) if events else "",
        events=access_advisor._history_events(prompt, [], events) if events else [],
        agent_id=HISTORY_AGENT_ID,
        agent_title=AGENT_TITLE,
    )


_INSTRUCTION = """Инструкция — файл instruction.md (Markdown, UTF-8). По ней ИИ-агент будет выполнять процесс за сотрудника,
поэтому она описывает работу так, чтобы её можно было повторить без записи:
# Инструкция: <название процесса>
## Цель и результат — зачем процесс и что получается на выходе.
## Когда выполняется и что нужно на входе — событие или расписание, входящие документы и данные, откуда они берутся.
## Порядок выполнения — нумерованные шаги в том порядке, в каком их выполняет сотрудник. Шаг: где (программа → база
   или раздел → форма → вкладка → кнопка или поле, надписи дословно из расшифровок), что сделать, какой результат.
   Развилки — «если …, то …». Не пропускай переходы между формами и программами.
## Проверка и передача результата — как убедиться, что всё сделано, куда и кому уходит результат.
## Что решает человек — решения, согласования и действия, которые остаются за сотрудником (если такие есть).

Как писать:
- Ответы сотрудника — такой же источник, как расшифровки: правило из ответа входит в инструкцию как норма.
- Описывай действие с видом документа («письмо клиента с заявкой»), а не с конкретным номером или датой;
  одинаковые действия с разными документами одного вида — один шаг.
- Случайные действия, простой, личные дела и сама программа «Конструктор» в инструкцию не входят.
- Без слов «запись экрана», «видео», «фрагмент», «расшифровка», «вопрос», «ответ сотрудника».
- Ничего не выдумывай: программ, полей, сроков и развилок, которых нет ни в расшифровках, ни в ответах.
- Без HTML и блоков кода."""


def _prompt(workspace: Path, who: str, *, final: bool) -> str:
    if final:
        task = f"""Вопросов больше не задавай: собери всё, что есть в расшифровках и ответах, и напиши инструкцию.
В result.json "questions": [].

{_INSTRUCTION}"""
    else:
        task = f"""Затем реши, хватает ли сведений, чтобы ИИ-агент выполнял этот процесс за сотрудника. Открытый вопрос — то,
без чего агент не справится и чего не понять из расшифровок и прошлых ответов: откуда берутся входные данные,
по какому правилу принимается решение на развилке, что делать в другом случае, куда уходит результат, как часто
выполняется процесс, что на записи осталось непонятным.

Вопросы задаются по одному, как в разговоре. Собери заново список открытых вопросов — не больше {MAX_QUESTIONS},
по важности: первым тот, без которого агенту труднее всего. Сотрудник увидит только первый; после его ответа ты
снова пересоберёшь список. Последний ответ мог закрыть и другие пробелы — закрытое убери, новое, что из ответа
выяснилось, добавь; «{NO_ANSWER}» не переспрашивай. Каждый вопрос — одна понятная сотруднику фраза без
технических терминов, why — коротко, что агент не сможет сделать без ответа.

Если открытых вопросов нет — "questions": [] и в этот же ход напиши инструкцию.
Если вопросы есть — instruction.md не пиши.

{_INSTRUCTION}"""
    return f"""Ты аналитик бизнес-процессов. Сотрудник {who} записал свой экран: показал, как выполняет рабочий
процесс, и сам остановил запись. Запись шла фрагментами по 30 секунд, каждый фрагмент уже расшифрован Gemini.
Сотрудник видит твой ход как сообщение в чате: reply и вопросы под ним; отвечает тоже сообщением в чате.

В рабочем каталоге `{workspace}`:
- timeline.json — расшифровки по порядку: day, from, to (часы сотрудника), apps, summary, steps, objects,
  process_hint. Простой уже убран, подряд идущие фрагменты с одной подсказкой process_hint склеены в один промежуток;
- pauses.json — паузы записи (day, from, to, comment). В паузу записи нет — не додумывай, что он делал;
- answers.json — разговор по порядку: round, questions (что ты спросил) и answer — ответ сотрудника своими словами;
  «{NO_ANSWER}» — сотрудник не ответил (пусто — вопросов ещё не было);
- previous.json — прошлый ход: process (как ты понял процесс) и openQuestions (список открытых вопросов, первый из
  них ты задал); пусто — это первый ход.

Сначала пойми, что это за процесс. На записи всегда один процесс: случайные действия, простой, личные дела и сама
программа «Конструктор» к нему не относятся. Названия программ, баз, форм, кнопок и документов бери из расшифровок дословно.

{task}

Формат result.json (сохрани файл целиком, валидный JSON в UTF-8):
{{
  "reply": "Сообщение сотруднику в чате, 1–2 предложения на «вы»: в первый ход — какой процесс ты увидел, дальше — что понял из его ответа; если вопросов нет — что инструкция готова. Вопрос сюда не пиши — он идёт отдельно",
  "process": {{
    "name": "Короткое название процесса",
    "description": "Цель, с чего начинается, основные шаги, результат, в каких программах",
    "apps": ["программы"],
    "steps": ["шаги по порядку"]
  }},
  "questions": [{{"text": "вопрос сотруднику", "why": "зачем агенту ответ"}}]
}}
Сначала сохрани result.json, потом пиши instruction.md: если ход прервётся по времени, сохранённое не пропадёт.
Работай только с файлами этого каталога: исходный код системы, другие каталоги и .env не читай.
В конце одной фразой: какой процесс и сколько вопросов осталось открытыми."""


# ---------- действия со страницы ----------


def owned(db: Session, user_id: str, campaign_id: str) -> ScreenWatchCampaign:
    row = campaigns.owned(db, user_id, campaign_id)
    if row.purpose != campaigns.AGENT:
        raise KeyError("Запись для ИИ-агента не найдена")
    return row


def answer(db: Session, row: ScreenWatchCampaign, message: str, *, enough: bool = False) -> None:
    """Ответ сотрудника в чате на заданный вопрос. enough — «Сформировать агента»: сразу инструкция."""
    state = _state(row)
    if state.get("stage") != QUESTIONS:
        raise campaigns.WatchError("Вопросов сейчас нет")
    text = str(message or "").strip()[:ANSWER_LIMIT]
    if not text and not enough:
        raise campaigns.WatchError("Напишите ответ")
    history = list(state.get("answers") or [])
    history.append(
        {
            "round": len(state.get("rounds") or []),
            "questions": [item["text"] for item in (state.get("questions") or [])[:1]],
            "answer": text,
            "enough": bool(enough),
        }
    )
    _save(
        row,
        stage=THINKING,
        answers=history,
        questions=[],
        enough=bool(enough or state.get("enough")),
        runStartedAt="",
        error="",
    )
    db.commit()
    kick(row.id)


def retry(db: Session, row: ScreenWatchCampaign) -> None:
    state = _state(row)
    if state.get("stage") != ERROR:
        raise campaigns.WatchError("Повторять нечего")
    _save(row, stage=THINKING, runStartedAt="", error="")
    db.commit()
    kick(row.id)


def task_prompt(row: ScreenWatchCampaign) -> str:
    """Задача для «Создать ИИ-агента» — то, что сотрудник написал бы сам, только по записи и его ответам."""
    state = _state(row)
    process = state.get("process") or {}
    who = f" Сейчас процесс выполняет {_employee(row)}." if row.fio or row.position else ""
    description = str(process.get("description") or "").strip()
    return f"""Создай ИИ-агента, который выполняет процесс «{process.get('name') or 'процесс'}» за сотрудника.{who}
{description}

Ниже инструкция — как процесс выполняется сейчас. Она собрана по записи экрана, на которой сотрудник показал процесс, и по его ответам на вопросы.

Агент делает те шаги инструкции, которые можно выполнить через доступные системы и инструменты, и отдаёт сотруднику готовый результат. Что агент делает сам, а что оставляет человеку (решения, согласования, действия, меняющие данные), определи по инструкции; спорное уточни у меня.

Инструкция:
<<<
{str(state.get('instruction') or '').strip()}
>>>"""


def claim(db: Session, row: ScreenWatchCampaign) -> dict[str, str]:
    """Страница создаёт ИИ-агента по инструкции. Одна инструкция — один агент, даже из двух окон."""
    state = _state(row)
    stage = state.get("stage")
    if stage == DONE:
        raise campaigns.WatchError("ИИ-агент по этой записи уже создан")
    claimed = _at(state.get("claimedAt"))
    if stage == CREATING and claimed is not None and claimed >= _now() - CLAIM_LEASE:
        raise campaigns.WatchError("ИИ-агент по этой записи уже создаётся")
    if stage not in {READY, CREATING} or not str(state.get("instruction") or "").strip():
        raise campaigns.WatchError("Инструкция ещё не готова")
    _save(row, stage=CREATING, claimedAt=_now().isoformat(), createError="")
    db.commit()
    return {"title": str((state.get("process") or {}).get("name") or "ИИ-агент по записи")[:120], "prompt": task_prompt(row)}


def link(db: Session, row: ScreenWatchCampaign, *, session_id: str, agent_id: str, error: str = "") -> None:
    """Агент создан (сессия платформы агентов) или не создался — тогда инструкцию можно отправить снова."""
    if _state(row).get("stage") not in {CREATING, READY}:
        raise campaigns.WatchError("ИИ-агент по этой записи не создаётся")
    if error or not session_id:
        _save(row, stage=READY, claimedAt="", createError=(error or "Платформа агентов не вернула сессию")[:1000])
    else:
        _save(row, stage=DONE, sessionId=session_id[:128], agentId=agent_id[:128], createError="")
    db.commit()


def state_out(row: ScreenWatchCampaign) -> dict[str, Any]:
    state = _state(row)
    stage = state.get("stage") or ""
    process = state.get("process") or {}
    return {
        "stage": stage,
        "process": {
            "name": str(process.get("name") or ""),
            "description": str(process.get("description") or ""),
            "apps": list(process.get("apps") or []),
            "steps": list(process.get("steps") or []),
        },
        "questions": [
            {"id": item["id"], "text": item["text"], "why": item.get("why") or ""}
            for item in state.get("questions") or []
            if isinstance(item, dict) and item.get("id")
        ],
        "chat": _chat(state),
        "rounds": len(state.get("rounds") or []),
        "maxRounds": MAX_ROUNDS,
        "instruction": str(state.get("instruction") or "") if stage in {READY, CREATING, DONE} else "",
        "error": str(state.get("error") or ""),
        "createError": str(state.get("createError") or ""),
        "sessionId": str(state.get("sessionId") or ""),
        "agentId": str(state.get("agentId") or ""),
    }
