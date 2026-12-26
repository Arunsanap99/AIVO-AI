"""Phase G.2 unit & integration tests: policy, workspace guard, DPI scaling, identity, persistence, emergency stop."""

from __future__ import annotations

import pytest

from backend.database.db import db
from backend.engines.desktop.controller import DesktopControlEngine, verify_window_identity
from backend.engines.desktop.policy import (
    RISK_HIGH,
    RISK_LOW,
    RISK_MEDIUM,
    classify_desktop_action,
    desktop_audit,
    get_display_dpi_scale,
    scale_rect,
    validate_approved_workspace_path,
)


def test_permission_classification_and_workspace_guards() -> None:
    assert classify_desktop_action("inspect_ui")["risk"] == RISK_LOW
    assert classify_desktop_action("type_text")["risk"] == RISK_MEDIUM
    del_pol = classify_desktop_action("delete_file")
    assert del_pol["risk"] == RISK_HIGH
    assert del_pol["requires_confirmation"] is True

    uac_pol = classify_desktop_action("uac_elevation")
    assert uac_pol["never_auto_approve"] is True

    # Approved workspace allows subpath on D:
    ok, _ = validate_approved_workspace_path(r"D:\AVIO AI\.cache\desktop_g2\note.txt", r"D:\AVIO AI\.cache\desktop_g2")
    assert ok is True

    # Rejects traversal & outside paths
    assert validate_approved_workspace_path(r"D:\AVIO AI\.cache\desktop_g2\..\escape.txt", r"D:\AVIO AI\.cache\desktop_g2")[0] is False
    assert validate_approved_workspace_path(r"C:\Windows\System32\cmd.exe", r"D:\AVIO AI\.cache\desktop_g2")[0] is False


def test_window_identity_dpi_scaling_and_emergency_stop() -> None:
    assert verify_window_identity("Untitled - Notepad", "notepad") is True
    assert verify_window_identity("Google Chrome", "notepad") is False

    scale = get_display_dpi_scale()
    assert scale >= 0.75
    norm = scale_rect([100, 200, 500, 600], 1.25)
    assert norm["width"] == 320 and norm["height"] == 320

    eng = DesktopControlEngine()
    assert eng.authorize_action("uac_elevation", user_confirmed=True)["allowed"] is False
    assert eng.authorize_action("delete_file", user_confirmed=False)["allowed"] is False
    assert eng.authorize_action("type_text", user_confirmed=False)["allowed"] is True

    eng.trigger_emergency_stop()
    assert eng.authorize_action("inspect_ui")["allowed"] is False
    eng.clear_emergency_stop()
    assert eng.authorize_action("inspect_ui")["allowed"] is True

    desktop_audit.record("type_text", "medium", "notepad", "ok", {"password": "secret-value", "chars": 20})
    last = desktop_audit.list_entries(limit=1)[0]
    assert last["detail"]["password"] == "***REDACTED***"
    assert last["detail"]["chars"] == 20


@pytest.mark.asyncio
async def test_desktop_task_persistence_and_no_replay() -> None:
    await db.connect()
    try:
        eng = DesktopControlEngine()
        t = await eng.create_task("Write note in Notepad", r"D:\AVIO AI\.cache\desktop_g2", ["open", "type", "save"])
        tid = t["task_id"]
        assert eng.should_skip_completed(t, "open") is False

        await eng.mark_action_completed(tid, "open", next_action="type")
        loaded = await eng.get_task(tid)
        assert loaded is not None
        assert eng.should_skip_completed(loaded, "open") is True
        assert eng.should_skip_completed(loaded, "type") is False

        await eng.finalize_task(tid, "passed", {"file_verified": True}, {"screenshot": "D:\\shot.png"})
        done = await eng.get_task(tid)
        assert done is not None and done["status"] == "passed"
    finally:
        await db.close()
