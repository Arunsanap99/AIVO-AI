# AIVO AI — Dependency Matrix & Environment Audit

## 1. Local Environment Audit (Measured 2026-12-26)

| Component | Detected Value | Status | Notes |
| :--- | :--- | :--- | :--- |
| **OS / Hardware** | HP Victus 15-fa1xxx, i5-12450H (8C/12T), 16 GB RAM | Verified | Target hardware confirmed |
| **GPU** | NVIDIA GeForce RTX 2050 (4096 MiB VRAM, Driver 610.91) + Intel UHD | Verified | Strict 4 GB VRAM budget; lazy model loading required |
| **Disk** | `C:` 2.08 GB free / `D:` 178.37 GB free | **CRITICAL** | All venvs, caches, and models MUST live on `D:\AVIO AI` |
| **Python** | 3.12.10 | Ready | Use `D:\AVIO AI\.venv` |
| **Node.js / npm** | v26.13.1 / 11.6.2 | Ready | Ready for React/TypeScript/Vite UI |
| **Git** | 2.48.1.windows.1 | Ready | Monorepo & phase checkpoints |
| **WebView2** | 159.0.4402.78 | Ready | Required by Tauri on Windows |
| **Tesseract OCR** | `C:\Program Files\Tesseract-OCR\tesseract.exe` | Ready | Local zero-VRAM OCR |
| **VS Code** | Installed | Ready | Target for coding workflows |
| **Rust / Cargo** | NOT FOUND | Missing | Needed only for Tauri native binary (`Aivo.exe`); install on `D:` |
| **FFmpeg** | NOT FOUND | Missing | Needed in Phase 9 for video/audio processing |
| **Ollama** | NOT FOUND | Missing | Optional local LLM fallback (Phase 2) |

---

## 2. Python Backend Dependencies (Pinned Compatible Ranges)

| Package | Version Pin | License | Phase | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| `fastapi` | `>=0.115.0,<1.0.0` | MIT | 1 | Local REST + WebSocket IPC gateway |
| `uvicorn[standard]` | `>=0.32.0,<1.0.0` | BSD-3 | 1 | ASGI server |
| `pydantic` | `>=2.9.0,<3.0.0` | MIT | 1 | Data & tool schema validation |
| `pydantic-settings` | `>=2.5.0,<3.0.0` | MIT | 1 | Environment & config management |
| `httpx` | `>=0.27.0,<1.0.0` | BSD-3 | 1 | Async HTTP client (Groq, OpenRouter, Ollama) |
| `aiosqlite` | `>=0.20.0,<1.0.0` | MIT | 1 | Async SQLite persistence |
| `keyring` | `>=25.5.0,<26.0.0` | MIT | 1 | Windows Credential Manager integration |
| `google-genai` | `>=1.0.0` | Apache-2.0 | 2 | Official Gemini & Gemini Live SDK |
| `groq` | `>=0.11.0,<1.0.0` | Apache-2.0 | 2 | Groq free-tier inference |
| `mcp` | `>=1.2.0,<2.0.0` | MIT | 2 | Model Context Protocol SDK |
| `psutil` | `>=6.0.0,<7.0.0` | BSD-3 | 3 | Process, CPU, RAM, disk monitoring |
| `pywin32` | `>=308` | PSF | 3 | Win32 APIs, COM, Shell |
| `pywinauto` | `>=0.6.8,<1.0.0` | BSD-3 | 3 | Windows UI Automation (UIA) |
| `pyautogui` | `>=0.9.54,<1.0.0` | BSD-3 | 3 | Level 3 mouse/keyboard fallback |
| `send2trash` | `>=1.8.3,<2.0.0` | BSD-3 | 3 | Safe Recycle Bin deletion |
| `pyperclip` | `>=1.9.0,<2.0.0` | BSD-3 | 3 | Clipboard operations |
| `mss` | `>=9.0.1,<11.0.0` | MIT | 4 | Fast multi-monitor screen capture |
| `dxcam` | `>=0.0.5` | MIT | 4 | High-FPS Windows Desktop Duplication capture |
| `pillow` | `>=10.4.0,<12.0.0` | HPND | 4 | Image processing |
| `opencv-python-headless` | `>=4.10.0,<5.0.0` | Apache-2.0 | 4 | Frame diffing & region analysis |
| `pytesseract` | `>=0.3.13,<1.0.0` | Apache-2.0 | 4 | Local Tesseract OCR wrapper |
| `faster-whisper` | `>=1.1.0,<2.0.0` | MIT | 5 | Offline STT |
| `sounddevice` | `>=0.5.0,<1.0.0` | MIT | 5 | Windows WASAPI audio streaming |
| `playwright` | `>=1.48.0,<2.0.0` | Apache-2.0 | 7 | Browser DOM automation |
| `trafilatura` | `>=1.12.0,<3.0.0` | Apache-2.0 | 7 | Fast web text extraction |
| `python-docx` | `>=1.1.2,<2.0.0` | MIT | 10 | Word document generation |
| `python-pptx` | `>=1.0.2,<2.0.0` | MIT | 10 | PowerPoint generation |
| `openpyxl` | `>=3.1.5,<4.0.0` | MIT | 10 | Excel workbook + formulas |
| `watchdog` | `>=5.0.0,<7.0.0` | Apache-2.0 | 12 | File-event conditional triggers |
| `pytest` / `pytest-asyncio` | `>=8.3.0` | MIT | 1 | Automated testing |

---

## 3. Known Conflict & Mitigation Notes

- **`pywinauto` + `comtypes` + `asyncio`:** `pywinauto` uses Windows COM STA; all UIA calls MUST run in a dedicated single-threaded executor (`ThreadPoolExecutor(max_workers=1)`) to prevent COM threading errors.
- **`PyMuPDF` License:** AGPL-3.0; replaced with `pypdf` (BSD-3) + `pdfplumber` (MIT) to maintain a permissive license profile.
- **4 GB VRAM Contention:** Never load `faster-whisper` and local VLM/LLM weights simultaneously on CUDA; enforce a `GPUResourceManager` lock.
