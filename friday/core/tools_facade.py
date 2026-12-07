"""Consolidated 7-facade tool layer for Friday dispatched via FacadeActionRegistry."""

from __future__ import annotations

import json
import re
import sys
import time
from typing import Any

import win32clipboard
import win32con
import win32gui

from friday.core.lazy_imports import build_lazy_map, list_lazy_dir, resolve_lazy_attr
from friday.core.plugin_manager import disabled_plugin_error, is_plugin_enabled
from friday.core.tool_handlers import (
    dispatch_facade_action,
    get_action_registry,
    list_facade_actions,
    register_builtin_tool_handlers,
    register_facade_action,
    unregister_facade_action,
)

_LAZY_MAP = build_lazy_map(
    {
        "friday.config": ("get_max_subagents", "is_ayugram_confirm_send"),
        "friday.core.confirm_gate": ("is_dangerous_browser_label", "is_post_form_submit_label", "request_confirmation"),
        "friday.core.engineer": ("get_engineer_status", "spawn_engineer_task"),
        "friday.core.episodes": ("record_episode", "search_episodes"),
        "friday.core.macro_recorder": ("cancel_macro_recording", "get_macro_recorder_status", "start_macro_recording", "stop_macro_recording"),
        "friday.core.memory": ("delete_memory_fact", "save_memory_fact", "search_memories"),
        "friday.core.prewarm": ("get_cached",),
        "friday.core.recall": ("next_recall_candidate", "recent_recall", "search_recall"),
        "friday.core.routines": ("delete_user_routine", "execute_user_routine", "load_presets", "save_user_routine"),
        "friday.core.scheduler": ("create_cron_job", "delete_cron_job", "list_cron_jobs", "run_cron_job_now", "toggle_cron_job"),
        "friday.core.security": ("classify_powershell_command",),
        "friday.core.session_archive": ("search_sessions",),
        "friday.core.skills": ("delete_skill", "list_skills", "load_skill", "save_skill"),
        "friday.core.subagents": ("cancel_subagent", "list_subagents", "spawn_subagent"),
        "friday.core.undo": ("list_undo_history", "undo_last_action"),
        "friday.core.user_profile": ("load_user_profile", "update_profile_field"),
        "friday.tools.audio_control": ("adjust_app_volume", "list_audio_apps", "mute_app", "set_app_volume"),
        "friday.tools.ayugram_bridge": ("ayugram_clear_draft", "ayugram_delete_message", "ayugram_edit_message", "ayugram_find_contact", "ayugram_open_chat", "ayugram_read_chat", "ayugram_read_unread", "ayugram_save_draft", "ayugram_send_message", "ayugram_status"),
        "friday.tools.browser_bridge": ("browser_click", "browser_close_tab", "browser_list_tabs", "browser_open_url", "browser_read_text", "browser_scan_page", "browser_scroll", "browser_switch_tab", "browser_type", "browser_video"),
        "friday.tools.browser_data": ("find_saved_sites",),
        "friday.tools.checkpoint": ("create_checkpoint", "list_checkpoints", "rollback_checkpoint"),
        "friday.tools.clipboard_guard": ("get_clipboard_guard_status", "set_clipboard_guard_enabled"),
        "friday.tools.desktop_scenes": ("delete_desktop_scene", "list_desktop_scenes", "restore_desktop_scene", "save_desktop_scene"),
        "friday.tools.dev_and_timers": ("cancel_shutdown", "cancel_timers", "git_status_quick", "inspect_port", "kill_port_process", "list_timers", "open_vscode_project", "schedule_shutdown", "set_reminder", "watch_process_exit"),
        "friday.tools.explorer_fs": ("fs_copy", "fs_list", "fs_mkdir", "fs_move", "fs_open", "fs_read", "fs_trash", "fs_write"),
        "friday.tools.file_search": ("get_recent_files", "reveal_in_explorer", "search_and_open_file", "search_file_contents", "search_files"),
        "friday.tools.google_workspace": ("calendar_add_event", "calendar_list_events", "drive_find_files", "gmail_read_recent", "gmail_send_email", "google_auth_status", "sheets_append_row"),
        "friday.tools.imap_mail": ("imap_read_recent", "list_imap_accounts"),
        "friday.tools.mcp_hub": ("mcp_call_tool", "mcp_list_tools"),
        "friday.tools.music_hub": ("control_music", "get_music_now_playing", "play_music"),
        "friday.tools.pc_controls": ("adjust_brightness", "clear_clipboard", "empty_recycle_bin", "get_battery_status", "get_brightness", "hibernate_pc", "lock_screen", "open_task_manager", "open_windows_settings", "read_clipboard_text", "restart_explorer", "restart_now_safe", "set_airplane_mode", "set_brightness", "set_radio_state", "set_windows_theme", "shutdown_now_safe", "sleep_pc", "take_screenshot", "turn_off_display"),
        "friday.tools.semantic_clipboard": ("transform_clipboard_text", "undo_clipboard"),
        "friday.tools.site_recipes": ("run_site_media_recipe", "switch_active_tab_episode"),
        "friday.tools.spicetify_bridge": ("is_spicetify_connected", "spicetify_control", "spicetify_play"),
        "friday.tools.system_tools": ("get_pc_status", "run_powershell_safe", "wait_seconds"),
        "friday.tools.telegram_bot": ("send_active_tab_to_phone", "send_clipboard_to_phone", "send_file_to_phone", "send_screenshot_to_phone", "send_text_to_phone"),
        "friday.tools.tg_call": ("tg_call_contact", "tg_call_owner"),
        "friday.tools.ui_inspector": ("capture_active_window_screenshot", "capture_active_window_som", "click_cached_ui_element", "click_screen_coordinates", "click_ui_element", "scan_active_window_ui", "type_into_element", "type_text_now"),
        "friday.tools.web_forms": ("browser_click_mark", "browser_click_point", "browser_click_text", "browser_fill_form", "browser_inspect_forms", "browser_screenshot_tab", "browser_select_option", "clear_recent_form_fill", "is_recent_form_fill_active"),
        "friday.tools.web_search": ("silent_web_search",),
        "friday.tools.windows_manager": ("control_system_media", "focus_or_open_app", "get_now_playing_info", "list_open_windows", "manage_window_state", "play_track_in_spotify", "send_hotkey_combo"),
    }
)


