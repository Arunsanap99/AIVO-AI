# AIVO AI — Open-Source Repository Registry & Integration Matrix

**Last Updated:** 2026-12-26  
**Hardware Envelope:** HP Victus 15-fa1xxx | i5-12450H | 16 GB RAM | NVIDIA RTX 2050 (4 GB VRAM)  
**Storage Constraint:** `C:` **0.52 GB free (CRITICAL)** | `D:` **170.30 GB free**

> No repository is blindly cloned or installed. Selections prioritize commercial-friendly licenses (MIT/Apache-2.0/BSD), low VRAM/RAM footprint, and Windows 11 compatibility.

## 1. Windows Computer Control
| Repository | License | Status in AIVO | Version / Method | Resource Impact | Rationale / Rejection Reason |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [pywinauto/pywinauto](https://github.com/pywinauto/pywinauto) | BSD-3 | **INTEGRATED** | `>=0.6.8` (`backend/engines/aivo_operator/operator.py`) | <30 MB RAM, 0 MB VRAM | Primary L2 Windows UI Automation tree inspection & control |
| [asweigart/pyautogui](https://github.com/asweigart/pyautogui) | BSD-3 | **INTEGRATED** | `>=0.9.54` (`operator.py`) | <15 MB RAM, 0 MB VRAM | L3 keyboard/mouse fallback only when native/UIA/DOM unavailable |
| [tesseract-ocr/tesseract](https://github.com/tesseract-ocr/tesseract) | Apache-2.0 | **INTEGRATED** | `pytesseract >=0.3.13` (`vision.py`) | CPU only, 0 MB VRAM | Fast local region OCR (**407.59 ms** measured) |
| [microsoft/UFO](https://github.com/microsoft/UFO) | MIT | EVALUATED (Pattern Reused) | Design reference | High token cost if full stack | Adopted hierarchical AppAgent/UIA priority; avoided redundant host loop |
| [simular-ai/Agent-S](https://github.com/simular-ai/Agent-S) | Apache-2.0 | EVALUATED | Reference | Multi-VLM heavy | Good grounding concepts; heavier than needed for 4 GB VRAM |
| [bytedance/UI-TARS-desktop](https://github.com/bytedance/UI-TARS-desktop) | Apache-2.0 | DEFERRED | Reference | Requires 7B+ VLM | Exceeds 4 GB VRAM locally; revisit via remote API if needed |
| [microsoft/OmniParser](https://github.com/microsoft/OmniParser) | MIT (code) / model checks | DEFERRED | Reference | ~1.5–3 GB VRAM | Unnecessary while UIA + DOM + Tesseract cover >90% of actions |
| [ra1nty/DXcam](https://github.com/ra1nty/DXcam) | MIT | OPTIONAL | Fallback is `mss` | Low | `mss` works reliably across headless & windowed modes |
| [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) | Apache-2.0 | DEFERRED | Heavy deps | ~1+ GB install | Avoided to protect `C:` (0.52 GB free); Tesseract already integrated |

## 2. Autonomous Software Development
| Repository | License | Status in AIVO | Integration / Notes |
| :--- | :--- | :--- | :--- |
| [All-Hands-AI/OpenHands](https://github.com/All-Hands-AI/OpenHands) | MIT | EVALUATED | Heavy Docker runtime; unsuitable for low `C:` disk space |
| [Aider-AI/aider](https://github.com/Aider-AI/aider) | Apache-2.0 | EVALUATED (Pattern) | Git checkpoint + diff-verification workflow adopted in `dev_engine.py` |
| [cline/cline](https://github.com/cline/cline) | Apache-2.0 | EVALUATED | VS Code extension; can be supervised externally via `code` CLI |
| [anomalyco/opencode](https://github.com/anomalyco/opencode) | MIT | EVALUATED | Terminal coding agent; candidate external CLI worker |
| [princeton-nlp/SWE-agent](https://github.com/princeton-nlp/SWE-agent) | MIT | EVALUATED | Linux/Docker heavy; benchmark patterns adopted |
| [tree-sitter/tree-sitter](https://github.com/tree-sitter/tree-sitter) | MIT | PLANNED | Lightweight AST indexing candidate for Phase 8 |

## 3. Agent Orchestration
| Repository | License | Status in AIVO | Integration / Notes |
| :--- | :--- | :--- | :--- |
| [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | MIT | EVALUATED | Heavy dep tree; `planner.py` + `orchestrator.py` provide lightweight stateful graph |
| [microsoft/autogen](https://github.com/microsoft/autogen) | MIT/CC-BY | EVALUATED | Optional future external supervisor |
| [crewAIInc/crewAI](https://github.com/crewAIInc/crewAI) | MIT | EVALUATED | Role-based delegation concept adopted in `workforce/supervisor.py` |
| [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) | MIT | PLANNED | Standard MCP adapter candidate for Phase 12 |

## 4. Browser & Research Intelligence
| Repository | License | Status in AIVO | Version / Method | Notes |
| :--- | :--- | :--- | :--- | :--- |
| [microsoft/playwright](https://github.com/microsoft/playwright) | Apache-2.0 | **INTEGRATED** | `>=1.48.0` (`browser_engine.py`) | Real Chromium DOM control, uploads, form approval gate |
| [adbar/trafilatura](https://github.com/adbar/trafilatura) | Apache-2.0 | **INTEGRATED** | `>=1.12.0` (`browser_engine.py`) | Live webpage extraction (**1,608.60 ms** on `example.com`) |
| [browser-use/browser-use](https://github.com/browser-use/browser-use) | MIT | EVALUATED | Reference | Good DOM indexing patterns; Playwright already covers core flows |
| [unclecode/crawl4ai](https://github.com/unclecode/crawl4ai) | Apache-2.0 | DEFERRED | Heavy deps | `trafilatura` + Playwright suffices |
| [assafelovic/gpt-researcher](https://github.com/assafelovic/gpt-researcher) | Apache-2.0 | EVALUATED | Pattern | Citation + untrusted-data pattern adopted |
| [searxng/searxng](https://github.com/searxng/searxng) | AGPL-3.0 | REJECTED (Core) | License/Docker | AGPL copyleft + Docker requirement unsuitable for commercial core |

## 5. Voice Authentication, Audio & Offline Intelligence
| Repository | License | Status in AIVO | Integration / Notes |
| :--- | :--- | :--- | :--- |
| [microsoft/onnxruntime](https://github.com/microsoft/onnxruntime) | MIT | **INTEGRATED** | Installed; powers ONNX ASV/anti-spoof plug-in slots in `voice_auth.py` |
| [SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper) | MIT | **INTEGRATED** | `base` int8 CPU on `D:\AVIO AI\models\whisper` |
| [livekit/livekit](https://github.com/livekit/livekit) | Apache-2.0 | **INTEGRATED** | Real-time bidirectional `aivo-mic` + `aivo-tts` tracks verified |
| [dscripka/openWakeWord](https://github.com/dscripka/openWakeWord) | Apache-2.0 | PLANNED (ONNX) | Ideal lightweight always-on wake-word engine for Smart Sleep |
| [wenet-e2e/wespeaker](https://github.com/wenet-e2e/wespeaker) | Apache-2.0 | PLANNED (ONNX) | Plug-in slot ready at `models/voice_auth/*.onnx` |
| [clovaai/aasist](https://github.com/clovaai/aasist) | MIT | PLANNED (ONNX) | Plug-in slot ready at `models/antispoof/*.onnx` |
| [speechbrain/speechbrain](https://github.com/speechbrain/speechbrain) | Apache-2.0 | DEFERRED | Requires PyTorch (`torch`), blocked by `C:` 0.52 GB free |
| [snakers4/silero-vad](https://github.com/snakers4/silero-vad) | MIT | PLANNED (ONNX) | Optional upgrade over energy/pre-roll VAD |
| [ggml-org/whisper.cpp](https://github.com/ggml-org/whisper.cpp) | MIT | EVALUATED | `faster-whisper` already covers offline CPU STT |
| [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) | MIT | PLANNED | Local GGUF offline reasoning option on `D:` |

## 6. Memory & Document Intelligence
| Repository | License | Status in AIVO | Integration / Notes |
| :--- | :--- | :--- | :--- |
| [py-pdf/pypdf](https://github.com/py-pdf/pypdf) | BSD-3 | **INTEGRATED** | Installed on `D:`; native PDF extraction verified E2E |
| [python-openxml/python-docx](https://github.com/python-openxml/python-docx) | MIT | **INTEGRATED** | Installed on `D:`; `.docx` create/extract verified E2E |
| [openpyxl](https://openpyxl.readthedocs.io/) / [python-pptx](https://github.com/scanny/python-pptx) | MIT | **INTEGRATED** | Installed on `D:`; `.xlsx`/`.pptx` verified in pytest |
| [mem0ai/mem0](https://github.com/mem0ai/mem0) | Apache-2.0 | EVALUATED | Pattern reused in `memory_engine.py` |
| [getzep/graphiti](https://github.com/getzep/graphiti) | Apache-2.0 | EVALUATED | Graph edge concept (`aivo_memory_edges`) reused |
| [facebookresearch/faiss](https://github.com/facebookresearch/faiss) | MIT | DEFERRED | Deferred until embedding model download is approved on `D:` |
| [docling-project/docling](https://github.com/docling-project/docling) / [microsoft/markitdown](https://github.com/microsoft/markitdown) | MIT | DEFERRED | `docling` requires PyTorch; `pypdf` + Office + Tesseract covers current need |

## 7. Testing & Security Evaluation
| Repository | License | Status in AIVO | Notes |
| :--- | :--- | :--- | :--- |
| [ethz-spylab/agentdojo](https://github.com/ethz-spylab/agentdojo) | MIT | EVALUATED | Prompt-injection test patterns adopted (`<untrusted_data>`) |
| [promptfoo/promptfoo](https://github.com/promptfoo/promptfoo) | MIT | PLANNED | Red-team/eval runner candidate for Phase 13 |
| [microsoft/WindowsAgentArena](https://github.com/microsoft/WindowsAgentArena) | MIT | EVALUATED | Benchmark methodology reference |
| [xlang-ai/OSWorld](https://github.com/xlang-ai/OSWorld) | Apache-2.0 | EVALUATED | Benchmark methodology reference |
