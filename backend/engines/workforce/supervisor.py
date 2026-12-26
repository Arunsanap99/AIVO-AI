"""Workforce Supervisor (Hardened): Delegation, Independent Verification, Corrective Feedback & Bounded Retries."""

from __future__ import annotations

import asyncio
from collections import deque
import time
from typing import Any, Awaitable, Callable, Optional


class WorkforceSupervisor:
    """Supervises autonomous/external agents with bounded retries, timeout, and corrective verification loops."""

    def __init__(self) -> None:
        self._agents: dict[str, dict[str, Any]] = {}
        self._triggers: list[dict[str, Any]] = []
        self._verifications: deque[dict[str, Any]] = deque(maxlen=150)

    def register_external_agent(self, agent_id: str, role: str, capabilities: list[str]) -> dict[str, Any]:
        entry = {
            "agent_id": agent_id,
            "role": role,
            "capabilities": capabilities,
            "status": "idle",
            "last_heartbeat": round(time.time(), 2),
            "runs": 0,
            "failures": 0,
        }
        self._agents[agent_id] = entry
        return entry

    def heartbeat(self, agent_id: str, status: str = "running") -> dict[str, Any]:
        if agent_id not in self._agents:
            return {"status": "error", "error": f"Unknown agent: {agent_id}"}
        self._agents[agent_id]["status"] = status
        self._agents[agent_id]["last_heartbeat"] = round(time.time(), 2)
        return self._agents[agent_id]

    def verify_output(self, task_id: str, output_text: str, required_checks: list[str]) -> dict[str, Any]:
        lower = output_text.lower()
        passed = [c for c in required_checks if c.lower() in lower]
        failed = [c for c in required_checks if c.lower() not in lower]
        result = {
            "task_id": task_id,
            "verified": len(failed) == 0,
            "passed": passed,
            "failed": failed,
            "checked_at": round(time.time(), 2),
        }
        self._verifications.append(result)
        return result

    async def execute_delegated_task(
        self,
        agent_id: str,
        task_id: str,
        runner: Callable[[Optional[str]], Awaitable[str]],
        verifier: Callable[[str], tuple[bool, str]],
        max_retries: int = 3,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        """Delegate work to an agent with independent verification, corrective feedback, and bounded retries."""
        if agent_id not in self._agents:
            return {"status": "error", "error": f"Agent not registered: {agent_id}"}

        feedback: Optional[str] = None
        attempts: list[dict[str, Any]] = []
        self._agents[agent_id]["runs"] += 1

        for attempt in range(1, max(1, max_retries) + 1):
            self.heartbeat(agent_id, "running")
            try:
                output = await asyncio.wait_for(runner(feedback), timeout=timeout_seconds)
                ok, critique = verifier(output)
                attempts.append({"attempt": attempt, "verified": ok, "critique": critique})
                self._verifications.append(
                    {"task_id": task_id, "agent_id": agent_id, "attempt": attempt, "verified": ok, "critique": critique, "checked_at": round(time.time(), 2)}
                )
                if ok:
                    self.heartbeat(agent_id, "idle")
                    return {"status": "verified", "task_id": task_id, "agent_id": agent_id, "output": output, "attempts": attempts}
                feedback = critique
            except asyncio.TimeoutError:
                self._agents[agent_id]["failures"] += 1
                feedback = f"Previous attempt timed out after {timeout_seconds}s."
                attempts.append({"attempt": attempt, "verified": False, "critique": feedback})
            except Exception as exc:
                self._agents[agent_id]["failures"] += 1
                feedback = f"Execution error: {exc}"
                attempts.append({"attempt": attempt, "verified": False, "critique": feedback})

        self.heartbeat(agent_id, "error")
        return {"status": "failed_verification", "task_id": task_id, "agent_id": agent_id, "attempts": attempts}

    def add_conditional_trigger(self, name: str, condition_type: str, target: str, action: str) -> dict[str, Any]:
        trig = {
            "name": name,
            "condition_type": condition_type,
            "target": target,
            "action": action,
            "enabled": True,
            "created_at": round(time.time(), 2),
        }
        self._triggers.append(trig)
        return trig

    def get_status(self) -> dict[str, Any]:
        return {
            "agents": list(self._agents.values()),
            "triggers": self._triggers,
            "recent_verifications": list(self._verifications)[-15:],
        }


workforce_supervisor = WorkforceSupervisor()