def __getattr__(name: str) -> Any:
    return resolve_lazy_attr(globals(), _LAZY_MAP, name)


def __dir__() -> list[str]:
    return list_lazy_dir(globals(), _LAZY_MAP)

register_builtin_tool_handlers()


def _gate_plugin(plugin_id: str) -> dict[str, Any] | None:
    """Return a structured disabled-module error if plugin_id is turned off, else None."""
    if is_plugin_enabled(plugin_id):
        return None
    return disabled_plugin_error(plugin_id)


def _read_selected_text() -> dict[str, Any]:
    """Copy currently selected text via Ctrl+C and return Unicode clipboard contents."""
    sys.modules[__name__].send_hotkey_combo(keys="ctrl+c", ensure_target=True)
    time.sleep(0.12)
    clip_text = ""
    for _ in range(3):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    clip_text = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
            finally:
                win32clipboard.CloseClipboard()
            break
        except Exception:
            time.sleep(0.04)
    return {"status": "ok" if clip_text else "empty", "text": clip_text[:4000]}


def browser(
    action: str,
    query: str = "",
    url: str = "",
    element_ref: str = "",
    text: str = "",
    tab_id: int = 0,
    seconds: float = 0.0,
    press_enter: bool = True,
    physical_click: bool = False,
    browser_name: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    """Unified Brave/Chrome DOM & navigation facade.

    Actions:
    - list_tabs: list open tabs
    - switch_tab: switch to tab_id
    - close_tab: close active tab or specified tab_id
    - scan_page: scan DOM elements/videos (optional query, tab_id)
    - scroll: scroll page using text='down'|'up'|'top'|'bottom'|'to_video'
    - read_text: read actual visible text on page/chat (optional tab_id)
    - click: click DOM element_ref ('frameId:domId', optional physical_click)
    - click_text: click link/button/card by visible text in query (works cleanly on React SPAs like 2GIS)
    - click_mark: click numbered Set-of-Mark badge [N] shown on screenshot (element_ref='14') — pinpoint 100% accurate
    - click_point: click normalized viewport coords text='x,y' (0..1000) matching browser screenshot
    - type: type text into element_ref (optional press_enter)
    - video: control HTML5 player using text='play'|'pause'|'toggle'|'seek'|'forward'|'backward'|'speed'|'quality 1080'|'quality 4k'|'quality max'|'fullscreen'|'exit_fullscreen'|'status' and optional seconds (do NOT pass element_ref; preserves fullscreen automatically)
    - open_url: open url in browser_name and immediately return page DOM (pass Cyrillic/spaces as plain UTF-8 like '?search_query=припять'; NEVER manually encode '%D0%...')
    - play_site_media: fast 1-step site search+play (url, query, text='episode=3;fullscreen=1') with automatic fallback
    - screenshot: capture JPEG screenshot of the active/target tab + visible DOM refs so you can visually read maps, slots, prices, and widgets
    - inspect_forms: inspect all visible form fields across iframes & compare with saved personal profile
    - fill_form: fill visible form fields from personal profile and optional JSON overrides in text (NEVER submits)
    - select_option: choose option value in <select> or custom combobox by element_ref and text
    - find_saved: search bookmarks/New Tab/history by query
    - web_search: silent background internet search (query) WITHOUT opening Brave/Chrome; use for fresh news, latest AI models, releases, prices, or 'посмотри в инете'
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "browser",
        act,
        sys.modules[__name__],
        {
            "act": act,
            "query": query,
            "url": url,
            "element_ref": element_ref,
            "text": text,
            "tab_id": tab_id,
            "seconds": seconds,
            "press_enter": press_enter,
            "physical_click": physical_click,
            "browser_name": browser_name,
            "confirmed": confirmed,
        },
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный browser action '{action}'. "
            "Доступны: list_tabs, switch_tab, close_tab, scan_page, scroll, read_text, click, click_text, click_mark, click_point, type, video, open_url, play_site_media, screenshot, inspect_forms, fill_form, select_option, find_saved, web_search."
        )
    }


def desktop_ui(
    action: str,
    app_name: str = "",
    filter_query: str = "",
    element_id: int = 0,
    text: str = "",
    keys: str = "",
    x: int = 0,
    y: int = 0,
    press_enter: bool = False,
    clear_first: bool = True,
    double_click: bool = False,
    right_click: bool = False,
    scan_after: bool = True,
) -> dict[str, Any]:
    """Unified Windows apps, UIA tree, relative offset cache, hotkeys & vision fallback facade.

    Actions:
    - list_windows: list visible Alt+Tab windows
    - focus_or_open: focus or launch app_name (scans UI if scan_after=True)
    - manage_window: minimize/maximize/restore/close/snap_left/snap_right via text arg on app_name
    - scan: scan active window UI elements (optional filter_query)
    - click: click scanned element_id (with post-action window check)
    - click_cached: fast click learned element by text label without UIA scan
    - type: type text into element_id (optional clear_first, press_enter)
    - type_active: paste text into currently focused input
    - hotkey: press shortcut keys (e.g. 'ctrl+k', 'alt+f4')
    - look_at_screen: lightweight JPEG screenshot when UIA misses custom/Electron/game controls
    - scan_som: capture Set-of-Mark [1..N] annotated screenshot for visual UI targeting
    - click_coords: click exact screen coordinates (x, y) from look_at_screen
    - read_selection: copy currently highlighted text via Ctrl+C and return it
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "desktop_ui",
        act,
        sys.modules[__name__],
        {
            "act": act,
            "app_name": app_name,
            "filter_query": filter_query,
            "element_id": element_id,
            "text": text,
            "keys": keys,
            "x": x,
            "y": y,
            "press_enter": press_enter,
            "clear_first": clear_first,
            "double_click": double_click,
            "right_click": right_click,
            "scan_after": scan_after,
        },
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный desktop_ui action '{action}'. "
            "Доступны: list_windows, focus_or_open, manage_window, scan, scan_som, "
            "click, click_cached, type, type_active, hotkey, look_at_screen, click_coords, read_selection."
        )
    }


