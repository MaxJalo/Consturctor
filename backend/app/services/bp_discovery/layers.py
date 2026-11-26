"""Три слоя карточки процесса: регламент, факт, утверждённая редакция.

Слой регламента читается из паспорта, факт — из модели наблюдения.
Предложения не меняют регламент, пока владелец их не утвердит.
"""

from __future__ import annotations

import re
from typing import Any

from .schema import BRANCH_COVERAGE, DISCREPANCY_KINDS

_STEP_LINE = re.compile(r"^\s*(\d+)\s*[.)]\s*(.+)$")
_MONTH = re.compile(
    r"(?<![А-Яа-яЁё])(?:январ[ья]|феврал[ья]|марта?|апрел[ья]|ма[йя]|июн[ья]|июл[ья]|августа?|сентябр[ья]|октябр[ья]|ноябр[ья]|декабр[ья])(?![А-Яа-яЁё])",
    re.IGNORECASE,
)
_PERSON = re.compile(r"«[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+){1,2}»")
_SHOWN = {"observed"}
_TOLD = {"confirmed"}


def standing_phrase(text: str) -> str:
    """Месяц и фамилия из одной записи не становятся формулировкой регламента."""

    def month(match: re.Match[str]) -> str:
        if text[: match.start()].casefold().endswith("за "):
            return "отчётный месяц"
        return "за отчётный месяц"

    result = _PERSON.sub("", _MONTH.sub(month, text))
    result = re.sub(r"«\s*»", "", result)
    result = re.sub(r"\s{2,}", " ", result)
    result = re.sub(r"\s+([.,;:»])", r"\1", result)
    return result.strip()


def documented_steps(stages: str) -> list[dict[str, str]]:
    """Шаги из поля паспорта «Основные этапы»."""
    rows: list[dict[str, str]] = []
    for line in (stages or "").splitlines():
        match = _STEP_LINE.match(line.strip())
        if not match:
            continue
        body = match.group(2).strip()
        parts = [part.strip() for part in re.split(r"\s+[—–-]\s+", body, maxsplit=2) if part.strip()]
        rows.append(
            {
                "id": f"D{match.group(1)}",
                "n": match.group(1),
                "title": parts[0] if parts else body,
                "actor": parts[1] if len(parts) > 1 else "",
                "source": "regulation",
            }
        )
    return rows


def stages_text(passport: dict[str, Any] | None) -> str:
    fields = (passport or {}).get("fields") or {}
    raw = fields.get("stages")
    if isinstance(raw, dict):
        return str(raw.get("value") or "")
    return str(raw or "")


def actual_steps(model: dict[str, Any] | None) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for index, step in enumerate((model or {}).get("steps") or [], start=1):
        if not isinstance(step, dict) or not str(step.get("title") or "").strip():
            continue
        rows.append(
            {
                "id": str(step.get("id") or f"S{index}"),
                "n": str(index),
                "title": str(step.get("title") or "").strip(),
                "actor": str(step.get("actor") or "").strip(),
                "source": "observation",
                "status": str(step.get("status") or ""),
            }
        )
    return rows


def _coverage(status: str) -> str:
    if status in _SHOWN:
        return "shown"
    if status in _TOLD:
        return "told"
    return "unexplored"


def branches_from_model(model: dict[str, Any] | None) -> list[dict[str, str]]:
    """На карточке остаются ветки, которые показали или рассказали. Непроверенные в список не попадают."""
    rows: list[dict[str, str]] = []
    for gateway in (model or {}).get("gateways") or []:
        if not isinstance(gateway, dict):
            continue
        gateway_id = str(gateway.get("id") or "")
        question = str(gateway.get("question") or "").strip()
        for index, branch in enumerate(gateway.get("branches") or [], start=1):
            if not isinstance(branch, dict):
                continue
            condition = str(branch.get("condition") or branch.get("outcome") or "").strip()
            if not condition:
                continue
            coverage = _coverage(str(branch.get("status") or "").casefold())
            if coverage != "shown" and coverage != "told":
                continue
            rows.append(
                {
                    "id": f"{gateway_id or 'X'}-{index}",
                    "gateway": gateway_id,
                    "question": question,
                    "condition": condition,
                    "coverage": coverage,
                }
            )
    return rows


