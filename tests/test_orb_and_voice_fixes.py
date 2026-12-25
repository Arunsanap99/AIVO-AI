"""Tests for Orb UI backend support, hallucination filtering, conversational routing, and stale task recovery."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.main import app
from backend.core.aivo_core.orchestrator import AivoCore, is_actionable_command
from backend.database.db import Database
from backend.engines.aivo_voice.voice import AivoVoice


def test_hallucination_and_duplicate_filtering() -> None:
    voice = AivoVoice()
    assert voice.should_accept_utterance("Thank you.") == (False, "")
    assert voice.should_accept_utterance("thanks for watching") == (False, "")
    assert voice.should_accept_utterance("...") == (False, "")

    ok1, txt1 = voice.should_accept_utterance("Open Chrome")
    assert ok1 is True and txt1 == "Open Chrome"
    # Duplicate within 3s rejected
    ok2, _ = voice.should_accept_utterance("Open Chrome")
    assert ok2 is False


def test_conversational_vs_actionable_classification() -> None:
    assert is_actionable_command("Hey Aivo") is False
    assert is_actionable_command("What is the weather today?") is False
    assert is_actionable_command("Open Chrome") is True
    assert is_actionable_command("Search for README.md") is True


@pytest.mark.asyncio
async def test_stale_task_recovery_on_startup(tmp_path: Path) -> None:
    test_db = Database(str(tmp_path / "stale.db"))
    await test_db.connect()
    await test_db.execute(
        "INSERT INTO tasks (id, title, instruction, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("stale1", "Old task", "open chrome", "running", "2026-12-26T00:00:00Z", "2026-12-26T00:00:00Z"),
    )
    await test_db.close()

    # Reconnect simulates backend restart
    await test_db.connect()
    try:
        row = await test_db.fetch_one("SELECT status, error FROM tasks WHERE id = 'stale1'")
        assert row is not None
        assert row["status"] == "failed"
        assert "restart" in (row["error"] or "").lower()
    finally:
        await test_db.close()


def test_voice_diagnostic_endpoints_and_chat() -> None:
    with TestClient(app) as client:
        res_tv = client.post("/api/voice/test-voice")
        assert res_tv.status_code == 200
        assert res_tv.json()["status"] == "ok"

        res_ts = client.post("/api/voice/test-speaker")
        assert res_ts.status_code == 200
        assert res_ts.json()["status"] == "ok"

        res_tm = client.post("/api/voice/test-mic")
        assert res_tm.status_code == 200
        assert res_tm.json()["status"] == "ok"

        res_chat = client.post("/api/chat", json={"instruction": "Hey Aivo"})
        assert res_chat.status_code == 200
        data = res_chat.json()
        assert data["kind"] == "conversation"
        assert "help" in data["reply"].lower()


def test_indian_male_voice_selection_and_livekit_token() -> None:
    from backend.engines.aivo_voice.livekit_bridge import livekit_bridge

    voice = AivoVoice()
    assert voice._select_indian_male_voice("Hello!", "en") == "hi-IN-MadhurNeural"
    assert voice._select_indian_male_voice("नमस्ते", "hi") == "hi-IN-MadhurNeural"
    assert voice._select_indian_male_voice("नमस्कार", "mr") == "hi-IN-MadhurNeural"

    if livekit_bridge.is_configured():
        jwt = livekit_bridge.create_token()
        assert isinstance(jwt, str) and len(jwt) > 20

    with TestClient(app) as client:
        d_res = client.get("/api/voice/diagnostics")
        assert d_res.status_code == 200
        assert "events" in d_res.json()
