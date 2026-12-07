"""Telegram, AyuGram, hotkeys, game watcher, weather, music priority, local recall & workspace settings."""

from __future__ import annotations

import os
from pathlib import Path

from friday.config.base import PROJECT_ROOT, _clamp_int, _load_cfg, _upsert_env


def get_telegram_api_id() -> int:
    """Return configured TELEGRAM_API_ID (0 if unset)."""
    _load_cfg()
    raw = os.getenv("TELEGRAM_API_ID", "").strip()
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0


def save_telegram_api_id(api_id: int | str) -> int:
    """Persist TELEGRAM_API_ID to .env."""
    try:
        val = int(str(api_id).strip())
    except (TypeError, ValueError):
        val = 0
    _upsert_env("TELEGRAM_API_ID", str(val) if val > 0 else "")
    return val


def get_telegram_api_hash() -> str:
    """Return configured TELEGRAM_API_HASH (empty if unset)."""
    _load_cfg()
    return os.getenv("TELEGRAM_API_HASH", "").strip()


def save_telegram_api_hash(api_hash: str) -> str:
    """Persist TELEGRAM_API_HASH to .env."""
    clean = (api_hash or "").strip()
    _upsert_env("TELEGRAM_API_HASH", clean)
    return clean


def get_telegram_proxy() -> str:
    """Return dedicated Telegram proxy string (tg://proxy?..., tg://socks?..., socks5://..., host:port:secret)."""
    _load_cfg()
    return os.getenv("TELEGRAM_PROXY", "").strip()


def save_telegram_proxy(raw_proxy: str) -> str:
    """Persist TELEGRAM_PROXY to .env (empty clears it)."""
    clean = (raw_proxy or "").strip()
    _upsert_env("TELEGRAM_PROXY", clean)
    return clean


def get_ayugram_exe_path() -> str:
    """Return configured path to AyuGram desktop executable."""
    _load_cfg()
    val = os.getenv("AYUGRAM_EXE_PATH", r"C:\Program Files\AyuGram\AyuGram.exe").strip()
    return val or r"C:\Program Files\AyuGram\AyuGram.exe"


