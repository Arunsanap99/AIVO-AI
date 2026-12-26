"""Autonomous Developer & Authorized External CLI/Agent Controller."""

from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Any, Optional

from backend.config import BASE_DIR
from backend.security.policy import wrap_untrusted_content
from backend.security.storage_guard import check_disk_space

ALLOWED_CLI_BINARIES = {"git", "python", "pytest", "node", "npm", "code"}
_BLOCKED_ARG_PATTERNS = ("reset --hard", "push --force", "clean -fd", "rm -rf", "del /s", "format ")


def _validate_cli_args(command: list[str]) -> Optional[str]:
    joined = " ".join(command).lower()
    for pat in _BLOCKED_ARG_PATTERNS:
        if pat in joined:
            return f"Blocked destructive CLI argument pattern: '{pat}'"
    return None


def run_authorized_cli(
    command: list[str],
    cwd: Optional[str] = None,
    timeout_seconds: int = 45,
) -> dict[str, Any]:
    """Execute an allowlisted local developer command and wrap output as untrusted data."""
    if not command:
        return {"status": "error", "error": "Empty command"}
    exe = Path(command[0]).stem.lower()
    if exe not in ALLOWED_CLI_BINARIES:
        return {"status": "blocked", "error": f"Executable '{exe}' is not in the authorized CLI allowlist."}
    arg_err = _validate_cli_args(command)
    if arg_err:
        return {"status": "blocked", "error": arg_err}

    disk = check_disk_space()
    if disk["d_critical"]:
        return {"status": "blocked", "error": "Insufficient space on D: drive."}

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


def get_git_workspace_status(repo_dir: Optional[str] = None) -> dict[str, Any]:
    """Inspect real Git status and recent checkpoints for the Autonomous Workspace."""
    work_dir = repo_dir or str(BASE_DIR)
    st = run_authorized_cli(["git", "status", "--short"], cwd=work_dir, timeout_seconds=15)
    log = run_authorized_cli(["git", "log", "-n", "5", "--oneline"], cwd=work_dir, timeout_seconds=15)
    return {"status": st.get("status"), "changes": st.get("output_wrapped", ""), "recent_commits": log.get("output_wrapped", "")}


def scaffold_project(target_dir: str, project_name: str, template: str = "python_cli") -> dict[str, Any]:
    """Scaffold a real starter software project on D: (guarded by storage_guard)."""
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
