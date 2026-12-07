"""Desktop Scenes ('F5 / F9'): snapshot and 1-to-1 restore of tabs, windows, Explorer folders, music, and task context."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlparse

import win32con
import win32gui

from friday.config import PROJECT_ROOT
from friday.core.confirm_gate import request_confirmation
from friday.core.event_bus import TOPIC_SCENE_RESTORED, TOPIC_SCENE_SAVED, emit
from friday.core.recall import recent_recall
from friday.core.security import is_sensitive_path
from friday.core.storage_utils import atomic_write_json
from friday.tools.browser_bridge import (
    browser_list_tabs,
    browser_open_url,
    browser_switch_tab,
    is_bridge_connected,
)
from friday.tools.explorer_fs import fs_open, get_explorer_context
from friday.tools.music_hub import get_music_now_playing, play_music
from friday.tools.win32_utils import get_virtual_screen_xywh
from friday.tools.spicetify_bridge import (
    is_spicetify_connected,
    spicetify_control,
    spicetify_now_playing,
    spicetify_play,
)
from friday.tools.windows_manager import (
    BROWSER_PROCESSES,
    _get_exe_for_hwnd,
    focus_or_open_app,
    force_focus_window,
    list_open_windows,
)

SCENES_PATH: Path = PROJECT_ROOT / "desktop_scenes.json"
QUICKSAVE_ID = "quicksave"
_SCENES_LOCK = threading.RLock()

_EXCLUDED_SCENE_PROCS = (
    "keepass",
    "keepassxc",
    "1password",
    "bitwarden",
    "enpass",
    "dashlane",
    "lastpass",
    "credential",
    "friday",
)

_SENSITIVE_URL_MARKERS = (
    "login",
    "signin",
    "sign-in",
    "auth",
    "oauth",
    "checkout",
    "payment",
    "oplata",
    "password",
    "reset-password",
    "seed-phrase",
    "sberbank",
    "tbank",
    "tinkoff",
    "alfabank",
    "vtb.ru",
    "gosuslugi",
    "binance.com",
    "bybit.com",
    "okx.com",
    "coinbase.com",
    "accounts.google",
    "id.vk.com",
    "passport.yandex",
    "web.telegram",
)


def _normalize_scene_id(name: str = "") -> str:
    clean = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not clean or clean in {"quicksave", "быстрый сейв", "быстрая", "f5", "f9", "рабочий стол", "сцена"}:
        return QUICKSAVE_ID
    slug = re.sub(r"[^\wа-яё-]+", "-", clean, flags=re.IGNORECASE).strip("-_")
    return (slug[:48] or QUICKSAVE_ID)


def _is_safe_scene_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    if any(m in low for m in _SENSITIVE_URL_MARKERS):
        return False
    try:
        parsed = urlparse(raw)
        return bool(parsed.netloc)
    except Exception:
        return False


def _is_safe_scene_folder(path_str: str) -> bool:
    raw = (path_str or "").strip()
    if not raw:
        return False
    p = Path(raw)
    try:
        if not p.is_dir():
            return False
        blocked, _ = is_sensitive_path(p)
        return not blocked
    except Exception:
        return False


def _get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    return get_virtual_screen_xywh()


def _clamp_window_rect(rect: list[int] | tuple[int, ...], bounds: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Convert [left, top, right, bottom] to clamped (x, y, width, height) inside virtual desktop."""
    vx, vy, vw, vh = bounds
    left, top, right, bottom = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
    w = max(240, min(vw, right - left))
    h = max(160, min(vh, bottom - top))
    x = max(vx, min(vx + vw - w, left))
    y = max(vy, min(vy + vh - h, top))
    return x, y, w, h


def _apply_window_geometry(
    hwnd: int,
    rect: list[int] | None,
    *,
    is_minimized: bool = False,
    is_maximized: bool = False,
) -> bool:
    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    try:
        if is_minimized:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWMINNOACTIVE)
            return True
        if is_maximized:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWMAXIMIZED)
            return True
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        if rect and len(rect) == 4:
            x, y, w, h = _clamp_window_rect(rect, _get_virtual_screen_bounds())
            win32gui.MoveWindow(hwnd, x, y, w, h, True)
        return True
    except Exception:
        return False


