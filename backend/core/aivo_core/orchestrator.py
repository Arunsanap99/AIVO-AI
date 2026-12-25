"""Aivo Core Autonomous Orchestrator."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.system_control import native as sys_native
from backend.security.policy import RiskTier, get_tool_risk, requires_confirmation


EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AivoCore:
    """Unified AI orchestrator: UNDERSTAND -> PLAN -> TOOL -> VERIFY -> COMPLETE."""

    def __init__(self) -> None:
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._event_listeners: list[EventCallback] = []
        self._foreground_lock = asyncio.Lock()
        self._emergency_stopped = False

    def subscribe(self, callback: EventCallback) -> None:
        self._event_listeners.append(callback)

    def unsubscribe(self, callback: EventCallback) -> None:
        if callback in self._event_listeners:
            self._event_listeners.remove(callback)

    async def emit(self, event: dict[str, Any]) -> None:
        for cb in list(self._event_listeners):
            try:
                await cb(event)
            except Exception:
                continue

    async def submit_task(self, instruction: str, mode: str = "autonomous", priority: int = 5) -> dict[str, Any]:
        self._emergency_stopped = False
        task_id = str(uuid.uuid4())[:8]
        now = _utc_now()
        title = instruction.strip()[:64] or "Untitled Task"

        await db.execute(
            """
            INSERT INTO tasks (id, title, instruction, status, priority, mode, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (task_id, title, instruction, "running", priority, mode, now, now),
        )
        await self._record_event(task_id, "UNDERSTAND", f"Received instruction: {instruction}")

        runner = asyncio.create_task(self._execute_task(task_id, instruction))
        self._active_tasks[task_id] = runner
        return {"id": task_id, "title": title, "status": "running", "mode": mode}

    async def cancel_task(self, task_id: str) -> bool:
        task = self._active_tasks.get(task_id)
        if task and not task.done():
            task.cancel()
        await db.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
            ("cancelled", _utc_now(), task_id),
        )
        await self._record_event(task_id, "CANCELLED", "Task cancelled by user.")
        return True

    async def emergency_stop(self) -> int:
        self._emergency_stopped = True
        count = 0
        for tid, task in list(self._active_tasks.items()):
            if not task.done():
                task.cancel()
                count += 1
            await db.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                ("cancelled", _utc_now(), tid),
            )
            await self._record_event(tid, "EMERGENCY_STOP", "Stopped via emergency kill switch.")
        await self.emit({"type": "emergency_stop", "cancelled_count": count})
        return count

    async def _record_event(
        self, task_id: str, step: str, message: str, payload: Optional[dict[str, Any]] = None
    ) -> None:
        now = _utc_now()
        await db.execute(
            "INSERT INTO task_events (task_id, step, message, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (task_id, step, message, json.dumps(payload or {}), now),
        )
        await self.emit(
            {
                "type": "task_event",
                "task_id": task_id,
                "step": step,
                "message": message,
                "payload": payload or {},
                "timestamp": now,
            }
        )

    async def _execute_task(self, task_id: str, instruction: str) -> None:
        try:
            lower = instruction.lower().strip()

            # Fast Level 1 local routing (zero LLM tokens for deterministic OS commands)
            if lower.startswith("open "):
                app = instruction[5:].strip()
                await self._record_event(task_id, "PLAN", f"Direct Level-1 launch for '{app}'")
                async with self._foreground_lock:
                    res = sys_native.open_application(app)
                await self._complete_task(task_id, f"Launched {res.get('target')}", res)
                return

            if lower in ("system status", "check system", "system metrics"):
                await self._record_event(task_id, "PLAN", "Querying local system telemetry")
                metrics = sys_native.get_system_metrics()
                summary = (
                    f"CPU {metrics['cpu_percent']}% | RAM {metrics['ram_used_gb']}/{metrics['ram_total_gb']} GB "
                    f"({metrics['ram_percent']}%)"
                )
                await self._complete_task(task_id, summary, metrics)
                return

            # General AI-planned execution via ModelRouter
            await self._record_event(task_id, "PLAN", "Consulting Aivo ModelRouter for execution plan...")
            system_prompt = (
                "You are Aivo, an autonomous Windows virtual operator. "
                "Provide a concise, actionable step-by-step response or plan. "
                "Never claim an action was executed unless a tool actually executed it."
            )
            try:
                resp = await model_router.generate(instruction, system_instruction=system_prompt)
                await self._record_event(
                    task_id,
                    "VERIFY",
                    f"Response generated via {resp.provider} ({resp.model}) in {resp.latency_ms} ms",
                )
                await self._complete_task(task_id, resp.text, {"provider": resp.provider, "model": resp.model})
            except Exception as llm_exc:
                # Honest reporting when no cloud/local LLM is configured yet
                await db.execute(
                    "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                    ("failed", str(llm_exc), _utc_now(), task_id),
                )
                await self._record_event(task_id, "FAILED", str(llm_exc))

        except asyncio.CancelledError:
            await db.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                ("cancelled", _utc_now(), task_id),
            )
        except Exception as exc:
            await db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                ("failed", str(exc), _utc_now(), task_id),
            )
            await self._record_event(task_id, "FAILED", str(exc))
        finally:
            self._active_tasks.pop(task_id, None)

    async def _complete_task(self, task_id: str, summary: str, payload: dict[str, Any]) -> None:
        await db.execute(
            "UPDATE tasks SET status = ?, result_summary = ?, updated_at = ? WHERE id = ?",
            ("completed", summary, _utc_now(), task_id),
        )
        await self._record_event(task_id, "COMPLETE", summary, payload)


aivo_core = AivoCore()
