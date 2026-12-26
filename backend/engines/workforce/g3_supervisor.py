"""Phase G.3 Multi-Agent Supervisor & Dependency-Aware Parallel Scheduler."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

from backend.database.db import db
from backend.engines.workforce.g3_models import (
    AgentMessage,
    AgentResult,
    SubTask,
    redact_secrets_recursive,
    reviewer_verify_deliverable,
    validate_task_graph,
)

AgentHandler = Callable[[SubTask, dict[str, AgentResult]], Awaitable[AgentResult]]


class G3SupervisorEngine:
    """Schedules specialist agents with dependency resolution, exclusive resource locks, retries & SQLite state."""

    def __init__(self, max_concurrency: int = 3) -> None:
        self.max_concurrency: int = max(1, max_concurrency)
        self._emergency_stopped: bool = False
        self._resource_locks: dict[str, asyncio.Lock] = {}
        self._messages: list[dict[str, Any]] = []

    def trigger_emergency_stop(self) -> dict[str, Any]:
        self._emergency_stopped = True
        return {"status": "stopped", "emergency_stopped": True}

    def clear_emergency_stop(self) -> dict[str, Any]:
        self._emergency_stopped = False
        return {"status": "ready", "emergency_stopped": False}

    def _get_lock(self, key: str) -> asyncio.Lock:
        if key not in self._resource_locks:
            self._resource_locks[key] = asyncio.Lock()
        return self._resource_locks[key]

    def emit_message(self, msg: AgentMessage) -> dict[str, Any]:
        ok, reason = msg.validate()
        if not ok:
            raise ValueError(f"Invalid AgentMessage: {reason}")
        safe = msg.to_safe_dict()
        self._messages.append(safe)
        return safe

    def get_messages(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._messages[-limit:]

    # --- SQLite Shared Task Memory ---
    async def ensure_table(self) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS supervisor_runs (
                run_id TEXT PRIMARY KEY,
                request TEXT NOT NULL,
                status TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                completed_json TEXT NOT NULL,
                results_json TEXT NOT NULL,
                errors_json TEXT NOT NULL,
                verification_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )

    async def create_run(self, request: str, tasks: list[SubTask], run_id: Optional[str] = None) -> dict[str, Any]:
        await self.ensure_table()
        ok, errs = validate_task_graph(tasks)
        if not ok:
            raise ValueError("Invalid task graph: " + "; ".join(errs))
        rid = run_id or f"sup_{uuid.uuid4().hex[:8]}"
        now = time.time()
        await db.execute(
            """
            INSERT INTO supervisor_runs (
                run_id, request, status, plan_json, completed_json,
                results_json, errors_json, verification_json, metrics_json, created_at, updated_at
            ) VALUES (?, ?, 'running', ?, '[]', '{}', '[]', '{}', '{}', ?, ?)
            """,
            (rid, request, json.dumps([t.to_dict() for t in tasks]), now, now),
        )
        return (await self.get_run(rid)) or {"run_id": rid}

    async def get_run(self, run_id: str) -> Optional[dict[str, Any]]:
        await self.ensure_table()
        row = await db.fetch_one("SELECT * FROM supervisor_runs WHERE run_id = ?", (run_id,))
        if not row:
            return None
        return {
            "run_id": row["run_id"],
            "request": row["request"],
            "status": row["status"],
            "plan": json.loads(row["plan_json"]),
            "completed_tasks": json.loads(row["completed_json"]),
            "results": json.loads(row["results_json"]),
            "errors": json.loads(row["errors_json"]),
            "verification": json.loads(row["verification_json"]),
            "metrics": json.loads(row["metrics_json"]),
        }

    async def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        await self.ensure_table()
        rows = await db.fetch_all("SELECT run_id FROM supervisor_runs ORDER BY created_at DESC LIMIT ?", (limit,))
        out = []
        for r in rows:
            item = await self.get_run(r["run_id"])
            if item:
                out.append(item)
        return out

    def should_skip_completed(self, run: dict[str, Any], task_id: str) -> bool:
        return task_id in (run.get("completed_tasks") or [])

    async def execute_graph(
        self,
        request: str,
        tasks: list[SubTask],
        handlers: dict[str, AgentHandler],
        already_completed: Optional[set[str]] = None,
    ) -> dict[str, Any]:
        """Execute a validated task graph with parallel scheduling, resource locks, retries & independent review."""
        t0 = time.perf_counter()
        ok, errs = validate_task_graph(tasks)
        if not ok:
            raise ValueError("Invalid task graph: " + "; ".join(errs))

        run = await self.create_run(request, tasks)
        run_id = run["run_id"]
        self._messages.clear()

        sem = asyncio.Semaphore(self.max_concurrency)
        by_id: dict[str, SubTask] = {t.task_id: t for t in tasks}
        completed: set[str] = set(already_completed or set())
        failed: set[str] = set()
        results: dict[str, AgentResult] = {}
        errors_log: list[dict[str, Any]] = []
        sum_task_ms = 0.0

        async def _run_one(task: SubTask) -> None:
            nonlocal sum_task_ms
            if self._emergency_stopped:
                task.status = "cancelled"
                results[task.task_id] = AgentResult(task.task_id, task.agent_role, "cancelled", errors=["Emergency stop active."])
                failed.add(task.task_id)
                return

            if task.risk_tier == "high" and not task.approved:
                task.status = "failed"
                results[task.task_id] = AgentResult(
                    task.task_id, task.agent_role, "rejected", errors=["High-risk task requires explicit user approval."]
                )
                failed.add(task.task_id)
                return

            handler = handlers.get(task.agent_role)
            if handler is None:
                task.status = "failed"
                results[task.task_id] = AgentResult(task.task_id, task.agent_role, "failed", errors=[f"No handler for role '{task.agent_role}'"])
                failed.add(task.task_id)
                return

            self.emit_message(AgentMessage(task.task_id, "supervisor", task.agent_role, "delegate", {"desc": task.description}))

            async with sem:
                lock = self._get_lock(task.resource_lock) if task.resource_lock else None
                if lock:
                    await lock.acquire()
                try:
                    last_res: Optional[AgentResult] = None
                    for attempt in range(1, max(1, task.max_retries) + 1):
                        if self._emergency_stopped:
                            last_res = AgentResult(task.task_id, task.agent_role, "cancelled", errors=["Emergency stop active."])
                            break
                        task.attempts = attempt
                        task.status = "running"
                        st_t = time.perf_counter()
                        try:
                            res = await asyncio.wait_for(handler(task, results), timeout=task.timeout_seconds)
                            res.duration_ms = round((time.perf_counter() - st_t) * 1000.0, 2)
                            res.retries = attempt - 1
                            sum_task_ms += res.duration_ms
                            last_res = res

                            # Independent Reviewer gate when expected artifacts are specified
                            if res.status == "passed" and task.expected_artifacts:
                                rev_ok, rev_issues = reviewer_verify_deliverable(res, task.expected_artifacts)
                                if not rev_ok:
                                    res.status = "rejected"
                                    res.errors.extend(rev_issues)
                            if res.status == "passed":
                                break
                        except asyncio.TimeoutError:
                            dur = round((time.perf_counter() - st_t) * 1000.0, 2)
                            sum_task_ms += dur
                            last_res = AgentResult(task.task_id, task.agent_role, "timeout", errors=[f"Timed out after {task.timeout_seconds}s"], duration_ms=dur, retries=attempt - 1)
                        except Exception as exc:
                            dur = round((time.perf_counter() - st_t) * 1000.0, 2)
                            sum_task_ms += dur
                            last_res = AgentResult(task.task_id, task.agent_role, "failed", errors=[str(exc)], duration_ms=dur, retries=attempt - 1)

                        if attempt < task.max_retries:
                            errors_log.append({"task_id": task.task_id, "attempt": attempt, "errors": last_res.errors})
                            self.emit_message(AgentMessage(task.task_id, "supervisor", task.agent_role, "retry", {"attempt": attempt + 1}))
                            await asyncio.sleep(min(0.15 * (2 ** (attempt - 1)), 1.0))

                    final = last_res or AgentResult(task.task_id, task.agent_role, "failed", errors=["Unknown execution state."])
                    results[task.task_id] = final
                    if final.status == "passed":
                        task.status = "passed"
                        completed.add(task.task_id)
                        self.emit_message(AgentMessage(task.task_id, task.agent_role, "supervisor", "report", {"status": "passed"}, evidence=final.evidence))
                    else:
                        task.status = final.status
                        failed.add(task.task_id)
                        errors_log.append({"task_id": task.task_id, "attempt": task.attempts, "errors": final.errors})
                        self.emit_message(AgentMessage(task.task_id, task.agent_role, "supervisor", "escalate", {"errors": final.errors}, status=final.status))
                finally:
                    if lock and lock.locked():
                        lock.release()

        # Scheduling loop: dispatch all ready independent tasks concurrently
        pending: set[str] = {t.task_id for t in tasks if t.task_id not in completed}
        in_flight: dict[str, asyncio.Task[None]] = {}

        while pending or in_flight:
            # Fail tasks whose dependencies failed
            blocked_ids = [tid for tid in pending if any(d in failed for d in by_id[tid].depends_on)]
            for tid in blocked_ids:
                pending.discard(tid)
                failed.add(tid)
                results[tid] = AgentResult(tid, by_id[tid].agent_role, "failed", errors=["Dependency failed."])

            ready = sorted(
                [tid for tid in pending if all(d in completed for d in by_id[tid].depends_on)],
                key=lambda x: by_id[x].priority,
            )
            for tid in ready:
                pending.discard(tid)
                in_flight[tid] = asyncio.create_task(_run_one(by_id[tid]))

            if not in_flight:
                break
            done_tasks, _ = await asyncio.wait(in_flight.values(), return_when=asyncio.FIRST_COMPLETED)
            for tid in [k for k, v in in_flight.items() if v in done_tasks]:
                in_flight.pop(tid, None)

        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        speedup = round(sum_task_ms / total_ms, 2) if total_ms > 0 else 1.0
        overall_status = "passed" if (not failed and len(completed) == len(tasks)) else "failed"
        metrics = {
            "total_ms": total_ms,
            "sum_task_ms": round(sum_task_ms, 2),
            "parallel_speedup": speedup,
            "completed_count": len(completed),
            "failed_count": len(failed),
        }
        await db.execute(
            """
            UPDATE supervisor_runs
            SET status = ?, completed_json = ?, results_json = ?, errors_json = ?, metrics_json = ?, updated_at = ?
            WHERE run_id = ?
            """,
            (
                overall_status,
                json.dumps(sorted(completed)),
                json.dumps(redact_secrets_recursive({k: v.to_dict() for k, v in results.items()})),
                json.dumps(redact_secrets_recursive(errors_log)),
                json.dumps(metrics),
                time.time(),
                run_id,
            ),
        )
        return {
            "run_id": run_id,
            "status": overall_status,
            "overall_pass": overall_status == "passed",
            "metrics": metrics,
            "results": {k: v.to_dict() for k, v in results.items()},
            "errors": redact_secrets_recursive(errors_log),
            "messages": self._messages,
        }


g3_supervisor = G3SupervisorEngine(max_concurrency=3)
