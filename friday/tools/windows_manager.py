"""Win32 window management, fast clipboard typing, and smart app/browser focus."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import threading
import time
from typing import Any

import psutil
import win32api
import win32clipboard
import win32con
import win32gui
import win32process

from friday.core.wait_utils import poll_until
from friday.tools.win32_utils import load_win32_dll

_SHCORE = load_win32_dll("shcore")
_USER32 = load_win32_dll("user32")
_DWMAPI = load_win32_dll("dwmapi")


def enable_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness so Win32 and UIA coordinates match."""
    try:
        _SHCORE.SetProcessDpiAwareness(2)
    except Exception:
        try:
            _USER32.SetProcessDPIAware()
        except Exception:
            pass


enable_dpi_awareness()

BROWSER_PROCESSES: set[str] = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "browser.exe",  # Yandex Browser
    "vivaldi.exe",
    "arc.exe",
}

_CHROME_ALIAS = {"is_browser": True, "processes": ["chrome.exe"], "titles": ["google chrome", "chrome"], "shortcuts": ["google chrome", "chrome"]}
_YANDEX_ALIAS = {"is_browser": True, "processes": ["browser.exe"], "titles": ["yandex", "яндекс"], "shortcuts": ["yandex", "яндекс"]}
_EDGE_ALIAS = {"is_browser": True, "processes": ["msedge.exe"], "titles": ["edge"], "shortcuts": ["microsoft edge", "edge"]}
_OPERA_ALIAS = {"is_browser": True, "processes": ["opera.exe"], "titles": ["opera"], "shortcuts": ["opera"]}
_FIREFOX_ALIAS = {"is_browser": True, "processes": ["firefox.exe"], "titles": ["firefox", "mozilla firefox"], "shortcuts": ["firefox", "mozilla firefox"]}
_TG_ALIAS = {"processes": ["ayugram.exe", "telegram.exe"], "titles": ["ayugram", "telegram"], "shortcuts": ["ayugram", "telegram"]}

