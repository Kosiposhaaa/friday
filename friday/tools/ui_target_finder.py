"""UI element query normalization, Quest Marker parsing, scoring, and browser/UIA target resolution."""

from __future__ import annotations

import difflib
import re
from typing import Any

_UI_QUERY_STOPWORDS: set[str] = {
    "кнопка",
    "кнопку",
    "кнопки",
    "иконка",
    "иконку",
    "значок",
    "поле",
    "вкладка",
    "вкладку",
    "пункт",
    "меню",
    "элемент",
    "button",
    "icon",
    "tab",
    "field",
    "menu",
    "item",
    "the",
    "a",
}

_UI_SYNONYMS: dict[str, tuple[str, ...]] = {
    "настройки": ("settings", "preferences", "options", "параметры", "шестеренка", "config"),
    "параметры": ("settings", "preferences", "options", "настройки", "properties"),
    "settings": ("настройки", "параметры", "preferences", "options"),
    "поиск": ("search", "find", "найти", "искать"),
    "search": ("поиск", "найти", "find"),
    "найти": ("search", "find", "поиск"),
    "закрыть": ("close", "крестик", "dismiss", "exit"),
    "close": ("закрыть", "крестик"),
    "сохранить": ("save", "сохранить как", "save as"),
    "save": ("сохранить",),
    "отправить": ("send", "submit", "отправка"),
    "send": ("отправить",),
    "экспорт": ("export", "выгрузить", "render"),
    "export": ("экспорт", "выгрузить"),
    "рендер": ("render", "export", "экспорт"),
    "render": ("рендер", "экспорт"),
    "удалить": ("delete", "remove", "trash", "корзина"),
    "delete": ("удалить", "remove"),
    "обновить": ("refresh", "reload", "update"),
    "refresh": ("обновить", "reload"),
    "назад": ("back", "previous", "prev"),
    "back": ("назад",),
    "вперед": ("forward", "next", "далее"),
    "forward": ("вперед", "далее"),
    "новая вкладка": ("new tab", "новая"),
    "new tab": ("новая вкладка",),
    "микрофон": ("mic", "microphone", "mute", "unmute"),
    "microphone": ("микрофон", "mic"),
    "наушники": ("headphones", "deafen", "audio"),
    "поделиться": ("share", "отправить"),
    "share": ("поделиться",),
    "копировать": ("copy", "скопировать"),
    "copy": ("копировать",),
    "вставить": ("paste",),
    "paste": ("вставить",),
    "терминал": ("terminal", "console", "shell", "powershell", "cmd"),
    "terminal": ("терминал", "console"),
    "запуск": ("run", "start", "launch", "запустить"),
    "запустить": ("run", "start", "запуск"),
    "run": ("запуск", "запустить", "start"),
    "воспроизвести": ("play", "играть", "пуск"),
    "play": ("воспроизвести", "играть", "пуск"),
    "пауза": ("pause", "стоп"),
    "pause": ("пауза",),
    "отмена": ("cancel", "abort"),
    "cancel": ("отмена",),
    "профиль": ("profile", "account", "аккаунт", "user"),
    "аккаунт": ("account", "profile", "профиль"),
    "profile": ("профиль", "аккаунт"),
    "файлы": ("files", "explorer", "проводник"),
    "проводник": ("explorer", "files", "файлы"),
    "добавить": ("add", "new", "create", "создать", "плюс"),
    "add": ("добавить", "создать"),
    "печать": ("print", "распечатать"),
    "print": ("печать",),
    "фильтр": ("filter", "фильтры"),
    "filter": ("фильтр",),
    "сортировка": ("sort", "сортировать"),
    "sort": ("сортировка",),
    "справка": ("help", "помощь", "about"),
    "помощь": ("help", "справка"),
    "help": ("справка", "помощь"),
    "свернуть": ("minimize", "minimise"),
    "minimize": ("свернуть",),
    "развернуть": ("maximize", "maximise", "restore"),
    "maximize": ("развернуть",),
}

_BROWSER_PROCESS_NAMES: set[str] = {"brave.exe", "chrome.exe", "msedge.exe"}


def normalize_ui_query(query: str) -> str:
    """Normalize a UI element query by stripping punctuation and generic control nouns."""
    clean = re.sub(r"[\"'«»`.,!?:;()\[\]{}]+", " ", (query or "").strip().lower())
    tokens = [tok for tok in clean.split() if tok]
    if not tokens:
        return ""
    filtered = [tok for tok in tokens if tok not in _UI_QUERY_STOPWORDS]
    return " ".join(filtered if filtered else tokens)


def _expand_query_candidates(query: str) -> list[str]:
    norm = normalize_ui_query(query)
    raw = " ".join((query or "").strip().lower().split())
    cands: list[str] = []
    for base in (norm, raw):
        if base and base not in cands:
            cands.append(base)
    for key in list(cands):
        for syn in _UI_SYNONYMS.get(key, ()):
            if syn not in cands:
                cands.append(syn)
        for tok in key.split():
            for syn in _UI_SYNONYMS.get(tok, ()):
                if syn not in cands:
                    cands.append(syn)
    return cands


