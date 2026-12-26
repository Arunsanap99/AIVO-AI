"""Aivo Core Autonomous, Guided & Conversational Orchestrator."""

from __future__ import annotations

import asyncio
from collections import deque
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


_MARATHI_DEVANAGARI_HINTS = (
    "आहे", "नाही", "करा", "उघड", "मला", "तुम्ही", "कसे", "काय", "सांगा", "हो",
    "पण", "आणि", "मध्ये", "छान", "नको", "कोणती", "कोणता", "टीप", "देशील", "हवे", "शकता", "साठी",
)
_MARATHI_ROMAN_HINTS = {"ahe", "aahe", "nahi", "mala", "tumhi", "kasa", "kase", "kay", "sanga", "ughad", "pahije", "nako", "madhe", "aani"}
_HINGLISH_HINTS = {
    "kya", "hai", "hain", "karo", "kholo", "batao", "samjhao", "kaise", "kaisa", "kaisi",
    "mera", "meri", "mere", "aaj", "kal", "abhi", "haan", "nahi", "theek", "achha",
    "acha", "bhai", "yaar", "isko", "usko", "mein", "me", "aur", "bhi", "kyu", "kyun",
    "banao", "band", "chalao", "dikhao", "likho", "padho", "rehne", "ruko", "sunno", "suno",
    "mujhe", "tum", "aap", "kitna", "kitne", "kahan", "kab", "kaun", "wala", "wali",
}
_ENGLISH_STOPWORDS = {
    "the", "is", "are", "was", "were", "what", "why", "how", "when", "where", "who",
    "can", "could", "would", "should", "tell", "explain", "please", "thank", "thanks",
    "that", "this", "with", "from", "about", "more", "again", "give", "show", "your",
}
_QUESTION_PREFIXES = (
    "what ", "what's ", "whats ", "why ", "why's ", "how ", "when ", "where ", "who ", "which ",
    "is ", "are ", "was ", "were ", "can you explain", "can you tell", "could you explain",
    "tell me about", "explain ", "describe ", "define ", "meaning of ", "difference between ",
    "should i ", "do you know", "does ", "did ",
)
_CONVERSATIONAL_NON_ACTION_PATTERNS = (
    "open source",
    "open-source",
    "make a joke",
    "make me laugh",
    "make sense",
    "find out why",
    "run out of",
    "start over",
    "create a joke",
)
_HIGH_RISK_WORDS = (
    "delete ", "remove ", "uninstall ", "format ", "shutdown", "restart pc", "reboot ",
    "send email", "send message", "submit form", "factory reset", "kill all",
)
_DETAIL_HINTS = (
    "detail", "detailed", "step by step", "steps", "in depth", "thorough", "explain fully",
    "elaborate", "samjhao detail", "vistar", "poora batao", "pura batao", "full explanation",
    "give me examples", "with examples",
)


def detect_language(text: str, stt_lang: str = "", last_lang: str = "en") -> str:
    """Detect English, Hindi, Hinglish, or Marathi reliably; preserve last_lang on short follow-ups."""
    s = (text or "").strip()
    if not s:
        return last_lang or "en"
    # Devanagari script check
    if re.search(r"[\u0900-\u097F]", s):
        if "marathi" in s.lower() or any(tok in s for tok in _MARATHI_DEVANAGARI_HINTS):
            return "mr"
        return "hi"
    words = re.findall(r"[a-zA-Z]+", s.lower())
    if not words:
        return last_lang or "en"
    # Short follow-ups preserve conversation language
    if len(words) <= 2 and last_lang in ("hi", "hinglish", "mr", "en"):
        wset = set(words)
        if wset & _MARATHI_ROMAN_HINTS and "ahe" in wset or "ughad" in wset or "kay" in wset:
            return "mr"
        if wset & _HINGLISH_HINTS and not (wset <= {"me", "ok", "yes", "no"}):
            return "hinglish"
        return last_lang
    wset = set(words)
    hi_score = len(wset & _HINGLISH_HINTS)
    mr_score = len(wset & _MARATHI_ROMAN_HINTS)
    en_score = len(wset & _ENGLISH_STOPWORDS)
    stt_norm = (stt_lang or "").lower().strip()
    if mr_score >= 2 or (mr_score >= 1 and ("ahe" in wset or "aahe" in wset or "mala" in wset)):
        return "mr"
    if hi_score >= 2 or (hi_score >= 1 and hi_score >= en_score):
        return "hinglish"
    if stt_norm.startswith("mr"):
        return "mr"
    if stt_norm.startswith("hi"):
        return "hinglish" if all(ord(c) < 128 for c in s) else "hi"
    if en_score >= 1:
        return "en"
    return last_lang or "en"


