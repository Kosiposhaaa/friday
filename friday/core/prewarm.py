"""Speculative read-only pre-warming and short-TTL state cache for TARS."""

from __future__ import annotations

import threading
import time
from typing import Any

from friday.core.bg_pool import submit_bg

TTL_SEC = 2.5
_DEBOUNCE_SEC = 1.2

_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, Any]] = {}
_LAST_WARM_TS: dict[str, float] = {}

_BROWSER_KEYWORDS = (
    "браузер",
    "брейв",
    "вкладк",
    "ютуб",
    "сериал",
    "фильм",
    "сайт",
    "4к",
    "четыре",
    "гемини",
    "чат",
    "страниц",
    "экран",
    "видео",
)

_WINDOW_KEYWORDS = (
    "телега",
    "ауграм",
    "спотик",
    "спотифай",
    "дискорд",
    "окн",
    "закрой",
    "сверни",
    "разверни",
    "открой",
)


def get_cached(key: str, max_age: float = TTL_SEC) -> Any | None:
    """Return cached item if present and younger than max_age seconds."""
    now = time.monotonic()
    with _LOCK:
        entry = _CACHE.get(key)
        if entry is None:
            return None
        ts, val = entry
        if now - ts <= max_age:
            return val
        del _CACHE[key]
        return None


def set_cached(key: str, value: Any) -> None:
    """Store item in TTL cache with current monotonic timestamp."""
    with _LOCK:
        _CACHE[key] = (time.monotonic(), value)


def invalidate(key: str | None = None) -> None:
    """Invalidate a single cache key or clear the entire cache when key is None."""
    with _LOCK:
        if key is None:
            _CACHE.clear()
        else:
            _CACHE.pop(key, None)


def _should_warm(domain: str) -> bool:
    now = time.monotonic()
    with _LOCK:
        last = _LAST_WARM_TS.get(domain, 0.0)
        if now - last < _DEBOUNCE_SEC:
            return False
        _LAST_WARM_TS[domain] = now
        return True


def _warm_browser() -> None:
    try:
        from friday.tools.browser_bridge import (
            browser_list_tabs,
            browser_scan_page,
            is_bridge_connected,
        )

        if not is_bridge_connected():
            return
        if get_cached("browser_tabs", max_age=2.0) is None:
            browser_list_tabs(use_cache=False)
        if get_cached("browser_page", max_age=2.0) is None:
            browser_scan_page(use_cache=False)
    except Exception:
        pass


def _warm_windows() -> None:
    try:
        from friday.tools.windows_manager import list_open_windows

        if get_cached("open_windows", max_age=2.0) is None:
            wins = list_open_windows()
            set_cached("open_windows", wins)
    except Exception:
        pass


def prewarm_from_partial_text(partial_text: str) -> None:
    """Speculatively warm read-only browser tabs/DOM or Win32 window cache while user is still speaking."""
    low = (partial_text or "").strip().lower()
    if not low:
        return

    if any(kw in low for kw in _BROWSER_KEYWORDS):
        if get_cached("browser_tabs", max_age=2.0) is None or get_cached("browser_page", max_age=2.0) is None:
            if _should_warm("browser"):
                submit_bg("prewarm-browser", _warm_browser)

    if any(kw in low for kw in _WINDOW_KEYWORDS):
        if get_cached("open_windows", max_age=2.0) is None:
            if _should_warm("windows"):
                submit_bg("prewarm-windows", _warm_windows)
