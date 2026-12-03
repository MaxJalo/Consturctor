"""Запускает сборщик действий и печатает в stdout по одной JSON-строке.

Строки: {"type":"ready"}, {"type":"activity"}, {"type":"events"}.
Набранный текст наружу не отдаётся — только поле и число символов.
"""

from __future__ import annotations

import json
import os
import sys
import time

# Встроенный Python установщика ищет модули только по python*._pth: папка скрипта туда не входит.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from screen_observer import DesktopObserver  # noqa: E402


def emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    # Electron читает stdout как UTF-8; без этого заголовки окон уходят в кодовой странице Windows.
    sys.stdout.reconfigure(encoding="utf-8")
    ignore = sys.argv[1] if len(sys.argv) > 1 else ""
    observer = DesktopObserver(lambda batch: emit({"type": "events", "events": batch}), ignore_exe=ignore)
    observer.start()
    # UI Automation поднимается в соседнем потоке; коротко ждём, чтобы сообщить точный статус.
    deadline = time.time() + 1.5
    while time.time() < deadline and observer.available and not observer.uia_available:
        time.sleep(0.05)
    emit({"type": "ready", "available": bool(observer.available), "uia": bool(observer.uia_available)})
    if not observer.available:
        observer.stop()
        return
    last = (0, 0)
    told_uia = bool(observer.uia_available)
    try:
        while True:
            if observer.uia_available and not told_uia:
                told_uia = True
                emit({"type": "ready", "available": True, "uia": True})
            current = (int(observer.last_action_ms or 0), int(observer.last_key_ms or 0))
            if current != last:
                last = current
                emit({"type": "activity", "lastActionMs": current[0], "lastKeyMs": current[1]})
            time.sleep(0.12)
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()


if __name__ == "__main__":
    main()