def _load_store(store_path: Path | None = None) -> dict[str, Any]:
    target = store_path or SCENES_PATH
    with _SCENES_LOCK:
        if not target.is_file():
            return {"version": 1, "scenes": {}}
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("scenes"), dict):
                return raw
        except Exception:
            pass
        return {"version": 1, "scenes": {}}


def _save_store(store: dict[str, Any], store_path: Path | None = None) -> None:
    target = store_path or SCENES_PATH
    with _SCENES_LOCK:
        atomic_write_json(target, store)


def _capture_tabs() -> tuple[list[dict[str, Any]], str]:
    if not is_bridge_connected():
        return [], ""
    res = browser_list_tabs(use_cache=False)
    if not isinstance(res, dict) or "error" in res:
        return [], ""
    raw_tabs = res.get("tabs") or []
    tabs: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    active_url = ""
    for item in raw_tabs:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not _is_safe_scene_url(url) or url in seen_urls:
            continue
        seen_urls.add(url)
        is_act = bool(item.get("active"))
        if is_act and not active_url:
            active_url = url
        tabs.append(
            {
                "url": url,
                "title": str(item.get("title") or "").strip()[:140],
                "active": is_act,
            }
        )
        if len(tabs) >= 30:
            break
    return tabs, active_url


def _capture_windows() -> list[dict[str, Any]]:
    wins = list_open_windows()
    out: list[dict[str, Any]] = []
    for w in wins:
        hwnd = int(w.get("hwnd") or 0)
        proc = str(w.get("process_name") or "").strip()
        proc_low = proc.lower()
        title = str(w.get("title") or "").strip()
        if not hwnd or not title:
            continue
        if proc_low == "explorer.exe":
            # Explorer folder windows are captured cleanly via Shell COM in _capture_folders()
            continue
        if any(bad in proc_low for bad in _EXCLUDED_SCENE_PROCS):
            continue
        is_min = bool(w.get("is_minimized"))
        is_max = False
        rect_vals = [0, 0, 0, 0]
        try:
            placement = win32gui.GetWindowPlacement(hwnd)
            show_cmd = int(placement[1])
            is_max = show_cmd == win32con.SW_SHOWMAXIMIZED
            r_tuple = placement[4] if (is_min or is_max) else win32gui.GetWindowRect(hwnd)
            rect_vals = [int(r_tuple[0]), int(r_tuple[1]), int(r_tuple[2]), int(r_tuple[3])]
        except Exception:
            pass
        exe_path = ""
        try:
            exe_path = _get_exe_for_hwnd(hwnd) or ""
        except Exception:
            exe_path = ""
        out.append(
            {
                "title": title[:140],
                "process_name": proc,
                "exe_path": exe_path,
                "rect": rect_vals,
                "is_minimized": is_min,
                "is_maximized": is_max,
                "is_active": bool(w.get("is_active")),
                "is_browser": proc_low in BROWSER_PROCESSES,
            }
        )
        if len(out) >= 24:
            break
    return out


def _capture_folders() -> list[str]:
    try:
        ctx = get_explorer_context()
    except Exception:
        return []
    candidates: list[str] = []
    af = str(ctx.get("active_folder") or "").strip()
    if af:
        candidates.append(af)
    for item in ctx.get("open_folders") or []:
        s = str(item or "").strip()
        if s:
            candidates.append(s)
    out: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        norm = os.path.normpath(cand)
        key = norm.lower()
        if key in seen or not _is_safe_scene_folder(norm):
            continue
        seen.add(key)
        out.append(norm)
        if len(out) >= 12:
            break
    return out


def _capture_music() -> dict[str, Any]:
    if is_spicetify_connected():
        sp = spicetify_now_playing()
        if isinstance(sp, dict) and "error" not in sp and (sp.get("title") or sp.get("track")):
            return {
                "source": "spicetify",
                "provider": "spotify",
                "title": str(sp.get("title") or sp.get("track") or "").strip(),
                "artist": str(sp.get("artist") or "").strip(),
                "uri": str(sp.get("uri") or "").strip(),
                "is_playing": bool(sp.get("is_playing")),
                "position_ms": int(sp.get("position_ms") or 0),
                "volume_percent": sp.get("volume_percent"),
            }
    try:
        hub = get_music_now_playing(use_cache=True, allow_blocking=False)
    except Exception:
        hub = {}
    if isinstance(hub, dict) and (hub.get("title") or hub.get("display")):
        return {
            "source": str(hub.get("source") or "music_hub"),
            "provider": str(hub.get("provider") or "").strip(),
            "title": str(hub.get("title") or hub.get("display") or "").strip(),
            "artist": str(hub.get("artist") or "").strip(),
            "uri": "",
            "is_playing": bool(hub.get("is_playing")),
            "position_ms": 0,
        }
    return {}


