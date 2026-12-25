# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)

> Only measured, post-implementation values are recorded here. Unmeasured metrics remain `PENDING`.

| Metric | Target | Measured | Phase | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Backend Startup Time | < 2.0 s | `PENDING` | 1 | Measured in Phase 1 |
| Local Command Latency (no LLM) | < 200 ms | `PENDING` | 3 | App launch / volume |
| Screen Capture Latency (`mss`/`DXcam`) | < 50 ms | `PENDING` | 4 | 1080p active monitor |
| Local OCR Latency (Tesseract) | < 400 ms | `PENDING` | 4 | Cropped region |
| Voice Interruption (Barge-in) Latency | < 250 ms | `PENDING` | 5 | VAD -> TTS stop |
| Idle Background RAM / CPU | < 250 MB / < 2% | `PENDING` | 12 | Minimized tray state |
| Peak VRAM Usage | <= 3.2 GB | `PENDING` | 5 | Hard cap for 4 GB RTX 2050 |
