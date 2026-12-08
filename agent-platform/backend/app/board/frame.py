"""Страница области для фрейма в окне Оркестратора.

Фрейм открывается с sandbox="allow-scripts": у него своё пустое происхождение, к Оркестратору и его
сессии он не дотягивается. Политика CSP пускает сеть только к сервису этого агента. Скрипту области
доступен window.board: data — данные области, onData(fn) — подписка на их обновление (окно
Оркестратора присылает их сообщением), service — адрес сервиса агента или пустая строка.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

_BASE_CSS = """
:root { color-scheme: light; }
html, body { margin: 0; }
body {
  padding: 2px 12px 12px;
  color: #171717;
  font: 13px/1.45 Inter, "Segoe UI", system-ui, -apple-system, sans-serif;
}
table { width: 100%; border-collapse: collapse; }
th, td { padding: 6px 8px; border-bottom: 1px solid #f0f0f0; text-align: left; vertical-align: top; }
th { position: sticky; top: 0; background: #fff; color: #6b6b6b; font-size: 12px; font-weight: 500; }
"""

_BOOT = """
(() => {
  const init = window.__BOARD__ || {};
  const listeners = [];
  const board = {
    area: init.area || '',
    data: init.data === undefined ? null : init.data,
    service: init.service || '',
    onData(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.push(fn);
      return () => {
        const index = listeners.indexOf(fn);
        if (index >= 0) listeners.splice(index, 1);
      };
    }
  };
  Object.defineProperty(window, 'board', { value: board });
  window.addEventListener('message', (event) => {
    if (event.source !== window.parent) return;
    const message = event.data;
    if (!message || message.type !== 'board:data') return;
    board.data = message.data;
    for (const fn of listeners.slice()) {
      try { fn(message.data); } catch (error) { report(error); }
    }
  });
  const report = (error) => {
    const text = error && error.message ? error.message : String(error);
    window.parent.postMessage({ type: 'board:error', area: board.area, message: text }, '*');
  };
  window.addEventListener('error', (event) => report(event.error || event.message));
  window.addEventListener('unhandledrejection', (event) => report(event.reason));
})();
"""


def _script_json(value: Any) -> str:
    """JSON внутри <script>: ни </script>, ни разрывы строк U+2028 не ломают разметку."""
    text = json.dumps(value, ensure_ascii=False)
    for raw, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        text = text.replace(raw, escaped)
    return text


def _closing(code: str, tag: str) -> str:
    return re.sub(rf"</({tag})", r"<\\/\1", code, flags=re.IGNORECASE)


def policy(service_port: int) -> str:
    own = f"http://127.0.0.1:{service_port}" if service_port else ""
    sockets = f"ws://127.0.0.1:{service_port}" if service_port else ""
    connect = " ".join(part for part in (own, sockets) if part) or "'none'"
    return "; ".join(
        (
            "default-src 'none'",
            f"script-src 'unsafe-inline' {own}".strip(),
            f"style-src 'unsafe-inline' {own}".strip(),
            f"img-src data: blob: {own}".strip(),
            f"font-src data: {own}".strip(),
            f"media-src data: blob: {own}".strip(),
            f"connect-src {connect}",
            "base-uri 'none'",
            "form-action 'none'",
        )
    )


def service_port(service: dict[str, Any]) -> int:
    """Порт живого сервиса области; не запущен — 0, и сеть фрейму закрыта."""
    return int(service.get("port") or 0) if service.get("state") == "running" else 0


def page(area: dict[str, Any], port: int) -> str:
    boot = {"area": area["id"], "data": area["data"], "service": f"http://127.0.0.1:{port}" if port else ""}
    return (
        "<!doctype html><html lang=\"ru\"><head><meta charset=\"utf-8\">"
        f"<title>{html.escape(area['title'])}</title>"
        f"<style>{_BASE_CSS}</style><style>{_closing(area['css'], 'style')}</style>"
        f"<script>window.__BOARD__ = {_script_json(boot)};</script><script>{_BOOT}</script>"
        f"</head><body>{area['html']}<script>{_closing(area['js'], 'script')}</script></body></html>"
    )
