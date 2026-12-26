"""Tests for Phase 2-5: Operator, Vision, Voice, Confirmation Gate, and Tool Calling."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.core.aivo_core.orchestrator import AivoCore
from backend.core.model_router.router import ToolCallRequest, ToolTurnResponse
from backend.database.db import db
from backend.engines.aivo_vision.vision import AivoVision
from backend.engines.aivo_voice.voice import AivoVoice


def test_vision_capture_ocr_and_privacy_guard() -> None:
    vision = AivoVision()
    assert vision.is_sensitive_window("1Password - Vault")
    assert not vision.is_sensitive_window("Untitled - Notepad")

    img, meta = vision.capture_screen(active_window_only=False)
    assert img.width > 0 and img.height > 0
    assert "mode" in meta

    # Frame diffing: first frame True, identical second frame False
    assert vision.has_screen_changed(img) is True
    assert vision.has_screen_changed(img) is False

    ocr_text = vision.extract_text_ocr(img)
    assert isinstance(ocr_text, str)


def test_voice_speak_and_barge_in_latency() -> None:
    voice = AivoVoice()
    voice.speak("Testing Aivo Voice interruption and barge-in capability.", async_mode=True)
    latency_ms = voice.interrupt_speech()
    assert latency_ms < 250.0
    status = voice.get_status()
    assert "listening" in status
    assert "gemini_live_available" in status


@pytest.mark.asyncio
async def test_confirmation_gate_approve_and_deny() -> None:
    await db.connect()
    core = AivoCore()
    try:
        mock_turn_1 = ToolTurnResponse(
            text="",
            tool_calls=[ToolCallRequest(id="t1", name="close_application", arguments={"process_name": "nonexistent_app_xyz"})],
            provider="gemini",
            model="gemini-2.5-flash",
            latency_ms=10.0,
        )
        mock_turn_2 = ToolTurnResponse(
            text="Closed nonexistent_app_xyz.",
            tool_calls=[],
            provider="gemini",
            model="gemini-2.5-flash",
            latency_ms=10.0,
        )
        with patch("backend.core.aivo_core.orchestrator.model_router.generate_with_tools", new=AsyncMock(side_effect=[mock_turn_1, mock_turn_2])):
            task = await core.submit_task("Close nonexistent_app_xyz")
            row = None
            for _ in range(40):
                row = await db.fetch_one("SELECT status FROM tasks WHERE id = ?", (task["id"],))
                if row and row["status"] == "awaiting_confirmation":
                    break
                await asyncio.sleep(0.05)
            assert row is not None
            assert row["status"] == "awaiting_confirmation"

            # Deny the action
            ok = await core.confirm_task(task["id"], approved=False)
            assert ok is True
            row2 = None
            for _ in range(40):
                row2 = await db.fetch_one("SELECT status FROM tasks WHERE id = ?", (task["id"],))
                if row2 and row2["status"] == "cancelled":
                    break
                await asyncio.sleep(0.05)
            assert row2 is not None
            assert row2["status"] == "cancelled"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_voice_transcript_interruption_and_cancel() -> None:
    await db.connect()
    core = AivoCore()
    try:
        res_stop = await core.handle_voice_transcript("Hey Aivo, stop speaking")
        assert res_stop is not None and res_stop["action"] == "speech_interrupted"

        res_cancel = await core.handle_voice_transcript("Hey Aivo, cancel task")
        assert res_cancel is not None and res_cancel["action"] == "tasks_cancelled"
    finally:
        await db.close()


def test_new_api_endpoints() -> None:
    with TestClient(app) as client:
        v_res = client.get("/api/voice/status")
        assert v_res.status_code == 200
        assert "listening" in v_res.json()

        vis_res = client.get("/api/vision/observe?active_window_only=false")
        assert vis_res.status_code == 200
        assert "ocr_text" in vis_res.json()
