"""Desktop UI & Dynamic Island visual appearance configuration for Friday."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from friday.config.base import _clamp_int, _load_cfg, _upsert_env

_DEFAULT_UI_APPEARANCE: dict[str, Any] = {
    "theme": "obsidian",
    "accent": "#e4e4e7",
    "glass": 72,
    "glow": 28,
    "island_style": "glass",
    "island_accent": "",
    "island_opacity": 94,
    "island_scale": 100,
    "island_position": "top",
}
_VALID_UI_THEMES = {"obsidian", "oled", "graphite", "frost"}
_VALID_ISLAND_STYLES = {"glass", "oled", "graphite", "neon"}
_VALID_ISLAND_POSITIONS = {"top", "bottom"}
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _normalize_ui_appearance(raw: Any, base: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(_DEFAULT_UI_APPEARANCE if base is None else base)
    if not isinstance(raw, dict):
        return out
    if "theme" in raw:
        t = str(raw.get("theme") or "").strip().lower()
        if t in _VALID_UI_THEMES:
            out["theme"] = t
    if "accent" in raw:
        a = str(raw.get("accent") or "").strip()
        if _HEX_COLOR_RE.fullmatch(a):
            out["accent"] = a.lower()
    if "glass" in raw:
        out["glass"] = _clamp_int(raw.get("glass"), 0, 100, int(out["glass"]))
    if "glow" in raw:
        out["glow"] = _clamp_int(raw.get("glow"), 0, 100, int(out["glow"]))
    if "island_style" in raw:
        st = str(raw.get("island_style") or "").strip().lower()
        if st in _VALID_ISLAND_STYLES:
            out["island_style"] = st
    if "island_accent" in raw:
        ia = str(raw.get("island_accent") or "").strip()
        if not ia:
            out["island_accent"] = ""
        elif _HEX_COLOR_RE.fullmatch(ia):
            out["island_accent"] = ia.lower()
    if "island_opacity" in raw:
        out["island_opacity"] = _clamp_int(raw.get("island_opacity"), 65, 100, int(out["island_opacity"]))
    if "island_scale" in raw:
        out["island_scale"] = _clamp_int(raw.get("island_scale"), 80, 135, int(out["island_scale"]))
    if "island_position" in raw:
        pos = str(raw.get("island_position") or "").strip().lower()
        if pos in _VALID_ISLAND_POSITIONS:
            out["island_position"] = pos
    return out


def get_ui_appearance() -> dict[str, Any]:
    """Return validated desktop UI & Dynamic Island appearance settings from .env."""
    _load_cfg()
    raw = os.getenv("FRIDAY_UI_APPEARANCE", "").strip()
    if not raw:
        return dict(_DEFAULT_UI_APPEARANCE)
    try:
        parsed = json.loads(raw)
    except Exception:
        return dict(_DEFAULT_UI_APPEARANCE)
    return _normalize_ui_appearance(parsed)


def save_ui_appearance(patch: dict[str, Any]) -> dict[str, Any]:
    """Merge, validate, and persist FRIDAY_UI_APPEARANCE JSON to .env."""
    cur = get_ui_appearance()
    updated = _normalize_ui_appearance(patch, base=cur)
    encoded = json.dumps(updated, ensure_ascii=False, separators=(",", ":"))
    _upsert_env("FRIDAY_UI_APPEARANCE", encoded)
    return updated


def is_onboarding_done() -> bool:
    """Return True if first-run onboarding wizard has been completed or dismissed."""
    _load_cfg()
    raw = os.getenv("FRIDAY_ONBOARDING_DONE", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def save_onboarding_done(done: bool) -> bool:
    """Persist FRIDAY_ONBOARDING_DONE flag to .env."""
    _upsert_env("FRIDAY_ONBOARDING_DONE", "true" if done else "false")
    return bool(done)
