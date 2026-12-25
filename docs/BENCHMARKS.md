# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Target | Measured | Phase | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Full `pytest` Suite (16 tests) | Pass | **16 passed in 16.46s** | 1–7 | Zero warnings |
| Fast Native Command (`open Chrome`) | < 1.0 s | **878.93 ms** | 6 | Down from 10,898.92 ms (**12.4x faster**, 0 LLM tokens) |
| Live Multi-Step Tool Call (`Notepad` + type) | - | **7,786.78 ms** | 6 | Down from 15,338.74 ms |
| Screen Capture Latency (`mss`, full monitor) | < 100 ms | **54.11 – 65.86 ms** | 4 | Measured across E2E runs |
| Region OCR Latency (`Tesseract`, `400x120`) | ~500 ms | **501.21 ms** | 6 | Down from 3,291.60 ms full-screen (**6.5x faster**) |
| Playwright Multi-Step Web Interaction | - | **3,193.55 ms** | 7 | `example.com` -> DOM inspect -> click -> `iana.org` |
| Voice Interruption (Barge-in, SAPI5) | < 250 ms | **0.02 ms** | 5–6 | Instant `SpVoice.Speak("", 2)` purge |
| Peak VRAM Usage (Phases 1–7) | <= 3.2 GB | **0 MB** (3962 MB free) | 1–7 | Zero resident GPU models |
| Desktop UI Production Build (`vite build`) | Pass | **4.60 s** | 1–7 | 0 vulnerabilities |