def score_ui_element_match(item: dict[str, Any], query: str) -> float:
    """Score how well a scanned UIA item matches a user query (0..106)."""
    import friday.tools.ui_inspector as _ui

    name = " ".join(str(item.get("name") or "").strip().lower().split())
    if not name:
        return 0.0
    if name.startswith("(иконка ") or name.startswith("(поле ") or name == "(без названия)":
        return 0.0

    cands = _expand_query_candidates(query)
    if not cands:
        return 0.0

    best = 0.0
    name_tokens = set(re.findall(r"[a-zа-яё0-9_+-]+", name))

    for idx, cand in enumerate(cands):
        if not cand:
            continue
        is_primary = idx == 0 or cand == normalize_ui_query(query)
        if name == cand:
            score = 100.0 if is_primary else 92.0
        elif re.search(rf"(?:^|\b|\s){re.escape(cand)}(?:$|\b|\s)", name):
            score = 84.0 if is_primary else 80.0
        elif any(tok.startswith(cand) for tok in name_tokens) and len(cand) >= 3:
            score = 78.0 if is_primary else 74.0
        elif cand in name and len(cand) >= 2:
            len_pen = min(14.0, max(0.0, (len(name) - len(cand)) * 0.25))
            score = (72.0 if is_primary else 68.0) - len_pen
        else:
            cand_tokens = set(re.findall(r"[a-zа-яё0-9_+-]+", cand))
            overlap = (len(cand_tokens & name_tokens) / max(1, len(cand_tokens))) if cand_tokens else 0.0
            ratio = difflib.SequenceMatcher(None, cand, name).ratio()
            if overlap >= 0.5:
                score = 54.0 + overlap * 20.0
            elif ratio >= 0.72:
                score = 50.0 + (ratio - 0.72) * 60.0
            else:
                score = 0.0

        if score > best:
            best = score

    if best > 0.0 and item.get("control_type") in _ui.INTERACTIVE_CONTROL_TYPES:
        best += 6.0

    if best > 0.0 and item.get("control_type") == "EditControl":
        rect = item.get("rect")
        if rect and len(rect) == 4:
            rw = int(rect[2]) - int(rect[0])
            rh = int(rect[3]) - int(rect[1])
            if rw > 500 and rh < 70 and not re.search(r"адрес|url|ссылк|поиск|search|строк", (query or "").lower()):
                best = max(0.0, best - 35.0)

    return round(best, 2)


def browser_dom_rect_to_screen(
    hwnd: int,
    dom_rect: dict[str, Any],
    viewport: dict[str, Any] | None = None,
) -> tuple[int, int, int, int]:
    """Map browser DOM CSS pixel rect to physical screen pixels across 100%/125%/150%/200% DPI."""
    import friday.tools.ui_inspector as _ui

    vp = viewport if isinstance(viewport, dict) else {}
    dpr = max(0.5, float(vp.get("dpr") or 1.0))
    inner_h = float(vp.get("inner_h") or 0.0)

    try:
        cl, ct, cr, cb = _ui.win32gui.GetClientRect(hwnd)
        client_left, client_top = _ui.win32gui.ClientToScreen(hwnd, (cl, ct))
        client_right, client_bottom = _ui.win32gui.ClientToScreen(hwnd, (cr, cb))
    except Exception:
        client_left, client_top, client_right, client_bottom = _ui.win32gui.GetWindowRect(hwnd)

    vp_h = int(round(inner_h * dpr)) if inner_h > 0 else max(10, client_bottom - client_top)

    vp_left = client_left
    vp_top = max(client_top, client_bottom - vp_h)

    render_rects: list[tuple[int, int, int, int]] = []

    def _child_cb(ch: int, _extra: Any) -> bool:
        try:
            if _ui.win32gui.GetClassName(ch) == "Chrome_RenderWidgetHostHWND":
                render_rects.append(_ui.win32gui.GetWindowRect(ch))
        except Exception:
            pass
        return True

    try:
        _ui.win32gui.EnumChildWindows(hwnd, _child_cb, None)
    except Exception:
        pass

    for rl, rt, rr, rb in render_rects:
        rh = rb - rt
        rw = rr - rl
        if rw >= 200 and abs(rh - vp_h) <= 12 and rt >= client_top + 20:
            vp_left = rl
            vp_top = rt
            break

    css_l = float(dom_rect.get("left") or 0.0)
    css_t = float(dom_rect.get("top") or 0.0)
    css_r = float(dom_rect.get("right") if dom_rect.get("right") is not None else (css_l + float(dom_rect.get("width") or 0.0)))
    css_b = float(dom_rect.get("bottom") if dom_rect.get("bottom") is not None else (css_t + float(dom_rect.get("height") or 0.0)))

    sx1 = vp_left + int(round(css_l * dpr))
    sy1 = vp_top + int(round(css_t * dpr))
    sx2 = vp_left + int(round(css_r * dpr))
    sy2 = vp_top + int(round(css_b * dpr))

    if (sx2 - sx1) < 10:
        sx2 = sx1 + 10
    if (sy2 - sy1) < 10:
        sy2 = sy1 + 10
    return (sx1, sy1, sx2, sy2)


