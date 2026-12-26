"""Guardian Security Mode & Smart Sleep (Hardened: Non-Disclosing Rejection, Battery & Resource Unload)."""

from __future__ import annotations

from collections import deque
import ctypes
import logging
import time
from typing import Any, Callable, Optional

import psutil

from backend.security.voice_auth import voice_auth

logger = logging.getLogger("aivo.security.guardian")

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170


class GuardianSecurity:
    """Protects all command execution paths, locks Windows on verified threats, and manages Smart Sleep."""

    def __init__(self) -> None:
        self.enabled: bool = False
        self.require_voice_auth: bool = False
        self.auto_lock_on_unauth: bool = False
        self.auto_sleep_seconds: int = 0
        self.low_battery_sleep_percent: int = 15
        self.smart_sleep_active: bool = False
        self.max_failed_attempts_before_lock: int = 3
        self._failed_attempts: int = 0
        self._last_activity_ts: float = time.time()
        self._last_owner_auth_ts: float = 0.0
        self._auth_grace_seconds: float = 30.0
        self._unload_callbacks: list[Callable[[], None]] = []
        self._security_events: deque[dict[str, Any]] = deque(maxlen=150)

    def register_unload_callback(self, cb: Callable[[], None]) -> None:
        """Register heavy-resource cleanup callbacks invoked when entering Smart Sleep."""
        self._unload_callbacks.append(cb)

    def configure(
        self,
        enabled: bool | None = None,
        require_voice_auth: bool | None = None,
        auto_lock_on_unauth: bool | None = None,
        auto_sleep_seconds: int | None = None,
        low_battery_sleep_percent: int | None = None,
    ) -> dict[str, Any]:
        if enabled is not None:
            self.enabled = bool(enabled)
        if require_voice_auth is not None:
            self.require_voice_auth = bool(require_voice_auth)
        if auto_lock_on_unauth is not None:
            self.auto_lock_on_unauth = bool(auto_lock_on_unauth)
        if auto_sleep_seconds is not None:
            self.auto_sleep_seconds = max(0, int(auto_sleep_seconds))
        if low_battery_sleep_percent is not None:
            self.low_battery_sleep_percent = max(5, min(50, int(low_battery_sleep_percent)))
        self._log("CONFIG_UPDATED", {"enabled": self.enabled, "require_voice_auth": self.require_voice_auth})
        return self.get_status()

    def _log(self, event_type: str, detail: dict[str, Any]) -> None:
        self._security_events.append({"ts": round(time.time(), 2), "event": event_type, "detail": detail})

    def get_battery_status(self) -> dict[str, Any]:
        try:
            batt = psutil.sensors_battery()
            if batt is None:
                return {"present": False, "percent": None, "power_plugged": True, "low_battery": False}
            return {
                "present": True,
                "percent": round(float(batt.percent), 1),
                "power_plugged": bool(batt.power_plugged),
                "low_battery": (not batt.power_plugged) and batt.percent <= self.low_battery_sleep_percent,
            }
        except Exception:
            return {"present": False, "percent": None, "power_plugged": True, "low_battery": False}

    def mark_owner_authenticated(self) -> None:
        self._last_owner_auth_ts = time.time()
        self._last_activity_ts = self._last_owner_auth_ts
        self._failed_attempts = 0

    def authorize_execution_path(self, source: str = "api") -> dict[str, Any]:
        """Fail-closed guard for non-voice execution paths when Guardian + Voice Auth are enforced."""
        if not self.enabled or not self.require_voice_auth:
            return {"allowed": True, "reason": "guardian_permissive"}
        if (time.time() - self._last_owner_auth_ts) <= self._auth_grace_seconds:
            return {"allowed": True, "reason": "recent_owner_auth"}
        self._log("PATH_REJECTED", {"source": source})
        return {"allowed": False, "message": "Unauthorized."}

    def authorize_command(
        self,
        speaker_verified: bool,
        spoof_suspected: bool = False,
        source: str = "voice",
    ) -> dict[str, Any]:
        """Authorize spoken command; rejects without disclosing internal details."""
        self._last_activity_ts = time.time()
        if not self.enabled or (not self.require_voice_auth and not spoof_suspected):
            return {"allowed": True, "reason": "guardian_permissive"}

        if spoof_suspected or not speaker_verified:
            reason = "spoof_suspected" if spoof_suspected else "unauthorized_speaker"
            self._failed_attempts += 1
            self._log("COMMAND_REJECTED", {"source": source, "reason": reason, "attempts": self._failed_attempts})
            locked = False
            if self.auto_lock_on_unauth and self._failed_attempts >= self.max_failed_attempts_before_lock:
                locked = self.lock_workstation(dry_run=False).get("status") == "locked"
            # Non-disclosing public message
            return {
                "allowed": False,
                "reason": reason,
                "message": "Unauthorized.",
                "failed_attempts": self._failed_attempts,
                "locked": locked,
            }

        self.mark_owner_authenticated()
        return {"allowed": True, "reason": "owner_verified"}

    def lock_workstation(self, dry_run: bool = False) -> dict[str, Any]:
        self._log("LOCK_WORKSTATION", {"dry_run": dry_run})
        if dry_run:
            return {"status": "dry_run_locked", "api": "user32.LockWorkStation"}
        try:
            ok = bool(ctypes.windll.user32.LockWorkStation())
            return {"status": "locked" if ok else "error", "api": "user32.LockWorkStation"}
        except Exception as exc:
            logger.error("LockWorkStation failed: %s", exc)
            return {"status": "error", "error": str(exc)}

    def enter_smart_sleep(self, dry_run: bool = False) -> dict[str, Any]:
        """Unload heavy resources and turn off the display while keeping low-power voice wake active."""
        self.smart_sleep_active = True
        unloaded = 0
        for cb in self._unload_callbacks:
            try:
                cb()
                unloaded += 1
            except Exception:
                pass
        batt = self.get_battery_status()
        self._log("SMART_SLEEP_ENTER", {"dry_run": dry_run, "resources_unloaded": unloaded, "battery": batt})
        if dry_run:
            return {
                "status": "dry_run_screen_off",
                "smart_sleep_active": True,
                "resources_unloaded": unloaded,
                "battery": batt,
            }
        try:
            ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)
            return {"status": "screen_off", "smart_sleep_active": True, "resources_unloaded": unloaded, "battery": batt}
        except Exception as exc:
            logger.error("Smart Sleep enter failed: %s", exc)
            return {"status": "error", "error": str(exc)}

    def wake_from_smart_sleep(self, authenticated: bool = True, dry_run: bool = False) -> dict[str, Any]:
        """Wake display only when authenticated if Guardian requires voice auth."""
        if self.enabled and self.require_voice_auth and not authenticated:
            self._log("WAKE_REJECTED", {"reason": "unauthenticated_wake"})
            return {"status": "denied", "smart_sleep_active": True, "message": "Unauthorized."}
        self.smart_sleep_active = False
        self._last_activity_ts = time.time()
        self._log("SMART_SLEEP_WAKE", {"dry_run": dry_run})
        if dry_run:
            return {"status": "dry_run_screen_on", "smart_sleep_active": False}
        try:
            ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, -1)
            return {"status": "screen_on", "smart_sleep_active": False}
        except Exception as exc:
            logger.error("Smart Sleep wake failed: %s", exc)
            return {"status": "error", "error": str(exc)}

    def check_auto_sleep_due(self) -> bool:
        if not self.enabled or self.smart_sleep_active:
            return False
        batt = self.get_battery_status()
        if batt.get("low_battery"):
            return True
        if self.auto_sleep_seconds <= 0:
            return False
        return (time.time() - self._last_activity_ts) >= self.auto_sleep_seconds

    def get_events(self) -> list[dict[str, Any]]:
        return list(self._security_events)

    def get_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "require_voice_auth": self.require_voice_auth,
            "auto_lock_on_unauth": self.auto_lock_on_unauth,
            "auto_sleep_seconds": self.auto_sleep_seconds,
            "low_battery_sleep_percent": self.low_battery_sleep_percent,
            "smart_sleep_active": self.smart_sleep_active,
            "failed_attempts": self._failed_attempts,
            "battery": self.get_battery_status(),
            "voice_auth": voice_auth.get_status(),
            "recent_events": len(self._security_events),
        }


guardian = GuardianSecurity()