APP_ALIASES: dict[str, dict[str, Any]] = {
    "браузер": {
        "is_browser": True,
        "processes": list(BROWSER_PROCESSES),
        "titles": ["chrome", "edge", "firefox", "yandex", "яндекс", "brave", "opera"],
        "shortcuts": ["brave", "google chrome", "microsoft edge", "yandex", "firefox"],
    },
    "брейв": {
        "is_browser": True,
        "processes": ["brave.exe"],
        "titles": ["brave"],
        "shortcuts": ["brave"],
    },
    "brave": {
        "is_browser": True,
        "processes": ["brave.exe"],
        "titles": ["brave"],
        "shortcuts": ["brave"],
    },
    "интернет": {
        "is_browser": True,
        "processes": list(BROWSER_PROCESSES),
        "titles": ["chrome", "edge", "firefox", "yandex", "яндекс"],
        "shortcuts": ["google chrome", "microsoft edge", "yandex"],
    },
    "хром": dict(_CHROME_ALIAS),
    "chrome": dict(_CHROME_ALIAS),
    "яндекс": dict(_YANDEX_ALIAS),
    "yandex": dict(_YANDEX_ALIAS),
    "эдж": dict(_EDGE_ALIAS),
    "edge": dict(_EDGE_ALIAS),
    "опера": dict(_OPERA_ALIAS),
    "opera": dict(_OPERA_ALIAS),
    "фаерфокс": dict(_FIREFOX_ALIAS),
    "firefox": dict(_FIREFOX_ALIAS),
    "антигравити": {"processes": ["antigravity.exe"], "titles": ["antigravity"], "shortcuts": ["antigravity"]},
    "вс код": {"processes": ["code.exe"], "titles": ["visual studio code"], "shortcuts": ["visual studio code"]},
    "телега": dict(_TG_ALIAS),
    "телеграм": dict(_TG_ALIAS),
    "тг": dict(_TG_ALIAS),
    "telegram": dict(_TG_ALIAS),
    "аюграм": {
        "processes": ["ayugram.exe"],
        "titles": ["ayugram"],
        "shortcuts": ["ayugram"],
    },
    "ayugram": {
        "processes": ["ayugram.exe"],
        "titles": ["ayugram"],
        "shortcuts": ["ayugram"],
    },
    "дискорд": {
        "processes": ["discord.exe"],
        "titles": ["discord"],
        "shortcuts": ["discord"],
    },
    "проводник": {
        "processes": ["explorer.exe"],
        "titles": ["проводник", "explorer"],
        "system_cmd": "explorer.exe",
    },
    "блокнот": {
        "processes": ["notepad.exe"],
        "titles": ["блокнот", "notepad"],
        "system_cmd": "notepad.exe",
    },
    "калькулятор": {
        "processes": ["calculatorapp.exe", "calc.exe"],
        "titles": ["калькулятор", "calculator"],
        "system_cmd": "calc.exe",
    },
    "стим": {
        "processes": ["steam.exe", "steamwebhelper.exe"],
        "titles": ["steam"],
        "shortcuts": ["steam"],
    },
    "спотифай": {
        "processes": ["spotify.exe"],
        "titles": ["spotify"],
        "shortcuts": ["spotify"],
    },
    "спотик": {
        "processes": ["spotify.exe"],
        "titles": ["spotify"],
        "shortcuts": ["spotify"],
    },
    "spotify": {
        "processes": ["spotify.exe"],
        "titles": ["spotify"],
        "shortcuts": ["spotify"],
    },
    "cmd": {
        "processes": ["cmd.exe", "windowsterminal.exe"],
        "titles": ["командная строка", "command prompt", "cmd.exe"],
        "system_cmd": "cmd.exe",
    },
    "цмд": {
        "processes": ["cmd.exe", "windowsterminal.exe"],
        "titles": ["командная строка", "command prompt", "cmd.exe"],
        "system_cmd": "cmd.exe",
    },
    "командная строка": {
        "processes": ["cmd.exe", "windowsterminal.exe"],
        "titles": ["командная строка", "command prompt", "cmd.exe"],
        "system_cmd": "cmd.exe",
    },
    "командную строку": {
        "processes": ["cmd.exe", "windowsterminal.exe"],
        "titles": ["командная строка", "command prompt", "cmd.exe"],
        "system_cmd": "cmd.exe",
    },
    "powershell": {
        "processes": ["powershell.exe", "pwsh.exe", "windowsterminal.exe"],
        "titles": ["powershell", "windows powershell"],
        "system_cmd": "powershell.exe",
    },
    "павершелл": {
        "processes": ["powershell.exe", "pwsh.exe", "windowsterminal.exe"],
        "titles": ["powershell", "windows powershell"],
        "system_cmd": "powershell.exe",
    },
    "повершелл": {
        "processes": ["powershell.exe", "pwsh.exe", "windowsterminal.exe"],
        "titles": ["powershell", "windows powershell"],
        "system_cmd": "powershell.exe",
    },
    "терминал": {
        "processes": ["windowsterminal.exe", "powershell.exe"],
        "titles": ["terminal", "терминал", "powershell"],
        "system_cmd": "powershell.exe",
    },
    "terminal": {
        "processes": ["windowsterminal.exe", "powershell.exe"],
        "titles": ["terminal", "терминал", "powershell"],
        "system_cmd": "powershell.exe",
    },
}

_EXCLUDED_TITLES = {
    "Program Manager",
    "Пятница",
    "Пятница — Настройки",
    "Пятница — Виджет",
    "Пятница Console",
    "Пятница Dynamic Island",
    "Пятница Overlay",
}

_OWN_HWNDS: set[int] = set()
_LAST_EXTERNAL_HWND: int = 0
_TRACKER_LOCK = threading.Lock()
_TRACKER_STARTED = False

_SPECIAL_VK: dict[str, int] = {
    "ctrl": win32con.VK_CONTROL,
    "control": win32con.VK_CONTROL,
    "alt": win32con.VK_MENU,
    "shift": win32con.VK_SHIFT,
    "win": win32con.VK_LWIN,
    "enter": win32con.VK_RETURN,
    "return": win32con.VK_RETURN,
    "esc": win32con.VK_ESCAPE,
    "escape": win32con.VK_ESCAPE,
    "tab": win32con.VK_TAB,
    "backspace": win32con.VK_BACK,
    "space": win32con.VK_SPACE,
    "delete": win32con.VK_DELETE,
    "del": win32con.VK_DELETE,
    "up": win32con.VK_UP,
    "down": win32con.VK_DOWN,
    "left": win32con.VK_LEFT,
    "right": win32con.VK_RIGHT,
    "home": win32con.VK_HOME,
    "end": win32con.VK_END,
    "pgup": win32con.VK_PRIOR,
    "pgdn": win32con.VK_NEXT,
    "volume_up": 0xAF,
    "volume_down": 0xAE,
    "volume_mute": 0xAD,
    "play_pause": 0xB3,
    "media_stop": 0xB2,
    "next_track": 0xB0,
    "prev_track": 0xB1,
}
_GLOBAL_MEDIA_KEYS = {
    "volume_up",
    "volume_down",
    "volume_mute",
    "play_pause",
    "media_stop",
    "next_track",
    "prev_track",
}
for _i in range(1, 13):
    _SPECIAL_VK[f"f{_i}"] = getattr(win32con, f"VK_F{_i}")