def media(action: str, query: str = "", steps: int = 1, provider: str = "") -> dict[str, Any]:
    """Unified background music (Spotify/Yandex Music/YT Music/SoundCloud/VK/SMTC) & per-app mixer facade.

    Actions:
    - play_music | play_track: search and play query in requested provider (or user priority order)
    - next | prev | play_pause | stop | volume_up | volume_down | mute (background playback & master volume)
    - now_playing: check real playing track title across Spicetify, Windows SMTC, and browser music tabs
    - play_spotify: play track/artist/playlist/liked via background Spicetify (fallback window only if offline)
    - like | queue | spotify_volume: active player heart/like, add query to Spotify queue, or set Spotify volume % (steps)
    - app_volume: set per-app volume 0..100% (query=app name e.g. 'brave'|'spotify'|'discord', steps=percent; negative steps adjust relatively)
    - app_volume_delta: change per-app volume relatively by steps (-100..+100%, e.g. 'потише на 30%' -> steps=-30)
    - app_mute: mute/unmute specific app (query=app name, steps=1 mute / 0 unmute / -1 toggle)
    - list_audio_apps: list apps with active Windows audio mixer sessions
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "media",
        act,
        sys.modules[__name__],
        {"act": act, "query": query, "steps": steps, "provider": provider},
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный media action '{action}'. "
            "Доступны: play_music, next, prev, play_pause, stop, volume_up, volume_down, mute, now_playing, "
            "play_spotify, like, queue, spotify_volume, app_volume, app_volume_delta, app_mute, list_audio_apps."
        )
    }


_SYSTEM_ACTION_ALIASES: dict[str, str] = {
    "status": "pc_status",
    "cpu": "pc_status",
    "ram": "pc_status",
    "stats": "pc_status",
    "read": "fs_read",
    "cat": "fs_read",
    "read_file": "fs_read",
    "write": "fs_write",
    "write_file": "fs_write",
    "create_file": "fs_write",
    "mkdir": "fs_mkdir",
    "create_dir": "fs_mkdir",
    "make_dir": "fs_mkdir",
    "list": "fs_list",
    "ls": "fs_list",
    "dir": "fs_list",
    "open": "fs_open",
    "move": "fs_move",
    "mv": "fs_move",
    "rename": "fs_move",
    "copy": "fs_copy",
    "cp": "fs_copy",
    "delete": "fs_trash",
    "remove": "fs_trash",
    "rm": "fs_trash",
    "trash": "fs_trash",
    "find": "fs_search",
    "search": "fs_search",
    "fs_find": "fs_search",
    "grep": "fs_grep",
    "find_text": "fs_grep",
    "recent": "fs_recent",
    "recent_files": "fs_recent",
    "reveal": "fs_reveal",
    "show_in_folder": "fs_reveal",
    "clipboard_fix": "clipboard_transform",
    "clip_transform": "clipboard_transform",
    "clip_undo": "clipboard_undo",
    "checkpoint": "git_checkpoint",
    "save_checkpoint": "git_checkpoint",
    "project_checkpoint": "git_checkpoint",
    "checkpoints": "git_checkpoints",
    "list_checkpoints": "git_checkpoints",
    "rollback": "git_rollback",
    "rollback_checkpoint": "git_rollback",
    "undo": "undo_last",
    "undo_action": "undo_last",
    "undo_stack": "undo_list",
    "undo_history": "undo_list",
    "clipboard_guard": "clipper_guard",
    "anti_clipper": "clipper_guard",
    "save_scene": "scene_save",
    "desktop_save": "scene_save",
    "restore_scene": "scene_restore",
    "load_scene": "scene_restore",
    "desktop_restore": "scene_restore",
    "list_scenes": "scene_list",
    "scenes": "scene_list",
    "delete_scene": "scene_delete",
    "tg_call_owner": "call_owner",
    "call_me": "call_owner",
    "help": "capabilities",
    "features": "capabilities",
}


def system(
    action: str,
    command: str = "",
    path: str = "",
    content: str = "",
    seconds: float = 1.0,
    confirmed: bool = False,
    app_name: str = "",
) -> dict[str, Any]:
    """System status, UTF-8 files, VS Code/Git/ports, timers/shutdown & guarded PowerShell.

    Actions:
    - pc_status | fs_list | fs_open | fs_mkdir | fs_write | fs_read | fs_move | fs_copy | fs_trash | fs_search | fs_find_open | fs_grep | fs_recent | fs_reveal | wait | powershell
    - fs_move | fs_copy: source in path (or command), destination in content
    - vscode_open: open project folder in VS Code cleanly via CLI (path or command = project name e.g. 'myapp', 'friday')
    - git_status: check git branch, changed files and last 3 commits for project
    - git_checkpoint | git_checkpoints | git_rollback: create a project checkpoint (git commit or zip snapshot, path=project, content=label), list saved checkpoints, or safely roll back (git stash + confirm_gate)
    - port_check | port_kill: inspect or kill process listening on TCP/UDP port (command = port number)
    - timer | timers_list | timers_cancel: set voice reminder (seconds, content=text), list or cancel timers
    - watch_process: watch running process/script (command=process name, content=optional label) and notify on exit
    - shutdown_timer | shutdown_cancel: schedule PC shutdown in minutes (seconds or command = minutes) or abort
    - screenshot: take screenshot (command='window' for active window only, saves PNG + copies to clipboard)
    - brightness: get/set/adjust display brightness (command='get' | '75' | '+15' | '-15')
    - battery: read battery percent & AC status
    - bluetooth | wifi | airplane_mode: toggle WinRT radios (command='on' | 'off')
    - power: PC power/screen control (command='lock' | 'sleep' | 'hibernate' | 'display_off' | 'shutdown' | 'restart' | 'cancel')
    - theme: switch Windows theme (command='dark' | 'light')
    - empty_recycle_bin | clipboard (command='read'|'clear') | clipboard_transform (command=instruction, content=optional text, confirmed=auto_paste) | clipboard_undo | clipper_guard (command='status'|'on'|'off') | win_settings (command=page) | task_manager | restart_explorer
    - scene_save | scene_restore | scene_list | scene_delete: save/restore/list/delete desktop scenes (tabs, windows, Explorer folders, music, context; command=scene name, content=optional note)
    - undo_last | undo_list: safely undo the last AI file/tab/clipboard action(s) (seconds=steps 1..10) or inspect recent reversible actions
    - mcp_list | mcp_call: discover or invoke tools on installed external MCP servers (command=query or 'server:tool', content='{json}')
    - cron_add | cron_list | cron_delete | cron_toggle | cron_run: recurring/one-shot schedules (command='каждое утро в 8:30'|'30 8 * * *', path=optional name, content=task prompt or JSON {name,prompt,mode,deliver})
    - delegate_task | subagent_list | subagent_cancel: run heavy research/checks in background (command=short title, content=detailed goal, path=optional deliver 'island,telegram')
    - engineer_run | engineer_status: run complex coding/scripts/integrations silently in background via configured Engineer backend (Claude Code / Codex / Gemini CLI / built-in; command=short title, path=optional project/folder, content=detailed goal, app_name=optional deliver (default 'chat'; pass 'telegram' or 'call' only if user asked), confirmed=bool)
    - phone: send to owner's Telegram phone bot (command='send_file'|'send_text'|'send_clipboard'|'send_screenshot'|'send_tab', path=..., content=...)
    - call_owner: call the user (owner) directly in Telegram via tg_call bridge (content=optional opening_text to say; NEVER use ayugram call_mission for calling the owner)
    - capabilities: inspect live active capabilities, connected integrations and example commands on this PC (command=optional category filter)
    """
    act = _SYSTEM_ACTION_ALIASES.get((action or "").strip().lower(), (action or "").strip().lower())
    handled, res = dispatch_facade_action(
        "system",
        act,
        sys.modules[__name__],
        {
            "act": act,
            "command": command,
            "path": path,
            "content": content,
            "seconds": seconds,
            "confirmed": confirmed,
            "app_name": app_name,
        },
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный system action '{action}'. "
            "Доступны: pc_status, fs_list, fs_open, fs_mkdir, fs_write, fs_read, fs_move, fs_copy, fs_trash, "
            "vscode_open, git_status, git_checkpoint, git_checkpoints, git_rollback, port_check, port_kill, timer, timers_list, timers_cancel, "
            "shutdown_timer, shutdown_cancel, cron_add, cron_list, cron_delete, cron_toggle, cron_run, "
            "delegate_task, subagent_list, subagent_cancel, engineer_run, engineer_status, "
            "screenshot, brightness, battery, bluetooth, wifi, airplane_mode, power, theme, empty_recycle_bin, "
            "clipboard, clipboard_transform, clipboard_undo, clipper_guard, scene_save, scene_restore, scene_list, scene_delete, undo_last, undo_list, win_settings, task_manager, restart_explorer, wait, powershell."
        )
    }


def memory(action: str, key: str = "", fact: str = "", query: str = "") -> dict[str, Any]:
    """Long-term SQLite FTS5 memory, user profile, episodes, progressive SKILL.md skills & session recall.

    Actions:
    - remember: save key -> fact
    - forget: delete fact by key
    - search: search facts/contacts by query
    - profile_get: read structured user profile (full_name, phone, email, birth_date, city, address, notes)
    - profile_set: save a structured user profile field (key=field name/alias, fact=value)
    - episode_save: store completed visit/booking/order (key=category, fact=JSON {place,service,price,address,contact,notes} or place text)
    - episode_search: find past bookings/orders by query
    - skill_list: list all saved SKILL.md modules (metadata only)
    - skill_load: read full SKILL.md instructions by slug/name/query (key or query)
    - skill_save: create or update reusable SKILL.md (key=name, fact=instructions or JSON {description,instructions,triggers})
    - skill_delete: delete saved SKILL.md by slug or name (key or query)
    - session_search: full-text FTS5 search across past dialogs/sessions (query)
    - recall_search: search Local Recall history of viewed sites, products, windows, and folders (query, optional fact=days)
    - recall_next: jump to the next ranked match from the latest recall_search when user says "не то / другая"
    - recall_recent: list recently viewed sites/windows/folders (optional fact=days)
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "memory",
        act,
        sys.modules[__name__],
        {"act": act, "key": key, "fact": fact, "query": query},
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный memory action '{action}'. "
            "Доступны: remember, forget, search, profile_get, profile_set, episode_save, episode_search, "
            "skill_list, skill_load, skill_save, skill_delete, session_search, recall_search, recall_next, recall_recent."
        )
    }


