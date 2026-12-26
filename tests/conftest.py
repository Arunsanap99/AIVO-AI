"""Deterministic pytest fixtures keeping unit-test TestClient lifespans free of orphaned LiveKit WebRTC handshakes."""

from __future__ import annotations

import os

os.environ.setdefault("AIVO_DISABLE_AUTO_VOICE", "1")
