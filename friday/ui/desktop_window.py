"""Native frameless Windows Edge WebView2 desktop window hosting Friday's settings UI."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Any

from friday.config import PROJECT_ROOT
from friday.tools.win32_utils import load_win32_dll
from friday.ui.tray import build_friday_ico_bytes

_USER32 = load_win32_dll("user32")
_DWMAPI = load_win32_dll("dwmapi")
_SHELL32 = load_win32_dll("shell32")

_EDGE_HT = {
    "w": 10,   # HTLEFT
    "e": 11,   # HTRIGHT
    "n": 12,   # HTTOP
    "nw": 13,  # HTTOPLEFT
    "ne": 14,  # HTTOPRIGHT
    "s": 15,   # HTBOTTOM
    "sw": 16,  # HTBOTTOMLEFT
    "se": 17,  # HTBOTTOMRIGHT
}


def _ensure_icon_file() -> Path:
    """Write Friday's multi-size .ico file into cache/ and return its path."""
    ico_path = PROJECT_ROOT / "cache" / "friday_icon.ico"
    try:
        ico_path.parent.mkdir(parents=True, exist_ok=True)
        if not ico_path.is_file() or ico_path.stat().st_size < 100:
            ico_path.write_bytes(build_friday_ico_bytes())
    except Exception:
        pass
    return ico_path


class _WindowApi:
    """JS bridge exposed to window.pywebview.api for custom titlebar controls and edge resize."""

    def __init__(self, title: str = "Пятница — Настройки") -> None:
        self._window: Any = None
        self._title = title
        self._maximized = False

    def bind(self, win: Any) -> None:
        self._window = win

    def minimize(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def toggle_maximize(self) -> None:
        if self._window is None:
            return
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True

    def close(self) -> None:
        if self._window is not None:
            self._window.destroy()

    def start_resize(self, edge: str) -> None:
        ht = _EDGE_HT.get(str(edge or "").strip().lower())
        if not ht or self._maximized:
            return
        try:
            hwnd = int(_USER32.FindWindowW(None, self._title) or 0)
            if not hwnd:
                return
            _USER32.ReleaseCapture()
            # WM_NCLBUTTONDOWN = 0x00A1
            _USER32.SendMessageW(hwnd, 0x00A1, ht, 0)
        except Exception:
            pass


def _apply_win11_window_polish(title: str, ico_path: Path) -> None:
    """Enable Win11 rounded corners and set Friday's icon on taskbar/Alt+Tab."""
    try:
        hwnd = int(_USER32.FindWindowW(None, title) or 0)
        if not hwnd:
            return
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dark = ctypes.c_int(1)
        _DWMAPI.DwmSetWindowAttribute(
            hwnd,
            20,
            ctypes.byref(dark),
            ctypes.sizeof(dark),
        )
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        pref = ctypes.c_int(2)
        _DWMAPI.DwmSetWindowAttribute(
            hwnd,
            33,
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )
        if ico_path.is_file():
            # IMAGE_ICON=1, LR_LOADFROMFILE|LR_DEFAULTSIZE = 0x0050
            hicon = _USER32.LoadImageW(0, str(ico_path), 1, 0, 0, 0x00000010 | 0x00000040)
            if hicon:
                # WM_SETICON = 0x0080 (0=ICON_SMALL, 1=ICON_BIG)
                _USER32.SendMessageW(hwnd, 0x0080, 0, hicon)
                _USER32.SendMessageW(hwnd, 0x0080, 1, hicon)
    except Exception:
        pass


def main() -> int:
    try:
        _SHELL32.SetCurrentProcessExplicitAppUserModelID("Friday.Settings.App")
    except Exception:
        pass

    import webview

    title = "Пятница — Настройки"
    ico_path = _ensure_icon_file()
    url = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else "http://127.0.0.1:18766"
    api = _WindowApi(title=title)
    win = webview.create_window(
        title,
        url=url,
        js_api=api,
        width=1180,
        height=780,
        min_size=(680, 480),
        background_color="#09090b",
        frameless=True,
        easy_drag=False,
        resizable=True,
    )
    api.bind(win)
    win.events.shown += lambda: _apply_win11_window_polish(title, ico_path)
    icon_arg = str(ico_path) if ico_path.is_file() else None
    try:
        webview.start(gui="edgechromium", icon=icon_arg)
    except Exception:
        webview.start(icon=icon_arg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
