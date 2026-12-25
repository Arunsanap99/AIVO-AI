# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Target | Measured | Phase | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Full `pytest` Suite (20 tests) | Pass | **20 passed in 23.54s** | Final | All unit, API, DB, voice & recovery tests |
| Desktop UI Production Build (`vite build`) | Pass | **10.55 s** | Orb-Only UI | `251.58 kB` JS (`77.43 kB` gzip) |
| Fast Native Command (`open Chrome`) | < 1.0 s | **942.65 ms** | E2E | 0 LLM tokens |
| Multi-Step Notepad + UIA Typing | - | **8,168.14 ms** | E2E | Live Gemini + UIA |
| Playwright Multi-Step Web Interaction | - | **7,744.51 ms** | E2E | `example.com` -> `iana.org` |
| Region OCR Latency (`Tesseract`, `400x120`) | ~500 ms | **407.59 ms** | E2E | 8x faster than full-screen |
| Voice Interruption (Barge-in) | < 250 ms | **0.06 ms** | E2E | Instant PCM/SAPI5 purge |
| Live Gemini / Groq / OpenRouter | Pass | **4,718 / 1,443 / 2,368 ms** | Live API | All 3 providers verified with model discovery |
| Peak VRAM Usage | <= 3.2 GB | **0 MB** (3962 MB free) | Final | Zero resident GPU models |
