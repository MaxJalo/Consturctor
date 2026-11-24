"""Локальный сборщик действий пользователя в Windows: щелчки, клавиши, смена окон.

Gemini видит экран не чаще 1 кадра/с и пропускает быстрые действия, поэтому
действия собираются по событиям ОС. Имя кнопки или поля под курсором берётся
через UI Automation (пакет uiautomation), если приложение его отдаёт; иначе
событие помечается пониженной достоверностью — только окно и координаты.

Набранный текст не сохраняется: только поле и число символов.
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.CallNextHookEx.restype = LRESULT
    user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
    user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetKeyState.argtypes = (ctypes.c_int,)
    user32.GetKeyState.restype = ctypes.c_short
    kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MOUSEWHEEL = 0x020A
GA_ROOT = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
MODIFIER_KEYS = {VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
NAMED_KEYS = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x1B: "Esc",
    0x2E: "Delete",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    **{0x70 + index: f"F{index + 1}" for index in range(12)},
}
# Клавиши, которые сами по себе — действие (подтверждение, переход, отмена).
ACTION_KEYS = {0x09, 0x0D, 0x1B, 0x2E, *range(0x70, 0x7C)}

CLICK_MERGE_MS = 400
TYPING_IDLE_S = 1.5
WINDOW_POLL_S = 0.4
FLUSH_S = 0.7


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clock(ms: int) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ms / 1000)) + f".{ms % 1000:03d}"


def _window_text(hwnd: Any) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _process_path(hwnd: Any) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _load_uia():
    try:
        import uiautomation  # type: ignore[import-not-found]

        return uiautomation
    except Exception:  # noqa: BLE001
        return None


class DesktopObserver:
    """Собирает действия пользователя и пачками отдаёт их в on_events."""

    def __init__(
        self,
        on_events: Callable[[list[dict[str, Any]]], None],
        *,
        ignore_exe: str = "",
    ) -> None:
        self.on_events = on_events
        self.ignore_exe = os.path.normcase(ignore_exe or "")
        self.last_input_ms = 0
        # Scrolling while reading is input too, but it does not make a question an interruption.
        self.last_action_ms = 0
        self.last_key_ms = 0
        self.recent: deque[dict[str, Any]] = deque(maxlen=300)
        self.available = IS_WINDOWS
        self.uia_available = False
        self._raw: queue.Queue = queue.Queue()
        self._out: list[dict[str, Any]] = []
        self._out_lock = threading.Lock()
        self._stop = threading.Event()
        self._hook_thread_id = 0
        self._hooks: list[Any] = []
        self._procs: list[Any] = []
        self._next_id = 1
        self._typing: dict[str, Any] | None = None
        self._last_click: dict[str, Any] | None = None
        self._window: tuple[Any, str] = (None, "")

    # ----- lifecycle -----

    def start(self) -> None:
        if not IS_WINDOWS:
            return
        self._stop.clear()
        threading.Thread(target=self._hook_loop, name="observer-hooks", daemon=True).start()
        threading.Thread(target=self._enrich_loop, name="observer-enrich", daemon=True).start()
        threading.Thread(target=self._window_loop, name="observer-windows", daemon=True).start()
        threading.Thread(target=self._flush_loop, name="observer-flush", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if IS_WINDOWS and self._hook_thread_id:
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)
        self._raw.put(None)
        self._flush()

    def idle_ms(self) -> int:
        return _now_ms() - self.last_input_ms if self.last_input_ms else 10**9

    def events_since(self, since_ms: int) -> list[dict[str, Any]]:
        return [event for event in list(self.recent) if event["ts"] >= since_ms]

    # ----- hooks: only enqueue, the callback must return fast -----

    def _hook_loop(self) -> None:
        self._hook_thread_id = kernel32.GetCurrentThreadId()
        module = kernel32.GetModuleHandleW(None)

        def mouse_proc(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                self.last_input_ms = self.last_action_ms = _now_ms()
                self._raw.put(("click", self.last_input_ms, wparam == WM_RBUTTONDOWN, info.pt.x, info.pt.y))
            elif code >= 0 and wparam == WM_MOUSEWHEEL:
                self.last_input_ms = _now_ms()
            return user32.CallNextHookEx(None, code, wparam, lparam)

        def key_proc(code: int, wparam: int, lparam: int) -> int:
            if code >= 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(info.vkCode)
                if vk not in MODIFIER_KEYS:
                    ctrl = bool(user32.GetKeyState(VK_CONTROL) & 0x8000)
                    alt = bool(user32.GetKeyState(VK_MENU) & 0x8000) or wparam == WM_SYSKEYDOWN
                    shift = bool(user32.GetKeyState(VK_SHIFT) & 0x8000)
                    self.last_input_ms = self.last_action_ms = self.last_key_ms = _now_ms()
                    self._raw.put(("key", self.last_input_ms, vk, ctrl, alt, shift))
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._procs = [HOOKPROC(mouse_proc), HOOKPROC(key_proc)]
        self._hooks = [
            user32.SetWindowsHookExW(WH_MOUSE_LL, self._procs[0], module, 0),
            user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._procs[1], module, 0),
        ]
        if not all(self._hooks):
            self.available = False
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            for hook in self._hooks:
                if hook:
                    user32.UnhookWindowsHookEx(hook)
            self._hooks = []

    # ----- enrichment: window, process, UI element -----

    def _enrich_loop(self) -> None:
        uia = _load_uia()
        self.uia_available = uia is not None
        if uia is not None:
            try:
                with uia.UIAutomationInitializerInThread(debug=False):
                    self._consume(uia)
                return
            except Exception:  # noqa: BLE001
                self.uia_available = False
        self._consume(None)

    def _consume(self, uia: Any) -> None:
        while not self._stop.is_set():
            try:
                item = self._raw.get(timeout=0.5)
            except queue.Empty:
                self._flush_typing(uia, idle_only=True)
                continue
            if item is None:
                break
            try:
                if item[0] == "click":
                    self._flush_typing(uia)
                    self._on_click(uia, *item[1:])
                else:
                    self._on_key(uia, *item[1:])
            except Exception:  # noqa: BLE001
                continue
        self._flush_typing(uia)

    def _element_at(self, uia: Any, x: int, y: int) -> dict[str, str]:
        if uia is None:
            return {}
        try:
            control = uia.ControlFromPoint(x, y)
        except Exception:  # noqa: BLE001
            return {}
        return self._describe(control)

    def _focused(self, uia: Any) -> dict[str, str]:
        if uia is None:
            return {}
        try:
            return self._describe(uia.GetFocusedControl())
        except Exception:  # noqa: BLE001
            return {}

    @staticmethod
    def _describe(control: Any) -> dict[str, str]:
        if control is None:
            return {}
        name = (control.Name or "").strip()
        label = ""
        if not name:
            try:
                label = (control.GetParentControl().Name or "").strip()
            except Exception:  # noqa: BLE001
                label = ""
        return {
            "element": name[:120],
            "near": label[:120],
            "control": str(control.ControlTypeName or "").replace("Control", "").lower(),
            "automation_id": str(control.AutomationId or "")[:80],
        }

    def _window_info(self, hwnd: Any) -> dict[str, str] | None:
        root = user32.GetAncestor(hwnd, GA_ROOT) if hwnd else None
        root = root or hwnd
        if not root:
            return {"app": "", "window": ""}
        path = _process_path(root)
        if self.ignore_exe and os.path.normcase(path) == self.ignore_exe:
            return None
        return {"app": os.path.basename(path), "window": _window_text(root)[:200]}

    def _on_click(self, uia: Any, ts: int, right: bool, x: int, y: int) -> None:
        window = self._window_info(user32.WindowFromPoint(wintypes.POINT(x, y)))
        if window is None:
            return
        last = self._last_click
        if (
            not right
            and last is not None
            and ts - last["ts"] <= CLICK_MERGE_MS
            and abs(last["x"] - x) < 6
            and abs(last["y"] - y) < 6
        ):
            last["action"] = "double_click"
            return
        element = self._element_at(uia, x, y)
        event = self._event(
            ts,
            "right_click" if right else "click",
            x=x,
            y=y,
            **window,
            **element,
        )
        self._last_click = event

    def _on_key(self, uia: Any, ts: int, vk: int, ctrl: bool, alt: bool, shift: bool) -> None:
        window = self._window_info(user32.GetForegroundWindow())
        if window is None:
            self._typing = None
            return
        combo = ctrl or alt
        if combo or vk in ACTION_KEYS:
            self._flush_typing(uia)
            name = NAMED_KEYS.get(vk) or (chr(vk) if 0x30 <= vk <= 0x5A else f"VK{vk:02X}")
            parts = [label for flag, label in ((ctrl, "Ctrl"), (alt, "Alt"), (shift and combo, "Shift")) if flag]
            key = "+".join([*parts, name])
            # Ctrl+C / Ctrl+V matter as data transfer; plain editing combos do not.
            if key in {"Ctrl+A", "Ctrl+Z", "Ctrl+Y"}:
                return
            self._event(ts, "key", key=key, **window, **self._focused(uia))
            return
        if vk in NAMED_KEYS:
            return
        if self._typing is None:
            focused = self._focused(uia)
            self._typing = {"ts": ts, "last": ts, "chars": 0, "window": window, "field": focused}
        self._typing["chars"] += 1
        self._typing["last"] = ts

    def _flush_typing(self, uia: Any, *, idle_only: bool = False) -> None:
        typing = self._typing
        if typing is None:
            return
        if idle_only and _now_ms() - typing["last"] < TYPING_IDLE_S * 1000:
            return
        self._typing = None
        self._event(typing["ts"], "type", chars=typing["chars"], **typing["window"], **typing["field"])

    # ----- window switches -----

    def _window_loop(self) -> None:
        while not self._stop.wait(WINDOW_POLL_S):
            try:
                hwnd = user32.GetForegroundWindow()
                if not hwnd:
                    continue
                title = _window_text(hwnd)
                last_hwnd, last_title = self._window
                if hwnd == last_hwnd and title == last_title:
                    continue
                self._window = (hwnd, title)
                window = self._window_info(hwnd)
                if window is None or not (window["window"] or window["app"]):
                    continue
                action = "window_title" if hwnd == last_hwnd else "switch_window"
                self._event(_now_ms(), action, **window)
            except Exception:  # noqa: BLE001
                continue

    # ----- output -----

    def _event(self, ts: int, action: str, **fields: Any) -> dict[str, Any]:
        event = {
            "ts": ts,
            "time": _clock(ts),
            "action": action,
            **{key: value for key, value in fields.items() if value not in ("", None)},
        }
        event["confidence"] = "ui" if event.get("element") or action in {"switch_window", "window_title"} else "window"
        with self._out_lock:
            event["id"] = self._next_id
            self._next_id += 1
            self._out.append(event)
        self.recent.append(event)
        return event

    def _flush_loop(self) -> None:
        while not self._stop.wait(FLUSH_S):
            self._flush()

    def _flush(self) -> None:
        with self._out_lock:
            batch, self._out = self._out, []
        if batch:
            try:
                self.on_events(batch)
            except Exception:  # noqa: BLE001
                pass


def describe_event(event: dict[str, Any]) -> str:
    """Одна строка о действии — для Gemini и для отчёта."""
    action = event.get("action")
    app = event.get("app") or ""
    window = event.get("window") or ""
    element = event.get("element") or event.get("near") or ""
    control = event.get("control") or ""
    target = f"«{element}»" + (f" ({control})" if control else "") if element else "элемент не распознан"
    place = f"{app} «{window}»" if window else app
    if action in {"click", "double_click", "right_click"}:
        verb = {"click": "щелчок", "double_click": "двойной щелчок", "right_click": "правый щелчок"}[action]
        text = f"{verb} {target}"
        if not element:
            text += f" в точке {event.get('x')},{event.get('y')}"
    elif action == "type":
        text = f"ввод текста, {event.get('chars', 0)} симв., поле {target}"
    elif action == "key":
        text = f"клавиша {event.get('key')}" + (f", фокус {target}" if element else "")
    elif action == "switch_window":
        text = "переход в окно"
    elif action == "window_title":
        text = "окно сменило заголовок"
    else:
        text = str(action)
    low = " [низкая достоверность]" if event.get("confidence") == "window" else ""
    return f"{event.get('time', '')} {place} — {text}{low}"
