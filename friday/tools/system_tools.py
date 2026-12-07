"""System status, waiting, and safe PowerShell command execution."""

from __future__ import annotations

import subprocess
import time
from typing import Any

import psutil

from friday.core.security import classify_powershell_command


def get_pc_status() -> dict[str, Any]:
    """Return CPU load, RAM usage, and top 5 processes by memory."""
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()

    procs: list[dict[str, Any]] = []
    for proc in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
        try:
            info = proc.info
            mem_mb = (info["memory_info"].rss if info.get("memory_info") else 0) / (1024 * 1024)
            procs.append(
                {
                    "name": info.get("name") or "",
                    "pid": info.get("pid"),
                    "ram_mb": round(mem_mb, 1),
                }
            )
        except Exception:
            continue

    procs.sort(key=lambda p: p["ram_mb"], reverse=True)
    return {
        "cpu_percent": cpu,
        "ram_used_gb": round(mem.used / (1024**3), 2),
        "ram_total_gb": round(mem.total / (1024**3), 2),
        "ram_percent": mem.percent,
        "top_processes": procs[:5],
    }


def wait_seconds(seconds: float) -> dict[str, Any]:
    """Pause execution between 0.2 and 5.0 seconds for UI transitions."""
    clamped = max(0.2, min(5.0, float(seconds)))
    time.sleep(clamped)
    return {"waited_seconds": clamped}


def run_powershell_safe(command: str, confirmed: bool = False) -> dict[str, Any]:
    """Execute a safe PowerShell command, hard-blocking secrets and requiring confirmation for mutations."""
    cls, reason = classify_powershell_command(command)
    if cls == "blocked_secret":
        return {
            "status": "blocked_secret",
            "reason": reason,
            "error": reason,
            "command": command,
        }
    if cls == "needs_confirmation" and not confirmed:
        return {
            "status": "blocked_needs_confirmation",
            "reason": reason,
            "command": command,
        }

    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
        )
        return {
            "status": "ok" if completed.returncode == 0 else "error",
            "returncode": completed.returncode,
            "stdout": (completed.stdout or "")[:2500],
            "stderr": (completed.stderr or "")[:1000],
        }
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": "Команда превысила лимит 10 секунд."}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
