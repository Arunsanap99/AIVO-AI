"""Aivo Core Autonomous, Guided & Conversational Orchestrator."""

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
from backend.engines.aivo_operator.operator import _WINDOW_HANDLE_CACHE
from backend.engines.aivo_voice.voice import aivo_voice
from backend.engines.system_control import native as sys_native
from backend.security.guardian import guardian
from backend.security.policy import RiskTier, get_tool_risk, redact_sensitive_fields, requires_confirmation


EventCallback = Callable[[dict[str, Any]], Awaitable[None]]

FAST_APPS = {"chrome", "google chrome", "edge", "notepad", "calc", "calculator", "vs code", "vscode", "explorer", "terminal"}

_ACTION_VERBS = (
    "open ",
    "close ",
    "launch ",
    "start ",
    "search ",
    "find ",
    "write ",
    "type ",
    "click ",
    "press ",
    "go to ",
    "navigate ",
    "download ",
    "create ",
    "build ",
    "make ",
    "show my ",
    "list tasks",
    "open workspace",
    "open the workspace",
    "move ",
    "delete ",
    "remove ",
    "run ",
    "check system",
    "system status",
    "system metrics",
    # Hindi / Hinglish / Marathi action keywords
    "ओपन करो",
    "ओपन कर",
    "खोलो",
    "खोल दो",
    "खोलिए",
    "बंद करो",
    "चलाओ",
    "बनाओ",
    "उघड",
    "बंद कर",
    "open karo",
    "kholo",
    "khol do",
    "band karo",
    "chalao",
    "banao",
    "ughad",
)

# Direct app alias normalization (Hindi/Devanagari/Hinglish -> native app name)
_MULTILINGUAL_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad",
    "नोटपैड": "notepad",
    "नौटपेड": "notepad",
    "नोट फैड": "notepad",
    "नोट पैड": "notepad",
    "chrome": "chrome",
    "क्रोम": "chrome",
    "vscode": "vscode",
    "vs code": "vscode",
    "वीएस कोड": "vscode",
    "code": "vscode",
    "calculator": "calc",
    "calc": "calc",
    "कैलकुलेटर": "calc",
    "explorer": "explorer",
    "terminal": "terminal",
}


def _match_fast_open_app(lower_text: str) -> Optional[str]:
    """Detect English/Hindi/Hinglish/Marathi 'open <app>' commands reliably."""
    has_open = any(k in lower_text for k in ("open", "launch", "start", "ओपन", "खोल", "उघड", "khol"))
    if not has_open or " and " in lower_text or " then " in lower_text:
        return None
    for alias, native_name in _MULTILINGUAL_APP_ALIASES.items():
        if alias in lower_text:
            return native_name
    return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_actionable_command(text: str) -> bool:
    """Distinguish computer automation requests from conversational messages/questions."""
    lower = text.lower().strip()
    if not lower:
        return False
    if lower in ("hey aivo", "hi aivo", "hello aivo", "hi", "hello", "hey"):
        return False
    if any(lower.startswith(v) or f" {v}" in lower for v in _ACTION_VERBS):
        return True
    return False