def _get_process_name(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid <= 0:
            return ""
        return psutil.Process(pid).name()
    except Exception:
        return ""


def _resolve_root_hwnd(hwnd: int) -> int:
    if not hwnd:
        return 0
    try:
        root = win32gui.GetAncestor(hwnd, win32con.GA_ROOT)
        return int(root or hwnd)
    except Exception:
        return hwnd


def register_own_hwnd(hwnd: int) -> None:
    """Register Friday's own console/overlay HWND so it is never targeted by automation."""
    global _LAST_EXTERNAL_HWND
    if not hwnd:
        return
    _OWN_HWNDS.add(hwnd)
    root = _resolve_root_hwnd(hwnd)
    if root:
        _OWN_HWNDS.add(root)
    if _LAST_EXTERNAL_HWND in (hwnd, root):
        _LAST_EXTERNAL_HWND = 0


def is_own_window(hwnd: int) -> bool:
    """Return True if hwnd belongs to Friday itself or is invalid."""
    if not hwnd:
        return True
    if hwnd in _OWN_HWNDS:
        return True
    root = _resolve_root_hwnd(hwnd)
    if root in _OWN_HWNDS:
        return True
    try:
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if title in _EXCLUDED_TITLES:
            return True
    except Exception:
        return True
    return False


def set_last_external_hwnd(hwnd: int) -> None:
    """Remember the most recent non-Friday visible window handle."""
    global _LAST_EXTERNAL_HWND
    if not hwnd or not win32gui.IsWindow(hwnd):
        return
    if is_own_window(hwnd):
        return
    _LAST_EXTERNAL_HWND = hwnd


def start_focus_tracker() -> None:
    """Start a lightweight background thread tracking the last external active window."""
    global _TRACKER_STARTED
    with _TRACKER_LOCK:
        if _TRACKER_STARTED:
            return
        _TRACKER_STARTED = True

    def _loop() -> None:
        while True:
            try:
                fg = win32gui.GetForegroundWindow()
                if fg and win32gui.IsWindow(fg) and win32gui.IsWindowVisible(fg):
                    if not is_own_window(fg):
                        set_last_external_hwnd(fg)
            except Exception:
                pass
            time.sleep(0.25)

    threading.Thread(target=_loop, name="friday-focus-tracker", daemon=True).start()


def ensure_external_foreground() -> dict[str, Any]:
    """Ensure a non-Friday window has focus before sending hotkeys, text, or UIA scans."""
    fg = win32gui.GetForegroundWindow()
    if fg and win32gui.IsWindow(fg) and not is_own_window(fg):
        set_last_external_hwnd(fg)
        return {
            "hwnd": fg,
            "title": (win32gui.GetWindowText(fg) or "").strip(),
            "process_name": _get_process_name(fg),
            "switched": False,
        }

    # Try last active external window first
    if (
        _LAST_EXTERNAL_HWND
        and win32gui.IsWindow(_LAST_EXTERNAL_HWND)
        and win32gui.IsWindowVisible(_LAST_EXTERNAL_HWND)
        and not is_own_window(_LAST_EXTERNAL_HWND)
    ):
        if force_focus_window(_LAST_EXTERNAL_HWND):
            return {
                "hwnd": _LAST_EXTERNAL_HWND,
                "title": (win32gui.GetWindowText(_LAST_EXTERNAL_HWND) or "").strip(),
                "process_name": _get_process_name(_LAST_EXTERNAL_HWND),
                "switched": True,
            }

    # Fallback: top non-minimized external window in Z-order
    candidates = [w for w in list_open_windows() if not w["is_minimized"]]
    if not candidates:
        candidates = list_open_windows()

    for win in candidates:
        if force_focus_window(win["hwnd"]):
            set_last_external_hwnd(win["hwnd"])
            return {
                "hwnd": win["hwnd"],
                "title": win["title"],
                "process_name": win["process_name"],
                "switched": True,
            }

    raise RuntimeError(
        "Нет открытого целевого окна (в фокусе окно Пятницы). "
        "Сначала открой нужное приложение через focus_or_open_app."
    )


def _is_dwm_cloaked(hwnd: int) -> bool:
    """Return True if a Windows 10/11 window is DWM-cloaked (ghost UWP/system window)."""
    try:
        cloaked = ctypes.c_int(0)
        hr = _DWMAPI.DwmGetWindowAttribute(
            ctypes.wintypes.HWND(hwnd),
            ctypes.c_int(14),  # DWMWA_CLOAKED
            ctypes.byref(cloaked),
            ctypes.sizeof(cloaked),
        )
        return hr == 0 and cloaked.value != 0
    except Exception:
        return False


def _is_real_app_window(hwnd: int) -> bool:
    """Match real Windows Alt+Tab user windows (skip tool/ghost/cloaked/owned popups)."""
    try:
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        is_app_win = bool(ex_style & win32con.WS_EX_APPWINDOW)
        if (ex_style & win32con.WS_EX_TOOLWINDOW) and not is_app_win:
            return False
        owner = win32gui.GetWindow(hwnd, win32con.GW_OWNER)
        if owner and not is_app_win:
            return False
        if _is_dwm_cloaked(hwnd):
            return False
    except Exception:
        return False
    return True


def list_open_windows(exclude_hwnds: set[int] | None = None) -> list[dict[str, Any]]:
    """Return real visible Alt+Tab top-level windows in Z-order (most recent first)."""
    excluded = (exclude_hwnds or set()) | _OWN_HWNDS
    foreground_hwnd = win32gui.GetForegroundWindow()
    windows: list[dict[str, Any]] = []

    def _enum_cb(hwnd: int, _extra: Any) -> bool:
        if hwnd in excluded or _resolve_root_hwnd(hwnd) in excluded or not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title or title in _EXCLUDED_TITLES or title.lower() in _IGNORED_TRAY_TITLES:
            return True
        if not _is_real_app_window(hwnd):
            return True
        is_minimized = bool(win32gui.IsIconic(hwnd))
        # Minimized windows report (-32000, -32000, ... 27px) via GetWindowRect; use rcNormalPosition instead
        try:
            if is_minimized:
                rect = win32gui.GetWindowPlacement(hwnd)[4]
            else:
                rect = win32gui.GetWindowRect(hwnd)
            if (rect[2] - rect[0]) < 80 or (rect[3] - rect[1]) < 60:
                return True
        except Exception:
            return True

        proc_name = _get_process_name(hwnd)
        windows.append(
            {
                "hwnd": hwnd,
                "title": title,
                "process_name": proc_name,
                "is_minimized": is_minimized,
                "is_active": hwnd == foreground_hwnd,
            }
        )
        return True

    win32gui.EnumWindows(_enum_cb, None)
    return windows


def _activate_foreground_alt(hwnd: int) -> None:
    alt_pressed = False
    try:
        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        alt_pressed = True
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    finally:
        if alt_pressed:
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)


