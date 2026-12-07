"""Instant local Fast-Path router (< 200 ms, zero LLM round-trips via FastRouteRegistry)."""

from __future__ import annotations

from datetime import datetime
import re
import sys
import time
from typing import Any
from urllib.parse import quote_plus

from friday.core.fast_helpers import (
    StepCallback,
    _AI_CTX_RE,
    _CLOUD_WORD_RE,
    _MULTI_STEP_HINTS,
    _OPEN_APP_RE,
    _QUICK_SITES,
    _REAL_CLOUD_RE,
    _RU_MONTHS,
    _RU_NUM_WORDS,
    _RU_ORDINAL_RE,
    _RU_ORDINAL_STEMS,
    _RU_WEEKDAYS,
    _STT_TERM_RULES,
    _answer_local_time_date,
    _emit,
    _eval_local_russian_math,
    _extract_duration_seconds,
    _format_calc_num,
    _format_mmss,
    _ordinals_to_digits,
    _parse_num_token,
    _parse_russian_video_seek,
    _strip_wake_prefix,
    _words_to_digits,
    normalize_stt_terms,
)
from friday.core.fast_routes import (
    _EN_APP_MAP,
    _dispatch_intent,
    _try_i18n_fast_route,
    dispatch_fast_routes,
    get_fast_route_registry,
    list_fast_routes,
    register_builtin_fast_routes,
    register_fast_route,
    trace_fast_route,
    try_ayugram_fast_route,
    try_hardware_and_phone_fast_route,
    try_series_video_fast_route,
    unregister_fast_route,
)
from friday.core.lazy_imports import build_lazy_map, list_lazy_dir, resolve_lazy_attr
from friday.core.plugin_manager import disabled_plugin_error, is_plugin_enabled
from friday.i18n import detect_text_language, get_all_fast_phrases, t

_LAZY_MAP = build_lazy_map(
    {
        "friday.core.macro_recorder": (
            "cancel_macro_recording",
            "get_macro_recorder_status",
            "start_macro_recording",
            "stop_macro_recording",
        ),
        "friday.core.memory": ("save_memory_fact",),
        "friday.core.routines": ("execute_user_routine", "match_routine_by_intent"),
        "friday.core.semantic_router": ("match_semantic_intent",),
        "friday.core.undo": ("list_undo_history", "undo_last_action"),
        "friday.tools.audio_control": (
            "adjust_app_volume",
            "mute_app",
            "set_app_volume",
            "set_master_volume",
            "switch_playback_device",
        ),
        "friday.tools.ayugram_bridge": (
            "ayugram_clear_draft",
            "ayugram_delete_message",
            "ayugram_open_chat",
            "ayugram_read_chat",
            "ayugram_read_unread",
            "ayugram_send_message",
            "get_last_incoming_ayugram",
            "is_ayugram_away_mode",
            "peek_away_report",
            "pop_away_report",
            "set_ayugram_away_mode",
        ),
        "friday.tools.briefing": ("build_briefing_summary", "fetch_weather_ru", "resolve_default_weather_city"),
        "friday.tools.browser_bridge": (
            "browser_close_tab",
            "browser_inspect_player",
            "browser_list_tabs",
            "browser_mute_tab",
            "browser_open_url",
            "browser_open_video_index",
            "browser_reload_tab",
            "browser_switch_tab",
            "browser_video",
            "is_bridge_connected",
        ),
        "friday.tools.browser_data": ("find_saved_sites",),
        "friday.tools.checkpoint": (
            "create_checkpoint",
            "list_checkpoints",
            "rollback_checkpoint",
        ),
        "friday.tools.clipboard_guard": (
            "get_clipboard_guard_status",
            "set_clipboard_guard_enabled",
        ),
        "friday.tools.desktop_scenes": (
            "delete_desktop_scene",
            "list_desktop_scenes",
            "restore_desktop_scene",
            "save_desktop_scene",
        ),
        "friday.tools.dev_and_timers": (
            "cancel_shutdown",
            "inspect_port",
            "kill_port_process",
            "open_vscode_project",
            "schedule_shutdown",
            "set_reminder",
            "watch_process_exit",
        ),
        "friday.tools.explorer_fs": ("fs_mkdir", "fs_move", "fs_open", "resolve_user_path"),
        "friday.tools.file_search": (
            "get_recent_files",
            "search_and_open_file",
            "search_files",
        ),
        "friday.tools.music_hub": (
            "control_music",
            "detect_provider_from_text",
            "get_music_now_playing",
            "play_music",
            "strip_provider_phrase",
        ),
        "friday.tools.pc_controls": (
            "adjust_brightness",
            "clear_clipboard",
            "convert_keyboard_layout",
            "empty_recycle_bin",
            "fix_selected_keyboard_layout",
            "get_battery_status",
            "get_brightness",
            "has_pending_power_action",
            "hibernate_pc",
            "lock_screen",
            "open_task_manager",
            "open_windows_settings",
            "read_clipboard_text",
            "restart_explorer",
            "restart_now_safe",
            "set_airplane_mode",
            "set_brightness",
            "set_radio_state",
            "set_windows_theme",
            "shutdown_now_safe",
            "sleep_pc",
            "take_screenshot",
            "turn_off_display",
            "write_clipboard_text",
        ),
        "friday.tools.semantic_clipboard": (
            "transform_clipboard_text",
            "undo_clipboard",
        ),
        "friday.tools.site_recipes": (
            "_pick_saved_media_site_url",
            "get_watch_progress",
            "resume_watch_progress",
            "run_site_media_recipe",
            "save_active_watch_progress",
            "switch_active_tab_episode",
        ),
        "friday.tools.spicetify_bridge": (
            "is_spicetify_connected",
            "spicetify_control",
            "spicetify_now_playing",
            "spicetify_play",
        ),
        "friday.tools.system_tools": ("get_pc_status",),
        "friday.tools.telegram_bot": (
            "send_active_tab_to_phone",
            "send_clipboard_to_phone",
            "send_file_to_phone",
            "send_screenshot_to_phone",
            "send_text_to_phone",
        ),
        "friday.tools.tg_call": ("tg_call_owner",),
        "friday.tools.windows_manager": (
            "_find_matching_window",
            "_phonetic_key",
            "_resolve_alias",
            "control_system_media",
            "focus_or_open_app",
            "get_now_playing_info",
            "list_open_windows",
            "manage_other_windows",
            "manage_window_state",
            "send_hotkey_combo",
        ),
    }
)


