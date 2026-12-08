"""Страница области для фрейма в окне Оркестратора.

Фрейм открывается с sandbox="allow-scripts": у него своё пустое происхождение, к Оркестратору и его
сессии он не дотягивается. Политика CSP пускает сеть только к сервису этого агента. Скрипту области
доступен window.board: data — данные области, onData(fn) — подписка на их обновление (окно
Оркестратора присылает их сообщением), service — адрес сервиса агента или пустая строка.

Базовые стили повторяют карточки вкладки «Сегодня» (home-theme.css): тот же шрифт, строки и таблицы
с теми же отступами и разделителями, метки .pill тех же цветов. Высоту фрейма окно подгоняет под
содержимое: страница сообщает её сообщением board:size.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

_BASE_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
html, body { margin: 0; }
body {
  padding: 0 4px 4px;
  color: #171717;
  font: 13px/1.4 Manrope, "Segoe UI", system-ui, -apple-system, Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3 { margin: 0 0 8px; font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif; font-weight: 600; }
h1 { font-size: 20px; letter-spacing: -0.03em; }
h2 { font-size: 15px; letter-spacing: -0.03em; }
h3 { font-size: 12px; font-weight: 650; color: #555; }
p { margin: 0 0 8px; }
a { color: inherit; }
b, strong { font-weight: 600; letter-spacing: -0.01em; }
small, .muted { color: #6f6f6f; font-size: 12.5px; }
.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
.red { color: #e53935; }
.yellow { color: #f57c00; }
.green { color: #2e9d57; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 9px 8px; border-bottom: 1px solid #f2f2f2; text-align: left; vertical-align: top; }
th:first-child, td:first-child { padding-left: 0; }
th:last-child, td:last-child { padding-right: 0; }
th { position: sticky; top: 0; z-index: 1; background: #fff; color: #6f6f6f; font-size: 12px; font-weight: 600; border-bottom-color: #ececec; }
tr:last-child td { border-bottom: 0; }
th.num, td.num { text-align: right; }
.rows { margin: 0; padding: 0; list-style: none; }
.rows > li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 12px; align-items: center; padding: 11px 0; border-bottom: 1px solid #f2f2f2; }
.rows > li:last-child { border-bottom: 0; }
.main { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.main > * { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pill { display: inline-flex; align-items: center; height: 22px; padding: 0 8px; border-radius: 999px; background: #f3f3f3; color: #555; font-size: 12px; font-weight: 600; white-space: nowrap; }
.pill-green { background: #e7f6ee; color: #146c43; }
.pill-yellow { background: #fff1df; color: #8a4b08; }
.pill-red { background: #fdecea; color: #b3261e; }
.pill-blue { background: #eef2ff; color: #243b8a; }
button, input, select, textarea { font: inherit; color: inherit; }
button { border: 1px solid #e4e4e4; border-radius: 8px; background: #fff; padding: 4px 10px; cursor: pointer; }
button:hover { border-color: #d0d0d0; background: #fafafa; }
input, select, textarea { border: 1px solid #e4e4e4; border-radius: 8px; background: #fff; padding: 5px 8px; }
::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: #d4d4d4; border-radius: 5px; }
::-webkit-scrollbar-thumb:hover { background: #bdbdbd; }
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
  let sent = -1;
  let queued = false;
  const measure = () => {
    queued = false;
    const body = document.body;
    if (!body) return;
    const height = Math.ceil(Math.max(body.scrollHeight, body.getBoundingClientRect().height));
    if (height === sent) return;
    sent = height;
    window.parent.postMessage({ type: 'board:size', area: board.area, height }, '*');
  };
  const queue = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(measure);
  };
  document.addEventListener('DOMContentLoaded', () => {
    new ResizeObserver(queue).observe(document.body);
    queue();
  });
  window.addEventListener('load', queue);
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
