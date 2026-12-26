"""Phase G.2 Unified Desktop Observation, Verified Control, Bounded Recovery & SQLite Persistence."""

from __future__ import annotations

import asyncio
import ctypes
import json
from pathlib import Path
import time
import uuid
from typing import Any, Optional

from backend.config import BASE_DIR
from backend.database.db import db
from backend.engines.aivo_operator.operator import _find_window, _UIA_EXECUTOR, aivo_operator
from backend.engines.aivo_vision.vision import aivo_vision
from backend.engines.desktop.policy import (
    classify_desktop_action,
    desktop_audit,
    get_display_dpi_scale,
    scale_rect,
    validate_approved_workspace_path,
)
from backend.engines.system_control.native import get_active_window_title

DESKTOP_SHOT_DIR = BASE_DIR / ".cache" / "desktop_qa"


def _set_window_rect_sync(title_re: str, x: int, y: int, width: int, height: int) -> bool:
    win = _find_window(title_re)
    if win is None or not hasattr(win, "handle"):
        return False
    hwnd = int(win.handle)
    return bool(ctypes.windll.user32.MoveWindow(hwnd, x, y, width, height, True))


def _focus_window_sync(title_re: str) -> dict[str, Any]:
    win = _find_window(title_re)
    if win is None or (hasattr(win, "exists") and not win.exists(timeout=2.0)):
        return {"status": "error", "error": f"Window not found: {title_re}"}
    try:
        hwnd = int(win.handle)
        user32 = ctypes.windll.user32
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        if hasattr(win, "set_focus"):
            win.set_focus()
        return {"status": "focused", "title": win.window_text(), "handle": hwnd}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def verify_window_identity(observed_title: str, expected_substring: str) -> bool:
    """Confirm foreground/target window matches the expected application identity."""
    if not observed_title or not expected_substring:
        return False
    return expected_substring.strip().lower() in observed_title.strip().lower()


