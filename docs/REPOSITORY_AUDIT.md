# AIVO AI — Mandatory Open-Source Repository Audit

**Date:** 2026-12-26  
**Target Environment:** Windows 11 (HP Victus 15-fa1xxx, Intel i5-12450H, 16 GB RAM, NVIDIA RTX 2050 4 GB VRAM, C: 2.08 GB free / D: 178.37 GB free)  
**Policy:** Free-first, local-first, modular, permissive-license preference, no blind cloning, adapter-based integration.

---

## Executive Summary & Hardware Constraints

Inspection of the local target hardware revealed two decisive engineering constraints:
1. **4 GB VRAM Ceiling (NVIDIA RTX 2050):** Local 7B+ Vision-Language Models (e.g., Qwen2.5-VL-7B) cannot run comfortably alongside STT/TTS/UI models. Therefore, AIVO AI uses **strict lazy-loading and mutual-exclusion GPU scheduling** for lightweight local models (`faster-whisper` small/base, `Kokoro-82M` / `Piper`, `Silero VAD` on CPU) and routes heavy reasoning/vision to **free-tier cloud providers** (Gemini, Groq, OpenRouter `:free`) with local **Ollama** (`3B` Q4_K_M) as offline fallback.
2. **Storage Partitioning:** `C:` has only **2.08 GB** free, whereas `D:` has **178.37 GB** free. All virtual environments, `models/`, HuggingFace/Torch caches, and build artifacts must reside on `D:\AVIO AI`.

---

## 1. Universal Computer Control & GUI Agents

### 1.1 Microsoft UFO (UFO² / UFO³)
- **URL:** https://github.com/microsoft/UFO
- **License:** MIT
- **Maintenance Status:** Active (Microsoft Research)
- **Capabilities:** `HostAgent` + `AppAgent` hierarchy, Windows UI Automation (UIA) + Win32/WinCOM hybrid execution, Picture-in-Picture virtual desktop, action batching, experience retrieval.
- **Dependencies:** `pywinauto`, `pywin32`, `uiautomation`, `pillow`, LLM APIs.
- **Hardware / Windows:** Windows-native; lightweight CPU/RAM; relies on LLM APIs for planning.
- **Security:** Executes arbitrary UI/OS actions; requires strict permission gating before adopting patterns.
- **Decision:** **ADAPT PATTERNS (Selected Conceptually).** Adopt UFO²'s `HostAgent` → `AppAgent` + Hybrid UIA/API-first execution architecture in `Aivo Operator`, rather than importing UFO's full runtime monolith.

### 1.2 Microsoft OmniParser (v2)
- **URL:** https://github.com/microsoft/OmniParser
- **License:** MIT (code + `icon_detect_v3` YOLOv9-E + Florence-2 caption weights; note older `icon_detect` YOLOv8 weights were AGPL-3.0 — **avoid v1/YOLOv8 weights**).
- **Maintenance Status:** Active.
- **Capabilities:** Converts screenshots into structured bounding boxes + functional icon captions.
- **Hardware / Windows:** ~0.8s/frame on RTX 4090; requires ~3–4 GB VRAM + PyTorch/CUDA. Too heavy to keep resident alongside STT/LLM on 4 GB RTX 2050.
- **Decision:** **OPTIONAL / LAZY-LOAD ADAPTER.** Use Windows UIA + Browser DOM first (Level 1 & 2). Load OmniParser v2 (`icon_detect_v3` MIT) lazily only for Level 3 fallback on opaque GUIs, or delegate screenshot grounding to Gemini Vision.

### 1.3 UI-TARS Desktop (`bytedance/UI-TARS-desktop`)
- **URL:** https://github.com/bytedance/UI-TARS-desktop
- **License:** Apache 2.0
- **Maintenance Status:** Active.
- **Capabilities:** Electron/desktop VLM computer-use agent, GUI grounding.
- **Decision:** **REJECTED as runtime** (requires dedicated UI-TARS 7B/72B VLM server, too heavy for 4 GB VRAM). Reference action-space normalization patterns only.

