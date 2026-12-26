"""Targeted evaluation scenarios for AIVO natural conversation, turn-taking, language routing, and barge-in."""

from __future__ import annotations

import asyncio
import pytest

from backend.core.aivo_core.orchestrator import (
    aivo_core,
    classify_intent,
    detect_language,
    is_actionable_command,
    is_detailed_request,
    _trim_for_speech,
)
from backend.core.model_router.router import ModelResponse, model_router
from backend.database.db import db
from backend.engines.aivo_voice.voice import _normalize_for_tts, aivo_voice


def test_language_detection_and_followup_persistence():
    assert detect_language("What is the weather today?", stt_lang="en", last_lang="en") == "en"
    assert detect_language("आज मौसम कैसा है?", stt_lang="hi", last_lang="en") == "hi"
    assert detect_language("Aaj mausam kaisa hai bhai?", stt_lang="en", last_lang="en") == "hinglish"
    assert detect_language("आज मला मदत हवी आहे", stt_lang="mr", last_lang="en") == "mr"
    assert detect_language("mala notepad ughad pahije", stt_lang="en", last_lang="en") == "mr"
    # Short follow-ups preserve active conversation language
    assert detect_language("more?", stt_lang="en", last_lang="hinglish") == "hinglish"
    assert detect_language("aur batao", stt_lang="en", last_lang="hinglish") == "hinglish"
    assert detect_language("okay", stt_lang="en", last_lang="mr") == "mr"


def test_intent_distinction_questions_vs_commands_vs_approval():
    # Questions / casual conversation must NOT trigger Windows tasks
    assert is_actionable_command("What is an open source license?") is False
    assert is_actionable_command("Why won't Chrome open?") is False
    assert is_actionable_command("Can you make a joke?") is False
    assert is_actionable_command("Explain how Python asyncio works.") is False
    assert classify_intent("What is an open source license?") == "conversation"
    assert classify_intent("How does voice recognition work?") == "conversation"
    # Real actionable commands
    assert classify_intent("Open Notepad") == "command"
    assert classify_intent("Notepad kholo") == "command"
    assert classify_intent("Create a note on D drive") == "command"
    assert classify_intent("Open workspace") == "command"
    # Control & interruption
    assert classify_intent("ruko") == "control"
    assert classify_intent("stop current task") == "control"
    assert classify_intent("haan") == "control"
    # High-risk approval required
    assert classify_intent("delete all temp files") == "approval_required"
    assert classify_intent("uninstall chrome") == "approval_required"


def test_detail_detection_and_speech_formatting():
    assert is_detailed_request("Explain FastAPI in detail") is True
    assert is_detailed_request("samjhao detail mein") is True
    assert is_detailed_request("What time is it?") is False

    raw = "- Visit [AIVO](https://example.com) — `C:\\test`... **done**!!"
    norm = _normalize_for_tts(raw)
    assert "https://" not in norm
    assert "**" not in norm
    assert "`" not in norm
    assert "C drive" in norm
    assert "Aivo" in norm

    long_txt = "First sentence is clear and complete. Second sentence explains the follow up step carefully. Third sentence keeps going beyond the normal limit for speech trimming so we verify clean sentence boundary behavior."
    trimmed = _trim_for_speech(long_txt, max_chars=95)
    assert trimmed.endswith(".")
    assert len(trimmed) <= 95


@pytest.mark.asyncio
async def test_multiturn_context_barge_in_drop_and_non_repetitive_greeting(monkeypatch):
    await db.connect()
    aivo_core.reset_conversation_context()
    try:
        captured_histories: list[list[dict[str, str]]] = []

        async def fake_generate_chat(messages, system_instruction="", preferred_provider=None, prefer_fast=False, temperature=0.45, max_tokens=None):
            captured_histories.append([dict(m) for m in messages])
            return ModelResponse(text="Got it, continuing with that topic.", provider="groq", model="qwen/qwen3.8-27b", latency_ms=120.0)

        monkeypatch.setattr(model_router, "generate_chat", fake_generate_chat)

        # Greeting variation
        g1 = await aivo_core.handle_user_input("hey aivo", mode="voice", speak_reply=False)
        g2 = await aivo_core.handle_user_input("hey aivo", mode="voice", speak_reply=False)
        assert g1["reply"] != g2["reply"]

        # Multi-turn follow-up context retention
        await aivo_core.handle_user_input("Mera favorite editor VS Code hai.", mode="voice", speak_reply=False)
        r2 = await aivo_core.handle_user_input("Usko open karne ka shortcut kya hai?", mode="voice", speak_reply=False)
        assert r2["language"] == "hinglish"
        assert len(captured_histories[-1]) >= 3
        assert any("VS Code" in m["content"] for m in captured_histories[-1])

        # Barge-in drops stale in-flight LLM generation
        async def slow_generate_chat(messages, **kwargs):
            await asyncio.sleep(0.15)
            return ModelResponse(text="Stale answer that should be dropped.", provider="groq", model="qwen/qwen3.8-27b", latency_ms=150.0)

        monkeypatch.setattr(model_router, "generate_chat", slow_generate_chat)
        task = asyncio.create_task(aivo_core.handle_user_input("Tell me a story", mode="voice", speak_reply=False))
        await asyncio.sleep(0.03)
        lat = aivo_voice.interrupt_speech()
        assert lat >= 0.0
        dropped = await task
        assert dropped.get("kind") == "interrupted" and dropped.get("discarded") is True
    finally:
        aivo_core.reset_conversation_context()
        await db.close()
