"""High-level browser form inspection, profile autofill, and select helpers."""

from __future__ import annotations

import base64
import json
import re
import time
from typing import Any

from friday.core.confirm_gate import (
    is_dangerous_browser_label,
    is_post_form_submit_label,
    request_confirmation,
)
from friday.core.prewarm import invalidate
from friday.core.user_profile import get_autofill_map, normalize_phone
from friday.tools.browser_bridge import _BRIDGE, _parse_ref, browser_scan_page

_LAST_SOM_LABELS: dict[str, str] = {}
_SOM_LINE_RE = re.compile(r"^\[(\d+)\]\s+\S+\s+\"(.+)\"$")
_LAST_FORM_FILL_STATE: tuple[float, int, str] = (0.0, 0, "")


def is_recent_form_fill_active(window_sec: float = 180.0, tab_id: int = 0) -> bool:
    """Return True if a web form was recently filled (within window_sec) on matching tab in this session."""
    ts, filled_tab, _ = _LAST_FORM_FILL_STATE
    if ts <= 0 or (time.monotonic() - ts) > max(1.0, float(window_sec)):
        return False
    if tab_id > 0 and filled_tab > 0 and int(tab_id) != filled_tab:
        return False
    return True


def clear_recent_form_fill() -> None:
    """Clear the post-form-fill submission window flag."""
    global _LAST_FORM_FILL_STATE
    _LAST_FORM_FILL_STATE = (0.0, 0, "")


