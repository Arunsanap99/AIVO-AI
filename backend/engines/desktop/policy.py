"""Phase G.2 Desktop Security Policy, Workspace Guards, DPI Scaling & Action Audit."""

from __future__ import annotations

from collections import deque
import ctypes
from pathlib import Path
import re
import time
from typing import Any

from backend.security.storage_guard import check_disk_space

RISK_LOW = "low"
RISK_MEDIUM = "medium"
RISK_HIGH = "high"

_ACTION_RISKS: dict[str, str] = {
    "read_window_title": RISK_LOW,
    "inspect_ui": RISK_LOW,
    "observe_desktop": RISK_LOW,
    "open_approved_app": RISK_LOW,
    "focus_window": RISK_LOW,
    "type_text": RISK_MEDIUM,
    "edit_text": RISK_MEDIUM,
    "save_file_workspace": RISK_MEDIUM,
    "select_menu": RISK_MEDIUM,
    "press_shortcut": RISK_MEDIUM,
    "click_control": RISK_MEDIUM,
    "delete_file": RISK_HIGH,
    "install_software": RISK_HIGH,
    "change_system_settings": RISK_HIGH,
    "submit_external_form": RISK_HIGH,
    "send_message": RISK_HIGH,
    "credential_access": RISK_HIGH,
    "uac_elevation": RISK_HIGH,
}

_NEVER_AUTO_APPROVE = {"uac_elevation", "credential_access"}


def classify_desktop_action(action_type: str) -> dict[str, Any]:
    """Classify desktop action into low/medium/high risk with explicit confirmation policy."""
    key = action_type.strip().lower()
    risk = _ACTION_RISKS.get(key, RISK_HIGH)
    return {
        "action_type": key,
        "risk": risk,
        "requires_confirmation": risk == RISK_HIGH,
        "never_auto_approve": key in _NEVER_AUTO_APPROVE,
    }


def validate_approved_workspace_path(target_path: str, approved_root: str) -> tuple[bool, str]:
    """Enforce workspace boundary, block path traversal, and protect critically low C: drive."""
    if not target_path or not approved_root:
        return False, "Missing path or approved workspace root."

    raw_norm = target_path.replace("\\", "/")
    if ".." in raw_norm.split("/"):
        return False, "Path traversal rejected."

    try:
        root_res = Path(approved_root).resolve()
        target_res = Path(target_path).resolve()
        target_res.relative_to(root_res)
    except ValueError:
        return False, f"Path '{target_path}' is outside approved workspace '{approved_root}'."

    if str(target_res).upper().startswith("C:") and not check_disk_space()["allow_c_writes"]:
        return False, "Refusing write on critically low C: drive."

    return True, "ok"


def get_display_dpi_scale() -> float:
    """Return primary system DPI scale factor (e.g., 1.0 for 96 DPI, 1.25 for 120 DPI)."""
    try:
        dpi = int(ctypes.windll.user32.GetDpiForSystem())
        if dpi >= 72:
            return round(dpi / 96.0, 2)
    except Exception:
        pass
    return 1.0


def scale_rect(rect: list[int] | dict[str, int], scale: float) -> dict[str, int]:
    """Normalize a bounding rectangle using display DPI scale."""
    if isinstance(rect, list) and len(rect) == 4:
        l, t, r, b = rect
    elif isinstance(rect, dict):
        l = int(rect.get("left", 0))
        t = int(rect.get("top", 0))
        r = int(rect.get("right", 0))
        b = int(rect.get("bottom", 0))
    else:
        return {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}
    factor = scale if scale > 0 else 1.0
    sl, st, sr, sb = int(round(l / factor)), int(round(t / factor)), int(round(r / factor)), int(round(b / factor))
    return {"left": sl, "top": st, "right": sr, "bottom": sb, "width": max(0, sr - sl), "height": max(0, sb - st)}


def _redact_detail(detail: dict[str, Any]) -> dict[str, Any]:
    sensitive = ("password", "token", "secret", "key", "content", "body")
    return {k: ("***REDACTED***" if any(s in k.lower() for s in sensitive) else v) for k, v in detail.items()}


class DesktopActionAudit:
    """Bounded, redacted audit log for desktop actions."""

    def __init__(self, maxlen: int = 200) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def record(self, action_type: str, risk: str, target: str, status: str, detail: dict[str, Any] | None = None) -> None:
        self._entries.append(
            {
                "ts": round(time.time(), 2),
                "action_type": action_type,
                "risk": risk,
                "target": re.sub(r"[\r\n]+", " ", target)[:120],
                "status": status,
                "detail": _redact_detail(detail or {}),
            }
        )

    def list_entries(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(self._entries)[-limit:]


desktop_audit = DesktopActionAudit()