class DesktopControlEngine:
    """Unified, verified Windows desktop observer and safe action executor."""

    def __init__(self) -> None:
        self.emergency_stopped: bool = False

    def trigger_emergency_stop(self) -> dict[str, Any]:
        self.emergency_stopped = True
        desktop_audit.record("emergency_stop", "low", "desktop", "stopped")
        return {"status": "stopped", "emergency_stopped": True}

    def clear_emergency_stop(self) -> dict[str, Any]:
        self.emergency_stopped = False
        return {"status": "ready", "emergency_stopped": False}

    # --- SQLite Task Persistence ---
    async def ensure_table(self) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS desktop_tasks (
                task_id TEXT PRIMARY KEY,
                instruction TEXT NOT NULL,
                approved_workspace TEXT NOT NULL,
                status TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                current_action TEXT NOT NULL,
                completed_actions_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                errors_json TEXT NOT NULL,
                retries INTEGER DEFAULT 0,
                result_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )

    async def create_task(self, instruction: str, approved_workspace: str, plan: list[str]) -> dict[str, Any]:
        await self.ensure_table()
        tid = f"dt_{uuid.uuid4().hex[:8]}"
        now = time.time()
        await db.execute(
            """
            INSERT INTO desktop_tasks (
                task_id, instruction, approved_workspace, status, plan_json,
                current_action, completed_actions_json, evidence_json, errors_json,
                retries, result_json, created_at, updated_at
            ) VALUES (?, ?, ?, 'running', ?, ?, '[]', '{}', '[]', 0, '{}', ?, ?)
            """,
            (tid, instruction, approved_workspace, json.dumps(plan), plan[0] if plan else "", now, now),
        )
        return (await self.get_task(tid)) or {"task_id": tid}

    async def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        await self.ensure_table()
        row = await db.fetch_one("SELECT * FROM desktop_tasks WHERE task_id = ?", (task_id,))
        if not row:
            return None
        return {
            "task_id": row["task_id"],
            "instruction": row["instruction"],
            "approved_workspace": row["approved_workspace"],
            "status": row["status"],
            "plan": json.loads(row["plan_json"]),
            "current_action": row["current_action"],
            "completed_actions": json.loads(row["completed_actions_json"]),
            "evidence": json.loads(row["evidence_json"]),
            "errors": json.loads(row["errors_json"]),
            "retries": row["retries"],
            "result": json.loads(row["result_json"]),
        }

    async def list_tasks(self, limit: int = 25) -> list[dict[str, Any]]:
        await self.ensure_table()
        rows = await db.fetch_all("SELECT task_id FROM desktop_tasks ORDER BY created_at DESC LIMIT ?", (limit,))
        out = []
        for r in rows:
            t = await self.get_task(r["task_id"])
            if t:
                out.append(t)
        return out

    async def mark_action_completed(self, task_id: str, action: str, next_action: str = "") -> None:
        task = await self.get_task(task_id)
        if not task:
            return
        done = list(task["completed_actions"])
        if action not in done:
            done.append(action)
        await db.execute(
            "UPDATE desktop_tasks SET completed_actions_json = ?, current_action = ?, updated_at = ? WHERE task_id = ?",
            (json.dumps(done), next_action, time.time(), task_id),
        )

    async def finalize_task(self, task_id: str, status: str, result: dict[str, Any], evidence: dict[str, Any]) -> None:
        await db.execute(
            "UPDATE desktop_tasks SET status = ?, result_json = ?, evidence_json = ?, updated_at = ? WHERE task_id = ?",
            (status, json.dumps(result), json.dumps(evidence), time.time(), task_id),
        )

    def should_skip_completed(self, task: dict[str, Any], action: str) -> bool:
        """Prevent replaying already completed non-idempotent actions on resume."""
        return action in (task.get("completed_actions") or [])

    # --- Observation ---
    async def observe_desktop(
        self,
        target_title: Optional[str] = None,
        screenshot_tag: Optional[str] = None,
        use_ocr_fallback: bool = False,
    ) -> dict[str, Any]:
        """Unified observation combining UIA tree, window metadata, DPI scale, screenshot & optional OCR."""
        t0 = time.perf_counter()
        dpi_scale = get_display_dpi_scale()
        fg_title = get_active_window_title()
        windows = await aivo_operator.discover_windows()

        controls: list[dict[str, Any]] = []
        target_matched = False
        if target_title:
            target_matched = verify_window_identity(fg_title, target_title)
            raw_ctrls = await aivo_operator.inspect_controls(target_title, max_depth=3)
            if raw_ctrls.get("status") == "ok":
                for c in raw_ctrls.get("controls", []):
                    controls.append(
                        {
                            "app_identity": target_title,
                            "window_title": raw_ctrls.get("window_title", ""),
                            "role": c.get("control_type", ""),
                            "name": c.get("name", ""),
                            "rect": scale_rect(c.get("rect", []), dpi_scale),
                            "enabled": True,
                            "visible": True,
                            "clickable": True,
                            "confidence": 1.0,
                            "source": "uia",
                        }
                    )

        screenshot_path: Optional[str] = None
        if screenshot_tag:
            DESKTOP_SHOT_DIR.mkdir(parents=True, exist_ok=True)
            img, _ = aivo_vision.capture_screen(active_window_only=False)
            p = DESKTOP_SHOT_DIR / f"{screenshot_tag}.png"
            img.save(str(p))
            screenshot_path = str(p)
            if use_ocr_fallback and not controls:
                ocr_txt = aivo_vision.extract_text_ocr(img)
                if ocr_txt:
                    controls.append(
                        {
                            "app_identity": target_title or "screen",
                            "window_title": fg_title,
                            "role": "ocr_text",
                            "name": ocr_txt[:160],
                            "rect": {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0},
                            "enabled": False,
                            "visible": True,
                            "clickable": False,  # Never assume OCR text alone is clickable!
                            "confidence": 0.6,
                            "source": "ocr",
                        }
                    )

        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "foreground_title": fg_title,
            "target_matched": target_matched,
            "dpi_scale": dpi_scale,
            "window_count": len(windows),
            "control_count": len(controls),
            "controls": controls[:40],
            "screenshot": screenshot_path,
            "latency_ms": elapsed,
        }

    # --- Safe Actions & Bounded Recovery ---
    async def focus_and_verify_window(self, target_title: str, max_retries: int = 3) -> dict[str, Any]:
        """Bring target window to foreground and verify identity with bounded retries."""
        if self.emergency_stopped:
            return {"status": "blocked", "reason": "emergency_stop_active"}
        t0 = time.perf_counter()
        loop = asyncio.get_running_loop()
        for attempt in range(1, max(1, max_retries) + 1):
            await loop.run_in_executor(_UIA_EXECUTOR, _focus_window_sync, target_title)
            await asyncio.sleep(0.25)
            fg = get_active_window_title()
            if verify_window_identity(fg, target_title):
                desktop_audit.record("focus_window", "low", target_title, "verified", {"attempt": attempt})
                return {
                    "status": "verified",
                    "foreground_title": fg,
                    "attempts": attempt,
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }
        desktop_audit.record("focus_window", "low", target_title, "failed", {"attempts": max_retries})
        return {"status": "failed", "error": f"Could not focus '{target_title}' after {max_retries} attempts."}

    async def move_window(self, target_title: str, x: int, y: int, width: int, height: int) -> bool:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_UIA_EXECUTOR, _set_window_rect_sync, target_title, x, y, width, height)

    def authorize_action(
        self,
        action_type: str,
        target_path: Optional[str] = None,
        approved_workspace: Optional[str] = None,
        user_confirmed: bool = False,
    ) -> dict[str, Any]:
        """Enforce emergency stop, risk-tier confirmation, and workspace boundaries."""
        if self.emergency_stopped:
            return {"allowed": False, "reason": "emergency_stop_active"}
        policy = classify_desktop_action(action_type)
        if policy["never_auto_approve"]:
            return {"allowed": False, "reason": f"Action '{action_type}' can never be auto-approved.", **policy}
        if policy["requires_confirmation"] and not user_confirmed:
            return {"allowed": False, "reason": f"High-risk action '{action_type}' requires explicit user confirmation.", **policy}
        if target_path and approved_workspace:
            ok, msg = validate_approved_workspace_path(target_path, approved_workspace)
            if not ok:
                return {"allowed": False, "reason": msg, **policy}
        return {"allowed": True, **policy}


desktop_engine = DesktopControlEngine()
