"""Phase G.1 unit & integration tests: task persistence, recovery, safe patching, secret redaction, CLI guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.database.db import db
from backend.engines.fullstack.runner import (
    apply_minimal_patches,
    classify_error,
    create_isolated_workspace,
    redact_secrets,
    run_workspace_npm,
    write_project_files,
)
from backend.engines.fullstack.engine import validate_generated_project
from backend.engines.fullstack.state import fullstack_store


def test_validate_generated_project_enforces_required_files_and_ui() -> None:
    # Missing src/App.tsx and other files must fail validation
    ok, issues = validate_generated_project({"package.json": "{}", "server/index.js": "console.log(1)"})
    assert ok is False
    assert any("src/App.tsx" in i for i in issues)

    # Placeholder App.tsx without auth/CRUD must fail validation
    minimal = {
        "package.json": "{}",
        "index.html": "<title>x</title>",
        "vite.config.ts": "export default {}",
        "tsconfig.json": "{}",
        "src/main.tsx": "import App from './App'",
        "src/App.tsx": "export default function App(){ return <div>Hello</div> }",
        "server/index.js": "/api/auth/register /api/auth/login /api/tasks scrypt",
    }
    ok2, issues2 = validate_generated_project(minimal)
    assert ok2 is False
    assert any("login flow" in i for i in issues2)


def test_workspace_path_traversal_and_secret_protection(tmp_path: Path) -> None:
    ws = tmp_path / "proj"
    ws.mkdir()

    # Path traversal rejected
    with pytest.raises(ValueError):
        write_project_files(ws, {"../escape.js": "console.log(1)"})

    with pytest.raises(ValueError):
        write_project_files(ws, {"C:\\Windows\\bad.txt": "bad"})

    # Secret leakage blocked in generated files
    fake_gemini = "AIza" + "A" * 35
    with pytest.raises(ValueError):
        write_project_files(ws, {"server.js": f'const k = "{fake_gemini}";'})

    assert "***REDACTED***" in redact_secrets(f"error with key {fake_gemini}")

    # Critically full C: workspace refused
    with pytest.raises(RuntimeError):
        create_isolated_workspace("test_c", root=Path("C:\\TempAivoG1"))


def test_error_classification_and_minimal_patching(tmp_path: Path) -> None:
    assert classify_error("Error: Cannot find module 'express'") == "missing_dependency"
    assert classify_error("SyntaxError: Unexpected token }") == "syntax"
    assert classify_error("401 Unauthorized") == "auth"
    assert classify_error("Horizontal overflow (520px > 390px)") == "visual_qa"
    assert classify_error("ECONNREFUSED 127.0.0.1:4000") == "timeout"

    ws = tmp_path / "patch_ws"
    write_project_files(
        ws,
        {
            "keep.txt": "do not touch me",
            "app.js": "const status = 'broken';\n",
        },
    )
    res = apply_minimal_patches(ws, [{"path": "app.js", "find": "'broken'", "replace": "'ok'"}])
    assert res["applied"] == ["app.js"]
    assert res["failed"] == []
    assert (ws / "app.js").read_text(encoding="utf-8") == "const status = 'ok';\n"
    assert (ws / "keep.txt").read_text(encoding="utf-8") == "do not touch me"

    # Disallowed npm script blocked
    assert run_workspace_npm(["run", "evil"], ws)["status"] == "blocked"
    assert run_workspace_npm(["exec", "curl"], ws)["status"] == "blocked"


@pytest.mark.asyncio
async def test_fullstack_task_persistence_and_resume() -> None:
    await db.connect()
    try:
        task = await fullstack_store.create_task("Build demo app", "D:\\AVIO AI\\.cache\\workspaces\\demo")
        tid = task["task_id"]
        await fullstack_store.set_plan(tid, {"steps": ["gen", "install", "test"]})
        await fullstack_store.advance_stage(tid, "planning", completed_stage="requirement_analysis")
        await fullstack_store.advance_stage(tid, "project_generation", completed_stage="planning")
        await fullstack_store.append_log(tid, "planning", "Plan created.")
        await fullstack_store.record_error(tid, "api_testing", "auth", "401 check")
        await fullstack_store.record_retry(tid, "self_correction", 1, "Patched auth middleware")

        next_stage = await fullstack_store.get_next_pending_stage(tid)
        assert next_stage == "project_generation"

        loaded = await fullstack_store.get_task(tid)
        assert loaded is not None
        assert loaded["completed_stages"] == ["requirement_analysis", "planning"]
        assert len(loaded["logs"]) == 1
        assert len(loaded["errors"]) == 1
        assert len(loaded["retry_history"]) == 1
    finally:
        await db.close()
