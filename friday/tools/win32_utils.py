"""Isolated Win32 DLL loading and virtual-screen metric helpers."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path

import win32api
import win32con


def load_win32_dll(name: str) -> ctypes.WinDLL:
    """Return an isolated ctypes.WinDLL instance so modules never collide on shared argtypes."""
    return ctypes.WinDLL(name, use_last_error=True)


_KERNEL32_DLL: ctypes.WinDLL | None = None


def to_windows_short_path(path: Path | str) -> str:
    """Return ASCII 8.3 short path for existing non-ASCII Windows paths (safe for C++ libs like Vosk)."""
    raw = str(path)
    if not raw or raw.isascii():
        return raw
    if not Path(raw).exists():
        return raw
    global _KERNEL32_DLL
    try:
        if _KERNEL32_DLL is None:
            dll = load_win32_dll("kernel32")
            dll.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
            dll.GetShortPathNameW.restype = wintypes.DWORD
            _KERNEL32_DLL = dll
        needed = int(_KERNEL32_DLL.GetShortPathNameW(raw, None, 0))
        if needed <= 1:
            return raw
        buf = ctypes.create_unicode_buffer(needed)
        written = int(_KERNEL32_DLL.GetShortPathNameW(raw, buf, needed))
        if 0 < written < needed and buf.value:
            return buf.value
    except Exception:
        pass
    return raw


def get_monitor_ltrb_for_hwnd(hwnd: int) -> tuple[int, int, int, int] | None:
    """Return (left, top, right, bottom) bounds for the monitor hosting hwnd."""
    if not hwnd:
        return None
    try:
        hmon = win32api.MonitorFromWindow(int(hwnd), win32con.MONITOR_DEFAULTTONEAREST)
        info = win32api.GetMonitorInfo(hmon)
        mon = info.get("Monitor") if isinstance(info, dict) else None
        if isinstance(mon, (tuple, list)) and len(mon) == 4:
            left, top, right, bottom = int(mon[0]), int(mon[1]), int(mon[2]), int(mon[3])
            if (right - left) > 100 and (bottom - top) > 100:
                return left, top, right, bottom
    except Exception:
        pass
    return None


def get_virtual_screen_xywh() -> tuple[int, int, int, int]:
    """Return (vx, vy, vw, vh) for the full Windows virtual desktop with safe fallback."""
    try:
        vx = int(win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN) or 0)
        vy = int(win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN) or 0)
        vw = int(win32api.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN) or 0)
        vh = int(win32api.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN) or 0)
        if vw > 200 and vh > 200:
            return vx, vy, vw, vh
        pw = int(win32api.GetSystemMetrics(0) or 1920)
        ph = int(win32api.GetSystemMetrics(1) or 1080)
        return 0, 0, max(640, pw), max(480, ph)
    except Exception:
        return 0, 0, 1920, 1080


def get_virtual_screen_ltrb() -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) bounds for the Windows virtual desktop."""
    vx, vy, vw, vh = get_virtual_screen_xywh()
    return vx, vy, vx + vw, vy + vh
