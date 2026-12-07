"""One-click silent launcher: ensures Friday backend (127.0.0.1:18766) is running and opens the desktop client."""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

IS_FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
PANEL_HOST = "127.0.0.1"
PANEL_PORT = 18766
PANEL_URL = f"http://{PANEL_HOST}:{PANEL_PORT}"
WINDOW_TITLE = "Пятница"


def _is_panel_open(timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((PANEL_HOST, PANEL_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _focus_existing_window() -> bool:
    try:
        user32 = ctypes.WinDLL("user32")
        hwnd = int(
            user32.FindWindowW(None, WINDOW_TITLE)
            or user32.FindWindowW(None, "Пятница — Настройки")
            or user32.FindWindowW(None, "Friday")
            or user32.FindWindowW(None, "Friday — Settings")
            or 0
        )
        if not hwnd:
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _resolve_pythonw() -> Path:
    cand = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if cand.is_file():
        return cand
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").is_file():
        return exe.with_name("pythonw.exe")
    return exe


def _resolve_client_exe() -> Path | None:
    for cand in (
        ROOT / "friday-settings.exe",
        ROOT / "desktop_app" / "target" / "release" / "friday-settings.exe",
    ):
        if cand.is_file():
            return cand
    return None


def main() -> None:
    if IS_FROZEN:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")

    if IS_FROZEN and any(
        flag in sys.argv[1:]
        for flag in ("--backend", "--minimized", "--selftest", "--no-voice", "--voice-only")
    ):
        forwarded = [arg for arg in sys.argv[1:] if arg != "--backend"]
        os.chdir(str(ROOT))
        sys.argv = ["friday.main", *forwarded]
        from friday.main import main as friday_main

        raise SystemExit(friday_main())

    flags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    exe = _resolve_client_exe()
    if not _is_panel_open():
        if IS_FROZEN:
            backend_args = [str(Path(sys.executable).resolve()), "--backend", "--overlay"]
        else:
            pyw = _resolve_pythonw()
            backend_args = [str(pyw), "-m", "friday.main", "--overlay"]
        if exe is None:
            backend_args.append("--open-panel")
        subprocess.Popen(
            backend_args,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if _focus_existing_window():
                return
            if _is_panel_open(timeout=0.15):
                break
            time.sleep(0.04)
        if _focus_existing_window():
            return

    if _focus_existing_window():
        return

    if exe is not None and _is_panel_open(timeout=0.4):
        subprocess.Popen(
            [str(exe), PANEL_URL],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    elif exe is None and _is_panel_open(timeout=0.4):
        webbrowser.open(PANEL_URL)


if __name__ == "__main__":
    main()