def __getattr__(name: str) -> Any:
    return resolve_lazy_attr(globals(), _LAZY_MAP, name)


def __dir__() -> list[str]:
    return list_lazy_dir(globals(), _LAZY_MAP)

_TAB_ALIAS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ютуб": ("youtube", "ютуб"),
    "youtube": ("youtube", "ютуб"),
    "gemini": ("gemini",),
    "chatgpt": ("chatgpt", "openai"),
    "claude": ("claude",),
    "deepseek": ("deepseek",),
    "perplexity": ("perplexity",),
    "твич": ("twitch",),
    "twitch": ("twitch",),
    "вк": ("vk.com", "вконтакте"),
    "vk": ("vk.com", "вконтакте"),
    "гитхаб": ("github",),
    "github": ("github",),
    "гугл": ("google.com", "поиск"),
    "google": ("google.com", "поиск"),
    "почта": ("mail.google", "gmail", "mail.yandex", "mail.ru", "outlook", "почта", "входящие", "inbox"),
    "почту": ("mail.google", "gmail", "mail.yandex", "mail.ru", "outlook", "почта", "входящие", "inbox"),
    "почте": ("mail.google", "gmail", "mail.yandex", "mail.ru", "outlook", "почта", "входящие", "inbox"),
    "mail": ("mail.google", "gmail", "mail.yandex", "mail.ru", "outlook", "inbox"),
    "мейл": ("mail.ru", "mail.yandex", "mail.google", "gmail", "mail"),
    "gmail": ("mail.google", "gmail"),
    "гмейл": ("mail.google", "gmail"),
    "яндекс почта": ("mail.yandex", "яндекс почта"),
    "телега": ("web.telegram", "telegram"),
    "телегу": ("web.telegram", "telegram"),
    "телеграм": ("web.telegram", "telegram"),
    "telegram": ("web.telegram", "telegram"),
    "спотифай": ("open.spotify", "spotify"),
    "спотик": ("open.spotify", "spotify"),
    "spotify": ("open.spotify", "spotify"),
    "яндекс музыка": ("music.yandex", "яндекс музыка"),
    "музыка": ("music.yandex", "music.youtube", "open.spotify", "soundcloud", "музыка"),
    "музыку": ("music.yandex", "music.youtube", "open.spotify", "soundcloud", "музыка"),
    "озон": ("ozon",),
    "ozon": ("ozon",),
    "вб": ("wildberries",),
    "вайлдберриз": ("wildberries",),
    "wildberries": ("wildberries",),
}

register_builtin_fast_routes()


def _disabled_reply(plugin_id: str, low_no_wake: str) -> str:
    """Return a localized user-facing reply explaining how to re-enable a disabled module."""
    lang = "en" if detect_text_language(low_no_wake, default_lang="ru") != "ru" else "ru"
    return str(disabled_plugin_error(plugin_id, lang=lang).get("error") or "")


def _normalize_fast_query(user_text: str) -> str:
    raw = normalize_stt_terms((user_text or "").strip())
    if not raw or len(raw) > 130:
        return ""
    low = raw.lower().strip(" .,!?")
    return _strip_wake_prefix(low)


def trace_fast_route_query(
    user_text: str,
    on_step: StepCallback | None = None,
) -> tuple[str | None, str | None]:
    """Normalize input and trace which registry route (or i18n) handled it."""
    low_no_wake = _normalize_fast_query(user_text)
    if not low_no_wake:
        return None, None
    i18n_ans = _try_i18n_fast_route(low_no_wake, on_step)
    if i18n_ans is not None:
        return i18n_ans, "i18n_dispatch"
    _fr = sys.modules[__name__]
    return trace_fast_route(_fr, low_no_wake, on_step)


def try_fast_route(user_text: str, on_step: StepCallback | None = None) -> str | None:
    """Execute unambiguous 1-step commands locally in ~30-200 ms without waiting for LLM."""
    low_no_wake = _normalize_fast_query(user_text)
    if not low_no_wake:
        return None

    i18n_ans = _try_i18n_fast_route(low_no_wake, on_step)
    if i18n_ans is not None:
        return i18n_ans

    _fr = sys.modules[__name__]
    return dispatch_fast_routes(_fr, low_no_wake, on_step)
