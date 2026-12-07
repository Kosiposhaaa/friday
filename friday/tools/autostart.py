"""Windows HKCU\\Run silent autostart management for Friday."""

from __future__ import annotations

import sys
import winreg
from pathlib import Path
from typing import Any

from friday.config import PROJECT_ROOT

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_VALUE = "FridayAssistant"


def _resolve_pythonw() -> Path:
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        cand = exe.with_name("pythonw.exe")
        if cand.is_file():
            return cand
    return exe


def get_autostart_command() -> str:
    """Build HKCU Run command launching Friday silently in tray (--minimized) without console or settings popup."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --minimized'
    py_exe = _resolve_pythonw()
    proj = str(PROJECT_ROOT).replace("\\", "\\\\").replace("'", "\\'")
    return (
        f'"{py_exe}" -c "import os, sys, runpy; '
        f"os.chdir('{proj}'); "
        f"sys.path.insert(0, '{proj}'); "
        f'runpy.run_module(\'friday.main\', run_name=\'__main__\')" --minimized'
    )


def is_autostart_enabled() -> bool:
    """Return True if FridayAssistant is registered in HKCU Run."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _APP_VALUE)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart_enabled(enabled: bool) -> dict[str, Any]:
    """Enable or disable silent Windows autostart (starts minimized to tray without opening settings)."""
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            if enabled:
                cmd = get_autostart_command()
                winreg.SetValueEx(key, _APP_VALUE, 0, winreg.REG_SZ, cmd)
                return {"ok": True, "enabled": True, "command": cmd}
            try:
                winreg.DeleteValue(key, _APP_VALUE)
            except FileNotFoundError:
                pass
            return {"ok": True, "enabled": False}
    except Exception as exc:
        return {"ok": False, "enabled": is_autostart_enabled(), "error": str(exc)}
