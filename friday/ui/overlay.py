"""Dynamic Island HUD and Alt+V global voice hotkey (headless, no Alt+J Tk popup)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import threading
from collections.abc import Callable

import win32con
import win32gui

from friday.config import (
    get_dictation_hotkey,
    get_region_hotkey,
    get_scene_load_hotkey,
    get_scene_save_hotkey,
)
from friday.core.agent import FridayAgent, StepCallback
from friday.tools.win32_utils import load_win32_dll
from friday.tools.windows_manager import is_own_window, set_last_external_hwnd
from friday.ui.island import DynamicIsland

_USER32 = load_win32_dll("user32")
_KERNEL32 = load_win32_dll("kernel32")

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
VK_V = ord("V")
VK_SPACE = 0x20
HOTKEY_VOICE_ID = 2
HOTKEY_DICTATION_ID = 3
HOTKEY_REGION_ID = 4
HOTKEY_SCENE_SAVE_ID = 5
HOTKEY_SCENE_LOAD_ID = 6


def _parse_hotkey_spec(spec: str) -> tuple[int, int]:
    """Parse hotkey string like 'alt+x', 'alt+f5', or 'ctrl+shift+space' into (modifiers, vk)."""
    clean = (spec or "").strip().lower()
    if clean in {"", "off", "none", "disabled"}:
        return 0, 0
    parts = [p.strip() for p in clean.split("+") if p.strip()]
    mods = MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in {"alt", "menu"}:
            mods |= MOD_ALT
        elif p in {"ctrl", "control"}:
            mods |= MOD_CONTROL
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p == "space":
            vk = VK_SPACE
        elif p.startswith("f") and p[1:].isdigit():
            f_num = int(p[1:])
            if 1 <= f_num <= 12:
                vk = 0x70 + (f_num - 1)
        elif len(p) == 1 and ("a" <= p <= "z" or "0" <= p <= "9"):
            vk = ord(p.upper())
    if vk == 0 or mods == MOD_NOREPEAT:
        return MOD_ALT | MOD_NOREPEAT, ord("X")
    return mods, vk


class FridayOverlay:
    """Auto-hide Dynamic Island HUD + Alt+V voice trigger & Super-Dictation global hotkey."""

    def __init__(
        self,
        agent: FridayAgent,
        on_log: Callable[[str], None] | None = None,
        on_step: StepCallback | None = None,
        on_voice_hotkey: Callable[[], None] | None = None,
        speaker: object | None = None,
        on_island_click: Callable[[], bool] | None = None,
        on_dictation_hotkey: Callable[[], None] | None = None,
        on_region_hotkey: Callable[[], None] | None = None,
        on_scene_save_hotkey: Callable[[], None] | None = None,
        on_scene_load_hotkey: Callable[[], None] | None = None,
    ) -> None:
        self.agent = agent
        self.on_log = on_log
        self.on_step = on_step
        self.on_voice_hotkey = on_voice_hotkey
        self.speaker = speaker
        self.on_dictation_hotkey = on_dictation_hotkey
        self.on_region_hotkey = on_region_hotkey
        self.on_scene_save_hotkey = on_scene_save_hotkey
        self.on_scene_load_hotkey = on_scene_load_hotkey

        self.island = DynamicIsland(on_click=on_island_click)
        self._stop_event = threading.Event()
        self._hotkey_thread: threading.Thread | None = None
        self._hotkey_tid: int = 0

    def _emit_log(self, text: str) -> None:
        if self.on_log:
            try:
                self.on_log(text)
            except Exception:
                pass

    def start(self) -> None:
        """Start Dynamic Island HUD + Alt+V listener and wait until stopped."""
        self.island.start()
        self._start_hotkey_listener()
        while not self._stop_event.wait(0.25):
            pass

    def stop(self) -> None:
        """Stop hotkey listener and Dynamic Island cleanly from any thread."""
        self._stop_event.set()
        self.island.stop()
        if self._hotkey_tid:
            try:
                _USER32.PostThreadMessageW(
                    self._hotkey_tid, win32con.WM_QUIT, 0, 0
                )
            except Exception:
                pass

    def show_toast(self, text: str, elapsed_ms: float = 0.0) -> None:
        """Thread-safe display of assistant response in the auto-hide Dynamic Island."""
        self.island.show("done", str(text), auto_hide_ms=5200, elapsed_ms=float(elapsed_ms))

    def show_voice_badge(self, status_text: str) -> None:
        """Thread-safe update of Dynamic Island live state ('__IDLE__' hides it completely)."""
        if status_text == "__IDLE__":
            self.island.hide()
            return
        raw = str(status_text)
        low = raw.lower()
        if raw.lstrip().startswith("🎙") or any(k in low for k in ("слушаю", "говори", "диктовк", "listening", "speak", "dictat")):
            self.island.show(
                "listening",
                raw,
                auto_hide_ms=45000 if ("диктовк" in low or "dictat" in low) else 20000,
            )
        elif any(k in low for k in ("отменена", "подожди", "cancel", "error", "ошибк")):
            self.island.show("error", str(status_text), auto_hide_ms=2200)
        elif "вставляю" in low or "pasting" in low:
            self.island.show("acting", str(status_text), auto_hide_ms=0)
        else:
            self.island.show("thinking", str(status_text), auto_hide_ms=0)

    def show_island(self, state: str, subtitle: str = "", auto_hide_ms: int = 0) -> None:
        """Thread-safe Dynamic Island HUD update (states: listening, thinking, acting, speaking, done, error, subtitle)."""
        self.island.show(state, subtitle, auto_hide_ms=auto_hide_ms)

    def show_confirm(self, text: str, on_decide: Callable[[bool], None], timeout_ms: int = 35000) -> None:
        """Show interactive [Да]/[Нет] confirmation card in Dynamic Island."""
        self.island.show_confirm(text=text, on_decide=on_decide, timeout_ms=timeout_ms)

    def clear_confirm(self) -> None:
        """Dismiss active confirmation card if shown."""
        self.island.clear_confirm()

    def hide_island(self) -> None:
        """Thread-safe immediate hide of Dynamic Island (completely invisible in idle)."""
        self.island.hide()

    def set_audio_level(self, level: float) -> None:
        """Forward normalized mic/speaker audio level to the Dynamic Island equalizer."""
        self.island.set_audio_level(level)

    def _start_hotkey_listener(self) -> None:
        def _run() -> None:
            user32 = _USER32
            kernel32 = _KERNEL32
            self._hotkey_tid = kernel32.GetCurrentThreadId()

            ok_v = user32.RegisterHotKey(None, HOTKEY_VOICE_ID, MOD_ALT | MOD_NOREPEAT, VK_V)
            if not ok_v:
                self._emit_log(
                    "[yellow]Не удалось зарегистрировать глобальный хоткей Alt+V "
                    "(возможно, занят другой программой).[/yellow]"
                )

            dict_spec = get_dictation_hotkey()
            dict_mods, dict_vk = _parse_hotkey_spec(dict_spec)
            ok_d = user32.RegisterHotKey(None, HOTKEY_DICTATION_ID, dict_mods, dict_vk)
            if not ok_d:
                self._emit_log(
                    f"[yellow]Не удалось зарегистрировать хоткей диктовки ({dict_spec}).[/yellow]"
                )

            reg_spec = get_region_hotkey()
            reg_mods, reg_vk = _parse_hotkey_spec(reg_spec)
            ok_r = user32.RegisterHotKey(None, HOTKEY_REGION_ID, reg_mods, reg_vk)
            if not ok_r:
                self._emit_log(
                    f"[yellow]Не удалось зарегистрировать хоткей области экрана ({reg_spec}).[/yellow]"
                )

            ss_spec = get_scene_save_hotkey()
            ss_mods, ss_vk = _parse_hotkey_spec(ss_spec)
            ok_ss = bool(ss_vk) and bool(user32.RegisterHotKey(None, HOTKEY_SCENE_SAVE_ID, ss_mods, ss_vk))

            sl_spec = get_scene_load_hotkey()
            sl_mods, sl_vk = _parse_hotkey_spec(sl_spec)
            ok_sl = bool(sl_vk) and bool(user32.RegisterHotKey(None, HOTKEY_SCENE_LOAD_ID, sl_mods, sl_vk))

            if not ok_v and not ok_d and not ok_r and not ok_ss and not ok_sl:
                return

            msg = ctypes.wintypes.MSG()
            try:
                while not self._stop_event.is_set():
                    res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if res <= 0:
                        break
                    if msg.message == WM_HOTKEY and msg.wParam in {
                        HOTKEY_VOICE_ID,
                        HOTKEY_DICTATION_ID,
                        HOTKEY_REGION_ID,
                        HOTKEY_SCENE_SAVE_ID,
                        HOTKEY_SCENE_LOAD_ID,
                    }:
                        fg_hwnd = win32gui.GetForegroundWindow()
                        if fg_hwnd and not is_own_window(fg_hwnd):
                            set_last_external_hwnd(fg_hwnd)
                        if msg.wParam == HOTKEY_VOICE_ID and self.on_voice_hotkey:
                            try:
                                self.on_voice_hotkey()
                            except Exception:
                                pass
                        elif msg.wParam == HOTKEY_DICTATION_ID and self.on_dictation_hotkey:
                            try:
                                self.on_dictation_hotkey()
                            except Exception:
                                pass
                        elif msg.wParam == HOTKEY_REGION_ID and self.on_region_hotkey:
                            try:
                                self.on_region_hotkey()
                            except Exception:
                                pass
                        elif msg.wParam == HOTKEY_SCENE_SAVE_ID and self.on_scene_save_hotkey:
                            try:
                                self.on_scene_save_hotkey()
                            except Exception:
                                pass
                        elif msg.wParam == HOTKEY_SCENE_LOAD_ID and self.on_scene_load_hotkey:
                            try:
                                self.on_scene_load_hotkey()
                            except Exception:
                                pass
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                if ok_v:
                    user32.UnregisterHotKey(None, HOTKEY_VOICE_ID)
                if ok_d:
                    user32.UnregisterHotKey(None, HOTKEY_DICTATION_ID)
                if ok_r:
                    user32.UnregisterHotKey(None, HOTKEY_REGION_ID)
                if ok_ss:
                    user32.UnregisterHotKey(None, HOTKEY_SCENE_SAVE_ID)
                if ok_sl:
                    user32.UnregisterHotKey(None, HOTKEY_SCENE_LOAD_ID)

        self._hotkey_thread = threading.Thread(
            target=_run, name="friday-hotkey", daemon=True
        )
        self._hotkey_thread.start()