def force_focus_window(hwnd: int) -> bool:
    """Restore if minimized and reliably bring the target window to foreground."""
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False

    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            poll_until(lambda: not win32gui.IsIconic(hwnd), timeout=0.12, interval=0.015)

        if win32gui.GetForegroundWindow() == hwnd:
            return True

        # Pressing & releasing Alt unlocks SetForegroundWindow across processes.
        _activate_foreground_alt(hwnd)
        if poll_until(lambda: win32gui.GetForegroundWindow() == hwnd, timeout=0.15, interval=0.015):
            return True

        # One retry after explicit SW_SHOW for background/restored Chromium windows
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        _activate_foreground_alt(hwnd)
        return bool(poll_until(lambda: win32gui.GetForegroundWindow() == hwnd, timeout=0.15, interval=0.015))
    except Exception:
        return False


def _resolve_vk(token: str) -> int | None:
    key = token.strip().lower()
    if key in _SPECIAL_VK:
        return _SPECIAL_VK[key]
    if len(key) == 1:
        if "a" <= key <= "z":
            return ord(key.upper())
        if "0" <= key <= "9":
            return ord(key)
        vk = win32api.VkKeyScan(key)
        if vk != -1:
            return vk & 0xFF
    return None


def send_hotkey_combo(keys: str, ensure_target: bool = False) -> dict[str, Any]:
    """Send a keyboard shortcut like 'ctrl+t', 'alt+f4', or 'enter'."""
    parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
    if not parts:
        raise ValueError("Empty hotkey specification")

    is_global_media = len(parts) == 1 and parts[0] in _GLOBAL_MEDIA_KEYS
    target_info: dict[str, Any] | None = None
    if ensure_target and not is_global_media:
        target_info = ensure_external_foreground()

    vks: list[int] = []
    for part in parts:
        vk = _resolve_vk(part)
        if vk is None:
            raise ValueError(f"Unknown key in combo: {part}")
        vks.append(vk)

    flags_down = win32con.KEYEVENTF_EXTENDEDKEY if is_global_media else 0
    flags_up = win32con.KEYEVENTF_KEYUP | (win32con.KEYEVENTF_EXTENDEDKEY if is_global_media else 0)

    pressed: list[int] = []
    try:
        for vk in vks:
            win32api.keybd_event(vk, 0, flags_down, 0)
            pressed.append(vk)
            time.sleep(0.015)
    finally:
        for vk in reversed(pressed):
            win32api.keybd_event(vk, 0, flags_up, 0)
            time.sleep(0.01)

    res: dict[str, Any] = {"status": "ok", "message": f"Pressed {keys}"}
    if target_info:
        res["window_title"] = target_info["title"]
        res["process_name"] = target_info["process_name"]
        res["switched"] = target_info["switched"]
    return res


