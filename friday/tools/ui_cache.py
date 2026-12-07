"""Relative UI-element offset cache per desktop process (ui_cache.json)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from friday.config import DATA_DIR
from friday.core.storage_utils import atomic_write_json, migrate_legacy_data_file
from friday.logger import log_event

UI_CACHE_PATH: Path = DATA_DIR / "ui_cache.json"
_LOCK = threading.Lock()
_SIZE_TOLERANCE_PX = 40
_MAX_PER_APP = 40


def _load_cache() -> dict[str, dict[str, dict[str, Any]]]:
    migrate_legacy_data_file(UI_CACHE_PATH)
    if not UI_CACHE_PATH.exists():
        return {}
    try:
        data = json.loads(UI_CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_cache(data: dict[str, dict[str, dict[str, Any]]]) -> None:
    try:
        atomic_write_json(UI_CACHE_PATH, data, trailing_newline=True)
    except Exception as exc:
        log_event("WARN", f"ui_cache_save: {exc}")


def record_ui_element(
    process_name: str,
    label: str,
    x: int,
    y: int,
    win_rect: tuple[int, int, int, int],
) -> None:
    """Remember a stable window-relative (dx, dy) offset for a named control."""
    proc = (process_name or "").strip().lower()
    clean_label = " ".join((label or "").split()).strip()
    if not proc or not clean_label:
        return
    if clean_label.startswith("(иконка ") or clean_label.startswith("(поле ") or clean_label == "(без названия)":
        return

    left, top, right, bottom = [int(v) for v in win_rect]
    win_w = right - left
    win_h = bottom - top
    if win_w < 180 or win_h < 120:
        return

    dx = int(x) - left
    dy = int(y) - top
    if not (0 <= dx <= win_w and 0 <= dy <= win_h):
        return

    lbl_key = clean_label.lower()
    with _LOCK:
        data = _load_cache()
        app_map = data.setdefault(proc, {})
        app_map[lbl_key] = {
            "label": clean_label,
            "dx": dx,
            "dy": dy,
            "win_w": win_w,
            "win_h": win_h,
            "updated_at": round(time.time(), 1),
        }
        if len(app_map) > _MAX_PER_APP:
            oldest_key = min(app_map, key=lambda k: float(app_map[k].get("updated_at", 0.0)))
            app_map.pop(oldest_key, None)
        _save_cache(data)


def lookup_ui_element(
    process_name: str,
    label_query: str,
    win_rect: tuple[int, int, int, int],
) -> tuple[int, int, str] | None:
    """Resolve live screen (x, y, matched_label) from saved relative offset if window dimensions match."""
    proc = (process_name or "").strip().lower()
    q = " ".join((label_query or "").split()).strip().lower()
    if not proc or not q:
        return None

    left, top, right, bottom = [int(v) for v in win_rect]
    cur_w = right - left
    cur_h = bottom - top

    with _LOCK:
        data = _load_cache()
        app_map = data.get(proc)
        if not isinstance(app_map, dict) or not app_map:
            return None

    best_entry: dict[str, Any] | None = None
    if q in app_map:
        best_entry = app_map[q]
    else:
        subs = [(len(k), v) for k, v in app_map.items() if q in k]
        if subs:
            subs.sort(key=lambda pair: pair[0])
            best_entry = subs[0][1]

    if not isinstance(best_entry, dict):
        return None

    saved_w = int(best_entry.get("win_w", 0))
    saved_h = int(best_entry.get("win_h", 0))
    if abs(cur_w - saved_w) > _SIZE_TOLERANCE_PX or abs(cur_h - saved_h) > _SIZE_TOLERANCE_PX:
        return None

    dx = int(best_entry.get("dx", 0))
    dy = int(best_entry.get("dy", 0))
    if not (0 <= dx <= cur_w and 0 <= dy <= cur_h):
        return None

    return (left + dx, top + dy, str(best_entry.get("label") or label_query))
