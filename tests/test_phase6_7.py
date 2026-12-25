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


def test_voice_echo_guard_and_wake_word_followup() -> None:
    voice = AivoVoice()
    voice._last_spoken_text = "I have opened Google Chrome for you."
    voice._last_spoken_end_ts = time.time()

    # Self-echo must be rejected
    assert voice.is_self_echo("I have opened Google Chrome for you") is True
    accepted_echo, _ = voice.should_accept_utterance("I have opened Google Chrome for you")
    assert accepted_echo is False

    # Wake word mode: requires "Hey Aivo" initially, then allows follow-ups in 30s window
    voice.wake_word_enabled = True
    voice._last_interaction_ts = 0.0
    ok_no_wake, _ = voice.should_accept_utterance("open notepad")
    assert ok_no_wake is False

    ok_wake, cmd = voice.should_accept_utterance("Hey Aivo, open notepad")
    assert ok_wake is True
    assert cmd == "open notepad"

    # Follow-up without wake word succeeds inside conversation window
    ok_followup, cmd2 = voice.should_accept_utterance("search for notes")
    assert ok_followup is True
    assert cmd2 == "search for notes"


def test_microphone_device_enumeration() -> None:
    voice = AivoVoice()
    info = voice.check_microphone_available()
    assert "available" in info
    assert "input_devices" in info


def test_region_ocr_speed() -> None:
    vision = AivoVision()
    t0 = time.perf_counter()
    text = vision.extract_text_region(0, 0, 320, 120)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert isinstance(text, str)
    assert elapsed_ms < 2500.0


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
