"""Handlers for the `desktop_ui` tool facade."""

from __future__ import annotations

import time
from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


def _handle_list_windows(tf: Any, **_kw: Any) -> dict[str, Any]:
    wins = tf.list_open_windows()
    vis = [f"{w['title']} ({w['process_name']})" for w in wins if not w.get("is_minimized")]
    minimized = [f"{w['title']} ({w['process_name']})" for w in wins if w.get("is_minimized")]
    return {
        "screen_state": "windows_visible" if vis else "desktop_all_minimized",
        "visible_on_screen": vis[:15],
        "minimized": minimized[:15],
        "count": len(wins),
        "windows": wins[:25],
    }


def _handle_focus_or_open(
    tf: Any,
    *,
    app_name: str = "",
    scan_after: bool = True,
    filter_query: str = "",
    **_kw: Any,
) -> dict[str, Any]:
    res = tf.focus_or_open_app(app_name=app_name)
    if scan_after and res.get("hwnd"):
        res["ui"] = tf.scan_active_window_ui(target_hwnd=int(res["hwnd"]), filter_query=filter_query)
    return res


def _handle_manage_window(tf: Any, *, app_name: str = "", text: str = "", filter_query: str = "", **_kw: Any) -> dict[str, Any]:
    win_act = (text or filter_query or "minimize").strip().lower()
    return tf.manage_window_state(action=win_act, app_name=app_name)


def _handle_scan(tf: Any, *, filter_query: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.scan_active_window_ui(filter_query=filter_query)


def _handle_click(
    tf: Any,
    *,
    act: str = "click",
    element_id: int = 0,
    text: str = "",
    filter_query: str = "",
    double_click: bool = False,
    right_click: bool = False,
    scan_after: bool = True,
    **_kw: Any,
) -> dict[str, Any]:
    before_title = (tf.win32gui.GetWindowText(tf.win32gui.GetForegroundWindow()) or "").strip()
    if act == "click":
        if int(element_id) <= 0:
            return {"error": "Укажи element_id из scan."}
        res = tf.click_ui_element(
            element_id=int(element_id),
            double_click=double_click,
            right_click=right_click,
        )
    else:
        lbl = (text or filter_query).strip()
        if not lbl:
            return {"error": "Укажи text (название кнопки из кэша)."}
        res = tf.click_cached_ui_element(
            label_query=lbl,
            double_click=double_click,
            right_click=right_click,
        )
        if res.get("status") == "cache_miss":
            return res

    time.sleep(0.18)
    after_title = (tf.win32gui.GetWindowText(tf.win32gui.GetForegroundWindow()) or "").strip()
    win_changed = after_title != before_title
    res["window_changed"] = win_changed
    res["after_title"] = after_title
    if scan_after:
        res["ui"] = tf.scan_active_window_ui()
    if not win_changed:
        res["verify_hint"] = (
            "Заголовок окна после клика не изменился. Если действие не сработало, "
            "попробуй горячую клавишу desktop_ui(action='hotkey') или look_at_screen."
        )
    return res


def _handle_type(
    tf: Any,
    *,
    element_id: int = 0,
    text: str = "",
    press_enter: bool = False,
    clear_first: bool = True,
    scan_after: bool = True,
    **_kw: Any,
) -> dict[str, Any]:
    if int(element_id) <= 0:
        return {"error": "Укажи element_id поля ввода."}
    res = tf.type_into_element(
        element_id=int(element_id),
        text=text,
        press_enter=press_enter,
        clear_first=clear_first,
    )
    if scan_after:
        time.sleep(0.25)
        res["ui"] = tf.scan_active_window_ui()
    return res


def _handle_type_active(tf: Any, *, text: str = "", press_enter: bool = False, **_kw: Any) -> dict[str, Any]:
    return tf.type_text_now(text=text, press_enter=press_enter)


def _handle_hotkey(tf: Any, *, keys: str = "", **_kw: Any) -> dict[str, Any]:
    if not keys.strip():
        return {"error": "Укажи keys (например 'ctrl+k')."}
    return tf.send_hotkey_combo(keys=keys, ensure_target=True)


def _handle_look_at_screen(tf: Any, *, double_click: bool = False, **_kw: Any) -> dict[str, Any]:
    return tf.capture_active_window_screenshot(full_screen=bool(double_click))


def _handle_scan_som(tf: Any, *, filter_query: str = "", double_click: bool = False, **_kw: Any) -> dict[str, Any]:
    return tf.capture_active_window_som(filter_query=filter_query, full_screen=bool(double_click))


def _handle_click_coords(
    tf: Any,
    *,
    x: int = 0,
    y: int = 0,
    double_click: bool = False,
    right_click: bool = False,
    **_kw: Any,
) -> dict[str, Any]:
    return tf.click_screen_coordinates(
        x=int(x),
        y=int(y),
        double_click=double_click,
        right_click=right_click,
    )


def _handle_read_selection(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf._read_selected_text()


def register_handlers() -> None:
    """Register all actions for the `desktop_ui` facade."""
    register_facade_action("desktop_ui", "list_windows", _handle_list_windows)
    register_facade_action("desktop_ui", "focus_or_open", _handle_focus_or_open)
    register_facade_action("desktop_ui", "manage_window", _handle_manage_window)
    register_facade_action("desktop_ui", "scan", _handle_scan)
    register_facade_action("desktop_ui", ("click", "click_cached"), _handle_click)
    register_facade_action("desktop_ui", "type", _handle_type)
    register_facade_action("desktop_ui", "type_active", _handle_type_active)
    register_facade_action("desktop_ui", "hotkey", _handle_hotkey)
    register_facade_action("desktop_ui", "look_at_screen", _handle_look_at_screen)
    register_facade_action("desktop_ui", ("scan_som", "som"), _handle_scan_som)
    register_facade_action("desktop_ui", "click_coords", _handle_click_coords)
    register_facade_action("desktop_ui", "read_selection", _handle_read_selection)
