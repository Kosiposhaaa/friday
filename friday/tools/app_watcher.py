"""Background Game / App Watcher: auto-ducks browser audio & mutes voice alerts during gameplay."""

from __future__ import annotations

import os
import threading
import time
from typing import Any
from collections.abc import Callable

import psutil
import win32gui
import win32process

from friday.config import is_game_watcher_enabled
from friday.tools.audio_control import list_audio_apps, set_app_volume

KNOWN_GAME_PROCS: set[str] = {
    "cs2.exe",
    "csgo.exe",
    "dota2.exe",
    "valorant-win64-shipping.exe",
    "gta5.exe",
    "r5apex.exe",
    "cyberpunk2077.exe",
    "witcher3.exe",
    "eldenring.exe",
    "fortniteclient-win64-shipping.exe",
    "overwatch.exe",
    "wow.exe",
    "helldivers2.exe",
    "rustclient.exe",
    "tslgame.exe",
    "pubg.exe",
    "javaw.exe",
    "minecraft.windows.exe",
    "baldursgate3.exe",
    "bg3.exe",
    "bg3_dx11.exe",
    "hogwartslegacy.exe",
    "escapefromtarkov.exe",
    "deadlock.exe",
    "project8.exe",
    "stalcraft.exe",
    "worldoftanks.exe",
    "tanksblitz.exe",
    "warthunder.exe",
    "aces.exe",
}

_BROWSER_AUDIO_PROCS = ("brave.exe", "chrome.exe", "msedge.exe", "opera.exe", "firefox.exe")


def _all_watched_game_procs() -> set[str]:
    procs = set(KNOWN_GAME_PROCS)
    extra = os.getenv("FRIDAY_GAME_PROCESSES", "").strip()
    if extra:
        for item in extra.split(","):
            clean = item.strip().lower()
            if clean:
                if not clean.endswith(".exe"):
                    clean += ".exe"
                procs.add(clean)
    return procs


def _get_foreground_proc_name() -> str:
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return ""
        return (psutil.Process(pid).name() or "").strip().lower()
    except Exception:
        return ""


