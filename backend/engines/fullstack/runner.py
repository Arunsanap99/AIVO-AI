"""Phase G.1 Safe Multi-File Workspace, Process Manager, Error Classifier & Minimal Patcher."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
from typing import Any, Optional

import httpx

from backend.config import BASE_DIR
from backend.security.storage_guard import check_disk_space

WORKSPACES_ROOT = BASE_DIR / ".cache" / "workspaces"
NPM_CACHE_DIR = BASE_DIR / ".cache" / "npm"
TMP_CACHE_DIR = BASE_DIR / ".cache" / "tmp"

_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z\-_]{30,}"),
    re.compile(r"gsk_[0-9A-Za-z]{20,}"),
    re.compile(r"sk-or-v1-[0-9A-Za-z]{20,}"),
    re.compile(r"sk-[0-9A-Za-z]{32,}"),
)

_ALLOWED_NPM_SUBCMDS = {"install", "ci", "run", "test"}
_ALLOWED_NPM_SCRIPTS = {"build", "dev", "start", "test", "lint"}


def redact_secrets(text: str) -> str:
    cleaned = text
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("***REDACTED***", cleaned)
    return cleaned


def contains_secret(text: str) -> bool:
    return any(pat.search(text) for pat in _SECRET_PATTERNS)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def create_isolated_workspace(task_id: str, root: Optional[Path] = None) -> Path:
    """Create an isolated workspace strictly on D: (refuses critically full C:)."""
    disk = check_disk_space()
    base = root or WORKSPACES_ROOT
    if str(base).upper().startswith("C:") and not disk["allow_c_writes"]:
        raise RuntimeError("Refusing to create workspace on critically full C: drive.")
    if disk["d_critical"]:
        raise RuntimeError("Insufficient space on D: drive.")
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", task_id)[:40] or "ws_default"
    ws = base / safe_id
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _resolve_safe_relpath(workspace: Path, rel_path: str) -> Path:
    cleaned = rel_path.replace("\\", "/").lstrip("/")
    if not cleaned or ".." in cleaned.split("/"):
        raise ValueError(f"Unsafe relative path rejected: '{rel_path}'")
    if re.match(r"^[a-zA-Z]:", cleaned):
        raise ValueError(f"Absolute Windows path rejected: '{rel_path}'")
    target = (workspace / cleaned).resolve()
    target.relative_to(workspace.resolve())  # Raises ValueError if escaping workspace
    return target


def write_project_files(workspace: Path, files: dict[str, str]) -> list[str]:
    """Write validated multi-file project sources inside workspace without secret leakage."""
    written: list[str] = []
    for rel_path, content in files.items():
        if contains_secret(content):
            raise ValueError(f"Potential API key/secret detected in generated file '{rel_path}'.")
        target = _resolve_safe_relpath(workspace, rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(rel_path)
    return written


def apply_minimal_patches(workspace: Path, patches: list[dict[str, str]]) -> dict[str, Any]:
    """Apply minimal search/replace patches (or targeted file writes) preserving untouched code."""
    applied: list[str] = []
    failed: list[dict[str, str]] = []
    for patch in patches:
        rel_path = patch.get("path", "")
        try:
            target = _resolve_safe_relpath(workspace, rel_path)
            if "find" in patch and "replace" in patch:
                if not target.exists():
                    failed.append({"path": rel_path, "error": "File does not exist for search/replace patch."})
                    continue
                old = target.read_text(encoding="utf-8")
                find_s = patch["find"]
                if find_s not in old:
                    failed.append({"path": rel_path, "error": "Target snippet not found."})
                    continue
                new = old.replace(find_s, patch["replace"], 1)
                if contains_secret(new):
                    failed.append({"path": rel_path, "error": "Patch rejected: secret detected."})
                    continue
                target.write_text(new, encoding="utf-8")
                applied.append(rel_path)
            elif "content" in patch:
                if contains_secret(patch["content"]):
                    failed.append({"path": rel_path, "error": "Patch rejected: secret detected."})
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(patch["content"], encoding="utf-8")
                applied.append(rel_path)
        except Exception as exc:
            failed.append({"path": rel_path, "error": str(exc)})
    return {"applied": applied, "failed": failed}


def classify_error(message: str) -> str:
    """Classify build/runtime/QA errors for targeted minimal root-cause correction."""
    low = message.lower()
    if any(k in low for k in ("cannot find module", "module not found", "err_module_not_found")):
        return "missing_dependency"
    if any(k in low for k in ("syntaxerror", "unexpected token", "ts2", "parse error", "expected ")):
        return "syntax"
    if any(k in low for k in ("401", "403", "unauthorized", "forbidden", "invalid token")):
        return "auth"
    if any(k in low for k in ("overflow", "missing <title>", "console error", "network 4", "network 5", "unlabeled")):
        return "visual_qa"
    if any(k in low for k in ("timeout", "econnrefused", "timed out")):
        return "timeout"
    if any(k in low for k in ("assertion", "expected", "404", "500")):
        return "runtime_http"
    return "unknown"


def _d_drive_env(extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    NPM_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    TMP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["npm_config_cache"] = str(NPM_CACHE_DIR)
    env["NPM_CONFIG_CACHE"] = str(NPM_CACHE_DIR)
    env["TEMP"] = str(TMP_CACHE_DIR)
    env["TMP"] = str(TMP_CACHE_DIR)
    env["HOST"] = "127.0.0.1"
    if extra:
        env.update(extra)
    return env


def run_workspace_npm(args: list[str], cwd: Path, timeout_seconds: int = 120) -> dict[str, Any]:
    """Run allowlisted npm command inside workspace with caches redirected to D:."""
    if not args or args[0] not in _ALLOWED_NPM_SUBCMDS:
        return {"status": "blocked", "error": f"Disallowed npm subcommand: {args[:1]}"}
    if args[0] == "run" and (len(args) < 2 or args[1] not in _ALLOWED_NPM_SCRIPTS):
        return {"status": "blocked", "error": f"Disallowed npm script: {args[1:2]}"}

    npm_bin = shutil.which("npm.cmd") or shutil.which("npm")
    if not npm_bin:
        return {"status": "error", "error": "npm executable not found on PATH."}

    disk = check_disk_space()
    if disk["d_critical"]:
        return {"status": "blocked", "error": "Insufficient space on D: drive."}

    try:
        proc = subprocess.run(
            [npm_bin, *args],
            cwd=str(cwd),
            env=_d_drive_env(),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
        )
        out = redact_secrets((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else ""))
        return {
            "status": "ok" if proc.returncode == 0 else "failed",
            "returncode": proc.returncode,
            "output": out[-3500:],
        }
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": f"npm {args} timed out after {timeout_seconds}s"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


class ManagedProcess:
    """Starts a local 127.0.0.1 process with log capture, health polling, and guaranteed shutdown."""

    def __init__(self, command: list[str], cwd: Path, env_extra: Optional[dict[str, str]] = None) -> None:
        self.command = command
        self.cwd = cwd
        self.env_extra = env_extra or {}
        self.proc: Optional[subprocess.Popen[str]] = None
        self.log_path: Path = cwd / "service.log"
        self._log_file: Any = None

    def start(self) -> None:
        self._log_file = self.log_path.open("w", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(
            self.command,
            cwd=str(self.cwd),
            env=_d_drive_env(self.env_extra),
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            text=True,
            shell=False,
        )

    def read_logs(self) -> str:
        if not self.log_path.exists():
            return ""
        return redact_secrets(self.log_path.read_text(encoding="utf-8", errors="replace")[-3000:])

    async def wait_for_health(self, url: str, timeout_seconds: float = 15.0) -> bool:
        deadline = time.perf_counter() + timeout_seconds
        async with httpx.AsyncClient(timeout=2.0) as client:
            while time.perf_counter() < deadline:
                if self.proc is not None and self.proc.poll() is not None:
                    return False
                try:
                    r = await client.get(url)
                    if r.status_code < 500:
                        return True
                except Exception:
                    pass
                time.sleep(0.25)
        return False

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None
