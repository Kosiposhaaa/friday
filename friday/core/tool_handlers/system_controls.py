"""Handlers for `system` facade OS controls, clipboard, scenes, micro-apps, call translation, MCP, phone & cron."""

from __future__ import annotations

import json
from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


def _handle_screenshot(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    active_win = (command or path).strip().lower() in {"window", "active", "окно", "1", "true"}
    return tf.take_screenshot(active_window=active_win)


def _handle_brightness(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    raw_b = (command or path).strip().lower()
    if not raw_b or raw_b in {"get", "status"}:
        return tf.get_brightness()
    if raw_b.startswith(("+", "-")):
        try:
            return tf.adjust_brightness(int(raw_b))
        except ValueError:
            pass
    if raw_b.rstrip("%").isdigit():
        return tf.set_brightness(int(raw_b.rstrip("%")))
    return {"error": "Укажи процент (0..100), +15/-15 или get."}


def _handle_battery(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.get_battery_status()


def _handle_radio(tf: Any, *, act: str = "", command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    on_flag = (command or path or "on").strip().lower() not in {"off", "0", "false", "выкл", "no"}
    return tf.set_radio_state(act, on_flag)


def _handle_airplane_mode(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    on_flag = (command or path or "on").strip().lower() not in {"off", "0", "false", "выкл", "no"}
    return tf.set_airplane_mode(on_flag)


def _handle_power(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    sub = (command or path).strip().lower()
    if sub == "lock":
        return tf.lock_screen()
    if sub == "display_off":
        return tf.turn_off_display()
    if sub == "sleep":
        return tf.sleep_pc()
    if sub == "hibernate":
        return tf.hibernate_pc()
    if sub == "shutdown":
        return tf.shutdown_now_safe()
    if sub == "restart":
        return tf.restart_now_safe()
    if sub == "cancel":
        return tf.cancel_shutdown()
    return {"error": "Укажи power command: lock, sleep, hibernate, display_off, shutdown, restart или cancel."}


def _handle_theme(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    dark_flag = (command or path or "dark").strip().lower() not in {"light", "светлая", "белая"}
    return tf.set_windows_theme(dark=dark_flag)


def _handle_empty_recycle_bin(tf: Any, **_kw: Any) -> dict[str, Any]:
    gate = tf.request_confirmation(
        "empty_recycle_bin",
        "Очистить корзину Windows безвозвратно?",
        detail="Удалённые файлы из корзины нельзя будет восстановить",
    )
    if not gate.get("approved"):
        return {
            "status": "needs_confirmation",
            "blocked_by": "confirm_gate",
            "error": "Очистка корзины требует подтверждения пользователя.",
        }
    return tf.empty_recycle_bin()


def _handle_clipboard(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    if (command or path).strip().lower() in {"clear", "очисти"}:
        return tf.clear_clipboard()
    res = tf.read_clipboard_text()
    if isinstance(res, dict) and res.get("status") == "ok" and res.get("text"):
        from friday.tools.clipboard_guard import redact_secrets_in_text

        masked, kinds = redact_secrets_in_text(str(res.get("text") or ""))
        if kinds:
            safe_res = dict(res)
            safe_res["text"] = masked
            safe_res["redacted_secrets"] = kinds
            safe_res["security_note"] = (
                "Секретные ключи и токены автоматически скрыты защитой буфера — "
                "не запрашивай и не выводи их в открытом виде."
            )
            return safe_res
    return res


def _handle_clipboard_transform(
    tf: Any,
    *,
    command: str = "",
    path: str = "",
    content: str = "",
    confirmed: bool = False,
    **_kw: Any,
) -> dict[str, Any]:
    return tf.transform_clipboard_text(
        instruction=(command or path or "исправь ошибки").strip(),
        text=(content or None),
        auto_paste=bool(confirmed),
    )


def _handle_clipboard_undo(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.undo_clipboard()


def _handle_clipper_guard(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    sub = (command or path or "status").strip().lower()
    if sub in {"on", "enable", "вкл", "включи"}:
        return tf.set_clipboard_guard_enabled(True)
    if sub in {"off", "disable", "выкл", "выключи"}:
        return tf.set_clipboard_guard_enabled(False)
    return tf.get_clipboard_guard_status()


def _handle_undo_last(tf: Any, *, command: str = "", seconds: float = 1.0, **_kw: Any) -> dict[str, Any]:
    steps_val = int(command) if command.strip().isdigit() else max(1, int(seconds or 1))
    return tf.undo_last_action(steps=steps_val)


def _handle_undo_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.list_undo_history()


def _handle_scene_save(tf: Any, *, command: str = "", path: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.save_desktop_scene(name=(command or path).strip(), note=content)


def _handle_scene_restore(tf: Any, *, command: str = "", path: str = "", confirmed: bool = False, **_kw: Any) -> dict[str, Any]:
    return tf.restore_desktop_scene(
        name=(command or path).strip(),
        close_extra=bool(confirmed),
    )


def _handle_scene_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    scenes = tf.list_desktop_scenes()
    return {"status": "ok", "count": len(scenes), "scenes": scenes}


def _handle_scene_delete(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    target_s = (command or path).strip()
    if not target_s:
        return {"error": "Укажи название сцены для удаления."}
    return tf.delete_desktop_scene(target_s)


def _handle_win_settings(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.open_windows_settings(page=(command or path).strip())


def _handle_system_volume_compat(
    tf: Any,
    *,
    act: str = "",
    command: str = "",
    path: str = "",
    content: str = "",
    seconds: float = 1.0,
    app_name: str = "",
    **_kw: Any,
) -> dict[str, Any]:
    target = (app_name or command or path or content).strip()
    if act in {"volume_up", "volume_down"}:
        if target:
            delta = int(seconds) if abs(int(seconds)) >= 5 else 15
            return tf.adjust_app_volume(target, delta if act == "volume_up" else -abs(delta))
        return tf.control_system_media(action=act, steps=max(1, int(seconds)))
    if act == "app_volume":
        if not target:
            return {"error": "Укажи имя приложения (app_name/command)."}
        raw_val = (content or "").strip()
        if raw_val.startswith(("+", "-")) and raw_val[1:].rstrip("%").isdigit():
            return tf.adjust_app_volume(target, int(raw_val.rstrip("%")))
        pct = int(raw_val.rstrip("%")) if raw_val.rstrip("%").isdigit() else max(0, min(100, int(seconds)))
        return tf.set_app_volume(app_name=target, percent=pct)
    if not target:
        return {"error": "Укажи имя приложения (app_name/command)."}
    mute_flag = False if (content or "").strip().lower() in {"0", "false", "unmute", "off"} else True
    return tf.mute_app(app_name=target, mute=mute_flag)


def _handle_task_manager(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.open_task_manager()


def _handle_restart_explorer(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.restart_explorer()


def _handle_mcp_list(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.mcp_list_tools(query=(command or path).strip())


def _handle_mcp_call(tf: Any, *, command: str = "", path: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.mcp_call_tool(target=(command or path).strip(), arguments_json=(content or "{}"))


def _handle_phone(tf: Any, *, command: str = "", path: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    sub = (command or "send_text").strip().lower()
    if sub == "send_file":
        return tf.send_file_to_phone(path_or_query=(path or content).strip(), caption=content if path else "")
    if sub == "send_clipboard":
        return tf.send_clipboard_to_phone()
    if sub == "send_screenshot":
        return tf.send_screenshot_to_phone(active_window=(path or content).strip().lower() in {"window", "active", "окно", "1", "true"})
    if sub in {"send_tab", "send_link", "send_url"}:
        return tf.send_active_tab_to_phone()
    return tf.send_text_to_phone(text=(content or path).strip())


def _sys_call_owner(tf: Any, *, content: str = "", command: str = "", **_kw: Any) -> dict[str, Any]:
    """Call the owner directly in Telegram via tg_call bridge."""
    opening = (content or command or "").strip()
    return tf.tg_call_owner(opening_text=opening)


def _handle_cron_add(tf: Any, *, command: str = "", path: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    raw_c = (content or "").strip()
    j_name = (path or "").strip()
    j_prompt = raw_c
    j_mode = "agent"
    j_deliver: Any = "island,telegram"
    if raw_c.startswith("{"):
        try:
            parsed = json.loads(raw_c)
            if isinstance(parsed, dict):
                j_name = str(parsed.get("name") or j_name).strip()
                j_prompt = str(parsed.get("prompt") or parsed.get("text") or "").strip()
                j_mode = str(parsed.get("mode") or j_mode).strip()
                j_deliver = parsed.get("deliver") or j_deliver
        except Exception:
            pass
    return tf.create_cron_job(
        name=j_name,
        schedule=(command or "").strip(),
        prompt=j_prompt,
        mode=j_mode,
        deliver=j_deliver,
    )


def _handle_cron_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    jobs = tf.list_cron_jobs()
    return {"status": "ok", "count": len(jobs), "jobs": jobs}


def _handle_cron_delete(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.delete_cron_job((command or path).strip())


def _handle_cron_toggle(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.toggle_cron_job((command or path).strip())


def _handle_cron_run(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.run_cron_job_now((command or path).strip())


def _handle_delegate_task(tf: Any, *, command: str = "", path: str = "", content: str = "", **_kw: Any) -> dict[str, Any]:
    goal_txt = (content or command).strip()
    title_txt = (command if content.strip() else path).strip()
    deliver_txt = (path if content.strip() else "island,telegram").strip() or "island,telegram"
    return tf.spawn_subagent(goal=goal_txt, title=title_txt, deliver=deliver_txt)


def _handle_subagent_list(tf: Any, **_kw: Any) -> dict[str, Any]:
    tasks = tf.list_subagents(include_finished=True)
    return {"status": "ok", "count": len(tasks), "max_parallel": tf.get_max_subagents(), "tasks": tasks}


def _handle_subagent_cancel(tf: Any, *, command: str = "", path: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.cancel_subagent((command or path).strip())


def _handle_engineer_run(
    tf: Any,
    *,
    command: str = "",
    path: str = "",
    content: str = "",
    app_name: str = "",
    confirmed: bool = False,
    **_kw: Any,
) -> dict[str, Any]:
    goal_txt = (content or command).strip()
    title_txt = command.strip() if content.strip() else ""
    deliver_txt = (app_name or "").strip() or "chat"
    return tf.spawn_engineer_task(
        goal=goal_txt,
        title=title_txt,
        workdir=path.strip(),
        deliver=deliver_txt,
        confirmed=bool(confirmed),
    )


def _handle_engineer_status(tf: Any, **_kw: Any) -> dict[str, Any]:
    return {"status": "ok", **tf.get_engineer_status()}


def _handle_capabilities(
    _tf: Any,
    *,
    command: str = "",
    path: str = "",
    content: str = "",
    **_kw: Any,
) -> dict[str, Any]:
    from friday.core.capabilities import get_capabilities_snapshot, set_pending_ui_card

    lang_hint = (content or "").strip().lower()
    snap = get_capabilities_snapshot(
        lang=lang_hint if lang_hint in {"ru", "en"} else "",
        category=(command or path).strip(),
        include_disabled=True,
    )
    set_pending_ui_card(snap.get("card"))
    return {
        "status": snap["status"],
        "assistant_name": snap["assistant_name"],
        "lang": snap["lang"],
        "ready_count": snap["ready_count"],
        "setup_needed_count": snap["setup_needed_count"],
        "categories": snap["categories"],
        "note": snap["note"],
    }


def register_handlers() -> None:
    """Register OS control, scene, micro-app, call-translate, MCP, phone & cron handlers on `system`."""
    register_facade_action("system", "screenshot", _handle_screenshot)
    register_facade_action("system", "brightness", _handle_brightness)
    register_facade_action("system", "battery", _handle_battery)
    register_facade_action("system", ("bluetooth", "wifi"), _handle_radio)
    register_facade_action("system", "airplane_mode", _handle_airplane_mode)
    register_facade_action("system", "power", _handle_power)
    register_facade_action("system", "theme", _handle_theme)
    register_facade_action("system", "empty_recycle_bin", _handle_empty_recycle_bin)
    register_facade_action("system", "clipboard", _handle_clipboard)
    register_facade_action("system", "clipboard_transform", _handle_clipboard_transform)
    register_facade_action("system", "clipboard_undo", _handle_clipboard_undo)
    register_facade_action("system", "clipper_guard", _handle_clipper_guard, plugin_id="clipboard_guard")
    register_facade_action("system", "undo_last", _handle_undo_last)
    register_facade_action("system", "undo_list", _handle_undo_list)
    register_facade_action("system", "scene_save", _handle_scene_save, plugin_id="desktop_scenes")
    register_facade_action("system", "scene_restore", _handle_scene_restore, plugin_id="desktop_scenes")
    register_facade_action("system", "scene_list", _handle_scene_list, plugin_id="desktop_scenes")
    register_facade_action("system", "scene_delete", _handle_scene_delete, plugin_id="desktop_scenes")
    register_facade_action("system", "win_settings", _handle_win_settings)
    register_facade_action("system", ("volume_up", "volume_down", "app_volume", "app_mute"), _handle_system_volume_compat)
    register_facade_action("system", "task_manager", _handle_task_manager)
    register_facade_action("system", "restart_explorer", _handle_restart_explorer)
    register_facade_action("system", "mcp_list", _handle_mcp_list, plugin_id="mcp_hub")
    register_facade_action("system", "mcp_call", _handle_mcp_call, plugin_id="mcp_hub")
    register_facade_action("system", "phone", _handle_phone, plugin_id="phone_bot")
    register_facade_action("system", ("call_owner", "tg_call_owner", "call_me"), _sys_call_owner, plugin_id="tg_calls")
    register_facade_action("system", "cron_add", _handle_cron_add, plugin_id="cron_subagents")
    register_facade_action("system", "cron_list", _handle_cron_list, plugin_id="cron_subagents")
    register_facade_action("system", "cron_delete", _handle_cron_delete, plugin_id="cron_subagents")
    register_facade_action("system", "cron_toggle", _handle_cron_toggle, plugin_id="cron_subagents")
    register_facade_action("system", "cron_run", _handle_cron_run, plugin_id="cron_subagents")
    register_facade_action("system", "delegate_task", _handle_delegate_task, plugin_id="cron_subagents")
    register_facade_action("system", "subagent_list", _handle_subagent_list, plugin_id="cron_subagents")
    register_facade_action("system", "subagent_cancel", _handle_subagent_cancel, plugin_id="cron_subagents")
    register_facade_action("system", "engineer_run", _handle_engineer_run, plugin_id="cron_subagents")
    register_facade_action("system", "engineer_status", _handle_engineer_status, plugin_id="cron_subagents")
    register_facade_action("system", ("capabilities", "help_capabilities"), _handle_capabilities)
