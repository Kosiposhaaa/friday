"""Fast Windows UI Automation (UIA) inspector and interaction without screenshots."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from collections import deque
import time
from typing import Any

import comtypes
import uiautomation as auto
import win32api
import win32gui

from friday.tools.ui_cache import lookup_ui_element, record_ui_element
from friday.tools.win32_utils import get_virtual_screen_ltrb, load_win32_dll
from friday.tools.windows_manager import (
    _find_matching_window,
    _get_process_name,
    ensure_external_foreground,
    force_focus_window,
    is_own_window,
    list_open_windows,
    paste_text_fast,
    send_hotkey_combo,
    set_last_external_hwnd,
)

INTERACTIVE_CONTROL_TYPES: set[str] = {
    "ButtonControl",
    "EditControl",
    "ComboBoxControl",
    "MenuItemControl",
    "TabItemControl",
    "HyperlinkControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ListItemControl",
    "TreeItemControl",
    "SplitButtonControl",
    "DocumentControl",
}

TEXT_FALLBACK_TYPES: set[str] = {"TextControl", "CustomControl"}
_LEAF_TYPES: set[str] = {
    "TextControl",
    "EditControl",
    "ImageControl",
    "ScrollBarControl",
    "SeparatorControl",
    "ThumbControl",
}

_ELEMENT_CACHE: dict[int, dict[str, Any]] = {}
_SOM_MARK_CACHE: dict[int, dict[str, Any]] = {}
_SOM_META: dict[str, Any] = {}
_WOKEN_RENDER_HWNDS: set[int] = set()
_IID_IACCESSIBLE = comtypes.GUID("{618736e0-3c3d-11cf-810c-00aa00389b71}")

try:
    _ACC_FROM_WINDOW = load_win32_dll("oleacc").AccessibleObjectFromWindow
    _ACC_FROM_WINDOW.argtypes = [
        ctypes.wintypes.HWND,
        ctypes.c_long,
        ctypes.POINTER(comtypes.GUID),
        ctypes.POINTER(ctypes.POINTER(comtypes.IUnknown)),
    ]
    _ACC_FROM_WINDOW.restype = ctypes.c_long
except Exception:
    _ACC_FROM_WINDOW = None


def _wake_chromium_web_uia(hwnd: int) -> None:
    """Nudge Chromium/Brave/Electron renderer HWND so web DOM elements expose via UIA."""
    if _ACC_FROM_WINDOW is None:
        return
    try:
        cls_name = win32gui.GetClassName(hwnd) or ""
    except Exception:
        return
    if "Chrome_WidgetWin" not in cls_name:
        return

    render_hwnds: list[int] = []

    def _child_cb(ch: int, _extra: Any) -> bool:
        try:
            if win32gui.GetClassName(ch) == "Chrome_RenderWidgetHostHWND":
                render_hwnds.append(ch)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumChildWindows(hwnd, _child_cb, None)
    except Exception:
        return

    woken_now = False
    for ch in render_hwnds:
        try:
            unk = ctypes.POINTER(comtypes.IUnknown)()
            _ACC_FROM_WINDOW(ch, -4, ctypes.byref(_IID_IACCESSIBLE), ctypes.byref(unk))
            if ch not in _WOKEN_RENDER_HWNDS:
                _WOKEN_RENDER_HWNDS.add(ch)
                woken_now = True
        except Exception:
            continue

    if woken_now:
        time.sleep(0.08)


def _get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    return get_virtual_screen_ltrb()


def _describe_zone(cx: int, cy: int, win_rect: tuple[int, int, int, int]) -> str:
    left, top, right, bottom = win_rect
    rel_x = (cx - left) / max(1, right - left)
    rel_y = (cy - top) / max(1, bottom - top)

    horiz = "лев" if rel_x < 0.25 else ("прав" if rel_x > 0.75 else "центр")
    vert = "верх" if rel_y < 0.18 else ("низ" if rel_y > 0.82 else "серед")
    return f"{horiz}-{vert}"


_UNNAMED_INPUT_TYPES = {"EditControl", "DocumentControl", "ComboBoxControl"}
_UNNAMED_ICON_TYPES = {
    "ButtonControl",
    "SplitButtonControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "MenuItemControl",
    "TabItemControl",
}


def _fallback_control_label(ctrl: auto.Control) -> str:
    """Try HelpText or meaningful AutomationId when an interactive control has empty Name."""
    try:
        help_text = (ctrl.GetPropertyValue(auto.PropertyId.HelpTextProperty) or "").strip()
        if help_text:
            return help_text.replace("\r", " ").replace("\n", " ")
    except Exception:
        pass

    try:
        auto_id = (ctrl.AutomationId or "").strip()
        if auto_id and len(auto_id) <= 60 and not auto_id.isdigit():
            return auto_id.replace("\r", " ").replace("\n", " ")
    except Exception:
        pass

    return ""


def scan_active_window_ui(
    filter_query: str = "",
    target_hwnd: int | None = None,
) -> dict[str, Any]:
    """Scan the UI tree of the active (or specified) window via Windows UIA."""
    started = time.perf_counter()
    _ELEMENT_CACHE.clear()

    if target_hwnd is not None:
        hwnd = target_hwnd
    else:
        fg = win32gui.GetForegroundWindow()
        if not fg:
            return {"error": "Нет активного окна для сканирования."}
        if is_own_window(fg):
            try:
                target = ensure_external_foreground()
                hwnd = target["hwnd"]
            except RuntimeError as exc:
                return {"error": str(exc)}
        else:
            hwnd = fg

    if not hwnd or not win32gui.IsWindow(hwnd):
        return {"error": "Нет активного окна для сканирования."}

    _wake_chromium_web_uia(hwnd)

    window_title = (win32gui.GetWindowText(hwnd) or "").strip()
    try:
        win_left, win_top, win_right, win_bottom = win32gui.GetWindowRect(hwnd)
    except Exception:
        win_left, win_top, win_right, win_bottom = _get_virtual_screen_bounds()

    scr_left, scr_top, scr_right, scr_bottom = _get_virtual_screen_bounds()

    max_depth = 12
    max_visited = 1200
    max_time_sec = 1.5
    max_results = 110

    win_rect = (win_left, win_top, win_right, win_bottom)
    raw_items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, int, int]] = set()
    visited = 0

    with auto.UIAutomationInitializerInThread():
        try:
            root = auto.ControlFromHandle(hwnd)
        except Exception as exc:
            return {
                "window_title": window_title,
                "hwnd": hwnd,
                "error": f"Не удалось подключиться к UIA окна: {exc}",
            }

        if root is None:
            return {"window_title": window_title, "hwnd": hwnd, "elements": []}

        queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
        while queue and visited < max_visited:
            if (time.perf_counter() - started) > max_time_sec:
                break

            ctrl, depth = queue.popleft()
            visited += 1

            try:
                ctrl_type = ctrl.ControlTypeName or ""
            except Exception:
                continue

            is_interactive = ctrl_type in INTERACTIVE_CONTROL_TYPES
            is_text_fallback = ctrl_type in TEXT_FALLBACK_TYPES

            if depth > 0 and (is_interactive or is_text_fallback):
                try:
                    rect = ctrl.BoundingRectangle
                except Exception:
                    rect = None

                if rect:
                    width = rect.right - rect.left
                    height = rect.bottom - rect.top
                    if width >= 6 and height >= 6:
                        cx = (rect.left + rect.right) // 2
                        cy = (rect.top + rect.bottom) // 2
                        in_window = (
                            win_left - 20 <= cx <= win_right + 20
                            and win_top - 20 <= cy <= win_bottom + 20
                        )
                        in_screen = scr_left <= cx <= scr_right and scr_top <= cy <= scr_bottom
                        if in_window and in_screen:
                            try:
                                name = (ctrl.Name or "").strip().replace("\r", " ").replace("\n", " ")
                            except Exception:
                                name = ""

                            is_meaningful_text = is_text_fallback and 1 <= len(name) <= 120
                            if is_interactive or is_meaningful_text:
                                if not name and is_interactive:
                                    name = _fallback_control_label(ctrl)

                                allow_unnamed_input = ctrl_type in _UNNAMED_INPUT_TYPES
                                allow_unnamed_icon = (
                                    ctrl_type in _UNNAMED_ICON_TYPES and width <= 140 and height <= 100
                                )
                                if name or allow_unnamed_input or allow_unnamed_icon:
                                    clean_name = name[:120]
                                    if not clean_name:
                                        zone = _describe_zone(cx, cy, win_rect)
                                        display_name = (
                                            f"(поле {zone})" if allow_unnamed_input else f"(иконка {zone})"
                                        )
                                    else:
                                        display_name = clean_name

                                    dedup_key = (ctrl_type, clean_name, cx // 6, cy // 6)
                                    if dedup_key not in seen_keys:
                                        seen_keys.add(dedup_key)
                                        raw_items.append(
                                            {
                                                "hwnd": hwnd,
                                                "name": display_name,
                                                "control_type": ctrl_type,
                                                "short_type": ctrl_type.removesuffix("Control"),
                                                "x": cx,
                                                "y": cy,
                                                "rect": (rect.left, rect.top, rect.right, rect.bottom),
                                            }
                                        )

            if depth < max_depth and ctrl_type not in _LEAF_TYPES:
                try:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
                except Exception:
                    continue

    query_low = filter_query.strip().lower()
    if query_low:
        matched = [
            it
            for it in raw_items
            if query_low in it["name"].lower() or query_low in it["short_type"].lower()
        ]
        others = [it for it in raw_items if it not in matched]
        ordered = (matched + others)[:max_results]
    else:
        ordered = raw_items[:max_results]

    lines: list[str] = []
    for idx, item in enumerate(ordered, start=1):
        _ELEMENT_CACHE[idx] = item
        label = item["name"] or "(без названия)"
        lines.append(f"[{idx}] {item['short_type']} \"{label}\" @({item['x']}, {item['y']})")

    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    result: dict[str, Any] = {
        "hwnd": hwnd,
        "window_title": window_title,
        "scan_ms": elapsed_ms,
        "visited_nodes": visited,
        "total_found": len(ordered),
        "elements_text": "\n".join(lines),
    }
    if len(ordered) < 3:
        result["hint"] = (
            "Найдено мало UIA-элементов (< 3). Возможно окно с правами администратора, "
            "кастомный рендер/игра, либо Electron-приложение без включённого accessibility."
        )
    return result


def _ensure_element_ready(element_id: int) -> dict[str, Any]:
    item = _ELEMENT_CACHE.get(element_id)
    if not item:
        raise ValueError(
            f"Элемент [{element_id}] не найден в кэше. Сначала вызови scan_window_ui()."
        )

    hwnd = item["hwnd"]
    fg = win32gui.GetForegroundWindow()
    if fg != hwnd:
        # Don't disrupt open popup menus (#32768 or Chrome/Electron popup widgets)
        fg_class = win32gui.GetClassName(fg) if fg else ""
        if fg_class != "#32768":
            force_focus_window(hwnd)
    return item


def click_ui_element(
    element_id: int,
    double_click: bool = False,
    right_click: bool = False,
) -> dict[str, Any]:
    """Click a previously scanned UI element by its [ID]."""
    item = _ensure_element_ready(element_id)
    set_last_external_hwnd(item["hwnd"])
    x, y = item["x"], item["y"]

    with auto.UIAutomationInitializerInThread():
        if right_click:
            auto.RightClick(x, y, waitTime=0.05)
            action = "right_click"
        elif double_click:
            auto.Click(x, y, waitTime=0.05)
            time.sleep(0.06)
            auto.Click(x, y, waitTime=0.05)
            action = "double_click"
        else:
            auto.Click(x, y, waitTime=0.05)
            action = "click"

    try:
        win_rect = win32gui.GetWindowRect(item["hwnd"])
        proc = _get_process_name(item["hwnd"])
        record_ui_element(proc, item["name"], x, y, win_rect)
    except Exception:
        pass

    return {
        "status": "ok",
        "action": action,
        "element_id": element_id,
        "name": item["name"],
        "coords": [x, y],
    }


def type_into_element(
    element_id: int,
    text: str,
    press_enter: bool = False,
    clear_first: bool = False,
) -> dict[str, Any]:
    """Click an element by [ID] and paste text into it."""
    item = _ensure_element_ready(element_id)
    set_last_external_hwnd(item["hwnd"])
    x, y = item["x"], item["y"]

    with auto.UIAutomationInitializerInThread():
        auto.Click(x, y, waitTime=0.05)

    time.sleep(0.08)
    if clear_first:
        send_hotkey_combo("ctrl+a")
        time.sleep(0.03)
        send_hotkey_combo("backspace")
        time.sleep(0.03)

    paste_text_fast(text)
    if press_enter:
        time.sleep(0.04)
        send_hotkey_combo("enter")

    try:
        win_rect = win32gui.GetWindowRect(item["hwnd"])
        proc = _get_process_name(item["hwnd"])
        record_ui_element(proc, item["name"], x, y, win_rect)
    except Exception:
        pass

    return {
        "status": "ok",
        "element_id": element_id,
        "name": item["name"],
        "typed_chars": len(text),
        "pressed_enter": press_enter,
    }


def type_text_now(text: str, press_enter: bool = False) -> dict[str, Any]:
    """Paste text directly into whatever external input currently has focus."""
    target = ensure_external_foreground()
    paste_text_fast(text)
    if press_enter:
        time.sleep(0.04)
        send_hotkey_combo("enter")
    return {
        "status": "ok",
        "window_title": target["title"],
        "process_name": target["process_name"],
        "switched": target["switched"],
        "typed_chars": len(text),
        "pressed_enter": press_enter,
    }


def capture_active_window_screenshot(full_screen: bool = False) -> dict[str, Any]:
    """Capture a lightweight JPEG screenshot of the active window (or full screen) as hybrid vision fallback."""
    import io

    from PIL import Image, ImageGrab

    started = time.perf_counter()

    if full_screen:
        fg = win32gui.GetForegroundWindow()
        try:
            cls = (win32gui.GetClassName(fg) or "") if fg else ""
        except Exception:
            cls = ""
        try:
            fg_title = (win32gui.GetWindowText(fg) or "").strip() if fg else ""
        except Exception:
            fg_title = ""
        try:
            is_min = bool(win32gui.IsIconic(fg)) if fg else True
        except Exception:
            is_min = False
        if not fg or cls in {"Progman", "WorkerW", "Shell_TrayWnd"} or is_min or not fg_title:
            title = "Рабочий стол (все окна свёрнуты)"
        else:
            title = fg_title
        img = ImageGrab.grab(all_screens=False)
        left, top, right, bottom = 0, 0, img.width, img.height
    else:
        target = ensure_external_foreground()
        hwnd = int(target["hwnd"])
        title = target["title"]
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        # Clamp to valid screen bounds
        sw = win32api.GetSystemMetrics(0)
        sh = win32api.GetSystemMetrics(1)
        left = max(0, min(sw - 10, left))
        top = max(0, min(sh - 10, top))
        right = max(left + 10, min(sw, right))
        bottom = max(top + 10, min(sh, bottom))
        img = ImageGrab.grab(bbox=(left, top, right, bottom))

    orig_w, orig_h = img.size
    max_w = 1024
    if orig_w > max_w:
        scale = max_w / float(orig_w)
        new_size = (max_w, max(1, int(orig_h * scale)))
        img = img.resize(new_size, Image.Resampling.BILINEAR)
    else:
        scale = 1.0

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=72, optimize=True)
    jpeg_bytes = buf.getvalue()
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

    return {
        "status": "ok",
        "window_title": title,
        "window_rect": [left, top, right, bottom],
        "image_size": [img.width, img.height],
        "scale": round(scale, 4),
        "jpeg_kb": round(len(jpeg_bytes) / 1024, 1),
        "capture_ms": elapsed_ms,
        "hint": (
            f"Координаты окна на экране: left={left}, top={top}, width={orig_w}, height={orig_h}. "
            "Чтобы кликнуть по точке (img_x, img_y) с картинки, передай в click_coords "
            f"экранные x = {left} + round(img_x / {round(scale, 4)}), y = {top} + round(img_y / {round(scale, 4)})."
        ),
        "_image_jpeg": jpeg_bytes,
    }


def click_screen_coordinates(
    x: int,
    y: int,
    double_click: bool = False,
    right_click: bool = False,
) -> dict[str, Any]:
    """Click exact screen coordinates (x, y) — used after look_at_screen for custom/Electron/game UIs."""
    ix, iy = int(x), int(y)
    with auto.UIAutomationInitializerInThread():
        if right_click:
            auto.RightClick(ix, iy, waitTime=0.05)
            action = "right_click"
        elif double_click:
            auto.Click(ix, iy, waitTime=0.05)
            time.sleep(0.06)
            auto.Click(ix, iy, waitTime=0.05)
            action = "double_click"
        else:
            auto.Click(ix, iy, waitTime=0.05)
            action = "click"
    return {"status": "ok", "action": action, "coords": [ix, iy]}


def click_cached_ui_element(
    label_query: str,
    double_click: bool = False,
    right_click: bool = False,
) -> dict[str, Any]:
    """Click a previously learned desktop UI control in ~15 ms via relative offset cache (zero UIA tree scan)."""
    target = ensure_external_foreground()
    hwnd = int(target["hwnd"])
    proc = str(target.get("process_name") or "") or _get_process_name(hwnd)
    win_rect = win32gui.GetWindowRect(hwnd)

    hit = lookup_ui_element(proc, label_query, win_rect)
    if hit is None:
        return {
            "status": "cache_miss",
            "process_name": proc,
            "query": label_query,
            "hint": "Вызови desktop_ui(action='scan') — в кэше нет совпадения или изменился размер окна.",
        }

    x, y, matched_label = hit
    set_last_external_hwnd(hwnd)
    with auto.UIAutomationInitializerInThread():
        if right_click:
            auto.RightClick(x, y, waitTime=0.05)
            action = "right_click"
        elif double_click:
            auto.Click(x, y, waitTime=0.05)
            time.sleep(0.06)
            auto.Click(x, y, waitTime=0.05)
            action = "double_click"
        else:
            auto.Click(x, y, waitTime=0.05)
            action = "click"

    return {
        "status": "ok",
        "cached": True,
        "action": action,
        "label": matched_label,
        "process_name": proc,
        "coords": [x, y],
    }


def get_cached_ui_element(element_id: int) -> dict[str, Any] | None:
    """Return cached UI element by numeric ID from SoM cache or UIA element cache."""
    eid = int(element_id)
    item = _SOM_MARK_CACHE.get(eid) or _ELEMENT_CACHE.get(eid)
    return dict(item) if isinstance(item, dict) else None


def resolve_som_mark(mark_id: int) -> dict[str, Any] | None:
    """Return cached Set-of-Mark desktop item by badge [ID]."""
    mid = int(mark_id)
    item = _SOM_MARK_CACHE.get(mid) or _ELEMENT_CACHE.get(mid)
    return dict(item) if isinstance(item, dict) else None


from friday.tools.ui_som import (
    _load_som_font,
    annotate_som_image,
    capture_active_window_som,
    norm_bbox_to_screen_rect,
)
from friday.tools.ui_target_finder import (
    _BROWSER_PROCESS_NAMES,
    _UI_QUERY_STOPWORDS,
    _UI_SYNONYMS,
    _expand_query_candidates,
    browser_dom_rect_to_screen,
    find_ui_target,
    normalize_ui_query,
    score_ui_element_match,
)
