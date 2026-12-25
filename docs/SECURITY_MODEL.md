# AIVO AI — Security & Privacy Model

## 1. Core Security Principles
- **Least Privilege:** Every tool is classified into a risk tier before execution.
- **Zero Plaintext Secrets:** API keys are stored in **Windows Credential Manager** via `keyring` (never in SQLite, logs, or `.env` committed to Git).
- **Local-First Privacy:** Local commands, file searches, and OCR run locally without transmitting screen data to cloud APIs.
- **Untrusted Data Isolation:** Web page content, downloaded files, documents, and terminal stdout/stderr are treated as untrusted data and wrapped in explicit data delimiters to prevent prompt injection.

## 2. Tool Permission Tiers
| Tier | Policy | Examples |
| :--- | :--- | :--- |
| **SAFE** | Auto-approved | Read screen/UI tree, list files, check system metrics, open non-destructive apps, web search |
| **CONFIRM** | Requires explicit user confirmation | Move/rename files, send messages/emails, install packages, run shell commands modifying files |
| **RESTRICTED** | Always requires explicit interactive confirmation + audit log | Permanent delete, shutdown/restart, registry/system settings, financial/purchase actions, admin elevation |

## 3. Sensitive Screen & Input Protection
- **Password Field Detection:** Before capturing or sending screenshots to any cloud VLM, `Aivo Operator` / `Aivo Vision` checks Windows UIA `IsPassword` attributes and common secret-window titles (password managers, banking, `.env` editors) and **blocks or redacts** cloud transmission.
- **Emergency Stop (`Ctrl+Shift+Escape` / UI Kill Switch):** Immediately cancels all running tasks, releases mouse/keyboard locks, and halts audio output.
- **Local IPC Security:** FastAPI binds exclusively to `127.0.0.1` with a per-session random bearer token (`X-Aivo-Token`) generated at startup.
