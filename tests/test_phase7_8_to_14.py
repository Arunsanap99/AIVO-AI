"""Hardening Tests for Phases 7.8–14: DPAPI, Fail-Closed VoiceLock, Guardian, Smart Sleep, Connect, Docs, Memory, Workforce."""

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
from backend.security.storage_guard import check_disk_space, dpapi_protect, dpapi_unprotect
from backend.security.voice_auth import VoiceAuthEngine


def _synth_voice_like(sr: int, f0: float, duration: float = 0.8) -> np.ndarray:
    t = np.linspace(0, duration, int(sr * duration), endpoint=False, dtype=np.float32)
    sig = (
        0.45 * np.sin(2 * np.pi * f0 * t)
        + 0.25 * np.sin(2 * np.pi * f0 * 2.0 * t)
        + 0.12 * np.sin(2 * np.pi * f0 * 3.0 * t)
        + 0.05 * np.sin(2 * np.pi * f0 * 5.0 * t)
    )
    rng = np.random.default_rng(int(f0))
    sig += 0.015 * rng.standard_normal(sig.shape).astype(np.float32)
    return np.clip(sig, -0.95, 0.95).astype(np.float32)


def test_dpapi_and_disk_guard() -> None:
    secret = b"aivo-owner-voiceprint-payload-123"
    enc = dpapi_protect(secret)
    assert enc != secret
    assert dpapi_unprotect(enc) == secret

    disk = check_disk_space(min_c_gb=1.0, min_d_gb=5.0)
    assert "c_free_gb" in disk and "d_free_gb" in disk
    assert disk["allow_d_model_downloads"] is True


def test_voicelock_dpapi_fail_closed_and_replay(tmp_path: Path) -> None:
    vp_path = tmp_path / "owner_voiceprint.bin"
    va = VoiceAuthEngine(profile_path=vp_path)
    owner = _synth_voice_like(16000, 145.0)
    impostor = _synth_voice_like(16000, 310.0)

    # Fail-closed when no owner enrolled
    un_res = va.verify(owner, sample_rate=16000)
    assert un_res["verified"] is False
    assert un_res["reason"] == "no_owner_enrolled"

    enr = va.enroll(owner, sample_rate=16000, owner_label="owner")
    assert enr["status"] == "enrolled"
    assert enr["encryption"] == "windows_dpapi"
    # Ensure voiceprint on disk is NOT plaintext JSON
    raw_bytes = vp_path.read_bytes()
    assert b"owner_label" not in raw_bytes

    # Reload from encrypted DPAPI store
    va2 = VoiceAuthEngine(profile_path=vp_path)
    assert va2.enrolled is True

    # Honest biometric_grade reporting when ONNX model is absent
    st = va2.get_status()
    assert st["encryption"] == "windows_dpapi"
    assert st["biometric_grade"] is False

    owner_fresh = _synth_voice_like(16000, 147.0)
    res_ok = va2.verify(owner_fresh, sample_rate=16000)
    assert res_ok["similarity"] >= 0.85

    # Exact replay triggers replay_hash_match
    _ = va2.detect_spoof(owner, sample_rate=16000)
    replay = va2.detect_spoof(owner, sample_rate=16000)
    assert "replay_hash_match" in replay["flags"]
    assert replay["is_spoof_suspected"] is True

    res_imp = va2.verify(impostor, sample_rate=16000, check_spoof=False)
    assert res_imp["similarity"] < res_ok["similarity"]


def test_guardian_non_disclosing_and_smart_sleep_unload() -> None:
    g = GuardianSecurity()
    unloaded = {"count": 0}
    g.register_unload_callback(lambda: unloaded.__setitem__("count", unloaded["count"] + 1))
    g.configure(enabled=True, require_voice_auth=True, auto_lock_on_unauth=False, auto_sleep_seconds=60)

    rej_path = g.authorize_execution_path(source="api")
    assert rej_path["allowed"] is False
    assert rej_path["message"] == "Unauthorized."

    rej_cmd = g.authorize_command(speaker_verified=False, spoof_suspected=False)
    assert rej_cmd["allowed"] is False
    assert rej_cmd["message"] == "Unauthorized."

    sleep_res = g.enter_smart_sleep(dry_run=True)
    assert sleep_res["smart_sleep_active"] is True
    assert sleep_res["resources_unloaded"] == 1
    assert unloaded["count"] == 1

    # Unauthenticated wake denied when Guardian requires voice auth
    wake_denied = g.wake_from_smart_sleep(authenticated=False, dry_run=True)
    assert wake_denied["status"] == "denied"
    assert wake_denied["smart_sleep_active"] is True

    wake_ok = g.wake_from_smart_sleep(authenticated=True, dry_run=True)
    assert wake_ok["smart_sleep_active"] is False


