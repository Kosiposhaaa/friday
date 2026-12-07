"""Handlers for the `browser` tool facade."""

from __future__ import annotations

import re
from typing import Any

from friday.core.tool_handlers.registry import register_facade_action


def _handle_web_search(tf: Any, *, query: str = "", text: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.silent_web_search(query=query or text)


def _handle_list_tabs(tf: Any, **_kw: Any) -> dict[str, Any]:
    return tf.browser_list_tabs()


def _handle_switch_tab(tf: Any, *, tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_switch_tab(tab_id=int(tab_id))


def _handle_close_tab(tf: Any, *, tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_close_tab(tab_id=int(tab_id))


def _handle_scroll(tf: Any, *, text: str = "", query: str = "", tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    dir_val = (text or query or "down").strip().lower()
    return tf.browser_scroll(direction=dir_val, tab_id=int(tab_id))


def _handle_scan_page(tf: Any, *, query: str = "", tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_scan_page(filter_query=query, tab_id=int(tab_id))


def _handle_read_text(tf: Any, *, tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_read_text(tab_id=int(tab_id))


def _handle_click(
    tf: Any,
    *,
    element_ref: str = "",
    physical_click: bool = False,
    tab_id: int = 0,
    **_kw: Any,
) -> dict[str, Any]:
    if not element_ref.strip():
        return {"error": "Укажи element_ref в формате 'frameId:domId'."}
    before = tf.get_cached("browser_page", max_age=30.0)
    if isinstance(before, dict):
        m_dom = re.search(
            rf"\[{re.escape(element_ref.strip())}\]\s+([^\n]+)",
            str(before.get("elements_text") or ""),
        )
        if m_dom:
            lbl_full = m_dom.group(1).strip()
            if tf.is_dangerous_browser_label(lbl_full) or (
                tf.is_recent_form_fill_active() and tf.is_post_form_submit_label(lbl_full)
            ):
                lbl = lbl_full[:60]
                gate = tf.request_confirmation(
                    "browser_click",
                    f"Нажать «{lbl}»?",
                    detail="Отправка формы или платёжное действие в браузере",
                )
                if not gate.get("approved"):
                    return {
                        "status": "needs_confirmation",
                        "blocked_by": "confirm_gate",
                        "label": lbl,
                        "error": "Действие требует подтверждения пользователя и не выполнено.",
                    }
                tf.clear_recent_form_fill()
    res = tf.browser_click(
        element_ref=element_ref,
        physical_click=physical_click,
        scan_after=True,
        tab_id=int(tab_id),
    )
    if "error" not in res and isinstance(res.get("page"), dict):
        after = res["page"]
        if isinstance(before, dict):
            changed = (
                before.get("url") != after.get("url")
                or before.get("total_elements") != after.get("total_elements")
                or before.get("elements_text") != after.get("elements_text")
            )
        else:
            changed = True
        res["changed"] = changed
        if not changed:
            res["verify_hint"] = (
                "Страница после клика не изменилась. Если кнопка не сработала — "
                "попробуй click с physical_click=True или проверь текст через read_text."
            )
    return res


def _handle_click_text(tf: Any, *, query: str = "", text: str = "", tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_click_text(query=query or text, tab_id=int(tab_id), confirmed=False)


def _handle_click_mark(
    tf: Any,
    *,
    element_ref: str = "",
    query: str = "",
    text: str = "",
    tab_id: int = 0,
    **_kw: Any,
) -> dict[str, Any]:
    return tf.browser_click_mark(mark_id=element_ref or query or text, tab_id=int(tab_id), confirmed=False)


def _handle_click_point(tf: Any, *, text: str = "", query: str = "", tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_click_point(coords=text or query, tab_id=int(tab_id))


def _handle_type(
    tf: Any,
    *,
    element_ref: str = "",
    text: str = "",
    press_enter: bool = True,
    tab_id: int = 0,
    **_kw: Any,
) -> dict[str, Any]:
    if not element_ref.strip():
        return {"error": "Укажи element_ref поля ввода."}
    return tf.browser_type(
        element_ref=element_ref,
        text=text,
        press_enter=press_enter,
        scan_after=True,
        tab_id=int(tab_id),
    )


def _handle_video(
    tf: Any,
    *,
    text: str = "",
    query: str = "",
    tab_id: int = 0,
    seconds: float = 0.0,
    **_kw: Any,
) -> dict[str, Any]:
    vid_act = (text or query or "toggle").strip().lower()
    sec_num = float(seconds) if seconds else 0.0
    sec_arg: float | None = sec_num if sec_num > 0 else (0.0 if vid_act == "seek" else None)
    return tf.browser_video(action=vid_act, tab_id=int(tab_id), seconds=sec_arg)


def _handle_open_url(tf: Any, *, url: str = "", browser_name: str = "", **_kw: Any) -> dict[str, Any]:
    if not url.strip():
        return {"error": "Укажи url."}
    from friday.tools.windows_launcher import has_corrupted_percent_encoding

    if has_corrupted_percent_encoding(url):
        return {
            "error": (
                "URL содержит битую percent-кодировку (например %DBF вместо кириллицы). "
                "НИКОГДА не кодируй русский текст в %D0%... вручную — передавай обычные русские буквы "
                "в URL (например https://www.youtube.com/results?search_query=припять), инструмент сам закодирует UTF-8."
            )
        }
    return tf.browser_open_url(url=url, browser_name=browser_name, scan_after=True)


def _handle_play_site_media(tf: Any, *, url: str = "", query: str = "", text: str = "", **_kw: Any) -> dict[str, Any]:
    ep_val = 0
    season_val = 0
    autoplay_val = True
    fs_val = False
    restart_val = False
    for part in re.split(r"[;,\s]+", (text or "").strip()):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        kl, vl = k.strip().lower(), v.strip().lower()
        if kl in {"episode", "ep"} and vl.isdigit():
            ep_val = int(vl)
        elif kl in {"season", "s"} and vl.isdigit():
            season_val = int(vl)
        elif kl in {"fullscreen", "fs"}:
            fs_val = vl in {"1", "true", "yes", "on"}
        elif kl in {"from_start", "restart", "start"}:
            restart_val = vl in {"1", "true", "yes", "on"}
        elif kl == "autoplay":
            autoplay_val = vl in {"1", "true", "yes", "on"}
    if not url.strip() and (ep_val > 0 or season_val > 0):
        return tf.switch_active_tab_episode(
            episode=ep_val,
            season=season_val,
            from_start=restart_val,
            fullscreen=fs_val,
        )
    if not url.strip():
        return {"error": "Укажи url сайта."}
    return tf.run_site_media_recipe(
        url=url.strip(),
        query=query.strip(),
        episode=ep_val,
        season=season_val,
        autoplay=autoplay_val,
        fullscreen=fs_val,
        from_start=restart_val,
    )


def _handle_screenshot(tf: Any, *, tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_screenshot_tab(tab_id=int(tab_id), include_elements=True)


def _handle_inspect_forms(tf: Any, *, tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_inspect_forms(tab_id=int(tab_id))


def _handle_fill_form(tf: Any, *, text: str = "", tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    return tf.browser_fill_form(fields_json=text, use_profile=True, tab_id=int(tab_id))


def _handle_select_option(tf: Any, *, element_ref: str = "", text: str = "", query: str = "", tab_id: int = 0, **_kw: Any) -> dict[str, Any]:
    if not element_ref.strip():
        return {"error": "Укажи element_ref списка в формате 'frameId:domId'."}
    return tf.browser_select_option(element_ref=element_ref, value=text or query, tab_id=int(tab_id))


def _handle_find_saved(tf: Any, *, query: str = "", browser_name: str = "", **_kw: Any) -> dict[str, Any]:
    return tf.find_saved_sites(query=query, browser=browser_name)


def register_handlers() -> None:
    """Register all actions for the `browser` facade."""
    register_facade_action("browser", "web_search", _handle_web_search)
    register_facade_action("browser", "find_saved", _handle_find_saved)

    register_facade_action("browser", "list_tabs", _handle_list_tabs, plugin_id="browser_bridge")
    register_facade_action("browser", "switch_tab", _handle_switch_tab, plugin_id="browser_bridge")
    register_facade_action("browser", "close_tab", _handle_close_tab, plugin_id="browser_bridge")
    register_facade_action("browser", "scroll", _handle_scroll, plugin_id="browser_bridge")
    register_facade_action("browser", "scan_page", _handle_scan_page, plugin_id="browser_bridge")
    register_facade_action("browser", "read_text", _handle_read_text, plugin_id="browser_bridge")
    register_facade_action("browser", "click", _handle_click, plugin_id="browser_bridge")
    register_facade_action("browser", "click_text", _handle_click_text, plugin_id="browser_bridge")
    register_facade_action("browser", "click_mark", _handle_click_mark, plugin_id="browser_bridge")
    register_facade_action("browser", "click_point", _handle_click_point, plugin_id="browser_bridge")
    register_facade_action("browser", "type", _handle_type, plugin_id="browser_bridge")
    register_facade_action("browser", "video", _handle_video, plugin_id="browser_bridge")
    register_facade_action("browser", "open_url", _handle_open_url, plugin_id="browser_bridge")
    register_facade_action("browser", "screenshot", _handle_screenshot, plugin_id="browser_bridge")
    register_facade_action("browser", "inspect_forms", _handle_inspect_forms, plugin_id="browser_bridge")
    register_facade_action("browser", "fill_form", _handle_fill_form, plugin_id="browser_bridge")
    register_facade_action("browser", "select_option", _handle_select_option, plugin_id="browser_bridge")

    register_facade_action(
        "browser",
        "play_site_media",
        _handle_play_site_media,
        plugin_id=("browser_bridge", "site_recipes"),
    )