### 1.4 Agent S (`simular-ai/Agent-S`)
- **URL:** https://github.com/simular-ai/Agent-S
- **License:** Apache 2.0
- **Maintenance Status:** Active.
- **Capabilities:** Hierarchical planning, episodic/narrative experience retrieval, error recovery.
- **Decision:** **ADAPT PATTERNS.** Borrow hierarchical planner + experience-retrieval memory schema for `Aivo Core` & `Aivo Memory`.

### 1.5 Open Interpreter (`OpenInterpreter/open-interpreter`)
- **URL:** https://github.com/OpenInterpreter/open-interpreter
- **License:** Apache 2.0
- **Capabilities:** Natural-language-to-code/terminal execution.
- **Security:** High risk if unsandboxed.
- **Decision:** **REJECTED as dependency** (overlapping orchestration with `Aivo Core`). Implement a safer, permission-gated `system_control` & `coding` executor directly.

### 1.6 OpenAdapt (`OpenAdaptAI/OpenAdapt`)
- **URL:** https://github.com/OpenAdaptAI/OpenAdapt
- **License:** MIT
- **Capabilities:** Human demonstration recording (input events + screenshots) and replay.
- **Decision:** **ADAPT PATTERNS.** Implement lightweight, privacy-filtered demonstration recording (excluding password fields) in `intelligence/workflow_learning/`.

### 1.7 Core Windows Automation Libraries
| Repository | License | Decision | Role in AIVO AI |
| :--- | :--- | :--- | :--- |
| `pywinauto` | BSD-3-Clause | **SELECTED** | Level 2 Windows UIA & Win32 semantic control |
| `pywin32` | PSF | **SELECTED** | Level 1 COM, window handles, Credential Manager, Shell |
| `pyautogui` | BSD-3-Clause | **SELECTED** | Level 3 fallback mouse/keyboard input |
| `PowerShell` | MIT | **SELECTED** | Level 1 OS automation, system queries |
| `AutoHotkey` / `Robot Framework` | GPL-2.0 / Apache-2.0 | **REJECTED** | Unnecessary external runtime; Python + `pywinauto`/`pywin32` covers all needs |

---

## 2. Screen Vision & Visual Intelligence

| Repository | License | Decision | Notes |
| :--- | :--- | :--- | :--- |
| `ra1nty/DXcam` | MIT | **SELECTED (Primary)** | Ultra-fast Windows Desktop Duplication API capture |
| `BoboTiG/python-mss` | MIT | **SELECTED (Fallback)** | Reliable multi-monitor capture when DXGI is unavailable |
| `opencv-python` + `Pillow` | Apache-2.0 / HPND | **SELECTED** | Frame diffing, change detection, cropping, resizing |
| `Tesseract` (`pytesseract`) | Apache-2.0 | **SELECTED (Installed)** | Already installed locally (`C:\Program Files\Tesseract-OCR`); zero VRAM |
| `PaddleOCR` | Apache-2.0 | **OPTIONAL** | Better layout/multilingual OCR if needed later |
| `Qwen2.5-VL` / `Florence-2` | Apache-2.0 / MIT | **DEFERRED / LAZY** | 7B Qwen2.5-VL exceeds 4 GB VRAM; use Gemini Vision API or lazy Florence-2 |

---

## 3. Browser Intelligence & Web Automation

| Repository | License | Decision | Notes |
| :--- | :--- | :--- | :--- |
| `microsoft/playwright` | Apache-2.0 | **SELECTED (Core)** | Deterministic DOM/ARIA browser control, downloads, visual testing |
| `browser-use/browser-use` | MIT | **SELECTED (Adapter)** | Autonomous LLM-driven browser agent on top of Playwright |
| `unclecode/crawl4ai` | Apache-2.0 | **SELECTED** | Clean LLM-ready Markdown extraction for research |
| `adbar/trafilatura` + `BeautifulSoup` | Apache-2.0 / MIT | **SELECTED** | Fast static HTML text extraction without launching browser |
| `Selenium` / `Stagehand` / `Scrapy` / `SearXNG` | Various | **REJECTED** | Playwright + `browser-use` + `crawl4ai` covers all requirements without Node/Docker overhead |

---

## 4. Real-Time Voice Intelligence

