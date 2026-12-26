"""Tests for Phase 7.8–14: Voice Auth, Anti-Spoofing, Guardian, Smart Sleep, Productivity, Memory, Workforce, Connect."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from backend.database.db import db
from backend.engines.connect.remote import AivoConnect
from backend.engines.memory.memory_engine import memory_engine
from backend.engines.productivity import documents as doc_engine
from backend.engines.workforce.supervisor import WorkforceSupervisor
from backend.security.guardian import GuardianSecurity
from backend.security.voice_auth import VoiceAuthEngine


def _synth_voice_like(sr: int, f0: float, duration: float = 0.8) -> np.ndarray:
    t = np.linspace(0, duration, int(sr * duration), endpoint=False, dtype=np.float32)
    sig = (
        0.45 * np.sin(2 * np.pi * f0 * t)
        + 0.25 * np.sin(2 * np.pi * f0 * 2.0 * t)
        + 0.12 * np.sin(2 * np.pi * f0 * 3.0 * t)
        + 0.05 * np.sin(2 * np.pi * f0 * 5.0 * t)
    )
    # Add light broadband upper-band energy like natural vocal breath
    rng = np.random.default_rng(int(f0))
    sig += 0.015 * rng.standard_normal(sig.shape).astype(np.float32)
    return np.clip(sig, -0.95, 0.95).astype(np.float32)


def test_voice_auth_enroll_verify_and_replay(tmp_path: Path) -> None:
    va = VoiceAuthEngine(profile_path=tmp_path / "voiceprint.json")
    owner = _synth_voice_like(16000, 145.0)
    impostor = _synth_voice_like(16000, 310.0)

    enr = va.enroll(owner, sample_rate=16000, owner_label="test_owner")
    assert enr["status"] == "enrolled"
    assert va.enrolled is True

    # Slightly shifted owner sample (fresh utterance, not exact hash replay)
    owner_fresh = _synth_voice_like(16000, 147.0)
    res_ok = va.verify(owner_fresh, sample_rate=16000)
    assert res_ok["similarity"] >= 0.85

    # Exact replay of the exact same buffer must trigger replay_hash_match
    _ = va.detect_spoof(owner, sample_rate=16000)
    replay_check = va.detect_spoof(owner, sample_rate=16000)
    assert "replay_hash_match" in replay_check["flags"]
    assert replay_check["is_spoof_suspected"] is True

    # Different pitch/spectral envelope must score lower
    res_imp = va.verify(impostor, sample_rate=16000, check_spoof=False)
    assert res_imp["similarity"] < res_ok["similarity"]


def test_guardian_mode_and_smart_sleep() -> None:
    g = GuardianSecurity()
    g.configure(enabled=True, require_voice_auth=True, auto_lock_on_unauth=False, auto_sleep_seconds=60)

    rejected = g.authorize_command(speaker_verified=False, spoof_suspected=False)
    assert rejected["allowed"] is False
    assert rejected["reason"] == "unauthorized_speaker"

    spoofed = g.authorize_command(speaker_verified=True, spoof_suspected=True)
    assert spoofed["allowed"] is False
    assert spoofed["reason"] == "spoof_suspected"

    allowed = g.authorize_command(speaker_verified=True, spoof_suspected=False)
    assert allowed["allowed"] is True

    lock_res = g.lock_workstation(dry_run=True)
    assert lock_res["status"] == "dry_run_locked"

    sleep_res = g.enter_smart_sleep(dry_run=True)
    assert sleep_res["smart_sleep_active"] is True
    wake_res = g.wake_from_smart_sleep(dry_run=True)
    assert wake_res["smart_sleep_active"] is False


def test_productivity_documents_roundtrip(tmp_path: Path) -> None:
    docx_p = tmp_path / "report.docx"
    xlsx_p = tmp_path / "sheet.xlsx"
    pptx_p = tmp_path / "deck.pptx"

    r1 = doc_engine.create_docx_report(
        str(docx_p),
        "AIVO Status",
        [("Summary", "Contact ops@aivo.local or 9876543210 on 2026-12-26.")],
    )
    assert r1["status"] == "created"
    ext1 = doc_engine.extract_document_text(str(docx_p))
    assert ext1["status"] == "ok"
    val = doc_engine.validate_document_fields(ext1["text"], required_patterns=["AIVO Status", "ops@aivo.local"])
    assert val["valid"] is True
    assert "ops@aivo.local" in val["emails"]

    r2 = doc_engine.create_xlsx_workbook(str(xlsx_p), "Metrics", ["Name", "Value"], [["CPU", 12], ["RAM", 45]])
    assert r2["status"] == "created"
    assert "CPU" in doc_engine.extract_document_text(str(xlsx_p))["text"]

    r3 = doc_engine.create_pptx_deck(str(pptx_p), "AIVO AI", [("Vision", "Real-time autonomous operator")])
    assert r3["status"] == "created"
    assert "autonomous operator" in doc_engine.extract_document_text(str(pptx_p))["text"]

    found = doc_engine.discover_local_documents(str(tmp_path), query="report")
    assert len(found) == 1
    assert found[0]["name"] == "report.docx"


@pytest.mark.asyncio
async def test_memory_engine_and_workflow_replay() -> None:
    await db.connect()
    try:
        await memory_engine.remember("User prefers dark mode emerald orb interface", category="preference", tags="ui orb")
        hits = await memory_engine.recall("emerald orb interface", limit=3)
        assert len(hits) >= 1
        assert "emerald" in hits[0]["content"].lower()

        sw = await memory_engine.save_workflow("morning_check", [{"tool": "system_metrics", "args": {}}])
        assert sw["status"] == "saved"
        wf = await memory_engine.get_workflow("morning_check")
        assert wf is not None and len(wf["steps"]) == 1

        ref = await memory_engine.record_reflection("task-1", "success", "Use fast native path for app launches")
        assert ref["status"] == "recorded"
    finally:
        await db.close()


def test_workforce_and_aivo_connect() -> None:
    sup = WorkforceSupervisor()
    sup.register_external_agent("codex-worker", "Coding", ["edit", "test"])
    hb = sup.heartbeat("codex-worker", "running")
    assert hb["status"] == "running"
    ver = sup.verify_output("t-1", "Build succeeded with 0 errors", ["Build succeeded", "0 errors"])
    assert ver["verified"] is True

    conn = AivoConnect()
    tok = conn.issue_pairing_token("android-pixel", ttl_seconds=120)
    assert conn.verify_pairing_token(tok["token"])["valid"] is True
    assert conn.verify_pairing_token(tok["token"] + "tamper")["valid"] is False

    wol = conn.send_wake_on_lan("AA:BB:CC:DD:EE:FF", dry_run=True)
    assert wol["status"] == "dry_run_sent"
    assert wol["packet_bytes"] == 102
