"""Single source of truth for facade tool action inventories and OpenAI/Groq JSON schemas."""

from __future__ import annotations

import inspect
from typing import Any, get_type_hints
from collections.abc import Callable

from friday.core.plugin_manager import is_plugin_enabled
from friday.core.tool_handlers.registry import list_facade_entries

_TYPE_MAP: dict[Any, str] = {
    str: "string",
    "str": "string",
    int: "integer",
    "int": "integer",
    float: "number",
    "float": "number",
    bool: "boolean",
    "bool": "boolean",
}

_FACADE_SUMMARIES: dict[str, str] = {
    "browser": "Browser & silent web search (use frameId:domId in click/type; play_site_media ONLY for movies/series/anime)",
    "desktop_ui": "Windows UI automation & screen vision (windows, hotkeys, UIA elements, screenshots)",
    "media": "Universal music playback (Spotify/Yandex/YTM/SMTC) & Windows per-app volume/mute",
    "system": "PC control, files, dev/git, timers, cron, background subagents & engineer_run (HTML/sites/code projects), MCP",
    "memory": "Long-term memory, user profile, episodes, self-learning SKILL.md & Local Recall history",
    "presets": "Custom multi-step routines & Record-and-Replay macro recorder",
    "ayugram": "Background multi-account Telegram/AyuGram MTProto & voice call missions",
    "google_mail": "Gmail, IMAP mail, Google Calendar, Drive & Sheets",
}