def _capture_context(
    note: str,
    windows: list[dict[str, Any]],
    tabs: list[dict[str, Any]],
    folders: list[str],
    music: dict[str, Any],
) -> tuple[str, list[dict[str, Any]]]:
    recall_items: list[dict[str, Any]] = []
    try:
        raw_rec = recent_recall(limit=5, days=1)
        for it in raw_rec or []:
            if not isinstance(it, dict):
                continue
            recall_items.append(
                {
                    "title": str(it.get("title") or "")[:90],
                    "domain": str(it.get("domain") or it.get("app") or "")[:48],
                    "kind": str(it.get("kind") or "")[:24],
                }
            )
    except Exception:
        pass

    parts: list[str] = []
    clean_note = (note or "").strip()
    if clean_note:
        parts.append(clean_note)
    act_win = next((w for w in windows if w.get("is_active")), windows[0] if windows else None)
    if act_win:
        parts.append(f"Окно: {act_win['title'][:55]}")
    act_tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)
    if act_tab:
        parts.append(f"Вкладка: {act_tab.get('title') or act_tab.get('url', '')[:45]}")
    if folders:
        parts.append(f"Папки: {', '.join(Path(f).name or f for f in folders[:2])}")
    if music.get("title"):
        m_lbl = f"{music['artist']} — {music['title']}" if music.get("artist") else music["title"]
        parts.append(f"Музыка: {m_lbl[:45]}")
    elif recall_items and not clean_note:
        r_lbl = recall_items[0].get("title") or recall_items[0].get("domain") or ""
        if r_lbl:
            parts.append(f"Недавнее: {r_lbl[:45]}")

    summary = " · ".join(p for p in parts if p)[:220] or "Сохранённое рабочее пространство"
    return summary, recall_items


def save_desktop_scene(
    name: str = QUICKSAVE_ID,
    note: str = "",
    *,
    store_path: Path | None = None,
) -> dict[str, Any]:
    """Capture open tabs, windows + geometry, Explorer folders, playing music, and task context."""
    scene_id = _normalize_scene_id(name)
    display_name = (
        "Быстрый сейв"
        if scene_id == QUICKSAVE_ID
        else re.sub(r"\s+", " ", (name or "").strip())[:60] or scene_id
    )
    tabs, active_url = _capture_tabs()
    windows = _capture_windows()
    folders = _capture_folders()
    music = _capture_music()
    context_summary, recall_items = _capture_context(note, windows, tabs, folders, music)

    now_ts = time.time()
    scene_obj: dict[str, Any] = {
        "scene_id": scene_id,
        "name": display_name,
        "note": (note or "").strip()[:200],
        "context_summary": context_summary,
        "saved_at": now_ts,
        "updated_at": now_ts,
        "updated_label": datetime.fromtimestamp(now_ts).strftime("%d.%m %H:%M"),
        "tabs": tabs,
        "active_url": active_url,
        "windows": windows,
        "folders": folders,
        "music": music,
        "recall_items": recall_items,
    }

    store = _load_store(store_path)
    existing = store.get("scenes", {}).get(scene_id)
    if isinstance(existing, dict) and existing.get("saved_at"):
        scene_obj["saved_at"] = float(existing["saved_at"])
    store.setdefault("scenes", {})[scene_id] = scene_obj
    _save_store(store, store_path)

    counts = {
        "tabs": len(tabs),
        "windows": len(windows),
        "folders": len(folders),
        "has_music": bool(music.get("title")),
    }
    emit(
        TOPIC_SCENE_SAVED,
        {
            "scene_id": scene_id,
            "name": display_name,
            "counts": counts,
            "context_summary": context_summary,
        },
        source="desktop_scenes",
    )
    return {
        "status": "saved",
        "ok": True,
        "scene_id": scene_id,
        "name": display_name,
        "saved_at": scene_obj["saved_at"],
        "updated_at": now_ts,
        "counts": counts,
        "context_summary": context_summary,
        "scene": scene_obj,
        "message": (
            f"Сцена «{display_name}» сохранена: {len(windows)} окон, "
            f"{len(tabs)} вкладок, {len(folders)} папок."
        ),
    }


