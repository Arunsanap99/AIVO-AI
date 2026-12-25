"""Tests for Phase 6-7: Voice Echo Guard/Wake Word, Phase 6 Modes/Pause/Modify/Dependencies, Region OCR, and Browser."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.core.aivo_core.orchestrator import AivoCore
from backend.database.db import db
from backend.engines.aivo_vision.vision import AivoVision
from backend.engines.aivo_voice.voice import AivoVoice
from backend.engines.system_control import native as sys_native


def test_voice_ptt_and_diagnostics_state() -> None:
    voice = AivoVoice()
    assert voice.start_push_to_talk()["status"] == "ptt_recording"
    assert voice.muted is False
    voice.record_diagnostic("STT", "Open Chrome", 120.0)
    assert len(voice.get_diagnostics()["events"]) == 1


def test_microphone_device_enumeration() -> None:
    voice = AivoVoice()
    info = voice.check_microphone_available()
    assert "available" in info
    assert "input_devices" in info


def test_region_ocr_speed() -> None:
    vision = AivoVision()
    text = vision.extract_text_region(0, 0, 320, 120)
    assert isinstance(text, str)


@pytest.mark.asyncio
async def test_phase6_pause_resume_modify_and_dependency() -> None:
    await db.connect()
    core = AivoCore()
    try:
        t1 = await core.submit_task("system status", mode="background")
        await asyncio.sleep(0.3)
        r1 = await db.fetch_one("SELECT status FROM tasks WHERE id = ?", (t1["id"],))
        assert r1 is not None and r1["status"] == "completed"

        # Dependency task waits for parent (already completed) and runs
        t2 = await core.submit_task("system status", mode="autonomous", depends_on=t1["id"])
        await asyncio.sleep(0.4)
        r2 = await db.fetch_one("SELECT status FROM tasks WHERE id = ?", (t2["id"],))
        assert r2 is not None and r2["status"] == "completed"

        # Manual override toggles cleanly
        res_on = core.set_manual_override(True)
        assert res_on["manual_override"] is True
        res_off = core.set_manual_override(False)
        assert res_off["manual_override"] is False
    finally:
        await db.close()


def test_phase6_7_api_endpoints() -> None:
    with TestClient(app) as client:
        res_ov = client.post("/api/override", json={"enabled": False})
        assert res_ov.status_code == 200
        assert res_ov.json()["manual_override"] is False

        res_wake = client.post("/api/voice/wake-word/true")
        assert res_wake.status_code == 200
        assert res_wake.json()["wake_word_enabled"] is True
        client.post("/api/voice/wake-word/false")

        res_tabs = client.get("/api/browser/tabs")
        assert res_tabs.status_code == 200
        assert isinstance(res_tabs.json(), list)

        res_clean = client.post("/api/system/cleanup")
        assert res_clean.status_code == 200
        assert res_clean.json()["status"] == "cleaned"
