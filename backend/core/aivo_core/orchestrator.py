"""Aivo Core Autonomous Orchestrator with Tool Calling, Confirmation Gate, and Voice Integration."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from backend.core.aivo_core.tools import FOREGROUND_TOOLS, TOOL_DEFINITIONS, execute_tool
from backend.core.model_router.router import model_router
from backend.database.db import db
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.system_control import native as sys_native
from backend.security.policy import RiskTier, get_tool_risk, redact_sensitive_fields, requires_confirmation


EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AivoCore:
    """Unified AI orchestrator: UNDERSTAND -> PLAN -> TOOL -> PERMISSION -> EXECUTE -> VERIFY -> COMPLETE."""

    def __init__(self) -> None:
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._confirm_events: dict[str, tuple[asyncio.Event, dict[str, bool]]] = {}
        self._event_listeners: list[EventCallback] = []
        self._foreground_lock = asyncio.Lock()
        self._emergency_stopped = False
        self.voice_feedback_enabled = False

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

    async def handle_voice_transcript(self, text: str, language: str = "en") -> Optional[dict[str, Any]]:
        """Process a live voice transcript: handle interruptions, cancellations, or new tasks."""
        cleaned = re.sub(r"^(hey\s+aivo[,!\s]*)", "", text.strip(), flags=re.IGNORECASE).strip()
        if not cleaned:
            return None
        lower = cleaned.lower()

        if lower in ("stop", "stop speaking", "be quiet", "shut up", "ruko"):
            aivo_voice.interrupt_speech()
            return {"action": "speech_interrupted"}

        if lower in ("cancel", "cancel task", "abort", "stop task"):
            for tid in list(self._active_tasks.keys()):
                await self.cancel_task(tid)
            if self.voice_feedback_enabled:
                aivo_voice.speak("Task cancelled.")
            return {"action": "tasks_cancelled"}

        return await self.submit_task(cleaned, mode="voice")

    async def submit_task(
        self,
        instruction: str,
        mode: str = "autonomous",
        priority: int = 5,
        auto_approve_confirm: bool = False,
    ) -> dict[str, Any]:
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

        runner = asyncio.create_task(self._execute_task(task_id, instruction, mode, auto_approve_confirm))
        self._active_tasks[task_id] = runner
        return {"id": task_id, "title": title, "status": "running", "mode": mode}

    async def confirm_task(self, task_id: str, approved: bool) -> bool:
        entry = self._confirm_events.get(task_id)
        if not entry:
            return False
        evt, state = entry
        state["approved"] = approved
        evt.set()
        return True

    async def cancel_task(self, task_id: str) -> bool:
        task = self._active_tasks.get(task_id)
        if task and not task.done():
            task.cancel()
        entry = self._confirm_events.get(task_id)
        if entry:
            evt, state = entry
            state["approved"] = False
            evt.set()
        await db.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
            ("cancelled", _utc_now(), task_id),
        )
        await self._record_event(task_id, "CANCELLED", "Task cancelled by user.")
        return True

    async def emergency_stop(self) -> int:
        self._emergency_stopped = True
        aivo_voice.interrupt_speech()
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

    async def _await_user_confirmation(
        self, task_id: str, tool_name: str, args: dict[str, Any], tier: RiskTier
    ) -> bool:
        evt = asyncio.Event()
        state = {"approved": False}
        self._confirm_events[task_id] = (evt, state)
        await db.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
            ("awaiting_confirmation", _utc_now(), task_id),
        )
        await self._record_event(
            task_id,
            "PERMISSION_REQUIRED",
            f"Confirmation required ({tier.value}) for tool '{tool_name}'",
            {"tool": tool_name, "arguments": redact_sensitive_fields(args), "risk_tier": tier.value},
        )
        try:
            await asyncio.wait_for(evt.wait(), timeout=120.0)
            approved = state["approved"]
        except asyncio.TimeoutError:
            approved = False
        finally:
            self._confirm_events.pop(task_id, None)

        await db.log_audit(tool_name, tier.value, approved, redact_sensitive_fields(args), _utc_now())
        if approved:
            await db.execute(
                "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
                ("running", _utc_now(), task_id),
            )
        return approved

    async def _execute_task(
        self,
        task_id: str,
        instruction: str,
        mode: str,
        auto_approve_confirm: bool,
    ) -> None:
        try:
            lower = instruction.lower().strip()

            # Fast Level 1 local routing for instant zero-token telemetry
            if lower in ("system status", "check system", "system metrics"):
                await self._record_event(task_id, "PLAN", "Querying local system telemetry")
                metrics = sys_native.get_system_metrics()
                summary = (
                    f"CPU {metrics['cpu_percent']}% | RAM {metrics['ram_used_gb']}/{metrics['ram_total_gb']} GB "
                    f"({metrics['ram_percent']}%)"
                )
                await self._complete_task(task_id, summary, metrics, mode)
                return

            system_prompt = (
                "You are Aivo, an autonomous Windows virtual operator. "
                "Use the provided tools to actually perform the user's request on Windows. "
                "Prefer Level 1 native tools and Level 2 UIA tools (open_application, inspect_controls, "
                "click_control, type_text, search_files) before visual fallback. "
                "After executing an action, verify the result using discover_windows, inspect_controls, "
                "or observe_screen when appropriate. Never claim an action succeeded unless a tool returned success."
            )

            messages: list[dict[str, Any]] = [{"role": "user", "content": instruction}]
            max_steps = 10
            last_provider = "none"
            last_model = "none"

            for step_idx in range(1, max_steps + 1):
                await self._record_event(task_id, "PLAN", f"Reasoning step {step_idx}/{max_steps}...")
                turn = await model_router.generate_with_tools(
                    messages=messages,
                    tools=TOOL_DEFINITIONS,
                    system_instruction=system_prompt,
                )
                last_provider = turn.provider
                last_model = turn.model

                if not turn.tool_calls:
                    final_text = turn.text or "Task completed."
                    await self._record_event(
                        task_id,
                        "VERIFY",
                        f"Verified via {turn.provider} ({turn.model}) in {turn.latency_ms} ms",
                    )
                    await self._complete_task(
                        task_id,
                        final_text,
                        {"provider": turn.provider, "model": turn.model, "steps": step_idx},
                        mode,
                    )
                    return

                messages.append(
                    {
                        "role": "assistant",
                        "content": turn.text,
                        "raw_content": turn.raw_content,
                        "tool_calls": [
                            {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                            for tc in turn.tool_calls
                        ],
                    }
                )

                for tc in turn.tool_calls:
                    tier = get_tool_risk(tc.name)
                    if requires_confirmation(tc.name, auto_approve_confirm=auto_approve_confirm):
                        approved = await self._await_user_confirmation(task_id, tc.name, tc.arguments, tier)
                        if not approved:
                            await db.execute(
                                "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                                ("cancelled", f"User denied '{tc.name}'", _utc_now(), task_id),
                            )
                            await self._record_event(task_id, "CANCELLED", f"Action '{tc.name}' denied by user.")
                            return

                    await self._record_event(
                        task_id,
                        "EXECUTE",
                        f"Running {tc.name}({json.dumps(redact_sensitive_fields(tc.arguments))})",
                    )
                    if tc.name in FOREGROUND_TOOLS:
                        async with self._foreground_lock:
                            result = await execute_tool(tc.name, tc.arguments)
                    else:
                        result = await execute_tool(tc.name, tc.arguments)

                    await self._record_event(
                        task_id,
                        "OBSERVE",
                        f"Tool '{tc.name}' returned result",
                        {"tool": tc.name, "result": result},
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(result, default=str)[:4000],
                        }
                    )

            await self._complete_task(
                task_id,
                "Reached maximum autonomous planning steps.",
                {"provider": last_provider, "model": last_model, "steps": max_steps},
                mode,
            )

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

    async def _complete_task(
        self, task_id: str, summary: str, payload: dict[str, Any], mode: str
    ) -> None:
        await db.execute(
            "UPDATE tasks SET status = ?, result_summary = ?, updated_at = ? WHERE id = ?",
            ("completed", summary, _utc_now(), task_id),
        )
        await self._record_event(task_id, "COMPLETE", summary, payload)
        if mode == "voice" or self.voice_feedback_enabled:
            aivo_voice.speak(summary[:220])


aivo_core = AivoCore()
