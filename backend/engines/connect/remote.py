"""Aivo Connect (Hardened): Authenticated Pairing, Replay Protection, Scopes & Device Revocation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import socket
import time
from typing import Any, Optional

from backend.config import BASE_DIR
from backend.security.storage_guard import dpapi_protect, dpapi_unprotect

STATE_PATH = BASE_DIR / "backend" / "database" / "connect_state.bin"
VALID_SCOPES = {"read", "command", "admin"}
MAX_TTL_SECONDS = 3600


class AivoConnect:
    """Hardened companion pairing & auth engine with DPAPI state, replay cache, scopes, and revocation."""

    def __init__(self, state_path: Optional[Path] = None) -> None:
        self.state_path: Path = state_path or STATE_PATH
        self._secret: bytes = secrets.token_bytes(32)
        self._paired_devices: dict[str, dict[str, Any]] = {}
        self._revoked_devices: set[str] = set()
        self._used_nonces: dict[str, float] = {}  # nonce -> expiry ts
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            raw = dpapi_unprotect(self.state_path.read_bytes())
            data = json.loads(raw.decode("utf-8"))
            self._secret = base64.b64decode(data["secret_b64"])
            self._paired_devices = dict(data.get("paired_devices", {}))
            self._revoked_devices = set(data.get("revoked_devices", []))
            self._used_nonces = {k: float(v) for k, v in data.get("used_nonces", {}).items()}
            self._prune_nonces()
        except Exception:
            # Fail closed with fresh secret if state cannot be decrypted
            self._secret = secrets.token_bytes(32)

    def _save_state(self) -> None:
        self._prune_nonces()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "secret_b64": base64.b64encode(self._secret).decode("ascii"),
            "paired_devices": self._paired_devices,
            "revoked_devices": sorted(self._revoked_devices),
            "used_nonces": self._used_nonces,
        }
        enc = dpapi_protect(json.dumps(payload).encode("utf-8"))
        self.state_path.write_bytes(enc)

    def _prune_nonces(self) -> None:
        now = time.time()
        expired = [n for n, exp in self._used_nonces.items() if exp < now]
        for n in expired:
            self._used_nonces.pop(n, None)

    def issue_pairing_token(
        self,
        device_name: str,
        ttl_seconds: int = 300,
        scopes: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        clean_name = re.sub(r"[^a-zA-Z0-9._-]", "", device_name.strip())[:48]
        if not clean_name:
            raise ValueError("Invalid device_name")
        if clean_name in self._revoked_devices:
            self._revoked_devices.discard(clean_name)

        ttl = min(MAX_TTL_SECONDS, max(30, int(ttl_seconds)))
        exp = int(time.time()) + ttl
        nonce = secrets.token_hex(16)
        clean_scopes = sorted({s for s in (scopes or ["read", "command"]) if s in VALID_SCOPES}) or ["read"]
        scope_str = ",".join(clean_scopes)
        payload = f"{clean_name}|{exp}|{nonce}|{scope_str}"
        sig = hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return {
            "device_name": clean_name,
            "token": f"{payload}|{sig}",
            "expires_at": exp,
            "scopes": clean_scopes,
        }

    def verify_pairing_token(self, token: str, required_scope: Optional[str] = None, consume_nonce: bool = True) -> dict[str, Any]:
        """Verify HMAC signature, TTL, revocation status, scope, and single-use nonce (replay protection)."""
        parts = token.split("|")
        if len(parts) != 5:
            return {"valid": False, "reason": "malformed_token"}
        device_name, exp_s, nonce, scope_str, sig = parts

        if device_name in self._revoked_devices:
            return {"valid": False, "reason": "device_revoked"}
        try:
            exp = int(exp_s)
        except ValueError:
            return {"valid": False, "reason": "invalid_expiry"}
        if time.time() > exp:
            return {"valid": False, "reason": "expired"}

        self._prune_nonces()
        if consume_nonce and nonce in self._used_nonces:
            return {"valid": False, "reason": "replay_detected"}

        payload = f"{device_name}|{exp_s}|{nonce}|{scope_str}"
        expected = hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return {"valid": False, "reason": "invalid_signature"}

        scopes = set(s for s in scope_str.split(",") if s in VALID_SCOPES)
        if required_scope and required_scope not in scopes and "admin" not in scopes:
            return {"valid": False, "reason": "insufficient_scope"}

        if consume_nonce:
            self._used_nonces[nonce] = float(exp)
        self._paired_devices[device_name] = {
            "paired_at": round(time.time(), 2),
            "scopes": sorted(scopes),
            "active": True,
        }
        self._save_state()
        return {"valid": True, "device_name": device_name, "scopes": sorted(scopes)}

    def revoke_device(self, device_name: str) -> dict[str, Any]:
        """Immediately revoke a paired device so all existing tokens are rejected."""
        self._revoked_devices.add(device_name)
        if device_name in self._paired_devices:
            self._paired_devices[device_name]["active"] = False
            self._paired_devices[device_name]["revoked_at"] = round(time.time(), 2)
        self._save_state()
        return {"status": "revoked", "device_name": device_name}

    def rotate_secret(self) -> dict[str, Any]:
        """Invalidate all previously issued tokens globally by rotating the HMAC secret."""
        self._secret = secrets.token_bytes(32)
        self._used_nonces.clear()
        self._save_state()
        return {"status": "secret_rotated"}

    def send_wake_on_lan(self, mac_address: str, broadcast_ip: str = "255.255.255.255", port: int = 9, dry_run: bool = False) -> dict[str, Any]:
        cleaned = re.sub(r"[^0-9A-Fa-f]", "", mac_address)
        if len(cleaned) != 12:
            return {"status": "error", "error": "Invalid MAC address"}
        mac_bytes = bytes.fromhex(cleaned)
        packet = b"\xff" * 6 + mac_bytes * 16
        if dry_run:
            return {"status": "dry_run_sent", "mac": mac_address, "packet_bytes": len(packet)}
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (broadcast_ip, port))
        return {"status": "sent", "mac": mac_address, "broadcast_ip": broadcast_ip, "port": port}

    def get_status(self) -> dict[str, Any]:
        self._prune_nonces()
        return {
            "paired_devices": self._paired_devices,
            "revoked_devices": sorted(self._revoked_devices),
            "tracked_nonces": len(self._used_nonces),
            "encryption": "windows_dpapi",
        }


aivo_connect = AivoConnect()
