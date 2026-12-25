# AIVO AI — Autonomous Intelligent Virtual Operator

**Think. Speak. Done.**

AIVO AI is a free-first, local-first, modular autonomous digital worker for Windows that combines natural voice interaction, dynamic planning, multi-tier Windows computer control, screen vision, and persistent memory.

## Documentation
- [Repository Audit](docs/REPOSITORY_AUDIT.md)
- [System Architecture](docs/ARCHITECTURE.md)
- [Dependency Matrix](docs/DEPENDENCY_MATRIX.md)
- [Implementation Roadmap](docs/IMPLEMENTATION_ROADMAP.md)
- [Security Model](docs/SECURITY_MODEL.md)
- [Third-Party Notices](docs/THIRD_PARTY_NOTICES.md)
- [Benchmarks](docs/BENCHMARKS.md)
- [Project Status](docs/PROJECT_STATUS.md)

## Quick Start (Development)
1. Activate the Python virtual environment on `D:\AVIO AI\.venv`:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   uvicorn backend.api.main:app --host 127.0.0.1 --port 8765
   ```
2. Start the Desktop UI:
   ```powershell
   cd apps/desktop
   npm install
   npm run dev
   ```