def find_ui_target(
    query: str,
    target_hwnd: int | None = None,
    use_cache: bool = True,
    min_score: float = 58.0,
) -> dict[str, Any]:
    """Locate a UI element in the target/active window via Browser DOM (for Chromium), UIA, or relative cache."""
    import friday.tools.ui_inspector as _ui

    clean_q = (query or "").strip()
    if not clean_q:
        return {"status": "not_found", "query": "", "error": "Пустой запрос элемента."}

    probe_hwnd = int(target_hwnd or 0)
    if probe_hwnd <= 0:
        try:
            fg = _ui.win32gui.GetForegroundWindow()
            if fg and not _ui.is_own_window(fg):
                probe_hwnd = int(fg)
        except Exception:
            probe_hwnd = 0

    if probe_hwnd > 0:
        try:
            proc_name = (_ui._get_process_name(probe_hwnd) or "").strip().lower()
        except Exception:
            proc_name = ""
        if proc_name in _BROWSER_PROCESS_NAMES:
            try:
                from friday.tools.browser_bridge import is_bridge_connected
                from friday.tools.web_forms import browser_locate_text

                if is_bridge_connected():
                    dom_res = browser_locate_text(
                        query=clean_q,
                        queries=_ui._expand_query_candidates(clean_q),
                    )
                    if isinstance(dom_res, dict) and dom_res.get("status") == "ok" and isinstance(dom_res.get("rect"), dict):
                        sc_rect = _ui.browser_dom_rect_to_screen(
                            probe_hwnd,
                            dom_res["rect"],
                            dom_res.get("viewport"),
                        )
                        cx = (sc_rect[0] + sc_rect[2]) // 2
                        cy = (sc_rect[1] + sc_rect[3]) // 2
                        win_title = (_ui.win32gui.GetWindowText(probe_hwnd) or "").strip()
                        try:
                            w_rect = _ui.win32gui.GetWindowRect(probe_hwnd)
                        except Exception:
                            w_rect = _ui._get_virtual_screen_bounds()
                        return {
                            "status": "ok",
                            "method": "browser_dom",
                            "score": 98.0,
                            "element_id": 0,
                            "element": {
                                "hwnd": probe_hwnd,
                                "name": str(dom_res.get("label") or clean_q).strip(),
                                "x": cx,
                                "y": cy,
                                "rect": sc_rect,
                                "short_type": "DOM",
                            },
                            "hwnd": probe_hwnd,
                            "window_title": win_title,
                            "zone": _ui._describe_zone(cx, cy, w_rect),
                        }
            except Exception:
                pass

    scan_res = _ui.scan_active_window_ui(filter_query=clean_q, target_hwnd=target_hwnd)
    if "error" in scan_res:
        return {"status": "not_found", "query": clean_q, "error": scan_res["error"]}

    hwnd = int(scan_res.get("hwnd") or 0)
    window_title = str(scan_res.get("window_title") or "").strip()
    try:
        win_rect = _ui.win32gui.GetWindowRect(hwnd) if hwnd else _ui._get_virtual_screen_bounds()
    except Exception:
        win_rect = _ui._get_virtual_screen_bounds()

    best_id = 0
    best_item: dict[str, Any] | None = None
    best_score = 0.0
    for eid, item in _ui._ELEMENT_CACHE.items():
        sc = _ui.score_ui_element_match(item, clean_q)
        if sc > best_score:
            best_score = sc
            best_id = eid
            best_item = item

    if best_item is not None and best_score >= float(min_score):
        cx = int(best_item["x"])
        cy = int(best_item["y"])
        return {
            "status": "ok",
            "method": "uia",
            "score": round(best_score, 1),
            "element_id": best_id,
            "element": dict(best_item),
            "hwnd": hwnd,
            "window_title": window_title,
            "zone": _ui._describe_zone(cx, cy, win_rect),
        }

    if use_cache and hwnd:
        proc = _ui._get_process_name(hwnd)
        norm_q = normalize_ui_query(clean_q) or clean_q
        hit = _ui.lookup_ui_element(proc, norm_q, win_rect)
        if hit is None and norm_q != clean_q.lower():
            hit = _ui.lookup_ui_element(proc, clean_q, win_rect)
        if hit is not None:
            cx, cy, matched_label = hit
            return {
                "status": "ok",
                "method": "cache",
                "score": 75.0,
                "element_id": 0,
                "element": {
                    "hwnd": hwnd,
                    "name": matched_label,
                    "x": cx,
                    "y": cy,
                    "rect": (cx - 26, cy - 18, cx + 26, cy + 18),
                    "short_type": "Cached",
                },
                "hwnd": hwnd,
                "window_title": window_title,
                "zone": _ui._describe_zone(cx, cy, win_rect),
            }

    return {
        "status": "not_found",
        "query": clean_q,
        "hwnd": hwnd,
        "window_title": window_title,
        "total_scanned": len(_ui._ELEMENT_CACHE),
        "scan_result": scan_res,
    }