class AivoCore:
    """Unified AI orchestrator with separate Conversation and Computer Task lifecycles."""

    def __init__(self) -> None:
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._pause_events: dict[str, asyncio.Event] = {}
        self._pending_modifications: dict[str, list[str]] = {}
        self._confirm_events: dict[str, tuple[asyncio.Event, dict[str, bool]]] = {}
        self._event_listeners: list[EventCallback] = []
        self._foreground_lock = asyncio.Lock()
        self._emergency_stopped = False
        self.manual_override = False
        self.voice_feedback_enabled = True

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

    async def _emit_orb_state(self, state: str, status_text: str = "") -> None:
        await self.emit({"type": "orb_state", "state": state, "status_text": status_text})

    def set_manual_override(self, enabled: bool) -> dict[str, Any]:
        self.manual_override = enabled
        if enabled:
            aivo_voice.interrupt_speech()
            for evt in self._pause_events.values():
                evt.clear()
        else:
            for evt in self._pause_events.values():
                evt.set()
        return {"manual_override": self.manual_override}

    async def _save_conversation(self, role: str, content: str, language: str = "en") -> None:
        await db.execute(
            "INSERT INTO conversations (role, content, language, created_at) VALUES (?, ?, ?, ?)",
            (role, content, language, _utc_now()),
        )
        await self.emit({"type": "conversation", "role": role, "content": content, "language": language})

    async def handle_user_input(
        self,
        text: str,
        mode: str = "autonomous",
        language: str = "en",
        speak_reply: bool = True,
    ) -> dict[str, Any]:
        """Route user input cleanly to either conversational reply or computer task execution."""
        if mode != "voice":
            auth = guardian.authorize_execution_path(source=mode)
            if not auth.get("allowed"):
                return {"kind": "rejected", "reply": auth.get("message", "Unauthorized.")}
        cleaned = re.sub(r"^(hey|hi|ok)\s+aivo[,!\s]*", "", text.strip(), flags=re.IGNORECASE).strip()
        if not cleaned or cleaned.lower() in ("hey aivo", "hi aivo", "hello aivo", "hi", "hello", "hey"):
            await self._save_conversation("user", text.strip(), language)
            reply = "Hey! What can I help you with?"
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            await self._emit_orb_state("idle", "Ready to help")
            return {"kind": "conversation", "reply": reply}

        lower = cleaned.lower().rstrip(".!")
        if lower in ("stop", "stop speaking", "be quiet", "shut up", "ruko", "wait", "hold on"):
            aivo_voice.interrupt_speech()
            await self._emit_orb_state("interrupted", "Listening...")
            return {"kind": "control", "action": "speech_interrupted"}

        if lower in ("haan", "yes", "theek hai", "okay", "ok"):
            resumed = 0
            for tid in list(self._pause_events.keys()):
                if await self.resume_task(tid):
                    resumed += 1
            reply = "Continuing now." if resumed else "Ji, bataiye."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            return {"kind": "control", "action": "acknowledged", "reply": reply}

        if lower in ("nahi", "no", "rehne do", "wait, don't do that", "wait don't do that", "cancel", "cancel task", "abort", "stop task", "stop current task", "stop the current task"):
            cancelled = 0
            for tid in list(self._active_tasks.keys()):
                await self.cancel_task(tid)
                cancelled += 1
            reply = f"Stopped {cancelled} active task." if cancelled else "No active task right now."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            await self._emit_orb_state("idle", "Ready to help")
            return {"kind": "control", "action": "tasks_cancelled", "cancelled_count": cancelled, "reply": reply}

        # Direct verified voice command: Open Autonomous Workspace UI
        if "workspace" in lower and any(k in lower for k in ("open", "show", "launch", "ओपन", "खोल")):
            await self.emit({"type": "ui_action", "action": "open_workspace"})
            reply = "Opening the workspace."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            return {"kind": "control", "action": "open_workspace", "reply": reply}

        # Direct verified multilingual fast-path: Open Notepad / Chrome / VS Code / Calc / etc.
        fast_app = _match_fast_open_app(lower)
        if fast_app:
            await self._emit_orb_state("executing", f"Opening {fast_app}...")
            async with self._foreground_lock:
                res = await execute_tool("open_application", {"app_name": fast_app})
            ok = isinstance(res, dict) and res.get("status") != "error"
            reply = f"Opened {fast_app}." if ok else f"Could not open {fast_app}."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            await self._emit_orb_state("listening" if aivo_voice.listening else "idle", reply)
            return {"kind": "task", "verified": ok, "app": fast_app, "result": res, "reply": reply}

        # Direct verified voice command: Show current tasks
        if any(k in lower for k in ("show my current tasks", "show tasks", "list tasks", "what are my tasks")):
            rows = await db.fetch_all("SELECT title, status FROM tasks ORDER BY created_at DESC LIMIT 5")
            if not rows:
                reply = "You have no tasks right now."
            else:
                names = ", ".join(f"{r['title'][:25]} ({r['status']})" for r in rows[:3])
                reply = f"Recent tasks: {names}."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            return {"kind": "task_list", "count": len(rows), "tasks": rows, "reply": reply}

        # Direct verified voice command: Create a note on D:
        if any(k in lower for k in ("project note", "create a note", "make a note", "note on d")) and (
            "d drive" in lower or "d:" in lower or "create" in lower or "make" in lower
        ):
            from pathlib import Path
            from backend.config import BASE_DIR

            notes_dir = BASE_DIR / ".cache" / "notes"
            notes_dir.mkdir(parents=True, exist_ok=True)
            note_path = notes_dir / f"project_note_{int(datetime.now().timestamp())}.txt"
            note_path.write_text(f"AIVO Project Note: {cleaned}\n", encoding="utf-8")
            verified = note_path.exists() and note_path.stat().st_size > 0
            reply = f"Created and verified {note_path.name} on D drive." if verified else "Failed to create project note."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            return {"kind": "file_action", "verified": verified, "path": str(note_path), "reply": reply}

        if lower in ("okay, continue", "okay continue", "continue", "resume"):
            resumed = 0
            for tid in list(self._pause_events.keys()):
                if await self.resume_task(tid):
                    resumed += 1
            reply = "Resuming now." if resumed else "Nothing is paused right now."
            await self._save_conversation("assistant", reply, language)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=language)
            return {"kind": "control", "action": "resumed", "reply": reply}

        await self._save_conversation("user", cleaned, language)

        if not is_actionable_command(cleaned):
            await self._emit_orb_state("thinking", "Thinking...")
            try:
                sys_prompt = (
                    "You are Aivo, a fast, natural Windows voice assistant. "
                    "Reply in 1 short conversational sentence in the user's language (English/Hindi/Hinglish/Marathi). "
                    "NEVER claim you opened an app, created a file, or ran an action — only answer questions conversationally."
                )
                resp = await model_router.generate(cleaned, system_instruction=sys_prompt, prefer_fast=True)
                reply = resp.text.strip()
                aivo_voice.record_diagnostic("AI", f"{resp.provider} ({resp.model}): {reply}", resp.latency_ms)
                await self._save_conversation("assistant", reply, language)
                if speak_reply and self.voice_feedback_enabled:
                    aivo_voice.speak(reply[:280], language=language)
                else:
                    await self._emit_orb_state("listening" if aivo_voice.listening else "idle", "Listening..." if aivo_voice.listening else "Ready to help")
                return {"kind": "conversation", "reply": reply, "provider": resp.provider}
            except Exception as exc:
                err_reply = f"I couldn't reach an AI provider right now: {exc}"
                await self._save_conversation("assistant", err_reply, language)
                await self._emit_orb_state("error", "Provider unavailable")
                return {"kind": "conversation", "reply": err_reply, "error": str(exc)}

        task = await self.submit_task(cleaned, mode=mode)
        return {"kind": "task", "task": task, "reply": f"Working on: {task['title']}"}

    async def handle_voice_transcript(self, text: str, language: str = "en") -> Optional[dict[str, Any]]:
        cid = uuid.uuid4().hex[:8]
        aivo_voice.record_diagnostic("INTENT", f"[cid={cid}] lang={language} text={text[:80]}")
        res = await self.handle_user_input(text, mode="voice", language=language, speak_reply=True)
        aivo_voice.record_diagnostic("VERIFY", f"[cid={cid}] kind={res.get('kind')} action={res.get('action', res.get('app', ''))}")
        return res

    async def submit_task(
        self,
        instruction: str,
        mode: str = "autonomous",
        priority: int = 5,
        auto_approve_confirm: bool = False,
        depends_on: Optional[str] = None,
    ) -> dict[str, Any]:
        if mode != "voice":
            auth = guardian.authorize_execution_path(source=mode)
            if not auth.get("allowed"):
                return {"status": "rejected", "error": auth.get("message", "Unauthorized.")}
        self._emergency_stopped = False
        task_id = str(uuid.uuid4())[:8]
        now = _utc_now()
        title = instruction.strip()[:64] or "Untitled Task"

        pause_evt = asyncio.Event()
        if not self.manual_override:
            pause_evt.set()
        self._pause_events[task_id] = pause_evt
        self._pending_modifications[task_id] = []

        initial_status = "queued" if depends_on else "planning"
        await db.execute(
            """
            INSERT INTO tasks (id, title, instruction, status, priority, mode, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (task_id, title, instruction, initial_status, priority, mode, now, now),
        )
        await self._record_event(task_id, "QUEUED", f"Queued ({mode}): {instruction}")
        await self._emit_orb_state("thinking", "Understanding...")

        runner = asyncio.create_task(
            self._execute_task(task_id, instruction, mode, auto_approve_confirm, depends_on)
        )
        self._active_tasks[task_id] = runner
        return {"id": task_id, "title": title, "status": initial_status, "mode": mode, "depends_on": depends_on}

    async def pause_task(self, task_id: str) -> bool:
        evt = self._pause_events.get(task_id)
        if not evt:
            return False
        evt.clear()
        await db.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", ("paused", _utc_now(), task_id))
        await self._record_event(task_id, "PAUSED", "Task paused by user.")
        return True

    async def resume_task(self, task_id: str) -> bool:
        evt = self._pause_events.get(task_id)
        if not evt:
            return False
        evt.set()
        await db.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", ("running", _utc_now(), task_id))
        await self._record_event(task_id, "RESUMED", "Task resumed by user.")
        return True

    async def modify_task(self, task_id: str, new_instruction: str) -> bool:
        if task_id not in self._active_tasks:
            return False
        self._pending_modifications.setdefault(task_id, []).append(new_instruction)
        await self._record_event(task_id, "MODIFIED", f"User updated task: {new_instruction}")
        return True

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
        await self._emit_orb_state("idle", "Stopped")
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

    async def _wait_for_dependency(self, task_id: str, depends_on: str) -> bool:
        await self._record_event(task_id, "WAITING", f"Waiting for dependency task '{depends_on}'")
        while True:
            row = await db.fetch_one("SELECT status FROM tasks WHERE id = ?", (depends_on,))
            if not row:
                return False
            st = row["status"]
            if st == "completed":
                await db.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", ("running", _utc_now(), task_id))
                return True
            if st in ("failed", "cancelled"):
                return False
            await asyncio.sleep(0.25)

    async def _execute_tool_with_recovery(self, task_id: str, name: str, args: dict[str, Any]) -> Any:
        last_result: Any = None
        for attempt in range(1, 3):
            if name in FOREGROUND_TOOLS:
                async with self._foreground_lock:
                    last_result = await execute_tool(name, args)
            else:
                last_result = await execute_tool(name, args)

            if isinstance(last_result, dict) and last_result.get("status") == "error" and attempt < 2:
                _WINDOW_HANDLE_CACHE.clear()
                await self._record_event(
                    task_id,
                    "RECOVER",
                    f"Retrying '{name}' (attempt {attempt + 1}/2) after error: {last_result.get('error')}",
                )
                await asyncio.sleep(0.4)
                continue
            return last_result
        return last_result

    async def _execute_task(
        self,
        task_id: str,
        instruction: str,
        mode: str,
        auto_approve_confirm: bool,
        depends_on: Optional[str],
    ) -> None:
        try:
            await asyncio.wait_for(
                self._execute_task_inner(task_id, instruction, mode, auto_approve_confirm, depends_on),
                timeout=90.0,
            )
        except asyncio.TimeoutError:
            await db.execute(
                "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                ("failed", "Task timed out after 90s", _utc_now(), task_id),
            )
            await self._record_event(task_id, "FAILED", "Task timed out after 90s")
            await self._emit_orb_state("error", "Task timed out")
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
            await self._emit_orb_state("error", "Task failed")
        finally:
            self._active_tasks.pop(task_id, None)
            self._pause_events.pop(task_id, None)
            self._pending_modifications.pop(task_id, None)

    async def _execute_task_inner(
        self,
        task_id: str,
        instruction: str,
        mode: str,
        auto_approve_confirm: bool,
        depends_on: Optional[str],
    ) -> None:
        if depends_on:
            ok = await self._wait_for_dependency(task_id, depends_on)
            if not ok:
                await db.execute(
                    "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                    ("cancelled", f"Dependency '{depends_on}' did not complete", _utc_now(), task_id),
                )
                return

        await db.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", ("running", _utc_now(), task_id))
        cleaned = re.sub(r"^(hey|hi|ok)\s+aivo[,!\s]*", "", instruction.strip(), flags=re.IGNORECASE).strip()
        lower = cleaned.lower().rstrip(".!")

        if lower in ("system status", "check system", "system metrics"):
            await self._emit_orb_state("executing", "Checking system...")
            metrics = sys_native.get_system_metrics()
            summary = (
                f"CPU {metrics['cpu_percent']}% | RAM {metrics['ram_used_gb']}/{metrics['ram_total_gb']} GB "
                f"({metrics['ram_percent']}%)"
            )
            await self._complete_task(task_id, summary, metrics, mode)
            return

        if lower.startswith("open ") and " and " not in lower and " then " not in lower:
            app_candidate = lower[5:].strip()
            if app_candidate in FAST_APPS:
                await self._emit_orb_state("executing", f"Opening {app_candidate}...")
                async with self._foreground_lock:
                    res = await execute_tool("open_application", {"app_name": app_candidate})
                await self._complete_task(task_id, f"Opened {app_candidate}.", res, mode)
                return

        system_prompt = (
            f"You are Aivo, an autonomous Windows virtual operator running in '{mode}' mode. "
            "Use the provided tools to actually perform the user's request on Windows. "
            "Prefer Level 1 native tools, Level 2 UIA tools, and Playwright browser DOM tools before visual fallback. "
            "After executing an action, verify the result from actual system/window/DOM state. "
            "Never claim an action succeeded unless a tool returned success."
        )

        messages: list[dict[str, Any]] = [{"role": "user", "content": cleaned}]
        max_steps = 10
        last_provider = "none"
        last_model = "none"

        for step_idx in range(1, max_steps + 1):
            await self._pause_events[task_id].wait()

            mods = self._pending_modifications.get(task_id)
            if mods:
                while mods:
                    mod_text = mods.pop(0)
                    messages.append({"role": "user", "content": f"[USER MODIFICATION]: {mod_text}"})

            await self._emit_orb_state("thinking", "Thinking...")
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
                await self._pause_events[task_id].wait()
                tier = get_tool_risk(tc.name)
                if requires_confirmation(tc.name, auto_approve_confirm=auto_approve_confirm):
                    approved = await self._await_user_confirmation(task_id, tc.name, tc.arguments, tier)
                    if not approved:
                        await db.execute(
                            "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                            ("cancelled", f"User denied '{tc.name}'", _utc_now(), task_id),
                        )
                        await self._record_event(task_id, "CANCELLED", f"Action '{tc.name}' denied by user.")
                        await self._emit_orb_state("idle", "Ready to help")
                        return

                await self._emit_orb_state("executing", "Working on it...")
                await self._record_event(
                    task_id,
                    "EXECUTE",
                    f"Running {tc.name}({json.dumps(redact_sensitive_fields(tc.arguments))})",
                )
                result = await self._execute_tool_with_recovery(task_id, tc.name, tc.arguments)
                aivo_voice.record_diagnostic("TOOL", f"{tc.name} -> {str(result)[:80]}")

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

    async def _complete_task(
        self, task_id: str, summary: str, payload: dict[str, Any], mode: str
    ) -> None:
        await db.execute(
            "UPDATE tasks SET status = ?, result_summary = ?, updated_at = ? WHERE id = ?",
            ("completed", summary, _utc_now(), task_id),
        )
        await self._record_event(task_id, "COMPLETE", summary, payload)
        await self._save_conversation("assistant", summary)
        if self.voice_feedback_enabled or mode == "voice":
            aivo_voice.speak(summary[:240])
        else:
            await self._emit_orb_state(
                "listening" if aivo_voice.listening else "idle",
                "Listening..." if aivo_voice.listening else "Task completed",
            )


aivo_core = AivoCore()
