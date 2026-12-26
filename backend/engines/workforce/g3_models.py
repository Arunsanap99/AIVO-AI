"""Phase G.3 Structured Task Graph, Agent Messages, Results & Cycle Validator."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import time
from typing import Any, Optional

from backend.security.policy import wrap_untrusted_content

VALID_ROLES = {"research", "developer", "desktop", "tester", "reviewer", "supervisor"}
VALID_INTENTS = {"delegate", "report", "verify", "retry", "escalate", "cancel"}


def redact_secrets_recursive(obj: Any) -> Any:
    sensitive = ("password", "token", "secret", "api_key", "key")
    if isinstance(obj, dict):
        return {
            k: ("***REDACTED***" if any(s in str(k).lower() for s in sensitive) else redact_secrets_recursive(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact_secrets_recursive(x) for x in obj]
    return obj


@dataclass
class AgentMessage:
    task_id: str
    sender: str
    recipient: str
    intent: str
    payload: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    timestamp: float = field(default_factory=lambda: round(time.time(), 3))

    def validate(self) -> tuple[bool, str]:
        if not self.task_id:
            return False, "Missing task_id"
        if self.sender not in VALID_ROLES or self.recipient not in VALID_ROLES:
            return False, f"Invalid role in message: {self.sender} -> {self.recipient}"
        if self.intent not in VALID_INTENTS:
            return False, f"Invalid message intent: {self.intent}"
        return True, "ok"

    def to_safe_dict(self) -> dict[str, Any]:
        return redact_secrets_recursive(asdict(self))


@dataclass
class AgentResult:
    task_id: str
    agent_role: str
    status: str  # passed | failed | rejected | cancelled | timeout
    output: str = ""
    artifacts: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    retries: int = 0

    def to_dict(self) -> dict[str, Any]:
        return redact_secrets_recursive(asdict(self))


@dataclass
class SubTask:
    task_id: str
    agent_role: str
    description: str
    depends_on: list[str] = field(default_factory=list)
    resource_lock: Optional[str] = None
    risk_tier: str = "low"  # low | medium | high
    priority: int = 5
    timeout_seconds: float = 45.0
    max_retries: int = 2
    expected_artifacts: list[str] = field(default_factory=list)
    verify_criterion: str = ""
    status: str = "pending"
    attempts: int = 0
    approved: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_task_graph(tasks: list[SubTask]) -> tuple[bool, list[str]]:
    """Validate task IDs, roles, missing dependencies, self-dependencies, and cycles (Kahn's algorithm)."""
    errors: list[str] = []
    if not tasks:
        return False, ["Task graph is empty."]

    ids: set[str] = set()
    for t in tasks:
        if not t.task_id:
            errors.append("Task missing task_id.")
        elif t.task_id in ids:
            errors.append(f"Duplicate task_id: '{t.task_id}'")
        ids.add(t.task_id)
        if t.agent_role not in VALID_ROLES:
            errors.append(f"Invalid agent_role '{t.agent_role}' for task '{t.task_id}'")

    adj: dict[str, list[str]] = {t.task_id: [] for t in tasks}
    indegree: dict[str, int] = {t.task_id: 0 for t in tasks}

    for t in tasks:
        for dep in t.depends_on:
            if dep == t.task_id:
                errors.append(f"Self-dependency detected on task '{t.task_id}'")
            elif dep not in ids:
                errors.append(f"Task '{t.task_id}' depends on missing task '{dep}'")
            else:
                adj[dep].append(t.task_id)
                indegree[t.task_id] += 1

    if errors:
        return False, errors

    q: deque[str] = deque(tid for tid, deg in indegree.items() if deg == 0)
    visited = 0
    while q:
        curr = q.popleft()
        visited += 1
        for nxt in adj[curr]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                q.append(nxt)

    if visited != len(tasks):
        errors.append("Circular dependency detected in task graph.")
        return False, errors

    return True, []


def wrap_agent_output(source: str, text: str) -> str:
    return wrap_untrusted_content(source, text)


def reviewer_verify_deliverable(result: AgentResult, expected_artifacts: list[str]) -> tuple[bool, list[str]]:
    """Independent Reviewer check: rejects unsupported completion claims without real evidence/artifacts."""
    from pathlib import Path

    issues: list[str] = []
    if result.status != "passed":
        issues.append(f"Result status is '{result.status}', not 'passed'.")
    if not result.evidence and not result.artifacts:
        issues.append("Claimed completion lacks both evidence and artifacts.")
    for art in expected_artifacts:
        if art not in result.artifacts:
            issues.append(f"Expected artifact '{art}' not reported.")
        elif not Path(art).exists():
            issues.append(f"Reported artifact does not exist on disk: '{art}'.")
    return len(issues) == 0, issues
