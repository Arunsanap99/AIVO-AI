# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Target | Measured | Phase | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Full `pytest` Suite (20 tests) | Pass | **20 passed in 19.98s** | 1–7+Orb | All unit, API, DB, voice & recovery tests |
| Desktop UI Production Build (`vite build`) | Pass | **9.51 s** | Orb UI | `253.74 kB` JS (`77.86 kB` gzip) |
| Live Gemini Connection (`gemini-3.5-flash-lite`) | Pass | **4,718.76 ms** | Live API | Model discovery + `OK.` verified |
| Live Groq Connection (`qwen/qwen3.8-27b`) | Pass | **1,443.39 ms** | Live API | Auto-discovered active chat model |
| Live OpenRouter Connection (`prime-intellect/intellect-4:free`) | Pass | **2,368.54 ms** | Live API | Auto-discovered `:free` model |
| Fast Native Command (`open Chrome`) | < 1.0 s | **878.93 ms** | 6 | 0 LLM tokens |
| Region OCR Latency (`Tesseract`, `400x120`) | ~500 ms | **501.21 ms** | 6 | 6.5x faster than full-screen |
| Voice Interruption (Barge-in, SAPI5) | < 250 ms | **0.02 ms** | 5–7 | Instant `SpVoice.Speak("", 2)` purge |
| Peak VRAM Usage | <= 3.2 GB | **0 MB** (3962 MB free) | 1–7+Orb | Zero resident GPU models |
