"""Aivo Operator: 3-Tier Windows Execution Engine (Native -> UIA -> PyAutoGUI)."""

from __future__ import annotations

import asyncio
import ctypes
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from backend.engines.system_control import native as sys_native

# Dedicated single-threaded executor for Windows COM / UIA STA calls
_UIA_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aivo-uia")

# Cache validated window handles: title_key -> (hwnd, timestamp)
_WINDOW_HANDLE_CACHE: dict[str, tuple[int, float]] = {}
_CACHE_TTL_SECONDS = 5.0


def _run_uia_discover_windows() -> list[dict[str, Any]]:
    from pywinauto import Desktop

    windows: list[dict[str, Any]] = []
    for win in Desktop(backend="uia").windows():
        try:
            title = win.window_text()
            if not title or not win.is_visible():
                continue
            rect = win.rectangle()
            windows.append(
                {
                    "title": title,
                    "handle": win.handle,
                    "pid": win.process_id(),
                    "class_name": win.class_name(),
                    "rect": {
                        "left": rect.left,
                        "top": rect.top,
                        "right": rect.right,
                        "bottom": rect.bottom,
                    },
                }
            )
        except Exception:
            continue
    return windows


def _find_window(title_re: str):
    from pywinauto import Desktop

    desktop = Desktop(backend="uia")
    key = title_re.lower().strip()
    now = time.time()

    # Check cached hwnd first and validate with Win32 IsWindow + IsWindowVisible
    cached = _WINDOW_HANDLE_CACHE.get(key)
    if cached and (now - cached[1]) <= _CACHE_TTL_SECONDS:
        hwnd = cached[0]
        user32 = ctypes.windll.user32
        if user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd):
            try:
                return desktop.window(handle=hwnd)
            except Exception:
                pass

    # Try exact substring match first for reliability, then regex
    for win in desktop.windows():
        try:
            t = win.window_text()
            if t and key in t.lower() and win.is_visible():
                _WINDOW_HANDLE_CACHE[key] = (win.handle, now)
                return win
        except Exception:
            continue
    return desktop.window(title_re=title_re, visible_only=True)


def _win_exists(win: Any, timeout: float = 2.0) -> bool:
    if win is None:
        return False
    if hasattr(win, "exists"):
        return bool(win.exists(timeout=timeout))
    return True


def _run_uia_inspect_controls(title_re: str, max_depth: int = 3, limit: int = 60) -> dict[str, Any]:
    win = _find_window(title_re)
    if not _win_exists(win, timeout=2.0):
        return {"status": "error", "error": f"Window not found: {title_re}"}

    controls: list[dict[str, Any]] = []

    def walk(ctrl: Any, depth: int) -> None:
        if depth > max_depth or len(controls) >= limit:
            return
        try:
            info = ctrl.element_info
            name = info.name or ""
            ctype = info.control_type or ""
            auto_id = info.automation_id or ""
            if name or auto_id:
                rect = ctrl.rectangle()
                controls.append(
                    {
                        "name": name[:80],
                        "control_type": ctype,
                        "automation_id": auto_id[:60],
                        "rect": [rect.left, rect.top, rect.right, rect.bottom],
                    }
                )
            for child in ctrl.children():
                if len(controls) >= limit:
                    break
                walk(child, depth + 1)
        except Exception:
            return

    walk(win, 0)
    return {
        "status": "ok",
        "window_title": win.window_text(),
        "control_count": len(controls),
        "controls": controls,
    }


def _run_uia_click_control(
    title_re: str,
    control_name: str,
    control_type: Optional[str] = None,
) -> dict[str, Any]:
    win = _find_window(title_re)
    if not _win_exists(win, timeout=3.0):
        return {"status": "error", "error": f"Window not found: {title_re}"}

    win.set_focus()
    kwargs: dict[str, Any] = {"title_re": f".*{control_name}.*", "found_index": 0}
    if control_type:
        kwargs["control_type"] = control_type

    ctrl = win.child_window(**kwargs)
    if not ctrl.exists(timeout=3.0):
        return {"status": "error", "error": f"Control '{control_name}' not found in '{win.window_text()}'"}

    try:
        ctrl.invoke()
    except Exception:
        ctrl.click_input()
    return {"status": "clicked", "window": win.window_text(), "control": control_name}


