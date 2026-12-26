"""Integration tests for Autonomous Cognitive Brain, Developer Controller, Native PDF, Skill Factory, Proactive & Offline Queue."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.database.db import db
from backend.engines.cognitive.planner import classify_intent, decompose_objective, replan_on_failure
from backend.engines.developer.dev_engine import get_git_workspace_status, run_authorized_cli, scaffold_project
from backend.engines.productivity import documents as doc_engine
from backend.engines.workforce.skill_factory import skill_proactive_engine


def test_cognitive_brain_intent_decompose_and_replan() -> None:
    assert classify_intent("open chrome")["intent"] == "simple_native"
    assert classify_intent("Fill my scholarship PDF form and upload resume")["intent"] == "document_form"
    assert classify_intent("Refactor this python project and run pytest")["intent"] == "coding"
    assert classify_intent("Search web for latest Gemini benchmarks")["requires_internet"] is True
    assert classify_intent("Delete old logs and submit form")["requires_approval"] is True

    plan = decompose_objective("Fill my scholarship PDF form")
    assert len(plan.steps) >= 3
    assert plan.steps[-1].tool_hint == "approval_gate"

    retry = replan_on_failure(plan, "s1", "Transient OCR error", max_attempts=2)
    assert retry["action"] == "retry"
    escalate = replan_on_failure(plan, "s1", "Permanent failure", max_attempts=2)
    assert escalate["action"] == "escalate"


def test_developer_cli_allowlist_git_and_scaffold(tmp_path: Path) -> None:
    # Unauthorized binary must be blocked
    blocked = run_authorized_cli(["powershell", "-Command", "echo hi"])
    assert blocked["status"] == "blocked"

    # Shell metacharacters, disallowed subcommands, and path traversal must be blocked
    assert run_authorized_cli(["git", "reset", "--hard"])["status"] == "blocked"
    assert run_authorized_cli(["git", "status;whoami"])["status"] == "blocked"
    assert run_authorized_cli(["git", "log", "../../etc/passwd"])["status"] == "blocked"
    assert run_authorized_cli(["python", "-m", "http.server"])["status"] == "blocked"
    assert run_authorized_cli(["git", "status"], cwd="C:\\Windows")["status"] == "blocked"

    # Authorized git status wraps output as untrusted data
    git_res = get_git_workspace_status()
    assert git_res["status"] == "ok"
    assert "<untrusted_data" in git_res["recent_commits"]

    # Refuse scaffolding on critically full C: drive
    c_block = scaffold_project("C:\\TempAivoTest", "demo_proj")
    assert c_block["status"] == "blocked"

    # Real scaffold on temp dir (D:)
    sc = scaffold_project(str(tmp_path), "demo_cli", template="python_cli")
    assert sc["status"] == "created"
    assert (tmp_path / "demo_cli" / "main.py").exists()


def test_native_pdf_extraction(tmp_path: Path) -> None:
    from pypdf import PdfWriter

    pdf_path = tmp_path / "blank_valid.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with pdf_path.open("wb") as f:
        writer.write(f)

    res = doc_engine.extract_document_text(str(pdf_path))
    assert res["status"] == "ok"
    assert res["pages"] == 1


@pytest.mark.asyncio
async def test_skill_factory_proactive_and_offline_queue() -> None:
    await db.connect()
    try:
        reg = await skill_proactive_engine.register_skill(
            "Check Workspace",
            "Check git status and system metrics",
            [{"tool": "system_metrics", "args": {}}],
        )
        assert reg["status"] == "registered"
        await skill_proactive_engine.record_skill_outcome("Check Workspace", succeeded=True)
        skills = await skill_proactive_engine.list_skills()
        match = [s for s in skills if s["name"] == "check_workspace"]
        assert match and match[0]["successes"] >= 1

        rem = await skill_proactive_engine.add_reminder("Run backup check", delay_seconds=0.0)
        assert rem["status"] == "scheduled"
        due = await skill_proactive_engine.get_due_reminders()
        assert any(r["id"] == rem["id"] for r in due)

        q = await skill_proactive_engine.enqueue_offline_task("Search web for latest FastAPI release")
        assert q["status"] == "queued"
        queued = await skill_proactive_engine.list_offline_queue()
        assert any(item["id"] == q["id"] for item in queued)
    finally:
        await db.close()
