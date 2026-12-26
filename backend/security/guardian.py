"""Guardian Security Mode & Smart Sleep (Screen-Off Low-Power Voice) for AIVO AI."""

from __future__ import annotations

from collections import deque
import ctypes
import logging
import time
from typing import Any

from backend.security.voice_auth import voice_auth

logger = logging.getLogger("aivo.security.guardian")

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170


class GuardianSecurity:
    """Controls owner-only command gating, Windows workstation locking, and Smart Sleep mode."""

    def __init__(self) -> None:
        self.enabled: bool = False
        self.require_voice_auth: bool = False
        self.auto_lock_on_unauth: bool = False
        self.auto_sleep_seconds: int = 0  # 0 = disabled
        self.smart_sleep_active: bool = False
        self.max_failed_attempts_before_lock: int = 3
        self._failed_attempts: int = 0
        self._last_activity_ts: float = time.time()
        self._security_events: deque[dict[str, Any]] = deque(maxlen=100)

    def configure(
        self,
        enabled: bool | None = None,
        require_voice_auth: bool | None = None,
        auto_lock_on_unauth: bool | None = None,
        auto_sleep_seconds: int | None = None,
    ) -> dict[str, Any]:
        if enabled is not None:
            self.enabled = bool(enabled)
        if require_voice_auth is not None:
            self.require_voice_auth = bool(require_voice_auth)
        if auto_lock_on_unauth is not None:
            self.auto_lock_on_unauth = bool(auto_lock_on_unauth)
        if auto_sleep_seconds is not None:
            self.auto_sleep_seconds = max(0, int(auto_sleep_seconds))
        self._log("CONFIG_UPDATED", self.get_status())
        return self.get_status()

    def _log(self, event_type: str, detail: dict[str, Any]) -> None:
        self._security_events.append({"ts": round(time.time(), 2), "event": event_type, "detail": detail})

    def authorize_command(self, speaker_verified: bool, spoof_suspected: bool = False, source: str = "voice") -> dict[str, Any]:
        """Decide whether a spoken/incoming command is allowed under Guardian Mode."""
        self._last_activity_ts = time.time()
        if not self.enabled or (not self.require_voice_auth and not spoof_suspected):
            return {"allowed": True, "reason": "guardian_permissive"}

        if spoof_suspected:
            self._failed_attempts += 1
            self._log("COMMAND_REJECTED", {"source": source, "reason": "spoof_suspected", "attempts": self._failed_attempts})
            locked = False
            if self.auto_lock_on_unauth and self._failed_attempts >= self.max_failed_attempts_before_lock:
                locked = self.lock_workstation(dry_run=False).get("status") == "locked"
            return {"allowed": False, "reason": "spoof_suspected", "failed_attempts": self._failed_attempts, "locked": locked}

        if not speaker_verified:
            self._failed_attempts += 1
            self._log("COMMAND_REJECTED", {"source": source, "reason": "unauthorized_speaker", "attempts": self._failed_attempts})
            locked = False
            if self.auto_lock_on_unauth and self._failed_attempts >= self.max_failed_attempts_before_lock:
                locked = self.lock_workstation(dry_run=False).get("status") == "locked"
            return {"allowed": False, "reason": "unauthorized_speaker", "failed_attempts": self._failed_attempts, "locked": locked}

        self._failed_attempts = 0
        return {"allowed": True, "reason": "owner_verified"}

    def lock_workstation(self, dry_run: bool = False) -> dict[str, Any]:
        """Lock Windows immediately via user32.LockWorkStation."""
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
        """Turn off the display for low-power operation while keeping Aivo voice listening active."""
        self.smart_sleep_active = True
        self._log("SMART_SLEEP_ENTER", {"dry_run": dry_run})
        if dry_run:
            return {"status": "dry_run_screen_off", "smart_sleep_active": True}
        try:
            ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)
            return {"status": "screen_off", "smart_sleep_active": True}
        except Exception as exc:
            logger.error("Smart Sleep enter failed: %s", exc)
            return {"status": "error", "error": str(exc)}

    def wake_from_smart_sleep(self, dry_run: bool = False) -> dict[str, Any]:
        """Wake the display from Smart Sleep."""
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
        if not self.enabled or self.auto_sleep_seconds <= 0 or self.smart_sleep_active:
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
            "smart_sleep_active": self.smart_sleep_active,
            "failed_attempts": self._failed_attempts,
            "voice_auth": voice_auth.get_status(),
            "recent_events": len(self._security_events),
        }


guardian = GuardianSecurity()
