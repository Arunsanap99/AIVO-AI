# AIVO AI — Autonomous Intelligent Virtual Operator

**Think. Speak. Done.**

AIVO AI is a free-first, local-first, modular autonomous Windows AI assistant built around a minimal **Orb-Only desktop interface**, full-duplex multilingual voice interaction (**English, Hindi, Hinglish, and Marathi**), multi-agent task orchestration, safe Windows desktop control, and autonomous full-stack development.

---

## Key Capabilities

### 1. Real-Time Multilingual Voice Pipeline
- **Full-duplex listening & instant barge-in** (`<15 ms` hardware stream abort, stale LLM reply drop guard, 1-ahead sentence prefetch).
- **STT (Speech-to-Text):** Groq `whisper-large-v3-turbo` with automatic cooldown fallback to local **`faster-whisper` (`base`)** — **RTX 2050 CUDA (`float16`)** accelerated when cuBLAS is installed, with automatic CPU (`int8`) fallback.
- **Language & VAD:** Quiet-mic auto-gain, 600 ms turn-taking endpointing, `en`/`hi`/`mr` language guard against foreign-language hallucinations, and self-echo rejection.
- **Consistent Indian Male Voice Routing:**
  - **Primary:** Gemini Live 1 Native Audio (`Charon`, Indian male, 24 kHz PCM) with quota cooldown.
  - **Per-language fallback** (configurable in Settings → Voice & Audio):
    - **English (`en`)** → `en-IN-PrabhatNeural`
    - **Hindi (`hi`) & Hinglish (`hinglish`)** → `hi-IN-MadhurNeural`
    - **Marathi (`mr`)** → `mr-IN-ManoharNeural`
  - Includes local A/B `.mp3` sample playback inside Settings so you can compare voices directly.
- **LiveKit Bridge:** Bidirectional room transport with published mic & TTS audio tracks and clean task teardown.

### 2. Multi-Turn Voice-Developer Conversation
- Bounded 12-turn short-term conversation context preserved across provider fallback (**Gemini → Groq → OpenRouter → Ollama**).
- Distinguishes **conversation / questions**, **control**, **commands**, and **approval-required** actions.
- Spoken-friendly coding/debugging guidance (no raw markdown, braces, or emojis read aloud) with persistent language switching across follow-ups.

### 3. Autonomous Execution Engines
- **Phase G.1 — Autonomous Full-Stack Engine:** Multi-file React + Vite + TypeScript + Node/Express + SQLite project generation, dependency install, build, API & Playwright Chromium E2E verification, Visual QA, and source-level self-correction.
- **Phase G.2 — Universal Windows Desktop Control:** Accessibility/UI Automation-first control with DPI scaling, foreground window verification, workspace sandboxing, OCR fallback, and SQLite task persistence.
- **Phase G.3 — Multi-Agent Supervisor Workforce:** DAG dependency scheduler, specialist agents (Research, Developer, Desktop Operator, Tester, Reviewer), exclusive `desktop_ui` locks, bounded retries, and approval gates.
- **Workspace Drawer:** Accessible from the Orb UI without cluttering the primary voice screen.

### 4. Security & Resource Protection
- **Windows Credential Manager** stores API keys securely (never hardcoded or committed).
- **Guardian & VoiceLock:** Fail-closed authorization hooks, risk-tiered confirmation gates, audit logging with secret redaction, and Emergency Stop.
- **Storage Guard:** Protects low-space `C:` drives (`min_c_gb=5.0` default); routes caches, models, temp files, and generated projects to `D:`.

---

## Project Structure

```text
apps/
  desktop/              # React + Vite + TypeScript + Tailwind Orb-Only UI & Settings
backend/
  api/                  # FastAPI gateway & WebSocket /ws/events server
  core/
    aivo_core/          # Orchestrator, intent routing, tools, confirmations
    model_router/       # Gemini / Groq / OpenRouter / Ollama fallback router
  database/             # Async SQLite persistence & voice_preferences.json
  engines/
    aivo_voice/         # Full-duplex voice, CUDA Whisper, LiveKit, Edge TTS
    aivo_operator/      # Windows operator
    aivo_vision/        # Screen capture & OCR
    browser/            # Playwright Chromium automation
    cognitive/          # Task planner
    connect/            # Remote companion APIs
    desktop/            # Phase G.2 Windows control & policy
    developer/          # Structured-policy CLI controller
    fullstack/          # Phase G.1 full-stack generator & runner
    memory/             # Project memory & knowledge graph
    productivity/       # Document discovery & PDF extraction
    system_control/     # Native Windows APIs & metrics
    visual_qa/          # Automated multi-viewport Visual QA
    workforce/          # Phase G.3 multi-agent supervisor & skill factory
  security/             # Credentials, Guardian, policy, VoiceLock, DPAPI storage guard
docs/                   # Architecture, roadmap, benchmarks, open-source registry
tests/                  # Pytest unit & integration suites
```

