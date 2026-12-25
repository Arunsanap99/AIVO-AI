# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Before | After (Phase 7.5) | Target | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Fast Native Command (`open Chrome`) | `10,898.92 ms` | **837.63 ms** (**13x faster**) | 1–2 s | 0 LLM tokens |
| Barge-In Interruption | - | **0.16 ms** | < 200 ms | Instant audio queue flush |
| Gemini Live TTS (`en-in-assistant-4`) | `2,429.43 ms` | **2,396.65 ms** (standalone) / **0 ms WS handshake** (active session reuse) | - | Persistent `genai.Client` + `_live_session` reuse |
| Region OCR Latency (`400x120`) | `3,291.60 ms` (full screen) | **407.59 ms** (**8x faster**) | ~500 ms | Cropped region OCR |
| Desktop UI Production Build (`vite build`) | - | **4.38 s** | Pass | `256.82 kB` JS (`79.20 kB` gzip) |
| Full `pytest` Suite (21 tests) | - | **21 passed in 20.29s** | Pass | Verified in Phase 7.5 |
| System Footprint | - | **CPU 17.7% \| RAM 71.6% \| VRAM 0 MB** | Low | Adaptive 30 FPS idle / 60 FPS active WebGL Orb |
