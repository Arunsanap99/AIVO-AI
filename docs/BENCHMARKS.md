# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Target | Measured | Phase | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Full `pytest` Suite (11 tests) | Pass | **11 passed in 10.24s** | 2–5 | Unit + API + DB + mocked 429 fallback |
| Screen Capture Latency (`mss`, full monitor) | < 50–100 ms | **54.11 – 65.86 ms** | 4 | Measured across 3 E2E runs |
| Local OCR Latency (Tesseract, full screen) | < 400 ms (cropped) | **2968 – 3291.6 ms** (full screen) | 4 | Full 1080p capture; use `active_window_only=True` for speed |
| Voice Interruption (Barge-in, SAPI5) | < 250 ms | **0.02 – 0.04 ms** | 5 | Instant `SpVoice.Speak("", 2)` purge |
| Live Gemini Tool Call (`open Chrome`) | - | **10.90 s** (incl. 1.5s window wait) | 2–3 | `gemini-3.5-flash-lite` via WinCreds |
| Live Multi-Step Tool Call (`Notepad` + type) | - | **15.34 s** | 2–3 | Launch + UIA focus + paste |
| Peak VRAM Usage (Phases 2–5) | <= 3.2 GB | **0 MB** (3962 MB free) | 2–5 | Zero resident GPU models |
| Backend Startup Time | < 2.0 s | `PENDING` | 1 | Standalone `uvicorn` timing not isolated yet |
| Idle Background RAM / CPU | < 250 MB / < 2% | `PENDING` | 12 | Measured in Phase 12 |