def is_ayugram_confirm_send() -> bool:
    """Return True if AyuGram background sends require explicit user confirmation."""
    _load_cfg()
    val = os.getenv("FRIDAY_AYUGRAM_CONFIRM_SEND", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_ayugram_confirm_send(enabled: bool) -> bool:
    """Persist FRIDAY_AYUGRAM_CONFIRM_SEND=on|off to .env."""
    _upsert_env("FRIDAY_AYUGRAM_CONFIRM_SEND", "on" if enabled else "off")
    return bool(enabled)


def get_ayugram_vip_contacts() -> list[str]:
    """Return configured VIP contact names/usernames (or ['*']) for live AyuGram alerts."""
    _load_cfg()
    raw = os.getenv("FRIDAY_AYUGRAM_VIP_CONTACTS", "").strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def save_ayugram_vip_contacts(raw_csv: str) -> list[str]:
    """Normalize and persist FRIDAY_AYUGRAM_VIP_CONTACTS to .env."""
    items = [part.strip() for part in (raw_csv or "").split(",") if part.strip()]
    _upsert_env("FRIDAY_AYUGRAM_VIP_CONTACTS", ", ".join(items))
    return items


def is_ayugram_vip_voice() -> bool:
    """Return True if incoming VIP AyuGram alerts should be softly spoken aloud."""
    _load_cfg()
    val = os.getenv("FRIDAY_AYUGRAM_VIP_VOICE", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_ayugram_vip_voice(enabled: bool) -> bool:
    """Persist FRIDAY_AYUGRAM_VIP_VOICE=on|off to .env."""
    _upsert_env("FRIDAY_AYUGRAM_VIP_VOICE", "on" if enabled else "off")
    return bool(enabled)


def is_ayugram_voice_transcribe() -> bool:
    """Return True if incoming VIP Telegram voice/video notes are auto-transcribed."""
    _load_cfg()
    val = os.getenv("FRIDAY_AYUGRAM_VOICE_TRANSCRIBE", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_ayugram_voice_transcribe(enabled: bool) -> bool:
    """Persist FRIDAY_AYUGRAM_VOICE_TRANSCRIBE=on|off to .env."""
    _upsert_env("FRIDAY_AYUGRAM_VOICE_TRANSCRIBE", "on" if enabled else "off")
    return bool(enabled)


def is_ayugram_cameo_enabled() -> bool:
    """Return True if in-chat Friday cameo blockquote replies are enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_AYUGRAM_CAMEO", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_ayugram_cameo_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_AYUGRAM_CAMEO=on|off to .env."""
    _upsert_env("FRIDAY_AYUGRAM_CAMEO", "on" if enabled else "off")
    return bool(enabled)


def get_ayugram_cameo_contacts() -> list[str]:
    """Return whitelisted contact/chat names, @usernames, or IDs for in-chat Friday cameo."""
    _load_cfg()
    raw = os.getenv("FRIDAY_AYUGRAM_CAMEO_CONTACTS", "").strip()
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def save_ayugram_cameo_contacts(raw_csv: str) -> list[str]:
    """Normalize and persist FRIDAY_AYUGRAM_CAMEO_CONTACTS to .env."""
    items = [part.strip() for part in (raw_csv or "").split(",") if part.strip()]
    _upsert_env("FRIDAY_AYUGRAM_CAMEO_CONTACTS", ", ".join(items))
    return items


_ALLOWED_DICTATION_HOTKEYS = {"alt+q", "alt+x", "alt+d", "alt+s", "ctrl+shift+space"}


def get_dictation_hotkey() -> str:
    """Return configured global Super-Dictation hotkey (default 'alt+q')."""
    _load_cfg()
    val = os.getenv("FRIDAY_DICTATION_HOTKEY", "alt+q").strip().lower()
    return val if val in _ALLOWED_DICTATION_HOTKEYS else "alt+q"


_ALLOWED_REGION_HOTKEYS = {"alt+s", "alt+r", "ctrl+shift+s"}


def get_region_hotkey() -> str:
    """Return configured Screen Region Capture hotkey (default 'alt+s', avoiding dictation collision)."""
    _load_cfg()
    val = os.getenv("FRIDAY_REGION_HOTKEY", "alt+s").strip().lower()
    chosen = val if val in _ALLOWED_REGION_HOTKEYS else "alt+s"
    if chosen == get_dictation_hotkey():
        return "alt+r"
    return chosen


_ALLOWED_SCENE_SAVE_HOTKEYS = {"alt+f5", "ctrl+alt+f5", "ctrl+shift+f5", "off"}
_ALLOWED_SCENE_LOAD_HOTKEYS = {"alt+f9", "ctrl+alt+f9", "ctrl+shift+f9", "off"}


def get_scene_save_hotkey() -> str:
    """Return configured global Desktop Scene quicksave hotkey (default 'alt+f5')."""
    _load_cfg()
    val = os.getenv("FRIDAY_SCENE_SAVE_HOTKEY", "alt+f5").strip().lower()
    return val if val in _ALLOWED_SCENE_SAVE_HOTKEYS else "alt+f5"


def save_scene_save_hotkey(spec: str) -> str:
    """Persist FRIDAY_SCENE_SAVE_HOTKEY to .env."""
    val = (spec or "").strip().lower()
    clean = val if val in _ALLOWED_SCENE_SAVE_HOTKEYS else "alt+f5"
    _upsert_env("FRIDAY_SCENE_SAVE_HOTKEY", clean)
    return clean


def get_scene_load_hotkey() -> str:
    """Return configured global Desktop Scene quickload hotkey (default 'alt+f9')."""
    _load_cfg()
    val = os.getenv("FRIDAY_SCENE_LOAD_HOTKEY", "alt+f9").strip().lower()
    return val if val in _ALLOWED_SCENE_LOAD_HOTKEYS else "alt+f9"


def save_scene_load_hotkey(spec: str) -> str:
    """Persist FRIDAY_SCENE_LOAD_HOTKEY to .env."""
    val = (spec or "").strip().lower()
    clean = val if val in _ALLOWED_SCENE_LOAD_HOTKEYS else "alt+f9"
    _upsert_env("FRIDAY_SCENE_LOAD_HOTKEY", clean)
    return clean


def is_game_watcher_enabled() -> bool:
    """Return True if automatic background Game Mode watcher is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_GAME_WATCHER", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_game_watcher_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_GAME_WATCHER=on|off to .env."""
    _upsert_env("FRIDAY_GAME_WATCHER", "on" if enabled else "off")
    return bool(enabled)


def get_weather_city() -> str:
    """Return configured city name for on-demand briefing weather."""
    _load_cfg()
    return os.getenv("FRIDAY_WEATHER_CITY", "").strip()


def save_weather_city(city: str) -> str:
    """Persist FRIDAY_WEATHER_CITY to .env."""
    clean = (city or "").strip()
    _upsert_env("FRIDAY_WEATHER_CITY", clean)
    return clean


def get_telegram_bot_token() -> str:
    """Return configured BotFather token for remote Telegram bot control."""
    _load_cfg()
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def save_telegram_bot_token(token: str) -> str:
    """Persist TELEGRAM_BOT_TOKEN to .env."""
    clean = (token or "").strip()
    _upsert_env("TELEGRAM_BOT_TOKEN", clean)
    return clean


def get_telegram_bot_owner_id() -> int:
    """Return allowed Telegram numeric user ID (0 if not set yet)."""
    _load_cfg()
    raw = os.getenv("TELEGRAM_BOT_OWNER_ID", "").strip()
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0


def save_telegram_bot_owner_id(owner_id: int | str) -> int:
    """Persist TELEGRAM_BOT_OWNER_ID to .env."""
    try:
        val = int(str(owner_id).strip())
    except (TypeError, ValueError):
        val = 0
    _upsert_env("TELEGRAM_BOT_OWNER_ID", str(val) if val > 0 else "")
    return val


DEFAULT_AWAY_SIGNATURE = "— Пятница, ИИ-ассистент"


def get_ayugram_away_signature() -> str:
    """Return configured signature appended to Away Mode auto-replies."""
    _load_cfg()
    raw = os.getenv("AYUGRAM_AWAY_SIGNATURE", "").strip()
    return raw or DEFAULT_AWAY_SIGNATURE


def save_ayugram_away_signature(signature: str) -> str:
    """Persist AYUGRAM_AWAY_SIGNATURE to .env."""
    clean = (signature or "").strip() or DEFAULT_AWAY_SIGNATURE
    _upsert_env("AYUGRAM_AWAY_SIGNATURE", clean)
    return clean


def get_tg_call_target() -> str:
    """Return configured Telegram target (@username or numeric user ID) for P2P voice calls."""
    _load_cfg()
    return os.getenv("FRIDAY_TG_CALL_TARGET", "").strip()


def save_tg_call_target(target: str) -> str:
    """Persist FRIDAY_TG_CALL_TARGET to .env."""
    clean = (target or "").strip()
    _upsert_env("FRIDAY_TG_CALL_TARGET", clean)
    return clean


def get_tg_call_relay_url() -> str:
    """Return optional VPS Call Relay WebSocket URL (empty = local direct P2P mode)."""
    _load_cfg()
    return os.getenv("FRIDAY_TG_CALL_RELAY_URL", "").strip()


def save_tg_call_relay_url(url: str) -> str:
    """Persist FRIDAY_TG_CALL_RELAY_URL to .env."""
    clean = (url or "").strip()
    _upsert_env("FRIDAY_TG_CALL_RELAY_URL", clean)
    return clean


def get_tg_call_relay_token() -> str:
    """Return Bearer token for authenticating against the VPS Call Relay."""
    _load_cfg()
    return os.getenv("FRIDAY_TG_CALL_RELAY_TOKEN", "").strip()


def save_tg_call_relay_token(token: str) -> str:
    """Persist FRIDAY_TG_CALL_RELAY_TOKEN to .env."""
    clean = (token or "").strip()
    _upsert_env("FRIDAY_TG_CALL_RELAY_TOKEN", clean)
    return clean


DEFAULT_MUSIC_PRIORITY: tuple[str, ...] = (
    "spotify",
    "yandex_music",
    "youtube_music",
    "soundcloud",
    "vk_music",
    "apple_music",
)


def _normalize_music_priority(raw: list[str] | str | None) -> list[str]:
    if isinstance(raw, str):
        items = [p.strip().lower() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(p or "").strip().lower() for p in raw if str(p or "").strip()]
    else:
        items = []

    valid = set(DEFAULT_MUSIC_PRIORITY)
    seen: set[str] = set()
    clean: list[str] = []
    for item in items:
        if item in valid and item not in seen:
            seen.add(item)
            clean.append(item)
    for item in DEFAULT_MUSIC_PRIORITY:
        if item not in seen:
            seen.add(item)
            clean.append(item)
    return clean


def get_music_priority() -> list[str]:
    """Return ordered list of music service IDs by user preference."""
    _load_cfg()
    raw = os.getenv("FRIDAY_MUSIC_PRIORITY", "").strip()
    return _normalize_music_priority(raw)


def save_music_priority(order: list[str] | str) -> list[str]:
    """Normalize and persist FRIDAY_MUSIC_PRIORITY to .env."""
    clean = _normalize_music_priority(order)
    _upsert_env("FRIDAY_MUSIC_PRIORITY", ",".join(clean))
    return clean


def is_recall_enabled() -> bool:
    """Return True if lightweight 100%-local FTS5 Recall is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_RECALL_ENABLED", "1").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_recall_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_RECALL_ENABLED=1|0 to .env."""
    _upsert_env("FRIDAY_RECALL_ENABLED", "1" if enabled else "0")
    return bool(enabled)


def get_recall_retention_days() -> int:
    """Return Local Recall retention window in days (1..90, default 14)."""
    _load_cfg()
    return _clamp_int(os.getenv("FRIDAY_RECALL_DAYS", "14"), 1, 90, 14)


def save_recall_retention_days(days: int) -> int:
    """Validate (1..90) and persist FRIDAY_RECALL_DAYS to .env."""
    clamped = _clamp_int(days, 1, 90, 14)
    _upsert_env("FRIDAY_RECALL_DAYS", str(clamped))
    return clamped


def is_recall_pause_in_games() -> bool:
    """Return True if Recall pauses background polling during fullscreen games and movies."""
    _load_cfg()
    val = os.getenv("FRIDAY_RECALL_PAUSE_GAMES", "1").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_recall_pause_in_games(enabled: bool) -> bool:
    """Persist FRIDAY_RECALL_PAUSE_GAMES=1|0 to .env."""
    _upsert_env("FRIDAY_RECALL_PAUSE_GAMES", "1" if enabled else "0")
    return bool(enabled)


def is_clipboard_guard_enabled() -> bool:
    """Return True if background Anti-Clipper clipboard guard is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_CLIPBOARD_GUARD", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_clipboard_guard_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_CLIPBOARD_GUARD=on|off to .env."""
    _upsert_env("FRIDAY_CLIPBOARD_GUARD", "on" if enabled else "off")
    return bool(enabled)


def get_projects_dir() -> Path:
    """Return configurable workspace root directory for VS Code/MCP/Explorer helpers."""
    _load_cfg()
    raw = os.getenv("FRIDAY_PROJECTS_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    parent = PROJECT_ROOT.parent
    if parent.is_dir() and parent.name.lower() in {"projects", "project", "repos", "dev", "workspace", "code"}:
        return parent
    home_proj = Path.home() / "Projects"
    if home_proj.is_dir():
        return home_proj
    return parent
