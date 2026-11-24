"""Состав Конструктора: что обязано лежать в репозитории и чего в нём быть не должно.

Один список для CI, выкладки TEST и выпуска PROD. Пути относительно корня репозитория.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Части Конструктора. Каждый путь читает код (backend, Electron, установщик) — без него часть не работает.
REQUIRED = {
    "бэкенд": [
        "backend/pyproject.toml",
        "backend/Dockerfile",
        "backend/run_dev.bat",
        "backend/app/main.py",
        "backend/app/config.py",
        "backend/app/db/session.py",
        "backend/app/api/v1/router.py",
        "backend/app/api/v1/auth.py",
        "backend/app/api/v1/workflows.py",
        "backend/app/api/v1/agents.py",
        "backend/app/celery_app.py",
        "backend/kpi/seed_pl_npo_010.py",
        "backend/tools/onec/password.py",
        "backend/app/data/routing_rules.json",
        "backend/data/pochta/routing_rules.json",
        "docker-compose.yml",
    ],
    "чат-бот регламента": [
        "backend/app/api/v1/regulation_creation.py",
        "backend/app/services/regulation_creation/dual_workflow.py",
        "backend/app/static/regulation_dual_agent/DUAL_WORKFLOW.md",
        "backend/app/static/regulation_dual_agent/INTERVIEWER_AGENT.md",
        "backend/app/static/regulation_dual_agent/REGULATION_BRIEF.md",
        "backend/app/static/regulation_dual_agent/RESEARCHER_AGENT.md",
        "desktop-electron/src/renderer/src/pages/RegulationChatPage.tsx",
    ],
    "подсматривальщик": [
        "backend/app/api/v1/screen_watch.py",
        "backend/app/services/screen_watch/transcribe.py",
        "backend/app/services/screen_watch/analyst.py",
        "desktop-electron/src/main/screenWatch.ts",
        "desktop-electron/src/main/inputWatcher.ts",
        "desktop-electron/src/renderer/screenwatch.html",
        "desktop-electron/src/renderer/screenwatch-badge.html",
        "desktop-electron/pybridge/screen_observer.py",
        "desktop-electron/pybridge/screen_observer_run.py",
        "asr-server/server.py",
        "asr-server/requirements.txt",
    ],
    "electron": [
        "desktop-electron/package.json",
        "desktop-electron/package-lock.json",
        "desktop-electron/electron.vite.config.ts",
        "desktop-electron/tsconfig.node.json",
        "desktop-electron/tsconfig.web.json",
        "desktop-electron/src/main/index.ts",
        "desktop-electron/src/main/agentSidecar.ts",
        "desktop-electron/src/main/agentPlatform.ts",
        "desktop-electron/src/main/bpLocalSdk.ts",
        "desktop-electron/src/preload/index.ts",
        "desktop-electron/src/renderer/index.html",
        "desktop-electron/src/renderer/overlay.html",
        "desktop-electron/src/renderer/src/api/client.ts",
        "desktop-electron/scripts/build_installer.py",
        "desktop-electron/scripts/afterSign.cjs",
    ],
    "агенты на компьютере пользователя": [
        "desktop-electron/pybridge/agent_sidecar.py",
        "desktop/app/config.py",
        "desktop/app/api_client.py",
        "desktop/app/sdk_agent/__init__.py",
        "desktop/app/tools/__init__.py",
        "desktop/requirements.txt",
        "desktop/.env.example",
        "desktop/sdk-agent/package.json",
        "desktop/sdk-agent/package-lock.json",
        "desktop/sdk-agent/src/runner.ts",
        "desktop/sdk-agent/src/bp_runner.ts",
        "tools/web_search_tool/websearch/engine.py",
        "tools/site_browser_tool/sitebrowser/browser.py",
        "tools/roseltorg_tender_search/roseltorg_tool.py",
    ],
    "платформа агентов": [
        "orchestrator/agent-platform/backend/run_platform.py",
        "orchestrator/agent-platform/backend/requirements.txt",
        "orchestrator/agent-platform/backend/app/config.py",
        "orchestrator/agent-platform/platform/configs/02-plan-instruction/package.json",
        "orchestrator/agent-platform/platform/configs/02-plan-instruction/package-lock.json",
        "orchestrator/agent-platform/platform/configs/03-plan-instruction/package.json",
        "orchestrator/agent-platform/platform/internal/onec-chat/package.json",
        "orchestrator/agent-platform/platform/internal/onec-chat/package-lock.json",
    ],
}

# Только Конструктор: само приложение Оркестратора сюда не переносится.
FORBIDDEN_PREFIXES = (
    "orchestrator/desktop-electron/",
    "orchestrator/pybridge/",
    "backend/var/",
    "desktop/data/outputs/",
    "desktop-electron/out/",
    "desktop-electron/release/",
    "desktop-electron/.installer-runtime/",
)
FORBIDDEN_PARTS = ("node_modules", "__pycache__")
ENV_FILE = re.compile(r"(^|/)\.env(\.[^/]*)?$")

SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    re.compile(r"gh[pousr]_[0-9A-Za-z]{36}"),
    re.compile(r"github_pat_[0-9A-Za-z_]{40,}"),
    re.compile(r"\bsk-[A-Za-z0-9]{32,}"),
    re.compile(r"\bkey_[0-9a-f]{48,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
SECRET_SCAN_SKIP = ("package-lock.json",)
SECRET_SCAN_MAX_BYTES = 2_000_000


def tracked_files(root: Path = ROOT) -> list[str]:
    out = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    return [item for item in out.split("\0") if item]


def missing_required(root: Path = ROOT) -> list[str]:
    problems = []
    for part, paths in REQUIRED.items():
        for rel in paths:
            if not (root / rel).is_file():
                problems.append(f"{part}: нет файла {rel}")
    return problems


def forbidden_tracked(files: list[str]) -> list[str]:
    problems = []
    for rel in files:
        if rel.startswith(FORBIDDEN_PREFIXES):
            problems.append(f"лишний файл в репозитории: {rel}")
        elif any(part in FORBIDDEN_PARTS for part in rel.split("/")):
            problems.append(f"служебный каталог в репозитории: {rel}")
        elif ENV_FILE.search(rel) and not rel.endswith(".env.example"):
            problems.append(f"файл окружения с ключами в репозитории: {rel}")
    return problems


def secrets_in(files: list[str], root: Path = ROOT) -> list[str]:
    problems = []
    for rel in files:
        if rel.endswith(SECRET_SCAN_SKIP):
            continue
        path = root / rel
        try:
            if path.stat().st_size > SECRET_SCAN_MAX_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                problems.append(f"похоже на ключ доступа: {rel}")
                break
    return problems


def version_problems(root: Path = ROOT) -> list[str]:
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    package = json.loads((root / "desktop-electron" / "package.json").read_text(encoding="utf-8"))
    if package.get("version") != version:
        return [
            f"VERSION ({version}) не совпадает с версией Electron в desktop-electron/package.json "
            f"({package.get('version')}). Поменяйте оба файла вместе."
        ]
    return []


def installer_sources(root: Path = ROOT) -> list[str]:
    """Каталоги, которые afterSign.cjs кладёт в установщик рядом с Electron."""
    script = (root / "desktop-electron" / "scripts" / "afterSign.cjs").read_text(encoding="utf-8")
    bases = {"electronRoot": "desktop-electron", "repoRoot": ""}
    found = []
    for base, args in re.findall(r"copyTree\(\s*path\.join\((electronRoot|repoRoot),\s*([^)]*)\)", script):
        parts = [bases[base], *re.findall(r"'([^']+)'", args)]
        found.append("/".join(part for part in parts if part))
    return found


def installer_problems(root: Path = ROOT) -> list[str]:
    sources = installer_sources(root)
    if not sources:
        return ["afterSign.cjs: не удалось прочитать, что копируется в установщик"]
    return [f"установщик копирует {rel}, а такого каталога нет" for rel in sources if not (root / rel).is_dir()]


def check(root: Path = ROOT) -> list[str]:
    files = tracked_files(root)
    return [
        *missing_required(root),
        *forbidden_tracked(files),
        *secrets_in(files, root),
        *version_problems(root),
        *installer_problems(root),
    ]
