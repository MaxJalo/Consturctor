"""OData для модулей KPI: настройки Constructor, не .env с чужого компьютера."""

from __future__ import annotations

import os
from pathlib import Path


def constructor_env_file() -> Path:
    """backend/.env рядом с пакетом kpi."""
    return Path(__file__).resolve().parents[1] / ".env"


def _parse_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def _from_mapping(env: dict[str, str]) -> dict[str, str]:
    url = env.get("ONEC_ODATA_URL") or env.get("ODATA_BASE_URL") or ""
    user = env.get("ONEC_ODATA_USER") or env.get("ODATA_USERNAME") or env.get("ERP_LOGIN") or ""
    password = (
        env.get("ONEC_ODATA_PASSWORD") or env.get("ODATA_PASSWORD") or env.get("ERP_PASSWORD") or ""
    )
    if url and user and password:
        return {
            "ONEC_ODATA_URL": url,
            "ONEC_ODATA_USER": user,
            "ONEC_ODATA_PASSWORD": password,
        }
    return {}


def load_onec_odata_env() -> dict[str, str]:
    """Сначала настройки приложения, затем backend/.env или файл из KPI_ODATA_ENV."""
    try:
        from app.services.onec_tools import _odata_auth, _odata_base_url

        auth = _odata_auth()
        base = _odata_base_url()
        if base and auth:
            return {
                "ONEC_ODATA_URL": base,
                "ONEC_ODATA_USER": auth[0],
                "ONEC_ODATA_PASSWORD": auth[1],
            }
    except Exception:
        pass
    explicit = os.environ.get("KPI_ODATA_ENV", "").strip()
    candidates = [Path(explicit)] if explicit else []
    candidates.append(constructor_env_file())
    for path in candidates:
        found = _from_mapping(_parse_env(path))
        if found:
            return found
    raise RuntimeError(
        "Нет настроек OData Constructor. Задайте их в backend/.env или в KPI_ODATA_ENV."
    )
