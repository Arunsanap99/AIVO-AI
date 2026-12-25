# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Before | After (Phase 7.6) | Target | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Full `pytest` Suite (21 tests) | - | **21 passed in 21.04s** | Pass | Temp redirected to `D:\AVIO AI\.cache\pytest_tmp` |
| Desktop UI Production Build (`vite build`) | - | **16.32 s** | Pass | `256.82 kB` JS (`79.20 kB` gzip) |
| Fast Native Command (`open Chrome`) | `10,898.92 ms` | **837.63 ms** (**13x faster**) | 1–2 s | 0 LLM tokens |
| Barge-In Interruption | - | **0.16 ms** | < 200 ms | 20 ms playback chunks + instant queue flush |
| Gemini Live TTS (`en-in-assistant-4`) | `2,429.43 ms` | **2,396.65 ms** (standalone) | 500–1000 ms | Free tier 20 RPD quota reached during Phase 7.6 multi-turn benchmark; falls back to neural `hi-IN-MadhurNeural` |
| Region OCR Latency (`400x120`) | `3,291.60 ms` | **407.59 ms** (**8x faster**) | ~500 ms | Cropped region OCR |
| Peak VRAM Usage | - | **0 MB** (3962 MB free) | Low | Zero resident GPU models |