def uncovered(branches: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [row for row in branches or [] if row.get("coverage") == "unexplored" and str(row.get("condition") or "").strip()]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").casefold()).strip()


def _same(left: str, right: str) -> bool:
    a, b = _norm(left), _norm(right)
    return bool(a and b and (a == b or a in b or b in a))


def infer_discrepancies(documented: list[dict[str, Any]], model: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Классификация, когда агент не вернул discrepancies: сравнение слоёв и статусов модели."""
    model = model or {}
    actual = actual_steps(model)
    rows: list[dict[str, Any]] = []

    def add(kind: str, *, step: str = "", current: str = "", proposed: str = "", reason: str = "", evidence: list[str] | None = None) -> None:
        if kind not in DISCREPANCY_KINDS:
            return
        if not (current or proposed or reason):
            return
        rows.append(
            {
                "kind": kind,
                "gap_id": "",
                "step": step,
                "current": current,
                "proposed": proposed,
                "reason": reason,
                "evidence": evidence or [],
                "session": "",
                "timecode": "",
            }
        )

    doc_titles = [step["title"] for step in documented]
    act_titles = [step["title"] for step in actual]
    for step in actual:
        if documented and not any(_same(step["title"], title) for title in doc_titles):
            add(
                "new_step",
                step=step["id"],
                current="",
                proposed=step["title"],
                reason="На записи есть операция, которой нет в регламенте",
            )
        elif step.get("status") == "hypothesis":
            add("uncertainty", step=step["id"], current=step["title"], proposed="", reason="Шаг остаётся предположением")
        elif documented:
            match = next((title for title in doc_titles if _same(step["title"], title)), "")
            action = ""
            full = next((row for row in model.get("steps") or [] if str(row.get("id") or "") == step["id"]), None)
            if isinstance(full, dict):
                action = str(full.get("action") or "")
                doc_actor = next((item.get("actor") or "" for item in documented if _same(item.get("title") or "", step["title"])), "")
                if doc_actor and step.get("actor") and not _same(doc_actor, step["actor"]):
                    add(
                        "responsibility",
                        step=step["id"],
                        current=f"{match} — {doc_actor}",
                        proposed=f"{step['title']} — {step['actor']}",
                        reason="Исполнитель на записи другой",
                    )
            if match and action and len(action) > len(match) + 40:
                add("detail", step=step["id"], current=match, proposed=action, reason="В факте шаг расписан подробнее регламента")
    for title in doc_titles:
        if actual and not any(_same(title, other) for other in act_titles):
            add("skip", current=title, proposed="", reason="Шаг регламента на записи не выполнялся")
    shared = [title for title in doc_titles if any(_same(title, other) for other in act_titles)]
    ordered_actual: list[str] = []
    for title in act_titles:
        hit = next((item for item in shared if _same(title, item) and item not in ordered_actual), "")
        if hit:
            ordered_actual.append(hit)
    if len(ordered_actual) > 1 and ordered_actual != shared[: len(ordered_actual)]:
        add(
            "order",
            current=" → ".join(shared),
            proposed=" → ".join(ordered_actual),
            reason="Одинаковые шаги идут в другом порядке",
        )
    for branch in branches_from_model(model):
        if branch["coverage"] == "unexplored" and branch.get("gateway"):
            add("branch", step=branch["gateway"], current=branch.get("question") or "", proposed=branch["condition"], reason="Ветка не показана и не рассказана")
    for row in model.get("exceptions") or []:
        if isinstance(row, dict) and str(row.get("title") or "").strip():
            add(
                "exception",
                current="",
                proposed=str(row.get("title")),
                reason=str(row.get("handling") or "Исключение из наблюдения"),
                evidence=list(row.get("evidence") or []),
            )
    return rows


def proposed_steps(documented: list[dict[str, Any]], proposals: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Редакция после утверждённых предложений. Отклонённые регламент не трогают."""
    approved = [row for row in proposals or [] if row.get("status") == "approved" and str(row.get("proposed") or "").strip()]
    if not approved:
        return []
    steps = [
        {
            "id": str(step.get("id") or ""),
            "n": str(step.get("n") or index),
            "title": str(step.get("title") or ""),
            "actor": str(step.get("actor") or ""),
            "source": "regulation",
        }
        for index, step in enumerate(documented, start=1)
    ]
    for proposal in approved:
        proposed = str(proposal.get("proposed") or "").strip()
        current = str(proposal.get("current") or "").strip()
        hit = next((step for step in steps if current and _same(current, step["title"])), None)
        title = proposed.splitlines()[0].strip()[:300]
        if hit is not None:
            hit["title"] = title
            hit["source"] = "approved"
        else:
            steps.append({"id": str(proposal.get("id") or f"P{len(steps) + 1}"), "n": str(len(steps) + 1), "title": title, "actor": "", "source": "approved"})
    return steps


def _stages_basis(passport: dict[str, Any] | None) -> str:
    raw = ((passport or {}).get("fields") or {}).get("stages")
    if isinstance(raw, dict):
        return str(raw.get("basis") or "")
    return ""


def remember_regulation(process: dict[str, Any]) -> None:
    """Первый порядок из документов остаётся слоем «как было» и не затирается записью."""
    disc = process.setdefault("discovery", {})
    if str(disc.get("regulation_stages") or "").strip():
        return
    if _stages_basis(process.get("passport")) == "observed":
        return
    text = stages_text(process.get("passport")).strip()
    if text:
        disc["regulation_stages"] = text


def sync_layers(process: dict[str, Any]) -> None:
    remember_regulation(process)
    disc = process.setdefault("discovery", {})
    original = str(disc.get("regulation_stages") or "").strip()
    if not original and _stages_basis(process.get("passport")) != "observed":
        original = stages_text(process.get("passport")).strip()
    disc["documented"] = documented_steps(original)
    model = disc.get("model") if isinstance(disc.get("model"), dict) else {}
    disc["actual"] = actual_steps(model)
    disc["branches"] = branches_from_model(model)
    suggested = str(disc.get("proposed_stages") or "").strip() or stages_from_model(model)
    disc["proposed"] = documented_steps(suggested) if suggested else proposed_steps(disc["documented"], disc.get("proposals") or [])
    disc.setdefault("card_status", "from_regulation")
    disc.setdefault("proposals", [])
    disc.setdefault("compliance", [])
    disc.setdefault("journal", [])


def proposals_from_discrepancies(name: str, discrepancies: list[dict[str, Any]] | None, *, start: int = 1) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    number = start
    for item in discrepancies or []:
        if not isinstance(item, dict):
            continue
        current = str(item.get("current") or "").strip()
        proposed = str(item.get("proposed") or "").strip()
        reason = str(item.get("reason") or "").strip()
        if not (current or proposed):
            continue
        evidence = item.get("evidence") if isinstance(item.get("evidence"), list) else []
        rows.append(
            {
                "id": f"P{number}",
                "process": name,
                "kind": str(item.get("kind") or "") if str(item.get("kind") or "") in DISCREPANCY_KINDS else "uncertainty",
                "current": current,
                "proposed": proposed,
                "reason": reason,
                "evidence": [str(entry) for entry in evidence if str(entry).strip()],
                "session": str(item.get("session") or ""),
                "timecode": str(item.get("timecode") or ""),
                "status": "pending",
            }
        )
        number += 1
    return rows


def accept_standing(draft: str, rewritten: str) -> str:
    """Текст проверки годится, если в нём те же шаги и те же развилки, что в черновике."""
    text = (rewritten or "").strip()
    if not text or len(documented_steps(text)) != len(documented_steps(draft)):
        return ""
    if text.count("Развилка") != (draft or "").count("Развилка"):
        return ""
    return text


def stages_from_model(model: dict[str, Any] | None) -> str:
    """Порядок регламента по тому, что показали: шаги записи и разобранные ветки."""
    model = model or {}
    steps = [step for step in model.get("steps") or [] if isinstance(step, dict) and str(step.get("title") or "").strip()]
    shown = [step for step in steps if str(step.get("status") or "") in {"observed", "confirmed"}]
    if not shown:
        shown = [step for step in steps if str(step.get("status") or "") != "untested"]
    if not shown:
        return ""
    gates = {
        str(gateway.get("after") or ""): gateway
        for gateway in model.get("gateways") or []
        if isinstance(gateway, dict) and gateway.get("after")
    }
    lines: list[str] = []
    for index, step in enumerate(shown, start=1):
        parts = [standing_phrase(str(step.get("title") or "").strip())]
        actor = str(step.get("actor") or "").strip()
        result = standing_phrase(str(step.get("outputs") or step.get("action") or "").strip())
        if actor:
            parts.append(actor)
        if result and result != parts[0]:
            parts.append(result)
        lines.append(f"{index}. " + " — ".join(parts))
        gateway = gates.get(str(step.get("id") or ""))
        if not isinstance(gateway, dict):
            continue
        taken = []
        for branch in gateway.get("branches") or []:
            if not isinstance(branch, dict) or _coverage(str(branch.get("status") or "")) == "unexplored":
                continue
            condition = standing_phrase(str(branch.get("condition") or branch.get("outcome") or "").strip())
            if condition:
                taken.append(condition)
        if not taken:
            continue
        question = str(gateway.get("question") or "").strip()
        if question:
            lines.append(f"   Развилка: {question}")
        lines.extend(f"   - {condition}" for condition in taken)
    return "\n".join(lines)


def regulation_markdown(process: dict[str, Any], stages: str) -> tuple[str, str]:
    name = str(process.get("name") or "процесс")
    title = f"Инструкция по выполнению процесса «{name}»"
    markdown = f"# {title}\n\n## 1. Порядок выполнения\n\n{stages.strip()}\n"
    return title, markdown


def compose_regulation(process: dict[str, Any], steps: list[dict[str, Any]], proposals: list[dict[str, Any]] | None) -> tuple[str, str]:
    """Текст новой версии только из утверждённых правок. Отклонённые в регламент не входят."""
    name = str(process.get("name") or "процесс")
    title = f"Инструкция по выполнению процесса «{name}»"
    lines = [f"# {title}", "", "## 1. Порядок выполнения", ""]
    if steps:
        for index, step in enumerate(steps, start=1):
            actor = f" — {step['actor']}" if step.get("actor") else ""
            lines.append(f"{index}. {step.get('title', '')}{actor}")
    else:
        lines.append("Порядок совпадает с действующим регламентом.")
    approved = [row for row in proposals or [] if row.get("status") == "approved"]
    if approved:
        lines.extend(["", "## 2. Утверждённые изменения", ""])
        for row in approved:
            current = row.get("current") or "—"
            proposed = row.get("proposed") or "—"
            lines.append(f"- Было: {current}")
            lines.append(f"- Стало: {proposed}")
            if row.get("reason"):
                lines.append(f"- Обоснование: {row['reason']}")
            lines.append("")
    return title, "\n".join(lines).strip() + "\n"


def journal_row(event: dict[str, Any], *, session_id: str, started_ms: int, step: str, text: str) -> dict[str, Any]:
    try:
        ts = int(event.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0
    offset = max(0, (ts - started_ms) // 1000) if started_ms and ts else 0
    return {
        "session": session_id,
        "ts": ts,
        "offset_s": offset,
        "text": text,
        "step": step,
    }


def normalize_discrepancy(item: Any, index: int) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kind = str(item.get("kind") or "").strip().casefold()
    if kind not in DISCREPANCY_KINDS:
        kind = "uncertainty"
    evidence = item.get("evidence")
    if isinstance(evidence, str):
        evidence = [part.strip() for part in re.split(r"[;,]\s*", evidence) if part.strip()]
    if not isinstance(evidence, list):
        evidence = []
    current = str(item.get("current") or "").strip()
    proposed = str(item.get("proposed") or "").strip()
    reason = str(item.get("reason") or "").strip()
    if not (current or proposed or reason):
        return None
    return {
        "id": str(item.get("id") or f"D{index}"),
        "kind": kind,
        "gap_id": str(item.get("gap_id") or "").strip(),
        "step": str(item.get("step") or "").strip(),
        "current": current,
        "proposed": proposed,
        "reason": reason,
        "evidence": [str(entry).strip() for entry in evidence if str(entry).strip()],
        "session": str(item.get("session") or "").strip(),
        "timecode": str(item.get("timecode") or "").strip(),
    }
