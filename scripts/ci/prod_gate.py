"""Правила выпуска: PROD получает только коммит, уже выложенный на TEST."""

from __future__ import annotations

import re


class ProdGateError(RuntimeError):
    pass


def normalize_sha(value):
    text = (value or "").strip().lower()
    if not text:
        return ""
    if not re.fullmatch(r"[0-9a-f]{40}", text):
        raise ProdGateError(
            "Укажите полный SHA коммита из 40 шестнадцатеричных знаков. PROD не изменён."
        )
    return text


def main_contains_sha(compare_status):
    """compare(base=коммит, head=main): ahead или identical значит, что main содержит коммит."""
    return compare_status in {"identical", "ahead"}


def newest_status(statuses):
    if not statuses:
        return None
    return max(statuses, key=lambda status: (status.get("created_at") or "", status.get("id") or 0))


def verified_test_shas(deployments, statuses_by_id):
    """Коммит прошёл TEST, если был успешный деплой, а последний статус — не ошибка.

    Следующая успешная выкладка переводит предыдущие в inactive.
    inactive не отменяет проверку, которая уже прошла.
    """
    grouped = {}
    for deployment in deployments:
        grouped.setdefault(deployment["sha"], []).extend(statuses_by_id.get(deployment["id"], []))
    verified = set()
    for sha, statuses in grouped.items():
        latest = newest_status(statuses)
        if latest is None or latest.get("state") not in {"success", "inactive"}:
            continue
        if any(status.get("state") == "success" for status in statuses):
            verified.add(sha)
    return verified


def current_prod_sha(deployments, statuses_by_id):
    ordered = sorted(deployments, key=lambda item: item.get("created_at") or "", reverse=True)
    for deployment in ordered:
        latest = newest_status(statuses_by_id.get(deployment["id"], []))
        if latest and latest.get("state") == "success":
            return deployment["sha"]
    return None


def promotion_decision(requested_sha, main_tip, sha_on_main, successful_test_shas, current_prod):
    target = requested_sha or main_tip
    if not target:
        raise ProdGateError("Не удалось определить коммит main. PROD не изменён.")
    if not sha_on_main:
        raise ProdGateError("Коммит не входит в main. PROD не изменён.")
    if target not in successful_test_shas:
        raise ProdGateError("Этот коммит не выложен на TEST успешно. PROD не изменён.")
    if current_prod and target == current_prod:
        return None
    return target
