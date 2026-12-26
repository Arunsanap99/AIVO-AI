# AIVO AI — Benchmarks & Performance Log

**Target Hardware:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)  
**Disk Status:** `C:` **0.52 GB free (CRITICAL)** | `D:` **170.30 GB free**

| Metric | Measured Value | Target | Notes |
| :--- | :--- | :--- | :--- |
| Hardware Audible Speech Interruption | **10.91 ms** (`resumed_after_interrupt: false`) | < 200 ms | `scripts/test_real_barge_in.py` |
| LiveKit Cloud Connect + Dual Track Publish | **2,546.96 ms** | < 5 s | `aivo-mic` (16 kHz) + `aivo-tts` (24 kHz) |
| Groq Whisper STT (`whisper-large-v3-turbo`) | **1,243.96 ms** | < 2 s | Live API verified |
| Neural Indian TTS (`hi-IN-MadhurNeural`) | **2,565.56 ms** (first sentence) | - | Quota-free, consistent male identity |
| Real Windows App Open+Close (`notepad`) | **1,442.59 ms** | 1–2 s | Live E2E (`launched` → `closed`) |
| Live Website Research (`example.com`) | **1,608.60 ms** | < 3 s | `trafilatura` + `<untrusted_data>` |
| Live LLM Dynamic Planning (`plan_with_llm`) | **4,565.46 ms** | < 6 s | Structured 3-step JSON plan |
| Phase F Autonomous Task App (Gen + QA v1 + Auto-Fix + QA v2 + CRUD) | **32,940.56 ms** | - | `score: 75 → 100`, `0.07%` pixel diff, `persisted_after_reload: true` |
| Phase G.1 Hardened Full-Stack Challenge (`fs_b4e4a418`, **PASS**) | **81,868.97 ms** | - | `gen: 34.62 s (3 attempts)`, `npm: 22.12 s`, `vite: 2.95 s`, `api: 12/12`, `qa: 100 → 0 → 100`, `browser_e2e: 9/9` |
| Phase G.2 Real Windows Notepad Workflow (`dt_60794c08`, **PASS**) | **12,298.93 ms** | - | `open: 1.23 s`, `obs: 2.17 s (22 ctrls)`, `recover: 284 ms`, `type: 1.50 s`, `save: 3.10 s`, exact match + reopen |
| Phase G.3 Multi-Agent Workforce (`sup_cba7be95`, **PASS**) | **18,144.99 ms** | - | `sum: 20.01 s (1.1x speedup)`, `6/6` agents passed, `qa: 100`, retry recovery + Notepad verify |
| Desktop UI Production Build (`vite build`) | **13.79 s** | Pass | `257.47 kB` JS (`79.32 kB` gzip) |
| Peak VRAM Usage (All Current Modules) | **0 MB** | Low | Zero resident GPU models |
| Physical Mic Multilingual Conversation | **PENDING** | Pass | Requires human speaker |
| Neural ASV / Anti-Spoofing (ONNX) | **PENDING** | Pass | Plug-in hooks ready |
