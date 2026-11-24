"""Агент «Запуск модулей KPI»: готовые модули, кэш на сервере и отчёт.

На платформе TurboTester это карточка 80d85957-2002-480d-b058-caa7a8198711.
ФИО людей на должности он читает только инструментом onec.position_holders.
PowerShell у него без подтверждения, кроме команд удаления и перезаписи файлов.
"""

from __future__ import annotations

from typing import Any

KPI_LAUNCH_PLATFORM_ID = "80d85957-2002-480d-b058-caa7a8198711"
KPI_LAUNCH_TITLE = "запуск модулей kpi"
KPI_DAILY_CLOCK = "09:00"


def is_kpi_launch_agent(blob: str) -> bool:
    text = (blob or "").casefold().replace("ё", "е")
    if KPI_LAUNCH_PLATFORM_ID in text:
        return True
    return KPI_LAUNCH_TITLE in text


def kpi_launch_runtime_tools() -> list[str]:
    return [
        "users.current",
        "onec.position_holders",
        "onec.odata_catalog",
        "onec.odata_get",
        "onec.sql_query",
        "kpi.publish_position_result",
        "workspace.powershell_run",
    ]


def kpi_launch_daily_message(fio: str) -> str:
    """Задача планового запуска: только сотрудник, на чьём компьютере открыт Оркестратор."""
    person = " ".join((fio or "").split())
    named = f"«{person}»" if person else "сотрудника, который вошёл в Оркестратор (users.current)"
    return (
        "Ежедневный расчёт KPI за сегодня, время Москвы. "
        f"Считай только {named}. "
        "Другие должности и других держателей этой должности не запускай, "
        "даже если план говорит «для каждого ФИО». "
        "Должность, подразделение и profile_id возьми у этого сотрудника. "
        "Дата среза — сегодня (Europe/Moscow), месяц — текущий. "
        "Модули запусти один раз с --fio этого человека и --month текущего месяца. "
        "Отчёт собери тем же ФИО. "
        "Один kpi.publish_position_result: status=done и people только с этим ФИО. "
        "Если этого ФИО нет среди people — status=done и people=[]. "
        "Если посчитать не удалось — status=failed и error."
    )


def kpi_launch_schedule_draft(fio: str) -> dict[str, Any]:
    """Каждый день в 09:00 МСК. Пустые weekdays — все дни, включая выходные."""
    return {
        "name": "Запуск модулей KPI",
        "goal": "Каждый день в 09:00 по Москве посчитать KPI сотрудника на его компьютере.",
        "triggers": [
            {
                "kind": "interval",
                "message": kpi_launch_daily_message(fio),
                "interval_value": 1.0,
                "interval_unit": "days",
                "once": False,
                "weekdays": [],
                "window_start": KPI_DAILY_CLOCK,
                "window_end": KPI_DAILY_CLOCK,
            }
        ],
    }
