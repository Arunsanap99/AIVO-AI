"""Autonomous Cognitive Brain: Intent Classification, Task Decomposition, Verification & Replanning."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any, Optional


@dataclass
class PlanStep:
    step_id: str
    description: str
    tool_hint: str
    depends_on: list[str] = field(default_factory=list)
    verify_criterion: str = ""
    status: str = "pending"  # pending | running | completed | failed | skipped
    attempts: int = 0
    error: Optional[str] = None


@dataclass
class CognitivePlan:
    objective: str
    intent: str
    requires_internet: bool
    requires_approval: bool
    steps: list[PlanStep]

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "intent": self.intent,
            "requires_internet": self.requires_internet,
            "requires_approval": self.requires_approval,
            "steps": [asdict(s) for s in self.steps],
        }


_SENSITIVE_TERMS = ("delete", "remove", "submit form", "payment", "pay ", "transfer", "purchase", "format ", "shutdown", "restart", "uninstall")
_ONLINE_TERMS = ("search web", "browse", "download", "research", "website", "http://", "https://", "latest news", "online")
_CODING_TERMS = ("code", "script", "project", "build", "pytest", "test", "bug", "debug", "refactor", "git", "scaffold", "app ", "website")
_DOC_TERMS = ("pdf", "docx", "xlsx", "pptx", "resume", "invoice", "document", "form", "scholarship", "application", "ocr")
_AGENT_TERMS = ("codex", "antigravity", "delegate", "supervisor", "external agent", "vscode", "vs code")


def classify_intent(objective: str) -> dict[str, Any]:
    """Classify user objective into operational domain and risk/connectivity flags."""
    lower = objective.lower().strip()
    requires_approval = any(t in lower for t in _SENSITIVE_TERMS)
    requires_internet = any(t in lower for t in _ONLINE_TERMS)

    if any(t in lower for t in _AGENT_TERMS):
        intent = "agent_delegation"
    elif any(t in lower for t in _DOC_TERMS):
        intent = "document_form"
    elif any(t in lower for t in _CODING_TERMS):
        intent = "coding"
    elif requires_internet:
        intent = "research"
    elif re.match(r"^(open|close|launch|start)\s+[a-z0-9\s]+$", lower):
        intent = "simple_native"
    elif any(w in lower for w in (" and ", " then ", "after that")):
        intent = "multi_step_plan"
    else:
        intent = "conversational"

    return {
        "intent": intent,
        "requires_internet": requires_internet,
        "requires_approval": requires_approval,
    }


def decompose_objective(objective: str) -> CognitivePlan:
    """Decompose a natural-language objective into an ordered, verifiable execution plan."""
    meta = classify_intent(objective)
    intent = meta["intent"]
    steps: list[PlanStep] = []

    if intent == "simple_native":
        steps.append(
            PlanStep(
                step_id="s1",
                description=f"Execute native action: {objective}",
                tool_hint="open_application",
                verify_criterion="process_or_window_visible",
            )
        )
    elif intent == "document_form":
        steps.extend(
            [
                PlanStep("s1", "Discover and extract relevant local documents", "discover_local_documents", [], "documents_extracted"),
                PlanStep("s2", "Classify and cross-validate extracted fields", "cross_validate_documents", ["s1"], "fields_consistent"),
                PlanStep("s3", "Fill target fields and detect missing info", "fill_web_form_with_approval", ["s2"], "no_missing_required_fields"),
                PlanStep("s4", "Pause for explicit owner approval before submission", "approval_gate", ["s3"], "owner_approved"),
            ]
        )
    elif intent == "coding":
        steps.extend(
            [
                PlanStep("s1", "Inspect project structure and Git status", "git_status", [], "repo_clean_or_known"),
                PlanStep("s2", "Implement changes for objective", "developer_edit", ["s1"], "files_updated"),
                PlanStep("s3", "Run automated tests / build verification", "run_authorized_cli", ["s2"], "exit_code_zero"),
                PlanStep("s4", "Create verified Git checkpoint", "git_checkpoint", ["s3"], "commit_created"),
            ]
        )
    elif intent == "research":
        steps.extend(
            [
                PlanStep("s1", "Search and extract content as untrusted data", "web_extract_article", [], "sources_collected"),
                PlanStep("s2", "Verify consistency and summarize with citations", "summarize_with_citations", ["s1"], "citations_present"),
            ]
        )
    elif intent == "agent_delegation":
        steps.extend(
            [
                PlanStep("s1", "Prepare bounded task brief for authorized agent", "workforce_delegate", [], "brief_ready"),
                PlanStep("s2", "Execute delegated work with timeout", "workforce_execute", ["s1"], "output_received"),
                PlanStep("s3", "Independently verify output and retry on failure", "verify_output", ["s2"], "verification_passed"),
            ]
        )
    elif intent == "multi_step_plan":
        parts = [p.strip() for p in re.split(r"\b(?:and then|then|and)\b", objective, flags=re.IGNORECASE) if p.strip()]
        prev: list[str] = []
        for idx, part in enumerate(parts, start=1):
            sid = f"s{idx}"
            steps.append(PlanStep(sid, part, "auto", list(prev), f"step_{idx}_verified"))
            prev = [sid]
    else:
        steps.append(PlanStep("s1", objective, "respond", [], "reply_delivered"))

    return CognitivePlan(
        objective=objective,
        intent=intent,
        requires_internet=meta["requires_internet"],
        requires_approval=meta["requires_approval"],
        steps=steps,
    )


def replan_on_failure(plan: CognitivePlan, failed_step_id: str, error: str, max_attempts: int = 2) -> dict[str, Any]:
    """Update plan state on step failure and decide whether to retry, escalate, or abort."""
    for s in plan.steps:
        if s.step_id == failed_step_id:
            s.attempts += 1
            s.error = error
            if s.attempts < max_attempts:
                s.status = "pending"
                return {"action": "retry", "step_id": s.step_id, "attempt": s.attempts + 1}
            s.status = "failed"
            return {"action": "escalate", "step_id": s.step_id, "error": error}
    return {"action": "not_found", "step_id": failed_step_id}


async def plan_with_llm(objective: str, available_tools: list[str]) -> CognitivePlan:
    """Use configured ModelRouter (Gemini/Groq/OpenRouter) for dynamic structured JSON planning.

    Falls back cleanly to deterministic `decompose_objective` if offline or if JSON parsing fails.
    """
    import json as _json
    from backend.core.model_router.router import model_router

    sys_prompt = (
        "You are AIVO AI's autonomous planning engine. "
        "Return ONLY valid JSON with keys: intent (string), requires_internet (bool), "
        "requires_approval (bool), steps (list of {step_id, description, tool_hint, depends_on, verify_criterion}). "
        f"Available tools: {', '.join(available_tools[:30])}. Keep plans concise (2-6 steps)."
    )
    try:
        resp = await model_router.generate(
            prompt=f"Create an executable plan for this objective: {objective}",
            system_instruction=sys_prompt,
            prefer_fast=True,
        )
        raw = resp.text.strip()
        # Strip optional markdown code fences
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL).strip()
        parsed = _json.loads(raw)
        raw_steps = parsed.get("steps") or []
        if not raw_steps:
            return decompose_objective(objective)
        steps = [
            PlanStep(
                step_id=str(s.get("step_id", f"s{i}")),
                description=str(s.get("description", "")),
                tool_hint=str(s.get("tool_hint", "auto")),
                depends_on=[str(d) for d in (s.get("depends_on") or [])],
                verify_criterion=str(s.get("verify_criterion", "verified")),
            )
            for i, s in enumerate(raw_steps[:8], start=1)
        ]
        return CognitivePlan(
            objective=objective,
            intent=str(parsed.get("intent", classify_intent(objective)["intent"])),
            requires_internet=bool(parsed.get("requires_internet", False)),
            requires_approval=bool(parsed.get("requires_approval", False)),
            steps=steps,
        )
    except Exception:
        return decompose_objective(objective)
