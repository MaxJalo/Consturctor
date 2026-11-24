"""Проверка состава Конструктора в текущем коммите. Запускают CI, Deploy TEST и Deploy PROD."""

import os
import sys
from pathlib import Path


def _utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


_utf8_stdio()

sys.path.insert(0, str(Path(__file__).resolve().parent))

from constructor_manifest import REQUIRED, check


def summarize(text):
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main():
    problems = check()
    if problems:
        summarize("Состав Конструктора не прошёл проверку:")
        for problem in problems:
            summarize(f"- {problem}")
        raise SystemExit(1)
    parts = ", ".join(REQUIRED)
    summarize(f"Состав Конструктора на месте: {parts}.")


if __name__ == "__main__":
    main()