def _find_scene_record(store: dict[str, Any], name: str) -> tuple[str, dict[str, Any]] | None:
    scenes = store.get("scenes") or {}
    if not isinstance(scenes, dict) or not scenes:
        return None
    norm = _normalize_scene_id(name)
    if norm in scenes and isinstance(scenes[norm], dict):
        return norm, scenes[norm]
    low = (name or "").strip().lower()
    for sid, obj in scenes.items():
        if not isinstance(obj, dict):
            continue
        if str(obj.get("name") or "").strip().lower() == low:
            return sid, obj
    if norm == QUICKSAVE_ID:
        # Fallback to most recently updated scene when quicksave slot isn't present yet
        ordered = sorted(
            ((sid, obj) for sid, obj in scenes.items() if isinstance(obj, dict)),
            key=lambda kv: float(kv[1].get("updated_at") or kv[1].get("saved_at") or 0.0),
            reverse=True,
        )
        if ordered:
            return ordered[0]
    return None


def _match_open_window(saved_win: dict[str, Any], current_wins: list[dict[str, Any]]) -> dict[str, Any] | None:
    s_proc = str(saved_win.get("process_name") or "").strip().lower()
    s_title = str(saved_win.get("title") or "").strip().lower()
    for w in current_wins:
        c_proc = str(w.get("process_name") or "").strip().lower()
        c_title = str(w.get("title") or "").strip().lower()
        if s_proc and c_proc == s_proc and (not s_title or s_title == c_title or s_title[:24] in c_title):
            return w
    if s_proc:
        for w in current_wins:
            if str(w.get("process_name") or "").strip().lower() == s_proc:
                return w
    return None


def _launch_saved_window(saved_win: dict[str, Any]) -> bool:
    exe = str(saved_win.get("exe_path") or "").strip()
    proc = str(saved_win.get("process_name") or "").strip()
    title = str(saved_win.get("title") or "").strip()
    if exe and os.path.isfile(exe):
        try:
            subprocess.Popen([exe], cwd=str(Path(exe).parent))
            return True
        except Exception:
            pass
    hint = proc.removesuffix(".exe") if proc.lower().endswith(".exe") else proc
    target = hint or title
    if target:
        res = focus_or_open_app(target)
        return res.get("status") in {"focused_existing", "woken_from_tray", "launched_and_focused", "launched"}
    return False