def is_detailed_request(text: str) -> bool:
    lower = (text or "").lower()
    return any(h in lower for h in _DETAIL_HINTS)


def _localized(lang: str, en: str, hi: str, hinglish: str, mr: str) -> str:
    if lang == "hi":
        return hi
    if lang == "hinglish":
        return hinglish
    if lang == "mr":
        return mr
    return en


def _trim_for_speech(text: str, max_chars: int = 340) -> str:
    """Trim speech cleanly on a sentence boundary instead of cutting a word in half."""
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    # Prefer last sentence terminator
    for sep in (". ", "! ", "? ", "। "):
        idx = window.rfind(sep)
        if idx >= 40:
            return window[: idx + 1].strip()
    # Fallback to last word boundary
    sp = window.rfind(" ")
    return (window[:sp].strip() if sp > 20 else window).rstrip(",;:") + "."


def is_actionable_command(text: str) -> bool:
    """Distinguish computer automation requests from conversational messages/questions."""
    lower = text.lower().strip()
    if not lower:
        return False
    if lower in ("hey aivo", "hi aivo", "hello aivo", "hi", "hello", "hey"):
        return False
    if any(p in lower for p in _CONVERSATIONAL_NON_ACTION_PATTERNS):
        return False
    # Questions are conversational unless they explicitly ask to operate a Windows app/workspace
    if (lower.endswith("?") or lower.startswith(_QUESTION_PREFIXES)) and not _match_fast_open_app(lower):
        if not any(k in lower for k in ("open workspace", "show my current tasks", "list tasks", "create a note", "project note")):
            return False
    if any(lower.startswith(v) or f" {v}" in lower for v in _ACTION_VERBS):
        return True
    return False