def presets(
    action: str,
    name: str = "",
    steps_json: str = "",
    triggers_csv: str = "",
    reply: str = "",
) -> dict[str, Any]:
    """Local instant multi-step presets/routines facade & semantic Record & Replay.

    Actions:
    - save: save preset name with steps_json (JSON array of steps), optional comma-separated triggers_csv, and optional reply
    - run: execute preset name locally
    - delete: remove preset name
    - list: list saved presets & trigger phrases
    - record_start | record_stop | record_cancel | record_status: semantic Record & Replay ('Покажи мышкой — я запомню': URLs, apps, UIA control names, hotkeys)

    Valid step objects for steps_json:
    - {"action": "open_app"|"close_app"|"minimize_app"|"maximize_app", "target": "steam|discord|brave|ayugram|spotify|..."}
    - {"action": "open_url", "target": "https://..."}
    - {"action": "click_ui", "target": "UIA control name", "app": "optional app"}
    - {"action": "browser_click_text", "target": "visible button/link text"}
    - {"action": "close_all_apps", "target": ""}
    - {"action": "media", "target": "play_pause|next|prev|volume_up|volume_down|mute"}
    - {"action": "power", "target": "shutdown|restart|sleep|hibernate|lock|display_off", "delay_seconds": 8}
    - {"action": "hotkey", "target": "win+d"}
    - {"action": "wait", "seconds": 1.5}
    - {"action": "say", "target": "фраза"}
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "presets",
        act,
        sys.modules[__name__],
        {
            "act": act,
            "name": name,
            "steps_json": steps_json,
            "triggers_csv": triggers_csv,
            "reply": reply,
        },
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный presets action '{action}'. "
            "Доступны: save, run, delete, list, record_start, record_stop, record_cancel, record_status."
        )
    }


def google_mail(
    action: str,
    query: str = "",
    to: str = "",
    subject: str = "",
    body: str = "",
    start_iso: str = "",
    duration_minutes: int = 60,
    spreadsheet_id: str = "",
    values_json: str = "",
    account: str = "",
    limit: int = 5,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Direct background Google Workspace & multi-account IMAP mail facade (zero browser needed).

    Actions:
    - status: check Google OAuth authentication status
    - gmail_read: read recent Gmail messages + verification codes (optional query, limit)
    - gmail_send: send email via Gmail (requires confirmed=True after user approval)
    - imap_read: read recent emails + OTP codes from IMAP accounts (account label, query, limit)
    - calendar_list: list upcoming Google Calendar events
    - calendar_add: create calendar event/reminder (summary=subject, start_iso, duration_minutes, body=description)
    - drive_find: search Google Drive files/sheets by query
    - sheets_append: append JSON array row (values_json) to spreadsheet_id
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "google_mail",
        act,
        sys.modules[__name__],
        {
            "act": act,
            "query": query,
            "to": to,
            "subject": subject,
            "body": body,
            "start_iso": start_iso,
            "duration_minutes": duration_minutes,
            "spreadsheet_id": spreadsheet_id,
            "values_json": values_json,
            "account": account,
            "limit": limit,
            "confirmed": confirmed,
        },
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный google_mail action '{action}'. "
            "Доступны: status, gmail_read, gmail_send, imap_read, calendar_list, calendar_add, drive_find, sheets_append."
        )
    }


def ayugram(
    action: str,
    contact: str = "",
    text: str = "",
    account: str = "",
    limit: int = 6,
    message_id: int = 0,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Multi-account background AyuGram (MTProto synced with desktop AyuGram.exe, zero mouse steal).

    Actions:
    - status: list connected AyuGram accounts
    - unread: read unread chats & last incoming messages across all accounts
    - read: read recent messages in contact chat (contact, optional account, limit) -> includes message id
    - find: search contact/chat across all connected accounts (understands Russian declensions/nicknames)
    - draft: save cloud draft into AyuGram chat without sending (syncs live to AyuGram UI!)
    - clear_draft: clear/delete unsent cloud draft (optional contact, optional account; NEVER use 'delete' for drafts!)
    - send: send message in background (saves live draft first if confirmation is needed; pass confirmed=True after user confirms)
    - edit: edit your sent message in background (contact, text=new_text, optional message_id, optional account)
    - delete: delete SENT message only (NEVER use for drafts — use clear_draft) (contact, optional message_id, text='me' for self-only, optional account)
    - open: open desktop AyuGram.exe directly on contact chat (NEVER opens plain Telegram)
    - call_mission: call a Telegram contact by voice to achieve mission in text (contact, text=mission goal, confirmed)
    """
    act = (action or "").strip().lower()
    handled, res = dispatch_facade_action(
        "ayugram",
        act,
        sys.modules[__name__],
        {
            "act": act,
            "contact": contact,
            "text": text,
            "account": account,
            "limit": limit,
            "message_id": message_id,
            "confirmed": confirmed,
        },
    )
    if handled:
        return res
    return {
        "error": (
            f"Неизвестный ayugram action '{action}'. "
            "Доступны: status, unread, read, find, draft, clear_draft, send, edit, delete, open, call_mission."
        )
    }


FACADE_TOOLS = [browser, desktop_ui, media, system, memory, presets, ayugram]


def is_google_mail_configured() -> bool:
    """Return True if Google Workspace OAuth or an IMAP account is configured and enabled."""
    tf = sys.modules[__name__]
    try:
        if is_plugin_enabled("google_workspace") and bool(tf.google_auth_status(allow_network=False).get("authenticated")):
            return True
    except Exception:
        pass
    try:
        if is_plugin_enabled("imap_mail") and bool(tf.list_imap_accounts()):
            return True
    except Exception:
        pass
    return False


def get_active_facade_tools() -> list[Any]:
    """Return facade tools allowed for currently enabled & configured modules."""
    tools = [
        fn for fn in FACADE_TOOLS
        if fn.__name__ != "ayugram" or is_plugin_enabled("ayugram")
    ]
    if is_google_mail_configured() and google_mail not in tools:
        tools.append(google_mail)
    return tools