def restore_desktop_scene(
    name: str = QUICKSAVE_ID,
    *,
    close_extra: bool = False,
    restore_music: bool = True,
    restore_geometry: bool = True,
    store_path: Path | None = None,
) -> dict[str, Any]:
    """Restore saved desktop scene (windows, geometry, Explorer folders, browser tabs, and music)."""
    store = _load_store(store_path)
    found = _find_scene_record(store, name)
    if found is None:
        return {
            "status": "not_found",
            "ok": False,
            "error": "Сохранённая сцена не найдена. Сначала сохрани рабочий стол (Alt+F5 или командой).",
        }
    scene_id, scene = found
    display_name = str(scene.get("name") or scene_id)
    saved_windows = [w for w in (scene.get("windows") or []) if isinstance(w, dict)]
    saved_tabs = [t for t in (scene.get("tabs") or []) if isinstance(t, dict)]
    saved_folders = [str(f) for f in (scene.get("folders") or []) if f]
    saved_music = scene.get("music") if isinstance(scene.get("music"), dict) else {}

    if close_extra:
        gate = request_confirmation(
            "scene_restore_close",
            f"Закрыть лишние окна перед загрузкой сцены «{display_name}»?",
            detail="Несохранённые данные в закрываемых окнах могут потеряться",
        )
        if not gate.get("approved"):
            return {
                "status": "needs_confirmation",
                "blocked_by": "confirm_gate",
                "ok": False,
                "error": "Закрытие лишних окон требует подтверждения пользователя.",
            }
        saved_procs = {str(w.get("process_name") or "").lower() for w in saved_windows if w.get("process_name")}
        for cw in list_open_windows():
            c_proc = str(cw.get("process_name") or "").lower()
            if c_proc and c_proc not in saved_procs and c_proc != "explorer.exe":
                try:
                    win32gui.PostMessage(int(cw["hwnd"]), win32con.WM_CLOSE, 0, 0)
                except Exception:
                    pass

    # 1. Restore windows (and geometry for existing or newly launched windows)
    restored_windows = 0
    current_wins = list_open_windows()
    active_target_hwnd = 0
    for sw in saved_windows:
        if sw.get("is_browser") and saved_tabs:
            # Browser tabs below will launch/focus browser; still restore existing browser geometry
            matched_b = _match_open_window(sw, current_wins)
            if matched_b:
                if restore_geometry:
                    _apply_window_geometry(
                        int(matched_b["hwnd"]),
                        sw.get("rect"),
                        is_minimized=bool(sw.get("is_minimized")),
                        is_maximized=bool(sw.get("is_maximized")),
                    )
                if sw.get("is_active"):
                    active_target_hwnd = int(matched_b["hwnd"])
                restored_windows += 1
            continue

        matched = _match_open_window(sw, current_wins)
        if matched is None:
            if _launch_saved_window(sw):
                restored_windows += 1
                time.sleep(0.25)
                current_wins = list_open_windows()
                matched = _match_open_window(sw, current_wins)
        else:
            restored_windows += 1

        if matched is not None:
            hwnd = int(matched["hwnd"])
            if restore_geometry:
                _apply_window_geometry(
                    hwnd,
                    sw.get("rect"),
                    is_minimized=bool(sw.get("is_minimized")),
                    is_maximized=bool(sw.get("is_maximized")),
                )
            if sw.get("is_active"):
                active_target_hwnd = hwnd

    # 2. Restore Explorer folders (skip already open)
    restored_folders = 0
    try:
        open_folders_now = {
            os.path.normpath(p).lower()
            for p in (get_explorer_context().get("open_folders") or [])
            if p
        }
    except Exception:
        open_folders_now = set()
    for folder in saved_folders:
        norm_f = os.path.normpath(folder)
        if not _is_safe_scene_folder(norm_f):
            continue
        if norm_f.lower() in open_folders_now:
            restored_folders += 1
            continue
        res_f = fs_open(norm_f)
        if isinstance(res_f, dict) and "error" not in res_f:
            restored_folders += 1

    # 3. Restore Browser Tabs (deduplicated against currently open tabs)
    restored_tabs = 0
    active_url = str(scene.get("active_url") or "").strip()
    if saved_tabs:
        open_by_url: dict[str, int] = {}
        if is_bridge_connected():
            cur_tabs_res = browser_list_tabs(use_cache=False)
            for item in (cur_tabs_res.get("tabs") or []) if isinstance(cur_tabs_res, dict) else []:
                if isinstance(item, dict) and item.get("url"):
                    open_by_url[str(item["url"]).strip()] = int(item.get("id") or 0)

        for idx, tab in enumerate(saved_tabs):
            t_url = str(tab.get("url") or "").strip()
            if not _is_safe_scene_url(t_url):
                continue
            if t_url in open_by_url:
                restored_tabs += 1
                continue
            if not is_bridge_connected() and idx >= 10:
                break
            res_t = browser_open_url(url=t_url, force_new_tab=True, scan_after=False)
            if isinstance(res_t, dict) and "error" not in res_t:
                restored_tabs += 1

        if active_url and is_bridge_connected():
            refreshed = browser_list_tabs(use_cache=False)
            for item in (refreshed.get("tabs") or []) if isinstance(refreshed, dict) else []:
                if isinstance(item, dict) and str(item.get("url") or "").strip() == active_url:
                    tid = int(item.get("id") or 0)
                    if tid > 0:
                        browser_switch_tab(tid)
                    break

    # 4. Restore Music playback if track was actively playing
    restored_music = False
    if restore_music and saved_music.get("title") and saved_music.get("is_playing"):
        artist = str(saved_music.get("artist") or "").strip()
        title = str(saved_music.get("title") or "").strip()
        query = f"{artist} {title}".strip() if artist else title
        if saved_music.get("source") == "spicetify" and is_spicetify_connected():
            res_m = spicetify_play(query)
            if isinstance(res_m, dict) and "error" not in res_m:
                restored_music = True
                pos_ms = int(saved_music.get("position_ms") or 0)
                if pos_ms > 2000:
                    try:
                        spicetify_control("seek", pos_ms)
                    except Exception:
                        pass
        else:
            prov = str(saved_music.get("provider") or "").strip()
            res_m = play_music(query, provider=prov)
            if isinstance(res_m, dict) and "error" not in res_m:
                restored_music = True

    if active_target_hwnd:
        force_focus_window(active_target_hwnd)

    summary = {
        "tabs": restored_tabs,
        "windows": restored_windows,
        "folders": restored_folders,
        "music": restored_music,
    }
    ctx_summary = str(scene.get("context_summary") or "")
    emit(
        TOPIC_SCENE_RESTORED,
        {
            "scene_id": scene_id,
            "name": display_name,
            "restored": summary,
            "context_summary": ctx_summary,
        },
        source="desktop_scenes",
    )
    msg = (
        f"Восстановила сцену «{display_name}»: {restored_windows} окон, "
        f"{restored_tabs} вкладок, {restored_folders} папок"
        + (" и музыку." if restored_music else ".")
    )
    return {
        "status": "restored",
        "ok": True,
        "scene_id": scene_id,
        "name": display_name,
        "restored": summary,
        "context_summary": ctx_summary,
        "message": msg,
    }


