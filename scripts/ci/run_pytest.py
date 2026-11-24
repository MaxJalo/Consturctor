"""Запуск pytest одного набора тестов Конструктора с учётом отложенных тестов.

python scripts/ci/run_pytest.py backend|platform|asr|desktop|tools

Отложенные тесты перечислены в scripts/ci/quarantine.txt с причиной. Файл без «::» —
модуль целиком (он падает уже при импорте), иначе — отдельный тест.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QUARANTINE = Path(__file__).resolve().parent / "quarantine.txt"

# Набор — один или несколько запусков (каталог, цели). Тесты инструментов импортируют
# свой пакет из каталога инструмента, поэтому каждый инструмент запускается из своей папки.
SUITES = {
    "backend": [(ROOT / "backend", ["tests"])],
    "platform": [(ROOT / "orchestrator" / "agent-platform" / "backend", ["tests"])],
    "asr": [(ROOT / "asr-server", ["test_guards.py", "test_engine_guards.py"])],
    "desktop": [(ROOT / "desktop", ["tests"])],
    "tools": [
        (ROOT / "tools" / "web_search_tool", ["tests"]),
        (ROOT / "tools" / "site_browser_tool", ["tests"]),
        (ROOT / "tools" / "roseltorg_tender_search", ["tests"]),
    ],
}
TEST_TIMEOUT_S = 300


def quarantined(suite: str) -> list[tuple[str, str]]:
    rows = []
    for raw in QUARANTINE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        entry, _, reason = line.partition("#")
        parts = entry.split()
        if len(parts) != 2:
            raise SystemExit(f"quarantine.txt: строка должна быть «набор путь  # причина»: {raw}")
        if not reason.strip():
            raise SystemExit(f"quarantine.txt: у отложенного теста нет причины: {raw}")
        if parts[0] == suite:
            rows.append((parts[1], reason.strip()))
    return rows


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in SUITES:
        raise SystemExit(f"Укажите набор: {', '.join(SUITES)}")
    suite = argv[0]
    skipped = quarantined(suite)
    if skipped:
        print(f"Отложено в scripts/ci/quarantine.txt: {len(skipped)} (набор {suite})", flush=True)
    failed = 0
    for cwd, targets in SUITES[suite]:
        args = [sys.executable, "-m", "pytest", *targets, "-q", "-rfE", "-p", "no:cacheprovider"]
        if importlib.util.find_spec("pytest_timeout") is not None:
            args.append(f"--timeout={TEST_TIMEOUT_S}")
        for nodeid, _reason in skipped:
            if "::" in nodeid:
                args.append(f"--deselect={nodeid}")
            else:
                args.append(f"--ignore={nodeid}")
        print(f"+ {' '.join(args)}  (cwd={cwd.relative_to(ROOT).as_posix()})", flush=True)
        failed = subprocess.run(args, cwd=cwd).returncode or failed
    return failed


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
