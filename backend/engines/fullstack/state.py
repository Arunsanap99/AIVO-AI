"""Phase G.1 Task Persistence & Recovery Store (SQLite)."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Optional

from backend.database.db import db

PIPELINE_STAGES = (
    "requirement_analysis",
    "planning",
    "project_generation",
    "dependency_installation",
    "execution",
    "api_testing",
    "visual_qa",
    "self_correction",
    "final_verification",
)


class FullStackTaskStore:
    """Persists autonomous full-stack development tasks for inspection and safe resumption."""

    async def ensure_table(self) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS fullstack_tasks (
                task_id TEXT PRIMARY KEY,
                request TEXT NOT NULL,
                workspace_dir TEXT NOT NULL,
                status TEXT NOT NULL,
                current_stage TEXT NOT NULL,
                completed_stages_json TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                logs_json TEXT NOT NULL,
                errors_json TEXT NOT NULL,
                retry_history_json TEXT NOT NULL,
                verification_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )

    async def create_task(self, request: str, workspace_dir: str, task_id: Optional[str] = None) -> dict[str, Any]:
        await self.ensure_table()
        tid = task_id or f"fs_{uuid.uuid4().hex[:8]}"
        now = time.time()
        await db.execute(
            """
            INSERT INTO fullstack_tasks (
                task_id, request, workspace_dir, status, current_stage,
                completed_stages_json, plan_json, logs_json, errors_json,
                retry_history_json, verification_json, metrics_json, created_at, updated_at
            ) VALUES (?, ?, ?, 'running', 'requirement_analysis', '[]', '{}', '[]', '[]', '[]', '{}', '{}', ?, ?)
            """,
            (tid, request, workspace_dir, now, now),
        )
        return (await self.get_task(tid)) or {"task_id": tid}

    def _decode(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "task_id": row["task_id"],
            "request": row["request"],
            "workspace_dir": row["workspace_dir"],
            "status": row["status"],
            "current_stage": row["current_stage"],
            "completed_stages": json.loads(row["completed_stages_json"]),
            "plan": json.loads(row["plan_json"]),
            "logs": json.loads(row["logs_json"]),
            "errors": json.loads(row["errors_json"]),
            "retry_history": json.loads(row["retry_history_json"]),
            "verification": json.loads(row["verification_json"]),
            "metrics": json.loads(row["metrics_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    async def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        await self.ensure_table()
        row = await db.fetch_one("SELECT * FROM fullstack_tasks WHERE task_id = ?", (task_id,))
        return self._decode(row) if row else None

    async def list_tasks(self, limit: int = 25) -> list[dict[str, Any]]:
        await self.ensure_table()
        rows = await db.fetch_all("SELECT * FROM fullstack_tasks ORDER BY created_at DESC LIMIT ?", (limit,))
        return [self._decode(r) for r in rows]

    async def advance_stage(self, task_id: str, stage: str, completed_stage: Optional[str] = None) -> None:
        task = await self.get_task(task_id)
        if not task:
            return
        done = list(task["completed_stages"])
        if completed_stage and completed_stage not in done:
            done.append(completed_stage)
        await db.execute(
            "UPDATE fullstack_tasks SET current_stage = ?, completed_stages_json = ?, updated_at = ? WHERE task_id = ?",
            (stage, json.dumps(done), time.time(), task_id),
        )

    async def set_plan(self, task_id: str, plan: dict[str, Any]) -> None:
        await db.execute(
            "UPDATE fullstack_tasks SET plan_json = ?, updated_at = ? WHERE task_id = ?",
            (json.dumps(plan), time.time(), task_id),
        )

    async def append_log(self, task_id: str, stage: str, message: str) -> None:
        task = await self.get_task(task_id)
        if not task:
            return
        logs = task["logs"]
        logs.append({"ts": round(time.time(), 2), "stage": stage, "message": message[:500]})
        await db.execute(
            "UPDATE fullstack_tasks SET logs_json = ?, updated_at = ? WHERE task_id = ?",
            (json.dumps(logs[-120:]), time.time(), task_id),
        )

    async def record_error(self, task_id: str, stage: str, category: str, message: str) -> None:
        task = await self.get_task(task_id)
        if not task:
            return
        errs = task["errors"]
        errs.append({"ts": round(time.time(), 2), "stage": stage, "category": category, "message": message[:500]})
        await db.execute(
            "UPDATE fullstack_tasks SET errors_json = ?, updated_at = ? WHERE task_id = ?",
            (json.dumps(errs[-50:]), time.time(), task_id),
        )

    async def record_retry(self, task_id: str, stage: str, attempt: int, patch_summary: str) -> None:
        task = await self.get_task(task_id)
        if not task:
            return
        hist = task["retry_history"]
        hist.append({"ts": round(time.time(), 2), "stage": stage, "attempt": attempt, "patch": patch_summary[:300]})
        await db.execute(
            "UPDATE fullstack_tasks SET retry_history_json = ?, updated_at = ? WHERE task_id = ?",
            (json.dumps(hist[-30:]), time.time(), task_id),
        )

    async def finalize(self, task_id: str, status: str, verification: dict[str, Any], metrics: dict[str, Any]) -> None:
        await db.execute(
            "UPDATE fullstack_tasks SET status = ?, verification_json = ?, metrics_json = ?, updated_at = ? WHERE task_id = ?",
            (status, json.dumps(verification), json.dumps(metrics), time.time(), task_id),
        )

    async def get_next_pending_stage(self, task_id: str) -> Optional[str]:
        """Determine where an interrupted task should resume safely."""
        task = await self.get_task(task_id)
        if not task:
            return None
        done = set(task["completed_stages"])
        for st in PIPELINE_STAGES:
            if st not in done:
                return st
        return None


fullstack_store = FullStackTaskStore()
