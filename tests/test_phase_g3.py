"""Phase G.3 tests: graph validation, parallelism, locks, retries, reviewer rejection, approval, persistence."""

from __future__ import annotations

import asyncio
import time

import pytest

from backend.database.db import db
from backend.engines.workforce.g3_models import (
    AgentMessage,
    AgentResult,
    SubTask,
    reviewer_verify_deliverable,
    validate_task_graph,
)
from backend.engines.workforce.g3_supervisor import G3SupervisorEngine


def test_task_graph_validation_and_messages() -> None:
    # Cycle rejected
    cyc = [SubTask("a", "developer", "x", ["b"]), SubTask("b", "tester", "y", ["a"])]
    assert validate_task_graph(cyc)[0] is False

    # Missing dependency rejected
    miss = [SubTask("a", "developer", "x", ["ghost"])]
    assert validate_task_graph(miss)[0] is False

    # Duplicate ID rejected
    dup = [SubTask("a", "developer", "x"), SubTask("a", "tester", "y")]
    assert validate_task_graph(dup)[0] is False

    # Message validation & secret redaction
    msg = AgentMessage("t1", "supervisor", "developer", "delegate", payload={"api_key": "secret123", "ok": True})
    assert msg.validate()[0] is True
    safe = msg.to_safe_dict()
    assert safe["payload"]["api_key"] == "***REDACTED***"
    assert safe["payload"]["ok"] is True

    # Reviewer rejects unsupported success claims
    fake_ok = AgentResult("t1", "developer", "passed", output="done", artifacts=[], evidence={})
    rev_ok, issues = reviewer_verify_deliverable(fake_ok, expected_artifacts=["D:\\missing_file.txt"])
    assert rev_ok is False
    assert len(issues) >= 1


@pytest.mark.asyncio
async def test_parallel_execution_locks_retry_and_persistence() -> None:
    await db.connect()
    try:
        sup = G3SupervisorEngine(max_concurrency=3)

        # 1. Parallel speedup verification: two independent 0.25s tasks run concurrently
        async def sleep_agent(task: SubTask, _: dict[str, AgentResult]) -> AgentResult:
            await asyncio.sleep(0.25)
            return AgentResult(task.task_id, task.agent_role, "passed", evidence={"slept": True})

        t_par = [
            SubTask("p1", "research", "r1"),
            SubTask("p2", "research", "r2"),
            SubTask("p3", "reviewer", "rev", depends_on=["p1", "p2"]),
        ]
        res_par = await sup.execute_graph("parallel check", t_par, {"research": sleep_agent, "reviewer": sleep_agent})
        assert res_par["overall_pass"] is True
        assert res_par["metrics"]["parallel_speedup"] >= 1.2

        # 2. Exclusive desktop resource lock prevents overlap
        active = {"count": 0, "max_seen": 0}

        async def lock_agent(task: SubTask, _: dict[str, AgentResult]) -> AgentResult:
            active["count"] += 1
            active["max_seen"] = max(active["max_seen"], active["count"])
            await asyncio.sleep(0.1)
            active["count"] -= 1
            return AgentResult(task.task_id, task.agent_role, "passed", evidence={"locked": True})

        t_lock = [
            SubTask("d1", "desktop", "ui1", resource_lock="desktop_ui"),
            SubTask("d2", "desktop", "ui2", resource_lock="desktop_ui"),
        ]
        res_lock = await sup.execute_graph("lock check", t_lock, {"desktop": lock_agent})
        assert res_lock["overall_pass"] is True
        assert active["max_seen"] == 1

        # 3. Bounded retry & recovery
        tries = {"n": 0}

        async def flaky_agent(task: SubTask, _: dict[str, AgentResult]) -> AgentResult:
            tries["n"] += 1
            if tries["n"] == 1:
                raise RuntimeError("Transient glitch")
            return AgentResult(task.task_id, task.agent_role, "passed", evidence={"recovered": True})

        res_retry = await sup.execute_graph(
            "retry check",
            [SubTask("f1", "tester", "flaky", max_retries=2)],
            {"tester": flaky_agent},
        )
        assert res_retry["overall_pass"] is True
        assert res_retry["results"]["f1"]["retries"] == 1

        # 4. Approval enforcement blocks unapproved high-risk tasks
        res_appr = await sup.execute_graph(
            "approval check",
            [SubTask("h1", "desktop", "delete stuff", risk_tier="high", approved=False)],
            {"desktop": lock_agent},
        )
        assert res_appr["overall_pass"] is False
        assert res_appr["results"]["h1"]["status"] == "rejected"

        # 5. Emergency stop cancels remaining execution
        sup.trigger_emergency_stop()
        res_stop = await sup.execute_graph("stop check", [SubTask("s1", "research", "r")], {"research": sleep_agent})
        assert res_stop["overall_pass"] is False
        assert res_stop["results"]["s1"]["status"] == "cancelled"
        sup.clear_emergency_stop()

        # 6. SQLite persistence check
        saved = await sup.get_run(res_par["run_id"])
        assert saved is not None and saved["status"] == "passed"
        assert sup.should_skip_completed(saved, "p1") is True
    finally:
        await db.close()
