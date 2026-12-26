"""Professional Digital Workforce, External AI Supervision & Self-Verification."""

from __future__ import annotations

from collections import deque
import time
from typing import Any, Awaitable, Callable


class WorkforceSupervisor:
    """Supervises autonomous agent tasks, verifies outputs, and manages conditional triggers."""

    def __init__(self) -> None:
        self._agents: dict[str, dict[str, Any]] = {}
        self._triggers: list[dict[str, Any]] = []
        self._verifications: deque[dict[str, Any]] = deque(maxlen=100)

    def register_external_agent(self, agent_id: str, role: str, capabilities: list[str]) -> dict[str, Any]:
        entry = {
            "agent_id": agent_id,
            "role": role,
            "capabilities": capabilities,
            "status": "idle",
            "last_heartbeat": round(time.time(), 2),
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
        """Deterministic self-verification check before declaring task completion."""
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

    async def dispatch_to_agent(
        self,
        agent_id: str,
        handler: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        if agent_id not in self._agents:
            return {"status": "error", "error": f"Agent not registered: {agent_id}"}
        self.heartbeat(agent_id, "running")
        try:
            res = await handler()
            self.heartbeat(agent_id, "idle")
            return {"status": "completed", "agent_id": agent_id, "result": res}
        except Exception as exc:
            self.heartbeat(agent_id, "error")
            return {"status": "error", "agent_id": agent_id, "error": str(exc)}

    def get_status(self) -> dict[str, Any]:
        return {
            "agents": list(self._agents.values()),
            "triggers": self._triggers,
            "recent_verifications": list(self._verifications)[-10:],
        }


workforce_supervisor = WorkforceSupervisor()