class GameWatcher:
    """Lightweight daemon polling active foreground process every 3s for game transitions."""

    def __init__(self, poll_sec: float = 3.0, exit_debounce_sec: float = 6.0) -> None:
        self.poll_sec = poll_sec
        self.exit_debounce_sec = exit_debounce_sec
        self.active = False
        self.active_app = ""
        self._saved_browser_vols: dict[str, int] = {}
        self._last_game_seen_ts = 0.0
        self._on_change: Callable[[bool, str], None] | None = None
        self._on_battery_low: Callable[[int], None] | None = None
        self._missed_events: list[dict[str, Any]] = []
        self._last_report: dict[str, Any] | None = None
        self._session_started_ts: float = 0.0
        self._has_battery: bool | None = None
        self._last_bat_check: float = 0.0
        self._bat_warned: bool = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def set_callback(self, on_change: Callable[[bool, str], None] | None) -> None:
        self._on_change = on_change

    def set_battery_callback(self, cb: Callable[[int], None] | None) -> None:
        self._on_battery_low = cb

    def record_event(self, kind: str, summary: str) -> None:
        clean = (summary or "").strip()
        if not clean:
            return
        with self._lock:
            if not self.active or len(self._missed_events) >= 25:
                return
            self._missed_events.append(
                {
                    "kind": str(kind or "info"),
                    "summary": clean[:160],
                    "ts": time.time(),
                }
            )

    def pop_last_report(self) -> dict[str, Any] | None:
        with self._lock:
            rep = self._last_report
            self._last_report = None
            return rep

    def _check_battery(self, ts: float) -> None:
        if self._has_battery is False or (ts - self._last_bat_check) < 30.0:
            return
        self._last_bat_check = ts
        try:
            bat = psutil.sensors_battery()
        except Exception:
            return
        if bat is None:
            self._has_battery = False
            return
        self._has_battery = True
        pct = int(round(float(bat.percent)))
        if bat.power_plugged or pct >= 25:
            self._bat_warned = False
            return
        if not bat.power_plugged and pct <= 15 and not self._bat_warned:
            self._bat_warned = True
            cb = self._on_battery_low
            if cb is not None:
                try:
                    cb(pct)
                except Exception:
                    pass

    def start(self, on_change: Callable[[bool, str], None] | None = None) -> None:
        if on_change is not None:
            self._on_change = on_change
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, name="friday-game-watcher", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self.active:
            self._leave_game_mode()

    def _enter_game_mode(self, proc_name: str) -> None:
        with self._lock:
            self._missed_events.clear()
            self._last_report = None
            self._session_started_ts = time.time()
        self.active = True
        self.active_app = proc_name
        self._saved_browser_vols.clear()
        try:
            sess = list_audio_apps()
            apps = sess.get("apps") if isinstance(sess, dict) else []
            for item in apps or []:
                p = str(item.get("process") or "").lower()
                vol = int(item.get("volume_percent") or 0)
                if p in _BROWSER_AUDIO_PROCS and vol > 25:
                    self._saved_browser_vols[p] = vol
                    set_app_volume(p, 20)
        except Exception:
            pass
        cb = self._on_change
        if cb is not None:
            try:
                cb(True, proc_name)
            except Exception:
                pass

    def _leave_game_mode(self) -> None:
        prev_app = self.active_app
        saved = dict(self._saved_browser_vols)
        self._saved_browser_vols.clear()
        with self._lock:
            if self._missed_events:
                self._last_report = {
                    "app": prev_app,
                    "duration_min": max(0, int(round((time.time() - self._session_started_ts) / 60.0))),
                    "events": list(self._missed_events),
                }
                self._missed_events.clear()
            else:
                self._last_report = None
        self.active = False
        self.active_app = ""
        for proc, orig_pct in saved.items():
            try:
                set_app_volume(proc, orig_pct)
            except Exception:
                pass
        cb = self._on_change
        if cb is not None:
            try:
                cb(False, prev_app)
            except Exception:
                pass

    def step_once(self, now: float | None = None) -> None:
        """Execute a single poll cycle (also usable synchronously in unit tests)."""
        ts = time.monotonic() if now is None else now
        self._check_battery(ts)
        if not is_game_watcher_enabled():
            if self.active:
                self._leave_game_mode()
            return

        fg = _get_foreground_proc_name()
        watched = _all_watched_game_procs()
        is_game = bool(fg and fg in watched)

        if is_game:
            self._last_game_seen_ts = ts
            if not self.active:
                self._enter_game_mode(fg)
            elif fg != self.active_app:
                self.active_app = fg
        elif self.active and (ts - self._last_game_seen_ts) >= self.exit_debounce_sec:
            self._leave_game_mode()

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self.poll_sec):
            try:
                self.step_once()
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        return {
            "enabled": is_game_watcher_enabled(),
            "active": self.active,
            "active_app": self.active_app,
            "ducked_browsers": dict(self._saved_browser_vols),
        }


_GAME_WATCHER = GameWatcher()


def start_app_watcher(on_change: Callable[[bool, str], None] | None = None) -> None:
    _GAME_WATCHER.start(on_change=on_change)


def stop_app_watcher() -> None:
    _GAME_WATCHER.stop()


def is_game_mode_active() -> bool:
    return bool(_GAME_WATCHER.active)


def set_battery_low_callback(cb: Callable[[int], None] | None) -> None:
    _GAME_WATCHER.set_battery_callback(cb)


def record_game_event(kind: str, summary: str) -> None:
    _GAME_WATCHER.record_event(kind=kind, summary=summary)


def pop_game_session_report() -> dict[str, Any] | None:
    return _GAME_WATCHER.pop_last_report()


def get_game_watcher_status() -> dict[str, Any]:
    return _GAME_WATCHER.status()
