"""Aivo Connect: Remote Companion Pairing Tokens & Wake-on-LAN."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import socket
import time
from typing import Any


class AivoConnect:
    """Manages HMAC-verified companion pairing tokens and Wake-on-LAN magic packets."""

    def __init__(self) -> None:
        self._secret = secrets.token_bytes(32)
        self._paired_devices: dict[str, dict[str, Any]] = {}

    def issue_pairing_token(self, device_name: str, ttl_seconds: int = 300) -> dict[str, Any]:
        exp = int(time.time()) + max(30, ttl_seconds)
        nonce = secrets.token_hex(8)
        payload = f"{device_name}|{exp}|{nonce}"
        sig = hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return {"device_name": device_name, "token": f"{payload}|{sig}", "expires_at": exp}

    def verify_pairing_token(self, token: str) -> dict[str, Any]:
        parts = token.split("|")
        if len(parts) != 4:
            return {"valid": False, "reason": "malformed_token"}
        device_name, exp_s, nonce, sig = parts
        try:
            exp = int(exp_s)
        except ValueError:
            return {"valid": False, "reason": "invalid_expiry"}
        if time.time() > exp:
            return {"valid": False, "reason": "expired"}
        payload = f"{device_name}|{exp_s}|{nonce}"
        expected = hmac.new(self._secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return {"valid": False, "reason": "invalid_signature"}
        self._paired_devices[device_name] = {"paired_at": round(time.time(), 2), "active": True}
        return {"valid": True, "device_name": device_name}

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
        return {"paired_devices": self._paired_devices}


aivo_connect = AivoConnect()