def _run_uia_type_text(
    title_re: str,
    text: str,
    control_name: Optional[str] = None,
    press_enter: bool = False,
) -> dict[str, Any]:
    import pyperclip
    from pywinauto import keyboard

    win = _find_window(title_re)
    if not _win_exists(win, timeout=3.0):
        return {"status": "error", "error": f"Window not found: {title_re}"}

    win.set_focus()
    if control_name:
        target = win.child_window(title_re=f".*{control_name}.*", found_index=0)
        if target.exists(timeout=2.0):
            target.click_input()
    else:
        # Focus common editable area if available (e.g., Notepad Document/Edit)
        for ctype in ("Document", "Edit"):
            try:
                edit = win.child_window(control_type=ctype, found_index=0)
                if edit.exists(timeout=1.0):
                    edit.click_input()
                    break
            except Exception:
                continue

    # Clipboard paste is fast, reliable, and preserves punctuation/newlines
    prev_clip = None
    try:
        prev_clip = pyperclip.paste()
    except Exception:
        pass
    pyperclip.copy(text)
    keyboard.send_keys("^v")
    if press_enter:
        keyboard.send_keys("{ENTER}")
    if prev_clip is not None:
        try:
            pyperclip.copy(prev_clip)
        except Exception:
            pass

    return {
        "status": "typed",
        "window": win.window_text(),
        "chars": len(text),
        "pressed_enter": press_enter,
    }


def _run_uia_select_menu(title_re: str, menu_path: str) -> dict[str, Any]:
    win = _find_window(title_re)
    if not _win_exists(win, timeout=3.0):
        return {"status": "error", "error": f"Window not found: {title_re}"}
    win.set_focus()
    win.menu_select(menu_path)
    return {"status": "selected", "window": win.window_text(), "menu_path": menu_path}


def _run_pyautogui_click(x: int, y: int, button: str = "left", clicks: int = 1) -> dict[str, Any]:
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.click(x=x, y=y, button=button, clicks=clicks)
    return {"status": "clicked_coords", "x": x, "y": y, "button": button, "clicks": clicks}


def _run_pyautogui_hotkey(keys: list[str]) -> dict[str, Any]:
    import pyautogui

    pyautogui.FAILSAFE = True
    pyautogui.hotkey(*keys)
    return {"status": "hotkey_sent", "keys": keys}


def is_password_field_focused() -> bool:
    """Check if the currently focused UIA element is a password field."""
    try:
        from pywinauto import Desktop

        # Lightweight check via Win32 + UIA
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        win = Desktop(backend="uia").window(handle=hwnd)
        focus = win.get_focus() if hasattr(win, "get_focus") else None
        if focus and getattr(focus.element_info, "is_password", False):
            return True
    except Exception:
        pass
    return False


class AivoOperator:
    """Async facade for 3-tier Windows automation with foreground serialization."""

    async def discover_windows(self) -> list[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_UIA_EXECUTOR, _run_uia_discover_windows)

    async def inspect_controls(self, title_re: str, max_depth: int = 3) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_UIA_EXECUTOR, _run_uia_inspect_controls, title_re, max_depth)

    async def click_control(
        self, title_re: str, control_name: str, control_type: Optional[str] = None
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            _UIA_EXECUTOR, _run_uia_click_control, title_re, control_name, control_type
        )

    async def type_text(
        self,
        title_re: str,
        text: str,
        control_name: Optional[str] = None,
        press_enter: bool = False,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            _UIA_EXECUTOR, _run_uia_type_text, title_re, text, control_name, press_enter
        )

    async def select_menu(self, title_re: str, menu_path: str) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_UIA_EXECUTOR, _run_uia_select_menu, title_re, menu_path)

    async def fallback_click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_UIA_EXECUTOR, _run_pyautogui_click, x, y, button, clicks)

    async def fallback_hotkey(self, keys: list[str]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_UIA_EXECUTOR, _run_pyautogui_hotkey, keys)

    # Level 1 pass-throughs
    def open_app(self, app_name: str) -> dict[str, Any]:
        return sys_native.open_application(app_name)

    def close_app(self, process_name: str) -> dict[str, Any]:
        return sys_native.close_application(process_name)


aivo_operator = AivoOperator()
