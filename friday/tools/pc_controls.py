"""Native Windows hardware, power, radio, display, screenshot & system controls (zero-elevation)."""

from __future__ import annotations

import ctypes
from datetime import datetime
import io
import math
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any
from collections.abc import Callable
import winreg

from PIL import ImageGrab
import psutil
import win32clipboard
import win32con
import win32gui

from friday.tools.win32_utils import load_win32_dll

_USER32 = load_win32_dll("user32")
_POWRPROF = load_win32_dll("powrprof")
_SHELL32 = load_win32_dll("shell32")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _run_ps(script: str, timeout: float = 8.0) -> tuple[bool, str]:
    """Run a hidden PowerShell snippet without flashing a console window."""
    try:
        cp = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        out = (cp.stdout or "").strip()
        err = (cp.stderr or "").strip()
        return cp.returncode == 0, (out or err)
    except Exception as exc:
        return False, str(exc)


# --- Radios (Bluetooth / Wi-Fi / Airplane Mode via WinRT) ---

_WINRT_RADIO_PRELUDE = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
function Await-WinRT($op, $resType) {
    $t = $asTaskGeneric.MakeGenericMethod($resType).Invoke($null, @($op))
    $t.Wait(6000) | Out-Null
    return $t.Result
}
$radios = Await-WinRT ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
"""


def set_radio_state(kind: str, enabled: bool) -> dict[str, Any]:
    """Turn Bluetooth ('bluetooth') or Wi-Fi ('wifi') radio On/Off via WinRT."""
    target_kind = "Bluetooth" if kind.strip().lower() in {"bt", "bluetooth", "блютуз"} else "WiFi"
    target_state = "On" if enabled else "Off"
    script = _WINRT_RADIO_PRELUDE + rf"""
$matched = @($radios | Where-Object {{ "$($_.Kind)" -eq "{target_kind}" }})
if (-not $matched.Count) {{ Write-Output "NOT_FOUND"; exit 2 }}
$resList = @()
foreach ($r in $matched) {{
    $st = Await-WinRT ($r.SetStateAsync([Windows.Devices.Radios.RadioState]::{target_state})) ([Windows.Devices.Radios.RadioAccessStatus])
    $resList += "$st"
}}
Write-Output ($resList -join ',')
"""
    ok, raw = _run_ps(script, timeout=10.0)
    if "NOT_FOUND" in raw:
        return {"status": "not_found", "kind": target_kind, "error": f"Адаптер {target_kind} не найден."}
    if not ok or "Denied" in raw:
        return {"status": "error", "kind": target_kind, "error": raw or "Не удалось изменить состояние радио."}
    return {
        "status": "ok",
        "kind": target_kind,
        "enabled": bool(enabled),
        "access": raw,
    }


def set_airplane_mode(enabled: bool) -> dict[str, Any]:
    """Toggle all Wi-Fi + Bluetooth radios (true = Airplane mode On, false = Off)."""
    target_state = "Off" if enabled else "On"
    script = _WINRT_RADIO_PRELUDE + rf"""