def control_system_media(action: str, steps: int = 1) -> dict[str, Any]:
    """Control Windows global media playback & volume in the background (without focusing or opening Spotify/players)."""
    act = (action or "").strip().lower()
    mapping = {
        "next": "next_track",
        "next_track": "next_track",
        "prev": "prev_track",
        "previous": "prev_track",
        "prev_track": "prev_track",
        "play": "play_pause",
        "pause": "play_pause",
        "play_pause": "play_pause",
        "toggle": "play_pause",
        "stop": "media_stop",
        "volume_up": "volume_up",
        "up": "volume_up",
        "volume_down": "volume_down",
        "down": "volume_down",
        "mute": "volume_mute",
        "unmute": "volume_mute",
        "volume_mute": "volume_mute",
    }
    key = mapping.get(act)
    if not key:
        return {
            "error": (
                f"Неизвестное медиа-действие '{action}'. "
                "Доступны: next, prev, play_pause, stop, volume_up, volume_down, mute."
            )
        }
    count = max(1, min(15, int(steps))) if key in {"volume_up", "volume_down"} else 1
    for _ in range(count):
        send_hotkey_combo(key, ensure_target=False)
        if count > 1:
            time.sleep(0.02)
    return {"status": "ok", "action": key, "steps": count, "background": True}


def manage_window_state(action: str, app_name: str = "") -> dict[str, Any]:
    """Minimize, maximize, restore, close, or snap left/right any open window (or active external window if app_name is empty)."""
    act = (action or "").strip().lower()
    if act not in {"minimize", "maximize", "restore", "close", "snap_left", "snap_right"}:
        return {
            "error": (
                f"Неизвестное действие с окном '{action}'. "
                "Доступны: minimize, maximize, restore, close, snap_left, snap_right."
            )
        }

    windows = list_open_windows()
    target: dict[str, Any] | None = None
    if app_name.strip():
        target = _find_matching_window(app_name, windows)
        if not target:
            return {"status": "not_found", "message": f"Открытое окно '{app_name}' не найдено."}
    else:
        ext = ensure_external_foreground()
        target = {"hwnd": ext["hwnd"], "title": ext["title"], "process_name": ext["process_name"]}

    hwnd = int(target["hwnd"])
    if act == "minimize":
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    elif act == "maximize":
        force_focus_window(hwnd)
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    elif act == "restore":
        force_focus_window(hwnd)
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    elif act == "close":
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    elif act == "snap_left":
        force_focus_window(hwnd)
        time.sleep(0.08)
        send_hotkey_combo("win+left", ensure_target=False)
    elif act == "snap_right":
        force_focus_window(hwnd)
        time.sleep(0.08)
        send_hotkey_combo("win+right", ensure_target=False)

    return {
        "status": "ok",
        "action": act,
        "title": target["title"],
        "process_name": target["process_name"],
    }