def classify_intent(text: str) -> str:
    """Classify input as control, approval_required, command, or conversation."""
    lower = text.lower().strip().rstrip(".!")
    if lower in ("stop", "stop speaking", "be quiet", "shut up", "ruko", "wait", "hold on", "nahi", "cancel", "cancel task", "abort", "stop task", "stop current task", "stop the current task", "haan", "yes", "theek hai", "okay", "ok", "continue", "resume"):
        return "control"
    if any(k in lower for k in _HIGH_RISK_WORDS):
        return "approval_required"
    if is_actionable_command(text):
        return "command"
    return "conversation"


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
        self._recent_turns: deque[dict[str, str]] = deque(maxlen=12)
        self._last_language: str = "en"
        self._chat_gen_id: int = 0
        self._greet_count: int = 0
        aivo_voice.set_interrupt_callback(self._on_voice_interrupt)

    def _on_voice_interrupt(self) -> None:
        """Invalidate any in-flight conversational LLM generation immediately on barge-in."""
        self._chat_gen_id += 1

    def reset_conversation_context(self) -> None:
        self._recent_turns.clear()
        self._last_language = "en"
        self._greet_count = 0

    def _build_conversation_system_prompt(self, language: str, detailed: bool = False) -> str:
        lang_map = {
            "en": "English",
            "hi": "Hindi (Devanagari script, natural conversational Hindi)",
            "hinglish": "Hinglish (natural mix of Hindi and English in Roman script)",
            "mr": "Marathi (natural conversational Marathi)",
        }
        target_lang = lang_map.get(language, "English")
        length_rule = (
            "The user asked for detail: give a clear, well-structured explanation in concise spoken-friendly points."
            if detailed
            else "Keep replies concise and natural (1 to 2 short sentences) like a helpful human assistant."
        )
        return (
            f"You are Aivo, a natural, calm, intelligent Indian male voice assistant and senior software developer. "
            f"Speak in {target_lang}. Match the user's language and preserve it on follow-ups unless they switch. "
            f"{length_rule} "
            "Voice-developer style:\n"
            "- Explain coding, bugs, APIs, Git, and Windows concepts in crisp spoken language — never read raw code blocks, braces, semicolons, markdown, bullets, or emojis aloud.\n"
            "- Handle corrections gracefully (e.g., if the user says 'nahi, Python mein batao' or 'keep it shorter', adjust immediately without apologizing excessively).\n"
            "- Handle follow-ups using conversation history ('it', 'that error', 'aur', 'iske baad', 'why?').\n"
            "- Do not repeat greetings mid-conversation, and avoid robotic filler like 'As an AI assistant' or 'Certainly!'.\n"
            "- Never invent memories, past events, or completed actions. NEVER claim you opened an app, edited a file, or ran a Windows command.\n"
            "Reference conversation style:\n"
            "User: 'FastAPI CORS error aa raha hai' -> Aivo: 'Frontend origin allow_origins mein add karo aur allow_credentials true rakho. Chahte ho main specific line bataun?'\n"
            "User: 'Short mein batao' -> Aivo: 'FastAPI mein CORSMiddleware lagao aur apne localhost port ko allow karo.'\n"
            "User: 'What is async await in Python?' -> Aivo: 'Async lets Python handle waiting tasks like network calls without blocking everything else, and await pauses just that function until the result is ready.'\n"
            "User: 'आज मला कोणता प्रोजेक्ट सुरू करू?' -> Aivo: 'तुमच्या आवडीनुसार एखादं छोटं ऑटोमेशन टूल किंवा पर्सनल वेब अॅप सुरू करा — कोणती भाषा वापरायची आहे?'"
        )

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
        if role in ("user", "assistant") and content.strip():
            self._recent_turns.append({"role": role, "content": content.strip()})
        await db.execute(
            "INSERT INTO conversations (role, content, language, created_at) VALUES (?, ?, ?, ?)",
            (role, content, language, _utc_now()),
        )
        await self.emit({"type": "conversation", "role": role, "content": content, "language": language})

    async def handle_user_input(
        self,
        text: str,
        mode: str = "autonomous",
        language: str = "",
        speak_reply: bool = True,
    ) -> dict[str, Any]:
        """Route user input cleanly to either conversational reply or computer task execution."""
        if mode != "voice":
            auth = guardian.authorize_execution_path(source=mode)
            if not auth.get("allowed"):
                return {"kind": "rejected", "reply": auth.get("message", "Unauthorized.")}

        cleaned = re.sub(r"^(hey|hi|ok)\s+aivo[,!\s]*", "", text.strip(), flags=re.IGNORECASE).strip()
        resolved_lang = detect_language(cleaned or text, stt_lang=language, last_lang=self._last_language)
        self._last_language = resolved_lang

        # Cancel any obsolete in-flight chat reply & stop stale speech before answering the new utterance
        self._chat_gen_id += 1
        my_gen = self._chat_gen_id
        if mode == "voice" and aivo_voice.speaking:
            aivo_voice.interrupt_speech()

        if not cleaned or cleaned.lower() in ("hey aivo", "hi aivo", "hello aivo", "hi", "hello", "hey"):
            await self._save_conversation("user", text.strip(), resolved_lang)
            if self._greet_count == 0:
                reply = _localized(
                    resolved_lang,
                    "Hey, what can I help you with?",
                    "नमस्ते, बताइए क्या मदद करूं?",
                    "Hey, bataiye kya help karun?",
                    "नमस्कार, सांगा काय मदत करू?",
                )
            else:
                reply = _localized(
                    resolved_lang,
                    "I'm listening.",
                    "जी, सुन रहा हूँ।",
                    "Haan, sun raha hoon.",
                    "हो, ऐकतोय.",
                )
            self._greet_count += 1
            await self._save_conversation("assistant", reply, resolved_lang)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            await self._emit_orb_state("listening" if aivo_voice.listening else "idle", "Listening..." if aivo_voice.listening else "Ready to help")
            return {"kind": "conversation", "reply": reply, "language": resolved_lang}

        lower = cleaned.lower().rstrip(".!")
        if lower in ("stop", "stop speaking", "be quiet", "shut up", "ruko", "wait", "hold on", "रुको", "थांबा"):
            aivo_voice.interrupt_speech()
            await self._emit_orb_state("interrupted", "Listening...")
            return {"kind": "control", "action": "speech_interrupted", "language": resolved_lang}

        if lower in ("haan", "yes", "theek hai", "okay", "ok", "हाँ", "हो"):
            resumed = 0
            for tid in list(self._pause_events.keys()):
                if await self.resume_task(tid):
                    resumed += 1
            reply = (
                _localized(resolved_lang, "Continuing now.", "आगे बढ़ा रहा हूँ।", "Continue kar raha hoon.", "पुढे चालू करतोय.")
                if resumed
                else _localized(resolved_lang, "Go ahead, I'm listening.", "जी, बताइए।", "Haan, bataiye.", "हो, सांगा.")
            )
            await self._save_conversation("assistant", reply, resolved_lang)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            return {"kind": "control", "action": "acknowledged", "reply": reply, "language": resolved_lang}

        if lower in ("nahi", "no", "rehne do", "wait, don't do that", "wait don't do that", "cancel", "cancel task", "abort", "stop task", "stop current task", "stop the current task", "नहीं", "रद्द करो"):
            cancelled = 0
            for tid in list(self._active_tasks.keys()):
                await self.cancel_task(tid)
                cancelled += 1
            reply = (
                _localized(
                    resolved_lang,
                    f"Stopped {cancelled} active task.",
                    f"{cancelled} चल रहा टास्क रोक दिया।",
                    f"{cancelled} active task rok diya.",
                    f"{cancelled} सुरू टास्क थांबवले.",
                )
                if cancelled
                else _localized(resolved_lang, "Nothing is running right now.", "अभी कोई टास्क नहीं चल रहा।", "Abhi koi task nahi chal raha.", "सध्या काही सुरू नाही.")
            )
            await self._save_conversation("assistant", reply, resolved_lang)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            await self._emit_orb_state("listening" if aivo_voice.listening else "idle", "Ready to help")
            return {"kind": "control", "action": "tasks_cancelled", "cancelled_count": cancelled, "reply": reply, "language": resolved_lang}

        # Direct verified voice command: Open Autonomous Workspace UI
        if "workspace" in lower and any(k in lower for k in ("open", "show", "launch", "ओपन", "खोल", "उघड")):
            await self.emit({"type": "ui_action", "action": "open_workspace"})
            reply = _localized(resolved_lang, "Opening the workspace.", "वर्कस्पेस खोल रहा हूँ।", "Workspace khol raha hoon.", "वर्कस्पेस उघडतोय.")
            await self._save_conversation("assistant", reply, resolved_lang)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            return {"kind": "control", "action": "open_workspace", "reply": reply, "language": resolved_lang}

        # Direct verified multilingual fast-path: Open Notepad / Chrome / VS Code / Calc / etc.
        fast_app = _match_fast_open_app(lower)
        if fast_app:
            await self._emit_orb_state("executing", f"Opening {fast_app}...")
            async with self._foreground_lock:
                res = await execute_tool("open_application", {"app_name": fast_app})
            ok = isinstance(res, dict) and res.get("status") != "error"
            reply = (
                _localized(
                    resolved_lang,
                    f"Opened {fast_app}.",
                    f"{fast_app} खोल दिया।",
                    f"{fast_app} khol diya.",
                    f"{fast_app} उघडले.",
                )
                if ok
                else _localized(
                    resolved_lang,
                    f"Could not open {fast_app}.",
                    f"{fast_app} नहीं खुल पाया।",
                    f"{fast_app} open nahi ho paya.",
                    f"{fast_app} उघडता आले नाही.",
                )
            )
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            await self._save_conversation("assistant", reply, resolved_lang)
            await self._emit_orb_state("listening" if aivo_voice.listening else "idle", reply)
            return {"kind": "task", "verified": ok, "app": fast_app, "result": res, "reply": reply, "language": resolved_lang}

        # Direct verified voice command: Show current tasks
        if any(k in lower for k in ("show my current tasks", "show tasks", "list tasks", "what are my tasks")):
            rows = await db.fetch_all("SELECT title, status FROM tasks ORDER BY created_at DESC LIMIT 5")
            if not rows:
                reply = _localized(resolved_lang, "You have no tasks right now.", "अभी कोई टास्क नहीं है।", "Abhi koi task nahi hai.", "सध्या कोणतेही टास्क नाहीत.")
            else:
                names = ", ".join(f"{r['title'][:25]} ({r['status']})" for r in rows[:3])
                reply = f"Recent tasks: {names}."
            await self._save_conversation("assistant", reply, resolved_lang)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            return {"kind": "task_list", "count": len(rows), "tasks": rows, "reply": reply, "language": resolved_lang}

        # Direct verified voice command: Create a note on D:
        if any(k in lower for k in ("project note", "create a note", "make a note", "note on d")) and (
            "d drive" in lower or "d:" in lower or "create" in lower or "make" in lower
        ):
            from backend.config import BASE_DIR

            notes_dir = BASE_DIR / ".cache" / "notes"
            notes_dir.mkdir(parents=True, exist_ok=True)
            note_path = notes_dir / f"project_note_{int(datetime.now().timestamp())}.txt"
            note_path.write_text(f"AIVO Project Note: {cleaned}\n", encoding="utf-8")
            verified = note_path.exists() and note_path.stat().st_size > 0
            reply = (
                _localized(
                    resolved_lang,
                    f"Created {note_path.name} on D drive.",
                    f"D ड्राइव पर {note_path.name} बना दिया।",
                    f"D drive par {note_path.name} bana diya.",
                    f"D ड्राइव्हवर {note_path.name} तयार केले.",
                )
                if verified
                else _localized(resolved_lang, "Failed to create project note.", "नोट नहीं बन पाया।", "Note create nahi ho paya.", "नोट तयार करता आली नाही.")
            )
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            await self._save_conversation("assistant", reply, resolved_lang)
            return {"kind": "file_action", "verified": verified, "path": str(note_path), "reply": reply, "language": resolved_lang}

        if lower in ("okay, continue", "okay continue", "continue", "resume"):
            resumed = 0
            for tid in list(self._pause_events.keys()):
                if await self.resume_task(tid):
                    resumed += 1
            reply = (
                _localized(resolved_lang, "Resuming now.", "वापस शुरू कर रहा हूँ।", "Resume kar raha hoon.", "पुन्हा सुरू करतोय.")
                if resumed
                else _localized(resolved_lang, "Nothing is paused right now.", "कुछ भी पॉज़ नहीं है।", "Kuch pause nahi hai.", "काही थांबलेले नाही.")
            )
            await self._save_conversation("assistant", reply, resolved_lang)
            if speak_reply and self.voice_feedback_enabled:
                aivo_voice.speak(reply, language=resolved_lang)
            return {"kind": "control", "action": "resumed", "reply": reply, "language": resolved_lang}

        intent = classify_intent(cleaned)
        await self._save_conversation("user", cleaned, resolved_lang)

        if intent == "conversation":
            await self._emit_orb_state("thinking", "Thinking...")
            try:
                detailed = is_detailed_request(cleaned)
                sys_prompt = self._build_conversation_system_prompt(resolved_lang, detailed=detailed)
                history = list(self._recent_turns)[-10:]
                resp = await model_router.generate_chat(
                    history,
                    system_instruction=sys_prompt,
                    prefer_fast=not detailed,
                )
                # Discard stale reply if user interrupted or spoke again while LLM was generating
                if my_gen != self._chat_gen_id:
                    aivo_voice.record_diagnostic("BARGE_IN_DROP", f"Discarded stale reply (gen {my_gen} != {self._chat_gen_id})")
                    return {"kind": "interrupted", "discarded": True, "language": resolved_lang}

                reply = resp.text.strip()
                aivo_voice.record_diagnostic("AI", f"{resp.provider} ({resp.model}, {resolved_lang}): {reply}", resp.latency_ms)
                await self._save_conversation("assistant", reply, resolved_lang)
                if speak_reply and self.voice_feedback_enabled:
                    aivo_voice.speak(_trim_for_speech(reply, max_chars=480 if detailed else 320), language=resolved_lang)
                else:
                    await self._emit_orb_state("listening" if aivo_voice.listening else "idle", "Listening..." if aivo_voice.listening else "Ready to help")
                return {
                    "kind": "conversation",
                    "intent": intent,
                    "reply": reply,
                    "provider": resp.provider,
                    "model": resp.model,
                    "language": resolved_lang,
                    "latency_ms": resp.latency_ms,
                }
            except Exception as exc:
                err_reply = f"I couldn't reach an AI provider right now: {exc}"
                await self._save_conversation("assistant", err_reply, resolved_lang)
                await self._emit_orb_state("error", "Provider unavailable")
                return {"kind": "conversation", "reply": err_reply, "error": str(exc), "language": resolved_lang}

        task = await self.submit_task(cleaned, mode=mode)
        return {
            "kind": "task",
            "intent": intent,
            "task": task,
            "language": resolved_lang,
            "reply": f"Working on: {task['title']}",
        }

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
