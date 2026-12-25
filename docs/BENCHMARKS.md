# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Before | After (Phase 7.7) | Target | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Hardware Audible Speech Interruption | Not stopping (`tts_level*0.28` blocked speech, no `stream.abort()`) | **6.9 ms** (`resumed_after_interrupt: false`) | < 200 ms | Real audible `MadhurNeural` playback aborted via `sounddevice.OutputStream.abort()` |
| Full `pytest` Suite (21 tests) | - | **21 passed** | Pass | Verified after final edit |
| Desktop UI Production Build (`vite build`) | - | **4.76 s** | Pass | `256.82 kB` JS (`79.20 kB` gzip) |
| Fast Native Command (`open Chrome`) | `10,898.92 ms` | **837.63 ms** (**13x faster**) | 1–2 s | 0 LLM tokens |
| Region OCR Latency (`400x120`) | `3,291.60 ms` | **407.59 ms** (**8x faster**) | ~500 ms | Cropped region OCR |
| Neural Indian TTS (`hi-IN-MadhurNeural`) | - | **2,966.58 ms** (first sentence) | - | Quota-free, consistent male identity |
| Peak VRAM Usage | - | **0 MB** (3962 MB free) | Low | Zero resident GPU models |