_PROTECTED_OTHER_PROCS = {
    "explorer.exe",
    "taskmgr.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "applicationframehost.exe",
}


def manage_other_windows(action: str = "close") -> dict[str, Any]:
    """Close or minimize all open external Alt+Tab windows except the currently active target window."""
    act = (action or "close").strip().lower()
    if act not in {"close", "minimize"}:
        return {"status": "error", "error": f"Неизвестное действие '{action}' (допустимо close/minimize)."}

    try:
        keep_info = ensure_external_foreground()
        keep_hwnd = int(keep_info.get("hwnd") or 0)
        keep_title = str(keep_info.get("title") or "").strip()
    except Exception:
        keep_hwnd = int(win32gui.GetForegroundWindow() or 0)
        keep_title = (win32gui.GetWindowText(keep_hwnd) or "").strip() if keep_hwnd else ""

    if not keep_hwnd or is_own_window(keep_hwnd):
        wins_now = list_open_windows()
        if not wins_now:
            return {"status": "not_found", "error": "Нет открытых окон."}
        keep_hwnd = int(wins_now[0]["hwnd"])
        keep_title = str(wins_now[0]["title"])

    affected: list[str] = []
    for win in list_open_windows(exclude_hwnds={keep_hwnd}):
        hwnd = int(win["hwnd"])
        if hwnd == keep_hwnd or is_own_window(hwnd):
            continue
        pname = str(win.get("process_name") or "").lower()
        if pname in _PROTECTED_OTHER_PROCS:
            continue
        if act == "close":
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        else:
            if not win.get("is_minimized"):
                win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        affected.append(str(win.get("title") or pname or hwnd))

    return {
        "status": "ok",
        "action": act,
        "kept": keep_title,
        "affected_count": len(affected),
        "affected": affected[:10],
    }


def close_all_windows() -> dict[str, Any]:
    """Gracefully close all open external Alt+Tab app windows (via WM_CLOSE) without touching Friday or Windows shell."""
    own_pid = os.getpid()
    closed: list[str] = []
    for win in list_open_windows():
        hwnd = int(win["hwnd"])
        if is_own_window(hwnd):
            continue
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == own_pid:
                continue
        except Exception:
            pass
        pname = str(win.get("process_name") or "").lower()
        if pname in _PROTECTED_OTHER_PROCS:
            continue
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        closed.append(str(win.get("title") or pname or hwnd))
    return {
        "status": "ok",
        "action": "close_all",
        "closed_count": len(closed),
        "closed": closed[:15],
    }


def _open_clipboard_retry(retries: int = 5) -> bool:
    for _ in range(retries):
        try:
            win32clipboard.OpenClipboard()
            return True
        except Exception:
            time.sleep(0.02)
    return False


def paste_text_fast(text: str, ensure_target: bool = False) -> None:
    """Copy text to clipboard, paste with Ctrl+V, and restore previous text or image clipboard."""
    prev_fmt: int | None = None
    prev_data: Any = None

    if _open_clipboard_retry():
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                prev_fmt = win32con.CF_UNICODETEXT
                prev_data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
            elif win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB):
                prev_fmt = win32con.CF_DIB
                prev_data = win32clipboard.GetClipboardData(win32con.CF_DIB)
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
    else:
        raise RuntimeError("Could not open Windows clipboard")

    time.sleep(0.02)
    send_hotkey_combo("ctrl+v", ensure_target=ensure_target)
    time.sleep(0.22)

    if prev_fmt is not None and prev_data is not None and _open_clipboard_retry():
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(prev_fmt, prev_data)
        except Exception:
            pass
        finally:
            win32clipboard.CloseClipboard()


from friday.tools.windows_launcher import (
    _CYR_TO_LAT,
    _IGNORED_TRAY_TITLES,
    _find_browser_exe,
    _find_matching_window,
    _find_shortcut_or_exe,
    _fuzzy_match,
    _get_exe_for_hwnd,
    _is_pip_title,
    _normalize_and_encode_url,
    _phonetic_key,
    _pick_browser_window,
    _resolve_alias,
    _shortcut_search_dirs,
    _wake_running_tray_app,
    focus_or_open_app,
    open_url_in_browser,
)
from friday.tools.windows_media_ui import (
    get_now_playing_info,
    play_track_in_spotify,
)