_ACTION_ARG_HINTS: dict[tuple[str, str], str] = {
    ("browser", "web_search"): "web_search(query)",
    ("browser", "find_saved"): "find_saved(query)",
    ("browser", "switch_tab"): "switch_tab(tab_id)",
    ("browser", "close_tab"): "close_tab(tab_id)",
    ("browser", "scan_page"): "scan_page(query,tab_id)",
    ("browser", "scroll"): "scroll(text=down|up|top|bottom|to_video)",
    ("browser", "read_text"): "read_text(tab_id)",
    ("browser", "click"): "click(element_ref)",
    ("browser", "click_text"): "click_text(query,tab_id)",
    ("browser", "click_mark"): "click_mark(element_ref)",
    ("browser", "click_point"): "click_point(text='x,y')",
    ("browser", "type"): "type(element_ref,text,press_enter)",
    ("browser", "video"): "video(text=play|pause|toggle|seek|forward|backward|fullscreen|exit_fullscreen|status,seconds)",
    ("browser", "open_url"): "open_url(url)",
    ("browser", "inspect_forms"): "inspect_forms(tab_id)",
    ("browser", "fill_form"): "fill_form(text=json_fields,tab_id)",
    ("browser", "select_option"): "select_option(element_ref,text)",
    ("browser", "play_site_media"): "play_site_media(url,query,text='season=..;episode=..;fullscreen=1')",
    ("desktop_ui", "focus_or_open"): "focus_or_open(app_name)",
    ("desktop_ui", "manage_window"): "manage_window(app_name,text=minimize|maximize|restore|close|snap_left|snap_right)",
    ("desktop_ui", "scan"): "scan(filter_query)",
    ("desktop_ui", "click"): "click(element_id)",
    ("desktop_ui", "click_cached"): "click_cached(text)",
    ("desktop_ui", "type"): "type(element_id,text,press_enter)",
    ("desktop_ui", "type_active"): "type_active(text)",
    ("desktop_ui", "hotkey"): "hotkey(keys)",
    ("desktop_ui", "click_coords"): "click_coords(x,y)",
    ("media", "play_music"): "play_music(query)",
    ("media", "play_spotify"): "play_spotify(query)",
    ("media", "queue"): "queue(query)",
    ("media", "spotify_volume"): "spotify_volume(steps)",
    ("media", "app_volume"): "app_volume(query=app,steps=%)",
    ("media", "app_volume_delta"): "app_volume_delta(query=app,steps=delta)",
    ("media", "app_mute"): "app_mute(query=app,steps=1|0|-1)",
    ("system", "fs_list"): "fs_list(path)",
    ("system", "fs_open"): "fs_open(path)",
    ("system", "fs_mkdir"): "fs_mkdir(path)",
    ("system", "fs_write"): "fs_write(path,content)",
    ("system", "fs_read"): "fs_read(path)",
    ("system", "fs_move"): "fs_move(path,command=dst)",
    ("system", "fs_copy"): "fs_copy(path,command=dst)",
    ("system", "fs_trash"): "fs_trash(path)",
    ("system", "fs_search"): "fs_search(command=query)",
    ("system", "fs_find_open"): "fs_find_open(command=query)",
    ("system", "fs_grep"): "fs_grep(command=pattern,path)",
    ("system", "fs_reveal"): "fs_reveal(path)",
    ("system", "vscode_open"): "vscode_open(path)",
    ("system", "git_status"): "git_status(path)",
    ("system", "git_checkpoint"): "git_checkpoint(path,command=msg)",
    ("system", "git_rollback"): "git_rollback(path,command=id)",
    ("system", "port_check"): "port_check(command=port)",
    ("system", "port_kill"): "port_kill(command=port,confirmed)",
    ("system", "timer"): "timer(seconds,command=label)",
    ("system", "shutdown_timer"): "shutdown_timer(seconds,command=shutdown|restart)",
    ("system", "wait"): "wait(seconds)",
    ("system", "screenshot"): "screenshot(command='window'|'')",
    ("system", "brightness"): "brightness(command='75'|'+15'|'get')",
    ("system", "power"): "power(command=lock|sleep|hibernate|display_off|shutdown|restart|cancel)",
    ("system", "theme"): "theme(command=dark|light)",
    ("system", "clipboard"): "clipboard(command=read|clear)",
    ("system", "clipboard_transform"): "clipboard_transform(command=mode)",
    ("system", "mcp_call"): "mcp_call(command='server:tool',content=json_args)",
    ("system", "cron_add"): "cron_add(command=schedule_and_task)",
    ("system", "delegate_task"): "delegate_task(command=goal)",
    ("system", "engineer_run"): "engineer_run(command=task_prompt,path=workdir,confirmed)",
    ("system", "powershell"): "powershell(command,confirmed)",
    ("system", "capabilities"): "capabilities(command=category)",
    ("memory", "remember"): "remember(key,fact)",
    ("memory", "forget"): "forget(key)",
    ("memory", "search"): "search(query)",
    ("memory", "profile_set"): "profile_set(key,fact)",
    ("memory", "episode_save"): "episode_save(key,fact)",
    ("memory", "episode_search"): "episode_search(query)",
    ("memory", "skill_load"): "skill_load(key=slug)",
    ("memory", "skill_save"): "skill_save(key=slug,fact=markdown)",
    ("memory", "skill_delete"): "skill_delete(key=slug)",
    ("memory", "session_search"): "session_search(query)",
    ("memory", "recall_search"): "recall_search(query)",
    ("presets", "save"): "save(name,steps_json,triggers_csv)",
    ("presets", "run"): "run(name)",
    ("presets", "delete"): "delete(name)",
    ("presets", "record_start"): "record_start(name)",
    ("presets", "record_stop"): "record_stop(name,triggers_csv)",
    ("ayugram", "unread"): "unread(account,limit)",
    ("ayugram", "read"): "read(contact,account,limit)",
    ("ayugram", "find"): "find(contact,account)",
    ("ayugram", "draft"): "draft(contact,text,account)",
    ("ayugram", "clear_draft"): "clear_draft(contact,account)",
    ("ayugram", "send"): "send(contact,text,account,confirmed)",
    ("ayugram", "edit"): "edit(contact,text,message_id,account)",
    ("ayugram", "delete"): "delete(contact,message_id,account)",
    ("ayugram", "open"): "open(contact,account)",
    ("ayugram", "call_mission"): "call_mission(contact,text=mission,confirmed)",
    ("google_mail", "gmail_read"): "gmail_read(query,limit)",
    ("google_mail", "gmail_send"): "gmail_send(to,subject,body,confirmed)",
    ("google_mail", "imap_read"): "imap_read(account,query,limit)",
    ("google_mail", "calendar_list"): "calendar_list(limit)",
    ("google_mail", "calendar_add"): "calendar_add(subject,start_iso,duration_minutes,body)",
    ("google_mail", "drive_find"): "drive_find(query,limit)",
    ("google_mail", "sheets_append"): "sheets_append(spreadsheet_id,values_json)",
}

