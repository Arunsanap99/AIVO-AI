"""Autonomous Developer & Structured-Policy External CLI Controller."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import Any, Optional

from backend.config import BASE_DIR
from backend.security.policy import wrap_untrusted_content
from backend.security.storage_guard import check_disk_space

# Structured per-binary subcommand allowlist (replaces naive denylist!)
COMMAND_POLICY: dict[str, set[str]] = {
    "git": {"status", "log", "diff", "branch", "rev-parse", "show"},
    "python": {"-V", "--version", "-m"},
    "pytest": {"-q", "-v", "--version", "-k", "--maxfail=1"},
    "node": {"-v", "--version"},
    "npm": {"-v", "--version", "test", "run"},
    "code": {"--version", "--list-extensions"},
}

_SHELL_META_RE = re.compile(r"[;&|`$\r\n<>]")
_ALLOWED_PYTHON_MODULES = {"pytest"}
_ALLOWED_NPM_SCRIPTS = {"build", "dev", "lint", "test"}


def _is_within_workspace(candidate: Path, workspace_root: Path) -> bool:
    try:
        candidate.resolve().relative_to(workspace_root.resolve())
        return True
    except ValueError:
        return False


def validate_structured_command(command: list[str], cwd: Optional[str] = None) -> tuple[bool, str]:
    """Validate executable, subcommand, arguments, shell metacharacters, and workspace isolation."""
    if not command or not all(isinstance(a, str) and a for a in command):
        return False, "Empty or invalid command arguments."

    for arg in command:
        if _SHELL_META_RE.search(arg):
            return False, f"Shell metacharacter rejected in argument: '{arg}'"

    exe = Path(command[0]).stem.lower()
    if exe not in COMMAND_POLICY:
        return False, f"Executable '{exe}' is not permitted by structured command policy."

    if len(command) >= 2:
        sub = command[1]
        if sub not in COMMAND_POLICY[exe]:
            return False, f"Subcommand/flag '{sub}' is not allowed for '{exe}'."
        if exe == "python" and sub == "-m":
            if len(command) < 3 or command[2] not in _ALLOWED_PYTHON_MODULES:
                return False, "Only allowlisted Python modules may run via '-m'."
        if exe == "npm" and sub == "run":
            if len(command) < 3 or command[2] not in _ALLOWED_NPM_SCRIPTS:
                return False, "Only allowlisted npm scripts may run via 'npm run'."

    # Block path traversal outside workspace root
    workspace_root = BASE_DIR.resolve()
    target_cwd = Path(cwd).resolve() if cwd else workspace_root
    if not _is_within_workspace(target_cwd, workspace_root):
        return False, f"Working directory '{target_cwd}' escapes workspace root."

    for arg in command[1:]:
        if ".." in arg.replace("\\", "/").split("/"):
            return False, f"Path traversal rejected in argument: '{arg}'"

    return True, "ok"


def run_authorized_cli(
    command: list[str],
    cwd: Optional[str] = None,
    timeout_seconds: int = 45,
) -> dict[str, Any]:
    """Execute a policy-validated developer command and wrap output as untrusted data."""
    ok, reason = validate_structured_command(command, cwd=cwd)
    if not ok:
        return {"status": "blocked", "error": reason}

    disk = check_disk_space()
    if disk["d_critical"]:
        return {"status": "blocked", "error": "Insufficient space on D: drive."}

    exe = Path(command[0]).stem.lower()
    work_dir = cwd or str(BASE_DIR)
    try:
        proc = subprocess.run(
            command,
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
        )
        raw_out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return {
            "status": "ok" if proc.returncode == 0 else "failed",
            "returncode": proc.returncode,
            "cwd": work_dir,
            "output_wrapped": wrap_untrusted_content(f"cli:{exe}", raw_out[:4000]),
        }
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": f"Command timed out after {timeout_seconds}s"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def discover_dev_tools() -> dict[str, Any]:
    """Discover real installed development & AI tools on this machine."""
    import shutil

    candidates = ("git", "python", "pytest", "node", "npm", "code", "pwsh", "powershell", "ollama", "ffmpeg", "tesseract")
    found: dict[str, str] = {}
    missing: list[str] = []
    for name in candidates:
        path = shutil.which(name)
        if path:
            found[name] = path
        else:
            missing.append(name)
    return {"installed": found, "missing": missing}


def get_git_workspace_status(repo_dir: Optional[str] = None) -> dict[str, Any]:
    work_dir = repo_dir or str(BASE_DIR)
    st = run_authorized_cli(["git", "status", "--short"], cwd=work_dir, timeout_seconds=15)
    log = run_authorized_cli(["git", "log", "-n", "5", "--oneline"], cwd=work_dir, timeout_seconds=15)
    return {"status": st.get("status"), "changes": st.get("output_wrapped", ""), "recent_commits": log.get("output_wrapped", "")}


def scaffold_project(target_dir: str, project_name: str, template: str = "python_cli") -> dict[str, Any]:
    target = Path(target_dir)
    if str(target).upper().startswith("C:") and not check_disk_space()["allow_c_writes"]:
        return {"status": "blocked", "error": "Refusing to scaffold project on critically full C: drive."}

    proj = target / project_name
    proj.mkdir(parents=True, exist_ok=True)
    if template == "python_cli":
        (proj / "main.py").write_text(
            f'"""{project_name} entry point."""\n\ndef main() -> None:\n    print("Hello from {project_name}")\n\nif __name__ == "__main__":\n    main()\n',
            encoding="utf-8",
        )
        (proj / "test_main.py").write_text(
            "from main import main\n\ndef test_main(capsys):\n    main()\n    assert capsys.readouterr().out.strip() != ''\n",
            encoding="utf-8",
        )
    elif template == "web_static":
        (proj / "index.html").write_text(
            f"<!doctype html><html><head><meta charset='utf-8'><title>{project_name}</title></head><body><h1>{project_name}</h1></body></html>\n",
            encoding="utf-8",
        )
    else:
        return {"status": "error", "error": f"Unsupported template: {template}"}
    return {"status": "created", "path": str(proj), "template": template}