def test_aivo_connect_hardened(tmp_path: Path) -> None:
    state_p = tmp_path / "connect_state.bin"
    conn = AivoConnect(state_path=state_p)
    tok = conn.issue_pairing_token("android-pixel", ttl_seconds=120, scopes=["read"])

    # Insufficient scope blocked
    bad_scope = conn.verify_pairing_token(tok["token"], required_scope="command", consume_nonce=False)
    assert bad_scope["valid"] is False
    assert bad_scope["reason"] == "insufficient_scope"

    # Valid read verification consumes single-use nonce
    ok = conn.verify_pairing_token(tok["token"], required_scope="read", consume_nonce=True)
    assert ok["valid"] is True

    # Replaying the exact same valid token must be rejected
    replayed = conn.verify_pairing_token(tok["token"], required_scope="read", consume_nonce=True)
    assert replayed["valid"] is False
    assert replayed["reason"] == "replay_detected"

    # Revoked device rejected even with fresh token verification
    conn.revoke_device("android-pixel")
    tok2 = conn.issue_pairing_token("tablet-1", ttl_seconds=120, scopes=["command"])
    conn.rotate_secret()
    after_rotate = conn.verify_pairing_token(tok2["token"], required_scope="command")
    assert after_rotate["valid"] is False
    assert after_rotate["reason"] == "invalid_signature"

    # State file is DPAPI-encrypted
    assert b"android-pixel" not in state_p.read_bytes()


def test_documents_classification_cross_validation_and_form_gate(tmp_path: Path) -> None:
    inv_p = tmp_path / "invoice.docx"
    doc_engine.create_docx_report(
        str(inv_p),
        "Invoice #104",
        [("Bill To", "Amount Due: 5000 GST 18%. Contact alice@aivo.local or 9876543210 on 2026-12-26.")],
    )
    ext = doc_engine.extract_document_text(str(inv_p))
    assert ext["status"] == "ok"
    assert ext["classification"]["doc_type"] == "invoice"

    cv_conflict = doc_engine.cross_validate_documents(
        [
            {"name": "doc1", "text": "alice@aivo.local 9876543210"},
            {"name": "doc2", "text": "bob@other.local 9876543210"},
        ]
    )
    assert cv_conflict["consistent"] is False
    assert cv_conflict["conflicts"][0]["field"] == "email"

    cv_ok = doc_engine.cross_validate_documents(
        [
            {"name": "doc1", "text": "alice@aivo.local 9876543210"},
            {"name": "doc2", "text": "alice@aivo.local +91 9876543210"},
        ]
    )
    assert cv_ok["consistent"] is True

    # Native PDF extraction via pypdf is now installed
    from pypdf import PdfWriter

    pdf_p = tmp_path / "sample.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with pdf_p.open("wb") as f:
        writer.write(f)
    assert doc_engine.extract_document_text(str(pdf_p))["status"] == "ok"


@pytest.mark.asyncio
async def test_form_missing_fields_gate() -> None:
    res = await doc_engine.fill_web_form_with_approval(
        field_values={"#name": "Amit"},
        required_fields=["#name", "#email"],
        submit_selector="#submit",
        approved=False,
    )
    assert res["status"] == "missing_required_information"
    assert "#email" in res["missing_fields"]
    assert res["submitted"] is False


@pytest.mark.asyncio
async def test_memory_project_edges_and_forget() -> None:
    await db.connect()
    try:
        m1 = await memory_engine.remember("AIVO uses emerald WebGL orb", category="arch", tags="ui orb", project="aivo")
        m2 = await memory_engine.remember("Use D drive for all caches", category="ops", tags="disk cache", project="aivo")
        await memory_engine.link_memories(m1["id"], "requires", m2["id"])

        related = await memory_engine.get_related(m1["id"])
        assert len(related) == 1
        assert related[0]["relation"] == "requires"

        await memory_engine.record_experience_outcome(m1["id"], succeeded=True)
        hits = await memory_engine.recall("emerald orb", limit=3, project="aivo")
        assert len(hits) >= 1

        del_res = await memory_engine.forget_memory(m1["id"])
        assert del_res["status"] == "deleted"
        assert await memory_engine.get_related(m1["id"]) == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_workforce_delegated_bounded_retry_with_feedback() -> None:
    sup = WorkforceSupervisor()
    sup.register_external_agent("coder-1", "Developer", ["code", "test"])

    calls: list[str | None] = []

    async def runner(feedback: str | None) -> str:
        calls.append(feedback)
        if feedback is None:
            return "draft without tests"
        return "complete solution with tests passed"

    def verifier(out: str) -> tuple[bool, str]:
        if "tests passed" in out:
            return True, "ok"
        return False, "Missing test verification evidence."

    res = await sup.execute_delegated_task("coder-1", "t-99", runner, verifier, max_retries=3)
    assert res["status"] == "verified"
    assert len(res["attempts"]) == 2
    assert calls[0] is None
    assert "Missing test verification" in (calls[1] or "")