def _call_ext(cmd: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Call extension command, auto-reloading stale service worker once on 'Неизвестная команда'."""
    res = _BRIDGE.call(cmd, params)
    err = str(res.get("error") or "").lower() if isinstance(res, dict) else ""
    if "неизвестная команда" not in err:
        return res

    _BRIDGE.call("reload_extension")
    time.sleep(0.45)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not _BRIDGE.is_connected:
        time.sleep(0.15)
    return _BRIDGE.call(cmd, params)


def browser_inspect_forms(tab_id: int = 0) -> dict[str, Any]:
    """Scan all forms across frames and compare fields against the saved personal profile."""
    params: dict[str, Any] = {}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _call_ext("inspect_forms", params)
    if not isinstance(res, dict) or "error" in res:
        return res

    autofill = get_autofill_map()
    ready_from_profile: list[dict[str, str]] = []
    missing_from_profile: list[dict[str, str]] = []
    enriched_fields: list[dict[str, Any]] = []

    for field in res.get("fields") or []:
        if not isinstance(field, dict):
            continue
        kind = str(field.get("kind") or "text")
        cur_val = str(field.get("value") or "").strip()
        has_profile_val = bool(autofill.get(kind))
        if not has_profile_val and kind == "first_name" and autofill.get("full_name"):
            has_profile_val = True
        if not has_profile_val and kind == "full_name" and autofill.get("first_name"):
            has_profile_val = True

        item = {**field, "can_autofill": has_profile_val}
        enriched_fields.append(item)

        summary = {
            "ref": str(field.get("ref") or ""),
            "kind": kind,
            "label": str(field.get("label") or kind),
        }
        lbl_low = str(field.get("label") or "").strip().lower()
        ftype_low = str(field.get("type") or "").strip().lower()
        is_search_field = (
            kind == "search"
            or ftype_low == "search"
            or bool(re.match(r"^(?:найти|поиск|search|искать)\b", lbl_low))
        )
        if has_profile_val:
            ready_from_profile.append(summary)
        elif not cur_val and kind not in {"checkbox", "radio"} and not is_search_field:
            missing_from_profile.append(summary)

    res["fields"] = enriched_fields
    res["ready_from_profile"] = ready_from_profile
    res["missing_from_profile"] = missing_from_profile
    return res


def browser_fill_form(
    fields_json: str = "",
    use_profile: bool = True,
    check_consents: bool = False,
    tab_id: int = 0,
) -> dict[str, Any]:
    """Fill visible form fields from personal profile and/or explicit JSON overrides without submitting."""
    merged: dict[str, str] = get_autofill_map() if use_profile else {}
    raw_override = (fields_json or "").strip()
    if raw_override:
        try:
            parsed = json.loads(raw_override)
        except json.JSONDecodeError as exc:
            return {"error": f"Некорректный JSON полей: {exc}"}
        if not isinstance(parsed, dict):
            return {"error": "fields_json должен быть JSON-объектом вида {'phone': '+7...', '0:3': 'Иван'}."}
        for k, v in parsed.items():
            key_str = str(k or "").strip()
            if not key_str or v is None:
                continue
            val_str = normalize_phone(str(v)) if key_str == "phone" else str(v).strip()
            if val_str:
                merged[key_str] = val_str

    if not merged:
        return {
            "error": (
                "Личная карточка пуста и значения не переданы. "
                "Спроси данные у пользователя или заполни «Личную карточку» в настройках."
            )
        }

    params: dict[str, Any] = {
        "values": merged,
        "check_consents": bool(check_consents),
    }
    if tab_id > 0:
        params["tab_id"] = int(tab_id)

    res = _call_ext("fill_form", params)
    if isinstance(res, dict) and "error" not in res:
        global _LAST_FORM_FILL_STATE
        _LAST_FORM_FILL_STATE = (
            time.monotonic(),
            int(res.get("tab_id") or tab_id or 0),
            str(res.get("url") or "").strip(),
        )
        invalidate("browser_page")
        res["submit_policy"] = (
            "Форма заполнена, но НЕ отправлена. Озвучь пользователю заполненные данные "
            "и дождись явного подтверждения перед нажатием кнопки отправки."
        )
    return res


def browser_select_option(element_ref: str, value: str, tab_id: int = 0) -> dict[str, Any]:
    """Select an option in native <select> or custom combobox by 'frameId:fieldId'."""
    try:
        frame_id, field_id = _parse_ref(element_ref, tab_id=int(tab_id))
    except ValueError:
        return {"error": f"Неверный формат element_ref '{element_ref}'. Ожидается 'frameId:domId'."}

    clean_val = (value or "").strip()
    if not clean_val:
        return {"error": "Укажи value (текст или значение опции для выбора)."}

    params: dict[str, Any] = {
        "frame_id": frame_id,
        "field_id": field_id,
        "value": clean_val,
    }
    if tab_id > 0:
        params["tab_id"] = int(tab_id)

    res = _call_ext("select_option", params)
    if isinstance(res, dict) and "error" not in res:
        invalidate("browser_page")
    return res


def browser_screenshot_tab(
    tab_id: int = 0,
    include_elements: bool = True,
    annotate_som: bool = True,
) -> dict[str, Any]:
    """Capture a JPEG screenshot of the active/target tab (with Set-of-Mark [1..N] overlay badges)."""
    params: dict[str, Any] = {"annotate_som": bool(annotate_som)}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)

    res = _call_ext("capture_tab", params)
    if not isinstance(res, dict) or "error" in res:
        return res

    cap_tab = int(res.get("tab_id") or tab_id or 0)
    cap_url = str(res.get("url") or "").strip()
    if _LAST_FORM_FILL_STATE[0] > 0 and (
        (cap_tab and _LAST_FORM_FILL_STATE[1] != cap_tab)
        or (cap_url and _LAST_FORM_FILL_STATE[2] != cap_url)
    ):
        clear_recent_form_fill()

    raw_b64 = str(res.pop("image_b64", "") or "").strip()
    if not raw_b64:
        return {"error": "Не удалось получить изображение вкладки от расширения."}

    try:
        jpeg_bytes = base64.b64decode(raw_b64)
    except Exception as exc:
        return {"error": f"Некорректный формат скриншота вкладки: {exc}"}

    out: dict[str, Any] = {
        "status": "ok",
        "tab_id": res.get("tab_id"),
        "title": res.get("title", ""),
        "url": res.get("url", ""),
        "marks_count": int(res.get("marks_count") or 0),
        "_image_jpeg": jpeg_bytes,
    }
    marks_txt = str(res.get("marks_text") or "").strip()
    if marks_txt:
        _LAST_SOM_LABELS.clear()
        for raw_ln in marks_txt.splitlines():
            m_som = _SOM_LINE_RE.match(raw_ln.strip())
            if m_som:
                _LAST_SOM_LABELS[m_som.group(1)] = m_som.group(2).strip()
        out["som_marks"] = marks_txt[:3200]
        out["som_hint"] = (
            "На скриншоте нарисованы жёлтые номера [1], [2], ... поверх кликабельных элементов. "
            "Чтобы точно нажать нужный элемент, вызови browser(action='click_mark', element_ref='14')."
        )
    if include_elements:
        scan_res = browser_scan_page(tab_id=int(tab_id), use_cache=False)
        if isinstance(scan_res, dict) and "error" not in scan_res:
            out["elements_text"] = str(scan_res.get("elements_text") or "")[:3200]
            out["total_elements"] = scan_res.get("total_elements", 0)
    return out


def _refresh_after_dom_click(res: dict[str, Any], tab_id: int, wait_after_ms: int) -> dict[str, Any]:
    """Invalidate page caches and attach compact post-click page preview."""
    invalidate("browser_page")
    invalidate("browser_tabs")
    if wait_after_ms > 0:
        time.sleep(min(2000, int(wait_after_ms)) / 1000.0)
    scan_res = browser_scan_page(tab_id=int(tab_id), use_cache=False)
    if isinstance(scan_res, dict) and "error" not in scan_res:
        res["url"] = scan_res.get("url", res.get("url", ""))
        res["title"] = scan_res.get("title", res.get("title", ""))
        res["elements_text"] = str(scan_res.get("elements_text") or "")[:2500]
    return res


def browser_click_text(
    query: str,
    tab_id: int = 0,
    wait_after_ms: int = 700,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Click a visible link/button/card on page or inside iframes by visible text."""
    clean_q = (query or "").strip()
    if not clean_q:
        return {"error": "Укажи текст элемента (query) для клика."}
    needs_gate = is_dangerous_browser_label(clean_q) or (
        is_recent_form_fill_active(tab_id=int(tab_id)) and is_post_form_submit_label(clean_q)
    )
    if needs_gate:
        gate = request_confirmation(
            "browser_click",
            f"Нажать «{clean_q[:60]}»?",
            detail="Отправка формы или платёжное действие в браузере",
        )
        if not gate.get("approved"):
            return {
                "status": "needs_confirmation",
                "blocked_by": "confirm_gate",
                "label": clean_q,
                "error": "Действие требует подтверждения пользователя и не выполнено.",
            }
        clear_recent_form_fill()
    params: dict[str, Any] = {"query": clean_q}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _call_ext("click_text", params)
    if not isinstance(res, dict) or "error" in res or res.get("status") == "not_found":
        return res
    return _refresh_after_dom_click(res, int(tab_id), wait_after_ms)


def browser_locate_text(
    query: str,
    queries: list[str] | None = None,
    tab_id: int = 0,
) -> dict[str, Any]:
    """Locate a visible DOM element's viewport rect + DPR without clicking or scrolling."""
    clean_q = (query or "").strip()
    if not clean_q and not queries:
        return {"error": "Укажи query для поиска элемента на странице."}
    params: dict[str, Any] = {"query": clean_q}
    if queries:
        params["queries"] = [str(q).strip() for q in queries if str(q).strip()]
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _call_ext("locate_text", params)


def browser_click_point(coords: str, tab_id: int = 0, wait_after_ms: int = 700) -> dict[str, Any]:
    """Click normalized viewport coordinates 'x,y' (0..1000) matching browser screenshot."""
    nums = re.findall(r"-?\d+(?:\.\d+)?", (coords or "").strip())
    if len(nums) != 2:
        return {"error": "Укажи координаты в формате 'x,y' от 0 до 1000 (например '450,320')."}
    try:
        x_val = max(0.0, min(1000.0, float(nums[0])))
        y_val = max(0.0, min(1000.0, float(nums[1])))
    except ValueError:
        return {"error": f"Некорректные координаты '{coords}'."}

    params: dict[str, Any] = {"x": round(x_val, 1), "y": round(y_val, 1)}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _call_ext("click_point", params)
    if not isinstance(res, dict) or "error" in res or res.get("status") == "not_found":
        return res
    return _refresh_after_dom_click(res, int(tab_id), wait_after_ms)


def browser_click_mark(
    mark_id: str | int,
    tab_id: int = 0,
    wait_after_ms: int = 700,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Click a numbered Set-of-Mark badge [N] shown on browser_screenshot_tab."""
    m = re.search(r"\d+", str(mark_id or ""))
    if not m:
        return {"error": f"Укажи номер метки со скриншота (например '14'), получено: '{mark_id}'."}
    mid = int(m.group(0))
    if mid <= 0:
        return {"error": "Номер метки должен быть > 0."}
    target_label = _LAST_SOM_LABELS.get(str(mid), "")
    needs_gate = bool(
        target_label
        and (
            is_dangerous_browser_label(target_label)
            or (is_recent_form_fill_active(tab_id=int(tab_id)) and is_post_form_submit_label(target_label))
        )
    )
    if needs_gate:
        gate = request_confirmation(
            "browser_click",
            f"Нажать [{mid}] «{target_label[:56]}»?",
            detail="Отправка формы или платёжное действие в браузере",
        )
        if not gate.get("approved"):
            return {
                "status": "needs_confirmation",
                "blocked_by": "confirm_gate",
                "mark_id": mid,
                "label": target_label,
                "error": "Действие требует подтверждения пользователя и не выполнено.",
            }
        clear_recent_form_fill()
    params: dict[str, Any] = {"mark_id": mid}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _call_ext("click_mark", params)
    if not isinstance(res, dict) or "error" in res or res.get("status") == "not_found":
        return res
    return _refresh_after_dom_click(res, int(tab_id), wait_after_ms)
