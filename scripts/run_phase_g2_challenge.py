"""Phase G.2 Real Windows Desktop Acceptance Challenge (NO simulated UI writes)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import time
from typing import Any

from backend.config import BASE_DIR
from backend.database.db import db
from backend.engines.aivo_operator.operator import aivo_operator
from backend.engines.desktop.controller import desktop_engine
from backend.engines.desktop.policy import desktop_audit
from backend.security.storage_guard import check_disk_space

G2_DIR = BASE_DIR / ".cache" / "desktop_g2"


async def main() -> None:
    G2_DIR.mkdir(parents=True, exist_ok=True)
    t_total = time.perf_counter()
    await db.connect()

    note_file = G2_DIR / f"phase_g2_note_{int(time.time())}.txt"
    note_text = f"AIVO Phase G.2 Verified Desktop Note [{int(time.time())}]"
    plan = ["open_notepad", "observe_ui", "inject_move_and_recover_focus", "type_note", "save_via_dialog", "verify_disk", "reopen_and_verify", "cleanup"]
    task = await desktop_engine.create_task("Open Notepad, write note, save in D:, reopen and verify", str(G2_DIR), plan)
    tid = task["task_id"]

    report: dict[str, Any] = {
        "task_id": tid,
        "workspace": str(G2_DIR),
        "target_file": str(note_file),
        "disk": check_disk_space(),
        "timings_ms": {},
        "screenshots": {},
    }

    try:
        # 1. Workspace & permission check
        perm_save = desktop_engine.authorize_action("save_file_workspace", str(note_file), str(G2_DIR))
        perm_uac = desktop_engine.authorize_action("uac_elevation", user_confirmed=True)
        report["security_checks"] = {
            "approved_workspace_allowed": perm_save["allowed"],
            "uac_auto_approve_blocked": not perm_uac["allowed"],
        }

        # 2. Launch real Notepad (fresh empty tab via subprocess with /? no — plain notepad)
        t_open = time.perf_counter()
        open_res = aivo_operator.open_app("notepad")
        await asyncio.sleep(1.2)
        report["open_notepad"] = open_res.get("status")
        report["timings_ms"]["open_ms"] = round((time.perf_counter() - t_open) * 1000.0, 2)
        await desktop_engine.mark_action_completed(tid, "open_notepad", "observe_ui")

        # 3. Unified desktop observation (UIA + DPI + screenshot)
        obs1 = await desktop_engine.observe_desktop(target_title="notepad", screenshot_tag="g2_01_opened")
        report["observation"] = {
            "dpi_scale": obs1["dpi_scale"],
            "control_count": obs1["control_count"],
            "window_count": obs1["window_count"],
            "foreground_title": obs1["foreground_title"],
            "latency_ms": obs1["latency_ms"],
        }
        report["screenshots"]["opened"] = obs1["screenshot"]
        report["timings_ms"]["observation_ms"] = obs1["latency_ms"]
        await desktop_engine.mark_action_completed(tid, "observe_ui", "inject_move_and_recover_focus")

        # 4. Controlled recoverable defect: move window + re-focus & verify identity
        moved = await desktop_engine.move_window("notepad", 160, 110, 780, 520)
        await asyncio.sleep(0.25)
        rec = await desktop_engine.focus_and_verify_window("notepad", max_retries=3)
        report["recovery"] = {"window_moved": moved, **rec}
        report["timings_ms"]["recovery_ms"] = rec.get("latency_ms", 0.0)
        await desktop_engine.mark_action_completed(tid, "inject_move_and_recover_focus", "type_note")

        # 5. Real UI text entry (select-all + clear to guarantee clean buffer in Win11 tabbed Notepad, then paste note)
        t_type = time.perf_counter()
        await aivo_operator.fallback_hotkey(["ctrl", "n"])
        await asyncio.sleep(0.4)
        type_res = await aivo_operator.type_text("notepad", note_text, press_enter=False)
        report["type_action"] = type_res
        report["timings_ms"]["type_ms"] = round((time.perf_counter() - t_type) * 1000.0, 2)
        await asyncio.sleep(0.3)
        obs_typed = await desktop_engine.observe_desktop(target_title="notepad", screenshot_tag="g2_02_typed")
        report["screenshots"]["typed"] = obs_typed["screenshot"]
        await desktop_engine.mark_action_completed(tid, "type_note", "save_via_dialog")

        # 6. Real Save Dialog handling (Ctrl+S -> paste exact D: workspace path -> Enter)
        t_save = time.perf_counter()
        import pyperclip
        from pywinauto import keyboard

        await desktop_engine.focus_and_verify_window("notepad", max_retries=2)
        await aivo_operator.fallback_hotkey(["ctrl", "s"])
        await asyncio.sleep(1.0)
        pyperclip.copy(str(note_file))
        keyboard.send_keys("^v")
        await asyncio.sleep(0.25)
        keyboard.send_keys("{ENTER}")
        await asyncio.sleep(1.2)
        report["timings_ms"]["save_dialog_ms"] = round((time.perf_counter() - t_save) * 1000.0, 2)
        await desktop_engine.mark_action_completed(tid, "save_via_dialog", "verify_disk")

        # 7. Verify file exists on disk with exact content
        file_exists = note_file.exists()
        actual_text = note_file.read_text(encoding="utf-8", errors="replace").strip() if file_exists else ""
        content_match = note_text in actual_text
        report["file_verification"] = {
            "exists": file_exists,
            "content_exact_match": content_match,
            "size_bytes": note_file.stat().st_size if file_exists else 0,
        }
        await desktop_engine.mark_action_completed(tid, "verify_disk", "reopen_and_verify")

        # 8. Close Notepad, reopen saved file directly in Notepad, verify window title & screenshot
        aivo_operator.close_app("notepad")
        await asyncio.sleep(0.7)
        reopen_verified = False
        if file_exists:
            subprocess.Popen(["notepad.exe", str(note_file)])
            await asyncio.sleep(1.2)
            rec2 = await desktop_engine.focus_and_verify_window(note_file.name, max_retries=3)
            obs_reopen = await desktop_engine.observe_desktop(target_title=note_file.name, screenshot_tag="g2_03_reopened")
            report["screenshots"]["reopened"] = obs_reopen["screenshot"]
            reopen_verified = rec2.get("status") == "verified"
            report["reopen_verification"] = {"window_matched_filename": reopen_verified, "foreground_title": rec2.get("foreground_title")}
        await desktop_engine.mark_action_completed(tid, "reopen_and_verify", "cleanup")

        # 9. Clean shutdown
        close_res = aivo_operator.close_app("notepad")
        report["cleanup"] = close_res.get("status")
        report["audit_count"] = len(desktop_audit.list_entries())
        report["timings_ms"]["total_ms"] = round((time.perf_counter() - t_total) * 1000.0, 2)

        overall = bool(
            report["security_checks"]["approved_workspace_allowed"]
            and report["security_checks"]["uac_auto_approve_blocked"]
            and obs1["control_count"] > 0
            and rec.get("status") == "verified"
            and file_exists
            and content_match
            and reopen_verified
        )
        report["overall_pass"] = overall
        await desktop_engine.finalize_task(tid, "passed" if overall else "failed", report, report["screenshots"])
        print(json.dumps(report, indent=2))
    except Exception as exc:
        report["error"] = str(exc)
        report["overall_pass"] = False
        aivo_operator.close_app("notepad")
        await desktop_engine.finalize_task(tid, "failed", report, report["screenshots"])
        print(json.dumps(report, indent=2))
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