def list_desktop_scenes(*, store_path: Path | None = None) -> list[dict[str, Any]]:
    """Return all saved desktop scenes sorted newest-first with compact preview metadata."""
    store = _load_store(store_path)
    scenes = store.get("scenes") or {}
    out: list[dict[str, Any]] = []
    for sid, obj in scenes.items():
        if not isinstance(obj, dict):
            continue
        tabs = obj.get("tabs") or []
        windows = obj.get("windows") or []
        folders = obj.get("folders") or []
        music = obj.get("music") or {}
        upd = float(obj.get("updated_at") or obj.get("saved_at") or 0.0)
        out.append(
            {
                "scene_id": sid,
                "name": str(obj.get("name") or sid),
                "is_quicksave": sid == QUICKSAVE_ID,
                "note": str(obj.get("note") or ""),
                "context_summary": str(obj.get("context_summary") or ""),
                "updated_at": upd,
                "updated_label": str(obj.get("updated_label") or datetime.fromtimestamp(upd).strftime("%d.%m %H:%M") if upd else ""),
                "counts": {
                    "tabs": len(tabs),
                    "windows": len(windows),
                    "folders": len(folders),
                    "has_music": bool(isinstance(music, dict) and music.get("title")),
                },
                "preview_windows": [str(w.get("title") or "")[:36] for w in windows[:3] if isinstance(w, dict)],
                "preview_tabs": [str(t.get("title") or t.get("url") or "")[:36] for t in tabs[:3] if isinstance(t, dict)],
                "music_label": (
                    f"{music.get('artist', '')} — {music.get('title', '')}".strip(" —")
                    if isinstance(music, dict) and music.get("title")
                    else ""
                ),
            }
        )
    out.sort(key=lambda item: float(item.get("updated_at") or 0.0), reverse=True)
    return out


def get_desktop_scene(name: str = QUICKSAVE_ID, *, store_path: Path | None = None) -> dict[str, Any]:
    """Return full saved scene payload by name or ID."""
    store = _load_store(store_path)
    found = _find_scene_record(store, name)
    if found is None:
        return {"status": "not_found", "ok": False, "error": f"Сцена «{name}» не найдена."}
    sid, obj = found
    return {"status": "ok", "ok": True, "scene_id": sid, "scene": obj}


def delete_desktop_scene(name: str, *, store_path: Path | None = None) -> dict[str, Any]:
    """Delete a saved desktop scene by name or ID."""
    store = _load_store(store_path)
    scenes = store.get("scenes") or {}
    norm = _normalize_scene_id(name)
    target_id = norm if norm in scenes else ""
    if not target_id:
        low = (name or "").strip().lower()
        for sid, obj in scenes.items():
            if isinstance(obj, dict) and str(obj.get("name") or "").strip().lower() == low:
                target_id = sid
                break
    if not target_id or target_id not in scenes:
        return {"status": "not_found", "ok": False, "error": f"Сцена «{name}» не найдена."}
    removed = scenes.pop(target_id, None)
    _save_store(store, store_path)
    disp = str((removed or {}).get("name") or target_id) if isinstance(removed, dict) else target_id
    return {"status": "deleted", "ok": True, "scene_id": target_id, "name": disp}
