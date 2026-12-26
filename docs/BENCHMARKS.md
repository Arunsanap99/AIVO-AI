# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)  
**Disk Status:** `C:` **0.54 GB free (CRITICAL)** | `D:` **170.32 GB free**

> Only measured values are recorded here. Unmeasured or human-dependent metrics remain `PENDING`.

| Metric | Measured Value | Target | Notes |
| :--- | :--- | :--- | :--- |
| Hardware Audible Speech Interruption | **10.91 ms** (`resumed_after_interrupt: false`) | < 200 ms | `scripts/test_real_barge_in.py` (prior: 6.9 ms) |
| LiveKit Cloud Connect + Dual Track Publish | **2,546.96 ms** | < 5 s | `aivo-mic` (16 kHz) + `aivo-tts` (24 kHz) |
| Groq Whisper STT (`whisper-large-v3-turbo`) | **1,243.96 ms** | < 2 s | Live API auth + response verified |
| Neural Indian TTS (`hi-IN-MadhurNeural`) | **2,565.56 ms** (first sentence) | - | Quota-free, consistent male identity |
| Desktop UI Production Build (`vite build`) | **13.79 s** | Pass | `257.47 kB` JS (`79.32 kB` gzip) |
| Fast Native Command (`open Chrome`) | **837.63 ms** | 1–2 s | Phase 7.5 baseline; 0 LLM tokens |
| Region OCR Latency (`400x120`) | **407.59 ms** | ~500 ms | Phase 7.5 baseline |
| Peak VRAM Usage (All Current Modules) | **0 MB** | Low | Zero resident GPU models |
| Physical Mic Multilingual Conversation | **PENDING** | Pass | Requires human speaker |
| Neural ASV / Anti-Spoofing (ONNX) | **PENDING** | Pass | Plug-in hooks ready; weights not yet downloaded |