---

## Quick Start (Windows Development)

### Prerequisites
- Windows 10/11 (PowerShell)
- Python **3.12+**
- Node.js **20+** & npm
- Optional: NVIDIA GPU + minimal `nvidia-cublas-cu12` / `nvidia-cuda-runtime-cu12` wheels for CUDA-accelerated `faster-whisper`

### 1. Backend Setup
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```
Copy `.env.example` to `.env` if needed, or store API keys securely via **Settings → AI Providers** (saved in Windows Credential Manager):
- `gemini` (Gemini Live / `gemini-3.5-flash-lite`)
- `groq` (`whisper-large-v3-turbo` STT + `qwen/qwen3.8-27b` fast chat)
- `openrouter` (free-tier fallback)
- `livekit_url`, `livekit_api_key`, `livekit_api_secret`

Start the FastAPI gateway:
```powershell
.\.venv\Scripts\uvicorn.exe backend.api.main:app --host 127.0.0.1 --port 8765
```

### 2. Desktop Orb UI
```powershell
cd apps\desktop
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```
Open `http://127.0.0.1:5173/` in Chrome. Keep **one** tab open to avoid duplicate WebGL/polling load.

### 3. Run Tests
```powershell
.\.venv\Scripts\pytest.exe -q
```
Production frontend build:
```powershell
cd apps\desktop
npm run build
```

---

## Measured Benchmarks (Reference Hardware: i5-12450H, 16 GB RAM, RTX 2050 4 GB)

| Component | Measured Result |
| --- | --- |
| `pytest` full suite | **`46 passed in 18.56s`** (`EXIT=0`) |
| RTX 2050 CUDA `faster-whisper base` (`float16`, Hindi `8.86 s`) | **`879.9 ms`** warm (`4.5×` faster than CPU `3,975.2 ms`, **`305 MiB / 4,096 MiB`** VRAM) |
| Hardware barge-in interrupt | **`0.03 – 10.48 ms`** |
| Fast-path Windows command (`Notepad kholo`) | **`1,616.9 ms`** (real `notepad.exe` verified) |
| Workspace / note / task commands | **`27 – 336 ms`** |
| Edge TTS warm `first_mp3` p50 (`en` / `hi` / `hinglish` / `mr`) | **`1,062 ms` / `982 ms` / `1,221 ms` / `982 ms`** |
| Edge TTS PyAV decode p50 | **`9.8 – 16.9 ms`** |

---

## Current Known Limitations
- **Physical microphone / speaker human verification:** Requires raising/unmuting the Windows microphone level on quiet Intel SST arrays and speaking directly to the Orb for final acceptance.
- **Provider quotas:** Gemini Live free-tier daily quota (`1011`) and intermittent Groq `429` limits trigger automatic cooldown fallback to local `faster-whisper`, Gemini text, and Indian male Edge TTS voices.
- **Groq Orpheus TTS:** Disabled unless explicitly authorized via `AIVO_ENABLE_GROQ_ORPHEUS=true`.
- **Desktop installer packaging (Tauri/MSI):** Deferred when system drive `C:` has `< 5 GB` free space.

---

## Documentation
- [Architecture](docs/ARCHITECTURE.md)
- [Development State](docs/DEVELOPMENT_STATE.md)
- [Implementation Roadmap](docs/IMPLEMENTATION_ROADMAP.md)
- [Benchmarks](docs/BENCHMARKS.md)
- [Open-Source Registry](docs/OPEN_SOURCE_REGISTRY.md)
- [Security Model](docs/SECURITY_MODEL.md)
- [Project Status](docs/PROJECT_STATUS.md)

## License
See [LICENSE](LICENSE) and [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md).
