<div align="center">

# AIVO AI

### Autonomous Intelligent Virtual Operator

**Think. Speak. Done.**

A local-first, free-first autonomous Windows AI operator combining **full-duplex multilingual voice**, **RTX 2050 GPU-accelerated speech recognition**, **multi-agent task supervision**, **safe Windows desktop automation**, and an **autonomous full-stack developer engine** — all inside a minimal **Orb-Only desktop interface**.

[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/UI-React%20%2B%20Vite%20%2B%20TS-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![LiveKit](https://img.shields.io/badge/Audio-LiveKit%20WebRTC-FF5A5F)](https://livekit.io/)
[![CUDA](https://img.shields.io/badge/Whisper-RTX%202050%20CUDA-76B900?logo=nvidia&logoColor=white)](https://developer.nvidia.com/cuda-toolkit)
[![Tests](https://img.shields.io/badge/Pytest-46%20passed-22C55E)](#verified-benchmarks)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)](https://www.microsoft.com/windows)

[Quick Start](#quick-start) • [Architecture](#architecture) • [Voice Pipeline](#voice-pipeline) • [Autonomous Engines](#autonomous-engines) • [Benchmarks](#verified-benchmarks) • [Security](#security--storage-safety)

</div>

---

## Why AIVO AI?

Most desktop assistants stop at chatbots or brittle single-command scripts. **AIVO AI** is engineered as a modular Windows operating layer that can:

- **Listen and talk naturally** across **English, Hindi, Hinglish, and Marathi** with instant hardware barge-in (`0.03–10.48 ms`).
- **Switch providers automatically** when rate limits or quotas hit (**Gemini → Groq → OpenRouter → Ollama**) while preserving multi-turn conversation context.
- **Act on Windows safely** — launching and verifying real applications, managing files on approved drives, automating Chromium with Playwright, and gating risky actions behind user confirmation.
- **Plan, build, test, and repair software** through its multi-file full-stack generator, automated Visual QA, and multi-agent supervisor.
- **Stay out of your way** with a clean **Orb-Only UI**; advanced tooling lives inside the collapsible **Workspace Drawer** and **Settings**.

---

## Architecture

```mermaid
flowchart LR
    User["User (Mic / Speaker)"] --> Voice["AivoVoice (VAD, Auto-Gain, Barge-In)"]
    Voice <--> LK["LiveKit WebRTC Bridge"]
    Voice --> STT["STT: Groq Whisper -> CUDA faster-whisper"]
    STT --> Core["AivoCore Orchestrator (Language + Intent + Context)"]
    Core --> Router["ModelRouter (Gemini / Groq / OpenRouter / Ollama)"]
    Core --> Tools["Fast-Path Native Tools & Confirm Gates"]
    Core --> G1["Phase G.1 Full-Stack Engine"]
    Core --> G2["Phase G.2 Windows Desktop Control"]
    Core --> G3["Phase G.3 Multi-Agent Supervisor"]
    Core --> TTS["TTS: Gemini Live Charon -> Indian Male Edge Voices"]
    TTS --> Voice
    Core <--> DB[("SQLite + Voice Prefs + Memory")]
    Core <--> WS["FastAPI + WebSocket /ws/events"]
    WS <--> UI["React + Vite WebGL Orb UI"]
```

---

## Voice Pipeline

| Stage | Primary | Fallback | Highlights |
| --- | --- | --- | --- |
| **Transport** | LiveKit Cloud WebRTC | Direct local audio | Bidirectional mic & TTS tracks, clean task teardown |
| **VAD / Capture** | `sounddevice` (16 kHz mono) | Auto-reconnect | Quiet-mic noise floor (`0.001`), auto-gain up to `10×`, `600 ms` turn endpointing |
| **STT** | Groq `whisper-large-v3-turbo` | Local `faster-whisper` (`base`) | **RTX 2050 CUDA (`float16`)** with CPU (`int8`) fallback; `en`/`hi`/`mr` language guard |
| **Conversation** | Multi-turn `AivoCore` | Same 12-turn history | Voice-developer persona, spoken-friendly answers, zero mid-word cut-offs |
| **TTS** | Gemini Live 1 (`Charon`, male) | Per-language Indian male Edge TTS | `300 s` quota cooldown, 1-ahead sentence prefetch, single-pass PyAV MP3 decode |
| **Interruption** | Hardware stream abort | Generation ID invalidation | Drains playback queue, cancels prefetch, drops stale in-flight LLM replies |

### Consistent Indian Male Voice Routing
Configured and previewable directly inside **Settings → Voice & Audio** (persisted to `backend/database/voice_preferences.json`):

| Language | Default Fallback Voice | Local A/B Sample |
| --- | --- | --- |
| English (`en`) | `en-IN-PrabhatNeural` | `en-IN-PrabhatNeural_english.mp3` |
| Hindi (`hi`) | `hi-IN-MadhurNeural` | `hi-IN-MadhurNeural_hindi.mp3` |
| Hinglish (`hinglish`) | `hi-IN-MadhurNeural` | `hi-IN-MadhurNeural_hinglish.mp3` |
| Marathi (`mr`) | `mr-IN-ManoharNeural` | `mr-IN-ManoharNeural_marathi.mp3` |

---

## Autonomous Engines

| Module | Path | Capabilities |
| --- | --- | --- |
| **Phase G.1 — Full-Stack Engine** | `backend/engines/fullstack/` | Multi-file React + Vite + TS + Node/Express + SQLite generation, auth/CRUD validation, source-level self-correction, clean rebuilds |
| **Phase G.2 — Windows Operator** | `backend/engines/desktop/` | Accessibility/UI Automation-first control, DPI scaling, foreground-window verification, OCR fallback, SQLite action persistence |
| **Phase G.3 — Multi-Agent Workforce** | `backend/engines/workforce/` | DAG dependency scheduler, specialist agents (Research, Developer, Desktop, Tester, Reviewer), exclusive `desktop_ui` locks, bounded retries |
| **Visual QA & Browser** | `backend/engines/visual_qa/`, `browser/` | Playwright Chromium E2E, desktop/tablet/mobile viewport checks, console/network error tracking |
| **Cognitive & Memory** | `backend/engines/cognitive/`, `memory/` | Intent decomposition, bounded replanning, SQLite project memory, knowledge edges, reflections |
| **Developer CLI Controller** | `backend/engines/developer/` | Structured per-binary subcommand allowlist, shell metacharacter blocking, workspace isolation |
| **Documents & Productivity** | `backend/engines/productivity/` | Local document discovery, native PDF text extraction (`pypdf`), safe note creation |

---

## Quick Start

### Prerequisites
- **OS:** Windows 10 / 11 (PowerShell)
- **Python:** `3.12+`
- **Node.js:** `20+` and `npm`
- **Optional GPU acceleration:** NVIDIA GPU with minimal official `nvidia-cublas-cu12` and `nvidia-cuda-runtime-cu12` wheels installed inside `.venv` (avoids the full CUDA Toolkit)

### 1. Clone & Set Up Backend
```powershell
git clone https://github.com/Arunsanap99/AIVO-AI.git
cd AIVO-AI

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

*(Optional)* Enable RTX 2050 CUDA acceleration for `faster-whisper` without installing the full CUDA Toolkit:
```powershell
pip install --no-deps --no-cache-dir nvidia-cublas-cu12 nvidia-cuda-runtime-cu12
```

### 2. Configure API Keys
Copy `.env.example` to `.env` if needed, or add keys inside the running UI (**Settings → AI Providers**), which stores secrets in **Windows Credential Manager**:

| Key | Purpose |
| --- | --- |
| `gemini` | Gemini Live (`Charon` voice) & `gemini-3.5-flash-lite` |
| `groq` | `whisper-large-v3-turbo` STT & `qwen/qwen3.8-27b` fast chat |
| `openrouter` | Free-tier LLM fallback |
| `livekit_url` / `livekit_api_key` / `livekit_api_secret` | Real-time bidirectional WebRTC audio |

### 3. Run Backend & Desktop Orb UI

**Terminal 1 — FastAPI Backend (`:8765`):**
```powershell
.\.venv\Scripts\uvicorn.exe backend.api.main:app --host 127.0.0.1 --port 8765
```

**Terminal 2 — React + Vite Orb UI (`:5173`):**
```powershell
cd apps\desktop
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

Open **`http://127.0.0.1:5173/`** in Chrome. Keep **one** tab open to avoid duplicate WebGL and polling load.

### 4. Run Tests & Production Build
```powershell
# Full backend regression suite (uses tests/conftest.py for deterministic isolation)
.\.venv\Scripts\pytest.exe -q

# Desktop UI production build
cd apps\desktop
npm run build
```

---

## Verified Benchmarks

Measured on reference hardware: **Intel i5-12450H • 16 GB RAM • NVIDIA RTX 2050 (4 GB VRAM) • Windows 11**.

| Metric | Measured Result | Notes |
| --- | ---: | --- |
| Full `pytest` suite | **`46 passed / 18.56 s`** | Exit code `0`, deterministic `TestClient` isolation |
| `faster-whisper base` load (CUDA vs CPU) | **`4,000 ms`** vs `8,748 ms` | **2.2×** faster on RTX 2050 (`float16` vs `int8`) |
| `faster-whisper base` Hindi `8.86 s` warm | **`879.9 ms`** vs `3,975.2 ms` | **4.5×** faster (`305 MiB / 4,096 MiB` VRAM) |
| Hardware barge-in interrupt | **`0.03 – 10.48 ms`** | Immediate stream abort + queue drain |
| Fast-path Windows command (`Notepad kholo`) | **`1,616.9 ms`** | Real `notepad.exe` PID verified |
| Workspace / note / task commands | **`27 – 336 ms`** | Direct native execution |
| Edge TTS warm `first_mp3` p50 (`en`/`hi`/`hinglish`/`mr`) | **`1,062 / 982 / 1,221 / 982 ms`** | PyAV decode p50: **`9.8 – 16.9 ms`** |
| Desktop UI production build | **`268.4 kB`** JS (`81.6 kB` gzip) | Zero TypeScript errors |

---

## Security & Storage Safety

- **Zero secrets in Git:** `.env`, `*.key`, `*.pem`, SQLite databases (`*.db`, `*.db-shm`, `*.db-wal`), models, caches, and build artifacts are excluded via [.gitignore](.gitignore).
- **Credential Manager:** Provider API keys are read from Windows Credential Manager via `backend/security/credentials.py`.
- **Fail-closed authorization:** Guardian, VoiceLock hooks, risk-tiered confirmation gates, audit logging with secret redaction, and a global **Emergency Stop** protect every execution path.
- **Structured CLI policy:** Allowlists approved binaries/subcommands, blocks shell metacharacters and path traversal, and wraps external output as untrusted data.
- **Low-disk protection:** `storage_guard.py` enforces a **`5.0 GB`** minimum free-space threshold on `C:` by default and directs caches, models, temp files, and generated projects to `D:`.

---

## Project Structure

```text
AIVO-AI/
├── apps/desktop/              # React + Vite + TypeScript Orb-Only UI, Settings & Workspace Drawer
├── backend/
│   ├── api/main.py            # FastAPI REST + WebSocket IPC gateway
│   ├── core/
│   │   ├── aivo_core/         # Orchestrator, language/intent routing, tools & confirmation gates
│   │   └── model_router/      # Gemini / Groq / OpenRouter / Ollama fallback router
│   ├── database/              # Async SQLite layer & voice_preferences.json
│   ├── engines/               # Voice, Operator, Vision, Browser, Full-Stack, Desktop, Workforce, Memory
│   └── security/              # Credentials, Guardian, policy, VoiceLock, DPAPI storage guard
├── docs/                      # Architecture, roadmap, benchmarks, open-source registry
├── scripts/                   # Benchmark & verification helpers
├── tests/                     # 46 pytest unit & integration tests
└── third_party_licenses/      # Open-source notices
```

---

## Known Limitations (Honest Status)

- **Physical microphone / speaker human verification:** Automated backend, API, WebSocket, LiveKit, and speaker checks pass; final live human speech and interruption verification requires raising/unmuting the Windows microphone level on quiet Intel SST arrays (`rms ≈ 0.00004` at idle) and speaking to the Orb directly.
- **External free-tier quotas:** Gemini Live free-tier daily quota (`1011`) and intermittent Groq `429` limits trigger automatic cooldown fallback to local CUDA `faster-whisper`, Gemini text, and Indian male Edge TTS voices.
- **Optional Groq Orpheus TTS:** Gated behind `AIVO_ENABLE_GROQ_ORPHEUS=true` until account terms are accepted.
- **Desktop installer packaging (Tauri/MSI):** Deferred while system drive `C:` has `< 5 GB` free space.

---

## Documentation

| Document | Description |
| --- | --- |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | System layers, IPC, and execution flow |
| [DEVELOPMENT_STATE.md](docs/DEVELOPMENT_STATE.md) | Verified phase-by-phase progress |
| [IMPLEMENTATION_ROADMAP.md](docs/IMPLEMENTATION_ROADMAP.md) | Roadmap & remaining commercial milestones |
| [BENCHMARKS.md](docs/BENCHMARKS.md) | Detailed latency & E2E verification evidence |
| [OPEN_SOURCE_REGISTRY.md](docs/OPEN_SOURCE_REGISTRY.md) | Evaluated dependencies & license audit |
| [SECURITY_MODEL.md](docs/SECURITY_MODEL.md) | Permissions, sandboxing, and threat model |
| [PROJECT_STATUS.md](docs/PROJECT_STATUS.md) | Current release readiness summary |
| [THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md) | Third-party attribution & licenses |

## License

Licensed under the terms in [LICENSE](LICENSE). See [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md) for third-party notices.
