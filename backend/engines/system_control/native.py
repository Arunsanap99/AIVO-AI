"""Level 1 Native Windows System & File Control Engine."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import psutil


def get_system_metrics() -> dict[str, Any]:
    """Return live CPU, RAM, disk, and GPU telemetry."""
    vm = psutil.virtual_memory()
    disks = {}
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts.lower() or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
            disks[part.mountpoint] = {
                "total_gb": round(usage.total / (1024**3), 2),
                "free_gb": round(usage.free / (1024**3), 2),
                "percent": usage.percent,
            }
        except OSError:
            continue

    gpu_info = get_gpu_metrics()
    return {
        "cpu_percent": psutil.cpu_percent(interval=0.1),
        "cpu_cores": psutil.cpu_count(logical=True),
        "ram_total_gb": round(vm.total / (1024**3), 2),
        "ram_used_gb": round(vm.used / (1024**3), 2),
        "ram_percent": vm.percent,
        "disks": disks,
        "gpu": gpu_info,
    }


def get_gpu_metrics() -> Optional[dict[str, Any]]:
    """Query NVIDIA GPU memory/utilization via nvidia-smi if available."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
        if not out:
            return None
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        return {
            "name": parts[0],
            "vram_total_mb": int(parts[1]),
            "vram_used_mb": int(parts[2]),
            "vram_free_mb": int(parts[3]),
            "utilization_percent": int(parts[4]),
        }
    except Exception:
        return None


def get_active_window_title() -> str:
    """Return the title of the current Windows foreground window."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


def open_application(app_name: str) -> dict[str, Any]:
    """Launch an authorized Windows application by name or executable."""
    app_map = {
        "chrome": "chrome.exe",
        "google chrome": "chrome.exe",
        "edge": "msedge.exe",
        "notepad": "notepad.exe",
        "calculator": "calc.exe",
        "calc": "calc.exe",
        "vs code": "code",
        "vscode": "code",
        "explorer": "explorer.exe",
        "terminal": "wt.exe",
        "powershell": "powershell.exe",
    }
    target = app_map.get(app_name.lower().strip(), app_name.strip())
    try:
        proc = subprocess.Popen(
            ["cmd", "/c", "start", "", target],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"status": "launched", "target": target, "pid": proc.pid}
    except Exception as exc:
        return {"status": "error", "target": target, "error": str(exc)}


def close_application(process_name: str) -> dict[str, Any]:
    """Gracefully terminate matching user-space processes."""
    target = process_name.lower().strip()
    if not target.endswith(".exe"):
        target_exe = f"{target}.exe"
    else:
        target_exe = target

    terminated = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info["name"] or "").lower()
            if pname in (target, target_exe):
                proc.terminate()
                terminated.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return {"status": "closed" if terminated else "not_found", "pids": terminated}


def search_files(root_dir: str, query: str, limit: int = 25) -> list[str]:
    """Search files under root_dir matching query substring (case-insensitive)."""
    root = Path(root_dir)
    if not root.exists():
        return []
    q = query.lower()
    matches: list[str] = []
    for dirpath, _, filenames in os.walk(root):
        for fname in filenames:
            if q in fname.lower():
                matches.append(str(Path(dirpath) / fname))
                if len(matches) >= limit:
                    return matches
    return matches


def move_file(src: str, dst: str) -> dict[str, Any]:
    """Move a file safely to destination."""
    src_p = Path(src)
    dst_p = Path(dst)
    if not src_p.exists():
        return {"status": "error", "error": f"Source not found: {src}"}
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    result = shutil.move(str(src_p), str(dst_p))
    return {"status": "moved", "destination": str(result)}


def safe_delete_to_recycle_bin(file_path: str) -> dict[str, Any]:
    """Move file to Windows Recycle Bin using PowerShell Shell.Application (no permanent wipe)."""
    target = Path(file_path).resolve()
    if not target.exists():
        return {"status": "error", "error": f"Path not found: {file_path}"}
    ps_script = (
        "$shell = New-Object -ComObject Shell.Application; "
        f"$item = $shell.Namespace(0).ParseName('{str(target)}'); "
        "if ($item) { $item.InvokeVerb('delete') } else { exit 1 }"
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], capture_output=True, text=True)
    if res.returncode != 0:
        return {"status": "error", "error": res.stderr.strip() or "Recycle Bin delete failed"}
    return {"status": "recycled", "path": str(target)}


def open_file_default(file_path: str) -> dict[str, Any]:
    """Open a file with its default Windows application using os.startfile."""
    p = Path(file_path)
    if not p.exists():
        return {"status": "error", "error": f"File not found: {file_path}"}
    os.startfile(str(p))
    return {"status": "opened", "path": str(p)}


def cleanup_disposable_caches() -> dict[str, Any]:
    """Safely clean ONLY disposable pip/download caches inside D:\\AVIO AI\\.cache (never user or project files)."""
    from backend.config import BASE_DIR

    cache_targets = [BASE_DIR / ".cache" / "pip" / "http-v2", BASE_DIR / ".cache" / "downloads"]
    removed_bytes = 0
    removed_files = 0
    for target in cache_targets:
        if not target.exists():
            continue
        for item in target.rglob("*"):
            if item.is_file():
                try:
                    size = item.stat().st_size
                    item.unlink()
                    removed_bytes += size
                    removed_files += 1
                except OSError:
                    continue
    return {"status": "cleaned", "removed_files": removed_files, "freed_mb": round(removed_bytes / (1024**2), 2)}