_PARAM_HINTS: dict[str, str] = {
    "action": "Action name to execute",
    "query": "Search query, filter, or target label",
    "text": "Text payload, option, or semicolon parameters",
    "url": "Target URL",
    "tab_id": "Browser tab ID (0 = active tab)",
    "element_ref": "DOM ref 'frameId:domId' from scan_page/inspect_forms",
    "element_id": "Desktop element ID from scan()",
    "app_name": "Application name or window title",
    "keys": "Hotkey combo, e.g. 'ctrl+c' or 'alt+tab'",
    "command": "Command string, label, port, or argument",
    "path": "File or directory path",
    "content": "File content or JSON payload",
    "confirmed": "Set true ONLY after explicit user confirmation",
    "contact": "Contact name, @username, or phone",
    "key": "Memory key or skill slug",
    "fact": "Fact or skill content to store",
    "name": "Routine or scene name",
}

_SCHEMA_CACHE: dict[tuple[tuple[str, ...], tuple[tuple[str, ...], ...]], list[dict[str, Any]]] = {}


def get_active_primary_actions(facade: str) -> list[str]:
    """Return canonical primary action names for a facade filtered by enabled plugins."""
    # Ensure tool_handlers are registered even if caller imported tool_specs before tools_facade.
    entries_map = list_facade_entries(facade)
    if not entries_map.get(facade):
        import friday.core.tools_facade  # noqa: F401
        entries_map = list_facade_entries(facade)

    out: list[str] = []
    seen: set[str] = set()
    for entry in entries_map.get(facade, []):
        if entry.is_alias:
            continue
        if any(not is_plugin_enabled(pid) for pid in entry.plugin_ids):
            continue
        if entry.action not in seen:
            seen.add(entry.action)
            out.append(entry.action)
    return out


def build_facade_compact_doc(facade: str) -> str:
    """Build compact, up-to-date description listing all active primary actions for a facade."""
    actions = get_active_primary_actions(facade)
    summary = _FACADE_SUMMARIES.get(facade, facade)
    if not actions:
        return summary
    rendered = [_ACTION_ARG_HINTS.get((facade, act), act) for act in actions]
    return f"{summary}. Actions: {', '.join(rendered)}."


def build_all_compact_tool_docs(tools: list[Callable[..., Any]] | None = None) -> dict[str, str]:
    """Return compact descriptions keyed by facade tool name."""
    if tools is None:
        facades = ("browser", "desktop_ui", "media", "system", "memory", "presets", "ayugram", "google_mail")
    else:
        facades = tuple(fn.__name__ for fn in tools)
    return {fac: build_facade_compact_doc(fac) for fac in facades}


def build_openai_tools_schema(tools: list[Callable[..., Any]]) -> list[dict[str, Any]]:
    """Build OpenAI/Groq JSON tool schemas from Python facade callables & FacadeActionRegistry."""
    tool_names = tuple(fn.__name__ for fn in tools)
    actions_by_tool = tuple(tuple(get_active_primary_actions(name)) for name in tool_names)
    cache_key = (tool_names, actions_by_tool)
    cached = _SCHEMA_CACHE.get(cache_key)
    if cached is not None:
        return cached

    schemas: list[dict[str, Any]] = []
    for fn, active_actions in zip(tools, actions_by_tool, strict=True):
        sig = inspect.signature(fn)
        try:
            hints = get_type_hints(fn)
        except Exception:
            hints = {}

        properties: dict[str, dict[str, Any]] = {}
        required: list[str] = []
        for param_name, param in sig.parameters.items():
            ann = hints.get(param_name, param.annotation)
            json_type = _TYPE_MAP.get(ann, "string")
            prop: dict[str, Any] = {"type": json_type}
            if param_name in _PARAM_HINTS:
                prop["description"] = _PARAM_HINTS[param_name]
            if param_name == "action" and active_actions:
                prop["enum"] = list(active_actions)
            properties[param_name] = prop
            if param.default is inspect.Parameter.empty:
                required.append(param_name)

        doc = build_facade_compact_doc(fn.__name__) or (inspect.getdoc(fn) or fn.__name__).strip()
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": fn.__name__,
                    "description": doc[:2400],
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": required,
                    },
                },
            }
        )

    _SCHEMA_CACHE[cache_key] = schemas
    return schemas