| Repository | License | Decision | Notes |
| :--- | :--- | :--- | :--- |
| **Gemini Live API** | Google API ToS | **SELECTED (Cloud Primary)** | Native full-duplex audio, barge-in, multilingual (EN/HI/Hinglish/MR) |
| `SYSTRAN/faster-whisper` | MIT | **SELECTED (Local STT)** | `base`/`small` int8 fits easily in <500 MB VRAM or fast CPU |
| `snakers4/silero-vad` | MIT | **SELECTED (VAD)** | Lightweight CPU voice activity detection for barge-in & turn-taking |
| `dscripka/openWakeWord` | Apache-2.0 (code) / CC-BY-NC-SA (default models) | **SELECTED (Optional)** | Use for "Hey Aivo!" wake word; train custom model for commercial distribution |
| `hexgrad/kokoro` / `OHF-Voice/piper1-gpl` | Apache-2.0 / GPL-3.0 | **SELECTED: Kokoro-82M** | **Kokoro-82M** (Apache-2.0) preferred over Piper (GPL-3.0) for permissive licensing |
| `spatialaudio/python-sounddevice` | MIT | **SELECTED** | Low-latency Windows WASAPI audio I/O |
| `pipecat` / `livekit` / `RealtimeSTT` | BSD-2 / Apache-2.0 | **ADAPT / OPTIONAL** | Direct `asyncio` audio pipeline is lighter and avoids heavy transitive deps |

---

## 5. Central AI Brain & Orchestration

| Repository | License | Decision | Notes |
| :--- | :--- | :--- | :--- |
| `google-genai` (Official SDK) | Apache-2.0 | **SELECTED** | Primary Gemini + Gemini Live integration |
| `groq` / `httpx` | Apache-2.0 / BSD-3 | **SELECTED** | Fast free-tier Groq & OpenRouter `:free` + Ollama local REST |
| `pydantic` / `pydantic-ai` | MIT | **SELECTED** | Strict structured tool schemas & validation |
| `modelcontextprotocol/python-sdk` | MIT | **SELECTED** | Standard MCP tool interoperability |
| `APScheduler` | MIT | **SELECTED** | Scheduled & conditional background tasks |
| `langgraph` / `autogen` / `crewai` / `smolagents` | MIT / Apache-2.0 | **REJECTED as core** | Avoid heavy framework lock-in; build clean custom `Aivo Core` state machine |
| `BerriAI/litellm` | MIT (enterprise exceptions) | **REJECTED** | Thin `ModelRouter` with explicit quota/rate-limit tracking is cleaner & lighter |

---

## 6. Coding, Creative, Video, Documents, Memory, System & UI

- **Coding:** Direct `ripgrep` + `tree-sitter` + `git` + `Playwright` + `VS Code` CLI (`code`) rather than bundling `Aider`/`OpenHands` monoliths.
- **Creative:** `Pillow`, `OpenCV`, `rembg` (MIT), Playwright-driven Canva/Figma (authorized sessions). `ComfyUI`/`Diffusers` deferred (4 GB VRAM constraint).
- **Video:** `FFmpeg` (LGPL/GPL CLI), `PySceneDetect` (BSD-3), `auto-editor` (Unlicense), `faster-whisper` (MIT) for subtitles.
- **Documents:** `python-docx` (MIT), `python-pptx` (MIT), `openpyxl` (MIT), `pandas` (BSD-3), `matplotlib` (PSF), `PyMuPDF` (AGPL-3.0 — **NOTE: use `pypdf` BSD-3 + `pdfplumber` MIT instead of PyMuPDF to keep licensing 100% permissive!**).
- **Memory:** `SQLite` (Public Domain) + `FAISS` (MIT) / `sentence-transformers` (Apache-2.0, `all-MiniLM-L6-v2` ~90 MB).
- **System:** `psutil` (BSD-3), `watchdog` (Apache-2.0), `send2trash` (BSD-3), `pyperclip` (BSD-3), `pywakeonlan` (MIT).
- **Desktop UI:** `React` + `TypeScript` + `Tailwind CSS` + `Zustand` + `Lucide` (all MIT) + `FastAPI` (MIT) + `Tauri` (MIT/Apache-2.0, pending Rust toolchain installation; browser-hosted Vite dev mode works immediately during Phase 1).