if (-not $radios.Count) {{ Write-Output "NOT_FOUND"; exit 2 }}
$changed = @()
foreach ($r in $radios) {{
    $st = Await-WinRT ($r.SetStateAsync([Windows.Devices.Radios.RadioState]::{target_state})) ([Windows.Devices.Radios.RadioAccessStatus])
    $changed += "$($r.Kind)=$st"
}}
Write-Output ($changed -join '; ')
"""
    ok, raw = _run_ps(script, timeout=10.0)
    if "NOT_FOUND" in raw:
        return {"status": "not_found", "error": "Радиомодули Wi-Fi/Bluetooth не обнаружены."}
    if not ok:
        return {"status": "error", "error": raw}
    return {
        "status": "ok",
        "airplane_mode": bool(enabled),
        "details": raw,
    }


# --- Display Brightness & Battery ---


def get_brightness() -> dict[str, Any]:
    """Read current internal/laptop display brightness (0..100)."""
    ok, raw = _run_ps(
        "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop | Select-Object -First 1).CurrentBrightness",
        timeout=5.0,
    )
    if ok and raw.strip().isdigit():
        return {"status": "ok", "percent": int(raw.strip())}
    return {"status": "unsupported", "error": raw or "Монитор не поддерживает WMI-яркость."}


def set_brightness(percent: int) -> dict[str, Any]:
    """Set internal display brightness (0..100%) via WMI."""
    pct = max(0, min(100, int(percent)))
    script = (
        f"$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop | Select-Object -First 1; "
        f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={pct}}} | Out-Null; "
        f"Write-Output {pct}"
    )
    ok, raw = _run_ps(script, timeout=6.0)
    if not ok:
        return {"status": "unsupported", "error": raw or "Не удалось изменить яркость (настольный монитор без DDC/CI)."}
    return {"status": "ok", "percent": pct}


def adjust_brightness(delta: int) -> dict[str, Any]:
    """Increase or decrease display brightness relative to current level."""
    cur = get_brightness()
    if cur.get("status") != "ok":
        return cur
    target = max(5, min(100, int(cur["percent"]) + int(delta)))
    return set_brightness(target)


def get_battery_status() -> dict[str, Any]:
    """Return battery percentage and AC charging status."""
    bat = psutil.sensors_battery()
    if bat is None:
        return {"status": "desktop", "message": "Батарея не обнаружена (стационарное питание)."}
    mins_left = None
    if bat.secsleft and bat.secsleft > 0:
        mins_left = int(bat.secsleft // 60)
    return {
        "status": "ok",
        "percent": int(round(float(bat.percent))),
        "plugged": bool(bat.power_plugged),
        "minutes_left": mins_left,
    }


# --- Screenshots ---


def _copy_pil_to_clipboard(img: Any) -> bool:
    """Copy a PIL RGB image as CF_DIB to the Windows clipboard."""
    try:
        rgb = img.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, "BMP")
        dib_data = buf.getvalue()[14:]  # Strip 14-byte BMP file header
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib_data)
        finally:
            win32clipboard.CloseClipboard()
        return True
    except Exception:
        return False


def take_screenshot(
    active_window: bool = False,
    save_dir: Path | None = None,
    copy_clipboard: bool = True,
) -> dict[str, Any]:
    """Capture full screen or foreground window, save PNG, and copy to clipboard."""
    bbox: tuple[int, int, int, int] | None = None
    win_title = ""
    if active_window:
        try:
            hwnd = int(win32gui.GetForegroundWindow() or 0)
            if hwnd:
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                if right - left >= 50 and bottom - top >= 50:
                    bbox = (left, top, right, bottom)
                    win_title = (win32gui.GetWindowText(hwnd) or "").strip()
        except Exception:
            bbox = None

    try:
        img = ImageGrab.grab(bbox=bbox, all_screens=True)
    except Exception as exc1:
        try:
            img = ImageGrab.grab(bbox=bbox, all_screens=False)
        except Exception as exc2:
            return {"status": "error", "error": f"Не удалось сделать скриншот: {exc2 or exc1}"}

    out_dir = save_dir or (Path.home() / "Pictures" / "Screenshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    fname = f"Friday_{stamp}.png"
    out_path = out_dir / fname
    img.save(str(out_path), format="PNG")

    copied = _copy_pil_to_clipboard(img) if copy_clipboard else False
    return {
        "status": "ok",
        "path": str(out_path),
        "filename": fname,
        "width": img.width,
        "height": img.height,
        "active_window": bool(bbox),
        "window_title": win_title[:80],
        "copied_to_clipboard": copied,
    }


# --- Power & Display State ---


def lock_screen() -> dict[str, Any]:
    """Lock the Windows workstation immediately."""
    try:
        ok = bool(_USER32.LockWorkStation())
        return {"status": "ok" if ok else "error"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def turn_off_display() -> dict[str, Any]:
    """Put connected displays into low-power stand-by mode."""
    def _do() -> None:
        time.sleep(0.35)
        try:
            _USER32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        except Exception:
            pass

    threading.Thread(target=_do, name="friday-display-off", daemon=True).start()
    return {"status": "ok", "action": "display_off"}


def sleep_pc(delay_sec: float = 0.8) -> dict[str, Any]:
    """Put the PC into sleep (Suspend S3/Modern Standby) after a short voice delay."""
    def _do() -> None:
        time.sleep(max(0.1, float(delay_sec)))
        try:
            _POWRPROF.SetSuspendState(ctypes.c_bool(False), ctypes.c_bool(True), ctypes.c_bool(False))
        except Exception:
            subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], check=False, creationflags=_NO_WINDOW)

    threading.Thread(target=_do, name="friday-pc-sleep", daemon=True).start()
    return {"status": "ok", "action": "sleep"}


def sleep_pc_now() -> dict[str, Any]:
    """Put Windows into Suspend (Sleep) immediately from an explicit post-call command."""
    try:
        _POWRPROF.SetSuspendState(ctypes.c_bool(False), ctypes.c_bool(True), ctypes.c_bool(False))
        return {"status": "ok", "action": "sleep_now"}
    except Exception as exc:
        try:
            subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], check=False, creationflags=_NO_WINDOW)
            return {"status": "ok", "action": "sleep_now"}
        except Exception:
            return {"status": "error", "error": str(exc)}


def hibernate_pc(delay_sec: float = 0.8) -> dict[str, Any]:
    """Hibernate the PC after a short voice delay."""
    def _do() -> None:
        time.sleep(max(0.1, float(delay_sec)))
        try:
            _POWRPROF.SetSuspendState(ctypes.c_bool(True), ctypes.c_bool(True), ctypes.c_bool(False))
        except Exception:
            subprocess.run(["shutdown", "/h"], check=False, creationflags=_NO_WINDOW)

    threading.Thread(target=_do, name="friday-pc-hibernate", daemon=True).start()
    return {"status": "ok", "action": "hibernate"}


_POWER_LOCK = threading.Lock()
_POWER_STATE: dict[str, Any] = {
    "action": None,
    "execute_at": 0.0,
    "cancel_event": None,
}
_POWER_CB: Callable[[str | None, int], None] | None = None


def set_power_countdown_callback(cb: Callable[[str | None, int], None] | None) -> None:
    """Register callback(action_or_none, remaining_seconds) for live UI power countdown."""
    global _POWER_CB
    with _POWER_LOCK:
        _POWER_CB = cb


def has_pending_power_action() -> dict[str, Any] | None:
    """Return active shutdown/restart countdown info if one is pending, else None."""
    with _POWER_LOCK:
        action = _POWER_STATE.get("action")
        ev = _POWER_STATE.get("cancel_event")
        execute_at = float(_POWER_STATE.get("execute_at") or 0.0)
        if not action or ev is None or ev.is_set():
            return None
        rem = max(0, int(math.ceil(execute_at - time.monotonic())))
        return {"action": str(action), "remaining_seconds": rem}


def cancel_pending_power_action(run_os_abort: bool = True) -> dict[str, Any]:
    """Cancel any pending local power countdown and optionally run `shutdown /a`."""
    with _POWER_LOCK:
        prev_action = str(_POWER_STATE.get("action") or "")
        ev = _POWER_STATE.get("cancel_event")
        if ev is not None:
            ev.set()
        _POWER_STATE["action"] = None
        _POWER_STATE["execute_at"] = 0.0
        _POWER_STATE["cancel_event"] = None
        cb = _POWER_CB

    if prev_action and cb is not None:
        try:
            cb(None, 0)
        except Exception:
            pass

    os_aborted = False
    if run_os_abort:
        try:
            cp = subprocess.run(
                ["shutdown", "/a"],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
            os_aborted = cp.returncode == 0
        except Exception:
            os_aborted = False

    return {
        "status": "ok" if (prev_action or os_aborted) else "info",
        "had_pending": bool(prev_action),
        "canceled_action": prev_action,
        "os_aborted": os_aborted,
    }


def _start_safe_power_countdown(action: str, delay_sec: int = 15) -> dict[str, Any]:
    """Start an in-process cancelable countdown before invoking OS shutdown/restart."""
    sec = max(10, min(60, int(delay_sec)))
    cancel_pending_power_action(run_os_abort=False)

    cancel_ev = threading.Event()
    execute_at = time.monotonic() + sec
    with _POWER_LOCK:
        _POWER_STATE["action"] = action
        _POWER_STATE["execute_at"] = execute_at
        _POWER_STATE["cancel_event"] = cancel_ev
        cb = _POWER_CB

    if cb is not None:
        try:
            cb(action, sec)
        except Exception:
            pass

    def _worker() -> None:
        last_shown = sec
        while True:
            remaining = execute_at - time.monotonic()
            if remaining <= 0:
                break
            rem_sec = max(1, int(math.ceil(remaining)))
            if rem_sec < last_shown:
                last_shown = rem_sec
                with _POWER_LOCK:
                    cur_cb = (
                        _POWER_CB
                        if (_POWER_STATE.get("cancel_event") is cancel_ev and not cancel_ev.is_set())
                        else None
                    )
                if cur_cb is not None:
                    try:
                        cur_cb(action, rem_sec)
                    except Exception:
                        pass
            if cancel_ev.wait(timeout=min(0.25, max(0.02, remaining))):
                return

        with _POWER_LOCK:
            if cancel_ev.is_set() or _POWER_STATE.get("cancel_event") is not cancel_ev:
                return
            _POWER_STATE["action"] = None
            _POWER_STATE["execute_at"] = 0.0
            _POWER_STATE["cancel_event"] = None
            cur_cb = _POWER_CB

        if cur_cb is not None:
            try:
                cur_cb(None, 0)
            except Exception:
                pass

        flag = "/s" if action == "shutdown" else "/r"
        subprocess.run(
            ["shutdown", flag, "/t", "0"],
            capture_output=True,
            text=True,
            creationflags=_NO_WINDOW,
        )

    threading.Thread(target=_worker, name="friday-power-countdown", daemon=True).start()
    return {"status": "ok", "action": action, "delay_seconds": sec}


def shutdown_now_safe(delay_sec: int = 15) -> dict[str, Any]:
    """Schedule PC shutdown with a cancelable local countdown (no Windows modal popup)."""
    return _start_safe_power_countdown("shutdown", delay_sec=delay_sec)


def restart_now_safe(delay_sec: int = 15) -> dict[str, Any]:
    """Schedule PC restart with a cancelable local countdown (no Windows modal popup)."""
    return _start_safe_power_countdown("restart", delay_sec=delay_sec)


# --- Theme, Recycle Bin, Clipboard & Utilities ---


def set_windows_theme(dark: bool) -> dict[str, Any]:
    """Switch Windows Apps & System light/dark theme via HKCU Personalize."""
    val = 0 if dark else 1
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
            winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)
        # Notify Explorer / apps that theme settings changed
        _USER32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 500, None)
        return {"status": "ok", "theme": "dark" if dark else "light"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def empty_recycle_bin() -> dict[str, Any]:
    """Empty the Windows Recycle Bin silently without confirmation prompts."""
    try:
        # Flags: SHERB_NOCONFIRMATION (1) | SHERB_NOPROGRESSUI (2) | SHERB_NOSOUND (4) = 7
        hr = int(_SHELL32.SHEmptyRecycleBinW(None, None, 0x7))
        if hr in {0, -2147418113, 0x8000FFFF}:
            return {"status": "already_empty" if hr != 0 else "ok"}
        return {"status": "error", "hresult": hr}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def read_clipboard_text() -> dict[str, Any]:
    """Read current Unicode text from the Windows clipboard without altering foreground app."""
    txt = ""
    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    txt = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
            finally:
                win32clipboard.CloseClipboard()
            break
        except Exception:
            time.sleep(0.04)
    return {"status": "ok" if txt else "empty", "text": txt[:4000]}


def clear_clipboard() -> dict[str, Any]:
    """Clear the Windows clipboard."""
    prev_text = ""
    try:
        prev_res = read_clipboard_text()
        if prev_res.get("status") == "ok":
            prev_text = str(prev_res.get("text") or "")
    except Exception:
        prev_text = ""
    try:
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
        finally:
            win32clipboard.CloseClipboard()
        if prev_text:
            try:
                from friday.core.undo import record_undo

                record_undo(
                    "clipboard_write",
                    "очистка буфера обмена",
                    {"previous_text": prev_text},
                    source="pc_controls",
                )
            except Exception:
                pass
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def write_clipboard_text(text: str) -> dict[str, Any]:
    """Write Unicode text into the Windows clipboard with brief retry on contention."""
    val = str(text or "")
    for _ in range(4):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, val)
            finally:
                win32clipboard.CloseClipboard()
            return {"status": "ok", "chars": len(val)}
        except Exception:
            time.sleep(0.04)
    return {"status": "error", "error": "Не удалось открыть буфер обмена Windows."}


def read_clipboard_image_png() -> bytes | None:
    """Return PNG bytes if Windows clipboard currently holds an image, else None."""
    try:
        from PIL import Image

        grabbed = ImageGrab.grabclipboard()
        if isinstance(grabbed, Image.Image):
            buf = io.BytesIO()
            grabbed.convert("RGBA").save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        pass
    return None


_SETTINGS_URI_MAP: dict[str, str] = {
    "": "ms-settings:",
    "windows": "ms-settings:",
    "bluetooth": "ms-settings:bluetooth",
    "блютуз": "ms-settings:bluetooth",
    "wifi": "ms-settings:network-wifi",
    "вайфай": "ms-settings:network-wifi",
    "сеть": "ms-settings:network",
    "звук": "ms-settings:sound",
    "звука": "ms-settings:sound",
    "экран": "ms-settings:display",
    "экрана": "ms-settings:display",
    "дисплей": "ms-settings:display",
    "батарея": "ms-settings:batterysaver",
    "батареи": "ms-settings:batterysaver",
    "питание": "ms-settings:powersleep",
    "приложения": "ms-settings:appsfeatures",
    "обновления": "ms-settings:windowsupdate",
}


def open_windows_settings(page: str = "") -> dict[str, Any]:
    """Open Windows Settings directly to a specific ms-settings page."""
    clean = (page or "").strip().lower()
    uri = _SETTINGS_URI_MAP.get(clean, "ms-settings:")
    try:
        os.startfile(uri)
        return {"status": "ok", "uri": uri}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def open_task_manager() -> dict[str, Any]:
    """Launch Windows Task Manager."""
    try:
        subprocess.Popen(["taskmgr.exe"], creationflags=_NO_WINDOW)
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


_EN_KEYS = "`~qwertyuiop[]asdfghjkl;'zxcvbnm,.QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>/@#$^&?"
_RU_VALS = "ёЁйцукенгшщзхъфывапролджэячсмитьбюЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ.\"№;:?,"
_EN_TO_RU_MAP = str.maketrans(dict(zip(_EN_KEYS, _RU_VALS, strict=False)))
_RU_TO_EN_MAP = str.maketrans(dict(zip(_RU_VALS[:66], _EN_KEYS[:66], strict=True)))


def convert_keyboard_layout(text: str) -> str:
    """Convert mistyped text between QWERTY (EN) and ЙЦУКЕН (RU) layouts."""
    raw = str(text or "")
    if not raw.strip():
        return raw
    lat_cnt = sum(1 for ch in raw if ("a" <= ch.lower() <= "z"))
    cyr_cnt = sum(1 for ch in raw if ("а" <= ch.lower() <= "я") or ch.lower() == "ё")
    return raw.translate(_EN_TO_RU_MAP if lat_cnt >= cyr_cnt else _RU_TO_EN_MAP)


def fix_selected_keyboard_layout() -> dict[str, Any]:
    """Copy currently selected mistyped text, flip QWERTY <-> ЙЦУКЕН, and paste back in place."""
    from friday.tools.windows_manager import send_hotkey_combo

    send_hotkey_combo("ctrl+c", ensure_target=True)
    time.sleep(0.12)
    clip = read_clipboard_text()
    original = str(clip.get("text") or "")
    if not original.strip():
        return {"status": "empty", "error": "Выдели текст перед командой."}
    converted = convert_keyboard_layout(original)
    wres = write_clipboard_text(converted)
    if wres.get("status") != "ok":
        return {"status": "error", "error": str(wres.get("error") or "Ошибка буфера обмена.")}
    time.sleep(0.06)
    send_hotkey_combo("ctrl+v", ensure_target=True)
    return {"status": "ok", "original": original[:200], "converted": converted[:200]}


def restart_explorer() -> dict[str, Any]:
    """Restart Windows Explorer cleanly."""
    try:
        subprocess.run(["taskkill", "/F", "/IM", "explorer.exe"], capture_output=True, creationflags=_NO_WINDOW)
        time.sleep(0.4)
        subprocess.Popen(["explorer.exe"])
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
