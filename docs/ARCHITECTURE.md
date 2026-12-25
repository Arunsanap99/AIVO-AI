# AIVO AI — System Architecture

**Tagline:** Think. Speak. Done.  
**Design Principles:** Free-first, local-first, modular, three-tier execution, single unified AI personality, strict security boundaries.

---

## 1. High-Level Architecture

```text
+-----------------------------------------------------------------------+
|                        AIVO DESKTOP UI (React + TS)                   |
|   Voice Orb | Live Task Timeline | Screen Preview | Settings & Auth   |
+----------------------------------+------------------------------------+
                                   | Local WebSocket / HTTPS (127.0.0.1)
                                   v
+-----------------------------------------------------------------------+
|                       FASTAPI GATEWAY & IPC SERVER                    |
|              Session Token Auth | Event Stream | REST API             |
+----------------------------------+------------------------------------+
                                   |
                                   v
+-----------------------------------------------------------------------+
|                              AIVO CORE                                |
|  Unified Personality | Intent Router | Dynamic Planner | Loop Engine  |
|  Model Router (Gemini -> Groq -> OpenRouter:free -> Ollama Local)     |
|  Task Scheduler (Priority Queue, Foreground Lock, Event Engine)       |
+---+---------------+---------------+---------------+---------------+---+
    |               |               |               |               |
    v               v               v               v               v
+--------+     +---------+     +---------+     +---------+     +---------+
|  AIVO  |     |  AIVO   |     |  AIVO   |     |  AIVO   |     |  AIVO   |
| VOICE  |     | VISION  |     |OPERATOR |     | MEMORY  |     |SECURITY |
+--------+     +---------+     +---------+     +---------+     +---------+
|Gemini  |     |DXcam/MSS|     |L1:Native|     |SQLite   |     |Policy   |
|Live /  |     |OpenCV   |     |L2:UIA/  |     |FAISS    |     |Gate     |
|Whisper |     |Tesseract|     |   DOM   |     |Workflow |     |WinCreds |
|+Kokoro |     |VLM/OCR  |     |L3:Visual|     |Store    |     |AuditLog |
+--------+     +---------+     +---------+     +---------+     +---------+
```

---

## 2. Module Responsibilities

### 2.1 `Aivo Core` (`backend/core/`)
- **Orchestrator Loop:** `UNDERSTAND -> PLAN -> SELECT TOOL -> CHECK PERMISSIONS -> EXECUTE -> OBSERVE -> VERIFY -> CORRECT -> COMPLETE`.
- **Model Router (`model_router/`):**
  1. Tracks per-provider free-tier quotas, RPM/TPM limits, and cooldowns.
  2. Routes tasks by complexity and privacy:
     - *Simple local commands* (open app, volume, file search) -> Local intent parser / small local model (zero cloud tokens).
     - *Complex planning & vision* -> Gemini Free Tier -> Groq Free Tier -> OpenRouter `:free` -> Local Ollama (`3B` quantized).
- **Task Scheduler & Event Engine (`task_scheduler/`, `event_engine/`):**
  - Async task queue with priority, cancellation tokens, pause/resume, and SQLite persistence.
  - **Foreground Resource Lock:** Ensures only one task at a time drives the mouse, keyboard, or active foreground window, while background tasks (downloads, builds, rendering, file monitoring) run concurrently.
  - **Conditional Triggers:** File watchers (`watchdog`), process exit monitors, download completion, and task-dependency DAGs.

### 2.2 `Aivo Operator` (`backend/engines/aivo_operator/`)
Three-tier execution hierarchy (always prefers lowest-numbered, highest-reliability tier):
- **Level 1 — Direct Native Execution:** `pywin32`, `PowerShell`, `subprocess`, `psutil`, `send2trash`, `FFmpeg`, `python-docx`/`openpyxl`/`python-pptx`, `git`.
- **Level 2 — Semantic Application Control:** Windows UI Automation (`pywinauto` UIA backend) and Browser DOM/ARIA (`Playwright`).
- **Level 3 — Visual Computer Control:** Screen capture + OCR/VLM grounding + `pyautogui` mouse/keyboard actions (used only when Level 1 & 2 are unavailable).

### 2.3 `Aivo Vision` (`backend/engines/aivo_vision/`)
- Capture via `DXcam` (with `mss` fallback) supporting DPI scaling and multi-monitor coordinates.
- **Bandwidth & Cost Optimization:** Frame-diffing via OpenCV prevents sending static screens to cloud VLMs; crops active window or relevant region first; runs local `Tesseract` OCR before escalating to cloud Vision.

### 2.4 `Aivo Voice` (`backend/engines/aivo_voice/`)
- Always-listening pipeline with `Silero VAD` + `sounddevice`.
- **Barge-in:** Immediately halts TTS playback on speech detection and feeds new audio to STT.
- **Modes:** Cloud full-duplex (`Gemini Live API`) or offline local fallback (`faster-whisper` + `Kokoro-82M`).

### 2.5 `Aivo Memory` (`backend/memory/`) & `Aivo Intelligence` (`backend/intelligence/`)
- **SQLite:** Tasks, checkpoints, preferences, audit logs, and learned workflows.
- **FAISS + MiniLM:** Semantic retrieval over past successful workflows, professional standards, and user preferences.
- **User Control:** Inspect, edit, export, and delete any stored memory.

### 2.6 `Security` (`backend/security/`)
- Least-privilege tool policy engine (`SAFE`, `CONFIRM`, `RESTRICTED`).
- Sensitive screen/password-field redaction before any cloud VLM call.
- Windows Credential Manager (`keyring` / Win32 CredRead/CredWrite) for API keys.
- Untrusted-data isolation: web pages, documents, and terminal outputs are tagged as untrusted to mitigate prompt injection.
