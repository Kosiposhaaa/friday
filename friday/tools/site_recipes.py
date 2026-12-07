"""Self-healing site recipe runner & cache for instant 1-call media playback (Stagehand-inspired)."""

from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlparse

from friday.config import PROJECT_ROOT
from friday.core.memory import load_memories, load_profile_md
from friday.core.storage_utils import atomic_write_json
from friday.core.text_utils import extract_url_domain
from friday.core.wait_utils import poll_value
from friday.logger import log_event
from friday.tools.browser_bridge import (
    browser_click,
    browser_inspect_player,
    browser_list_tabs,
    browser_open_url,
    browser_run_selector,
    browser_scan_page,
    browser_scroll,
    browser_select_episode,
    browser_type,
    browser_video,
)
from friday.tools.site_recipes_dom import (
    _EL_LINE_RE,
    _find_best_link,
    _find_episode_dropdown_trigger,
    _find_episode_element,
    _find_relative_episode_element,
    _find_search_input,
    _find_season_dropdown_trigger,
    _find_season_element,
    _forget_cached_item,
    _has_iframe_els,
    _learn_player_profile,
    _learn_selector,
    _norm,
    _pick_saved_media_site_url,
    _poll_scan,
    _poll_video_found,
    _sanitize_media_search_query,
    _ru_search_stem_query,
    _ru_stem_word,
    _tokens,
    parse_dom_elements,
)
from friday.tools.site_watch_progress import (
    _clean_media_title,
    _record_watch_progress_entry,
    get_watch_progress,
    load_watch_progress,
    resume_watch_progress,
    save_active_watch_progress,
    save_watch_progress_store,
)

_RECIPES_PATH = PROJECT_ROOT / "cache" / "site_recipes.json"
WATCH_PROGRESS_PATH = PROJECT_ROOT / "cache" / "watch_progress.json"

_DEFAULT_RECIPES: dict[str, dict[str, Any]] = {
    "youtube.com": {
        "search_hints": ["search", "поиск", "введите запрос"],
        "nav_skip": ["/shorts", "/feed/", "/channel/", "accounts.google"],
    },
}


def _extract_domain(url: str) -> str:
    return extract_url_domain(url, strip_mirror_prefix=True)


def load_site_recipes() -> dict[str, dict[str, Any]]:
    """Load seeded + learned domain recipes from cache/site_recipes.json."""
    recipes = {k: dict(v) for k, v in _DEFAULT_RECIPES.items()}
    try:
        if _RECIPES_PATH.is_file():
            raw = json.loads(_RECIPES_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, dict):
                        recipes[str(k)] = v
        else:
            save_site_recipes(recipes)
    except Exception:
        pass
    return recipes


def save_site_recipes(recipes: dict[str, dict[str, Any]]) -> None:
    try:
        atomic_write_json(_RECIPES_PATH, recipes)
    except Exception as exc:
        log_event("WARN", f"save_site_recipes: {exc}")


def _is_healthy_item_page(page: Any) -> bool:
    """Return True if a scanned page looks like a valid live media item page (not 404/blank)."""
    if not isinstance(page, dict) or "error" in page:
        return False
    title_low = _norm(str(page.get("title") or ""))
    if any(bad in title_low for bad in ("404", "не найден", "страница не найдена", "not found", "ошибка доступа")):
        return False
    return bool(
        int(page.get("iframes_count") or 0) > 0
        or len(page.get("videos") or []) > 0
        or int(page.get("total_elements") or 0) >= 5
    )


def _lookup_cached_item(recipe: dict[str, Any], query: str) -> tuple[str, dict[str, Any]] | None:
    """Find previously learned item URL on this domain by exact match or Russian stemmed tokens."""
    items = recipe.get("items")
    if not isinstance(items, dict) or not items:
        return None
    q_norm = _norm(query)
    if not q_norm:
        return None
    direct = items.get(q_norm)
    if isinstance(direct, dict) and str(direct.get("url") or "").startswith(("http://", "https://")):
        return q_norm, direct

    q_toks = _tokens(query)
    if not q_toks:
        return None
    q_stems = [_ru_stem_word(t) for t in q_toks]

    best: tuple[float, int, str, dict[str, Any]] | None = None
    for k, entry in items.items():
        if not isinstance(entry, dict):
            continue
        item_url = str(entry.get("url") or "").strip()
        if not item_url.startswith(("http://", "https://")):
            continue
        hay_str = f"{k} {entry.get('title', '')}"
        hay_norm = _norm(hay_str)
        h_toks = set(_tokens(hay_str))
        h_stems = {_ru_stem_word(t) for t in h_toks}
        matched = sum(
            1
            for qt, qs in zip(q_toks, q_stems, strict=True)
            if qt in h_toks or qt in hay_norm or (len(qs) >= 3 and (qs in h_stems or qs in hay_norm))
        )
        if matched == 0:
            continue
        ratio = matched / len(q_toks)
        if ratio < 0.75 and q_norm not in hay_norm:
            continue
        score = ratio + (0.25 if q_norm in hay_norm else 0.0)
        hits = int(entry.get("hits") or 0)
        if best is None or (score, hits) > (best[0], best[1]):
            best = (score, hits, str(k), entry)
    return (best[2], best[3]) if best is not None else None


def _learn_item_url(
    recipes: dict[str, dict[str, Any]],
    domain: str,
    query: str,
    item_url: str,
    item_title: str = "",
) -> None:
    """Persist learned item URL under domain recipe with LRU cap (60 items)."""
    clean_url = str(item_url or "").strip()
    norm_key = _norm(query)
    if not domain or not norm_key or not clean_url.startswith(("http://", "https://")):
        return
    rec = recipes.setdefault(domain, {})
    items = rec.setdefault("items", {})
    if not isinstance(items, dict):
        items = {}
        rec["items"] = items
    prev = items.get(norm_key) if isinstance(items.get(norm_key), dict) else {}
    items[norm_key] = {
        "url": clean_url,
        "title": (item_title or prev.get("title") or query).strip()[:120],
        "hits": int(prev.get("hits") or 0) + 1,
        "updated_at": int(time.time()),
    }
    if len(items) > 60:
        sorted_keys = sorted(
            items.keys(),
            key=lambda k: float((items[k] or {}).get("updated_at") or 0),
        )
        for old_k in sorted_keys[: len(items) - 60]:
            items.pop(old_k, None)


def _click_with_retry(
    ref: str,
    tab_id: int,
    before_page: dict[str, Any],
    wait_ms: int = 700,
) -> dict[str, Any]:
    """Click DOM ref, retrying via silent trusted CDP/physical click if DOM stays unchanged."""
    res = browser_click(element_ref=ref, physical_click=False, scan_after=True, wait_after_ms=wait_ms, tab_id=tab_id)
    if "error" in res:
        return res
    after = res.get("page") if isinstance(res.get("page"), dict) else None
    changed = True
    if after is not None and isinstance(before_page, dict):
        changed = (
            before_page.get("url") != after.get("url")
            or before_page.get("total_elements") != after.get("total_elements")
            or before_page.get("elements_text") != after.get("elements_text")
        )
    if not changed:
        retry = browser_click(element_ref=ref, physical_click=True, scan_after=True, wait_after_ms=wait_ms, tab_id=tab_id)
        if "error" not in retry:
            return retry
    return res


def _ensure_player_ready(tab_id: int, page: dict[str, Any]) -> dict[str, Any]:
    """Scroll to player and wake lazy-loaded iframe controls if needed."""
    els = parse_dom_elements(str(page.get("elements_text") or ""))
    has_iframe_els = any(el["frame_id"] != 0 for el in els)
    has_player_hints = any(
        "player-" in el["extra"] or re.search(r"сезон|сери|season|episode", _norm(el["text"]))
        for el in els
    )
    if has_iframe_els and has_player_hints:
        return page

    browser_scroll("to_video", tab_id=tab_id)
    page = _poll_scan(tab_id, _has_iframe_els, timeout=0.60, interval=0.12, initial_delay=0.14)
    if _has_iframe_els(page):
        return page

    browser_video("play", tab_id=tab_id)
    return _poll_scan(
        tab_id,
        lambda p: _has_iframe_els(p) or (isinstance(p, dict) and bool(p.get("videos"))),
        timeout=0.65, interval=0.13, initial_delay=0.15,
    )


def _seek_from_start(tab_id: int) -> dict[str, Any]:
    """Seek active player cleanly to 0:00, guarding against player localStorage timestamp resume."""
    def _near_start(st: Any) -> bool:
        return isinstance(st, dict) and bool(st.get("found")) and float(st.get("current_time") or 0.0) <= 5.0

    _poll_video_found(tab_id, timeout=0.45, initial_delay=0.10)
    res = browser_video("seek", tab_id=tab_id, seconds=0.0)
    st = poll_value(lambda: browser_video("status", tab_id=tab_id), _near_start, timeout=0.45, interval=0.09, initial_delay=0.12)
    if isinstance(st, dict) and st.get("found"):
        if float(st.get("current_time") or 0.0) > 5.0:
            res = browser_video("seek", tab_id=tab_id, seconds=0.0)
            st = poll_value(lambda: browser_video("status", tab_id=tab_id), _near_start, timeout=0.30, interval=0.08, initial_delay=0.08)
        if isinstance(st, dict) and st.get("paused"):
            res = browser_video("play", tab_id=tab_id)
        elif isinstance(st, dict):
            res = st
    return res


def _can_reuse_open_item_tab(domain: str, query: str) -> int | None:
    """Return tab_id if active tab is already an item page on domain matching query."""
    try:
        tabs_res = browser_list_tabs(use_cache=False)
        tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
    except Exception:
        return None
    active = next((t for t in tabs if t.get("active")), None)
    if not active or not active.get("id"):
        return None
    tab_url = str(active.get("url") or "")
    tab_dom = _extract_domain(tab_url)
    if not domain or tab_dom != domain:
        return None
    path = (urlparse(tab_url).path or "/").strip("/")
    if not path:
        return None
    q_toks = _tokens(query)
    if not q_toks:
        return int(active["id"])
    hay = _norm(f"{active.get('title', '')} {tab_url}")
    hay_stems = {_ru_stem_word(t) for t in _tokens(hay)}
    hits = sum(
        1
        for tok in q_toks
        if tok in hay or (len(_ru_stem_word(tok)) >= 3 and _ru_stem_word(tok) in hay_stems)
    )
    if hits >= max(1, (len(q_toks) + 1) // 2):
        return int(active["id"])
    return None


def _select_season_and_episode(
    tab_id: int,
    page: dict[str, Any],
    target_url: str,
    season: int = 0,
    episode: int = 0,
    relative: int = 0,
    autoplay: bool = True,
    translation: str = "",
) -> dict[str, Any]:
    """Select season, episode, and/or dubbing atomically in player frames, falling back to generic DOM scan."""
    if int(page.get("iframes_count") or 0) == 0:
        browser_scroll("to_video", tab_id=tab_id)
        scanned = _poll_scan(tab_id, lambda p: isinstance(p, dict) and int(p.get("iframes_count") or 0) > 0, timeout=1.20, interval=0.12, initial_delay=0.12)
        if isinstance(scanned, dict) and "error" not in scanned:
            page = scanned

    clean_tr = (translation or "").strip()
    if int(season) > 0 or int(episode) > 0 or int(relative) != 0 or clean_tr:
        direct = browser_select_episode(
            season=int(season),
            episode=int(episode),
            relative=int(relative),
            tab_id=tab_id,
            autoplay=bool(autoplay),
            translation=clean_tr,
        )
        if (
            isinstance(direct, dict)
            and direct.get("status") == "unverified"
            and int(season) > 0
            and int(episode) > 0
            and int(direct.get("current_season") or 0) == int(season)
            and int(direct.get("current_episode") or 0) != int(episode)
        ):
            time.sleep(0.6)
            direct = browser_select_episode(
                season=0,
                episode=int(episode),
                relative=0,
                tab_id=tab_id,
                autoplay=bool(autoplay),
                translation="",
            )
        if isinstance(direct, dict):
            d_st = direct.get("status")
            if d_st == "unverified":
                log_event("MEDIA_UNVERIFIED", f"host={direct.get('player_host') or '?'} req=S{season}E{episode} cur=S{direct.get('current_season')}E{direct.get('current_episode')} tab_act={direct.get('tab_activated', False)} reason={str(direct.get('reason') or '')[:120]}")
            if d_st in {"not_available", "unverified"}:
                return {**direct, "url": page.get("url") or target_url}
            if d_st == "ok" and direct.get("verified"):
                refreshed = _poll_scan(
                    tab_id,
                    lambda p: isinstance(p, dict) and ("error" in p or bool(p.get("videos")) or int(p.get("total_elements") or 0) >= 8),
                    timeout=0.45, interval=0.10, initial_delay=0.14,
                )
                if isinstance(refreshed, dict) and "error" not in refreshed:
                    page = refreshed
                vs = direct.get("verified_season")
                ve = direct.get("verified_episode")
                vt = direct.get("verified_translation") or ""
                log_event("MEDIA", f"selected method={direct.get('method')} host={direct.get('player_host') or ''} tab_act={direct.get('tab_activated', False)} season={vs} episode={ve} trans={vt}")
                return {
                    "status": "ok",
                    "page": page,
                    "method": direct.get("method", "dom_clicks"),
                    "player_host": direct.get("player_host", ""),
                    "verified_season": vs,
                    "verified_episode": ve,
                    "verified_translation": vt,
                }
        if clean_tr and int(season) <= 0 and int(episode) <= 0 and int(relative) == 0:
            if isinstance(direct, dict) and direct.get("reason"):
                return {**direct, "url": page.get("url") or target_url}
            return {
                "status": "not_available",
                "tab_id": tab_id,
                "url": page.get("url") or target_url,
                "reason": f"Озвучка «{clean_tr}» не найдена в плеере.",
            }

    page = _ensure_player_ready(tab_id, page)

    if int(season) > 0:
        els = parse_dom_elements(str(page.get("elements_text") or ""))
        season_el = _find_season_element(els, int(season))
        if season_el is None:
            trig = _find_season_dropdown_trigger(els)
            if trig is not None:
                t_click = _click_with_retry(trig["ref"], tab_id, page, wait_ms=600)
                if "error" not in t_click and isinstance(t_click.get("page"), dict):
                    page = t_click["page"]
                    els = [e for e in parse_dom_elements(str(page.get("elements_text") or "")) if e["ref"] != trig["ref"]]
                    season_el = _find_season_element(els, int(season))
        if season_el is None:
            return {
                "status": "fallback_needed",
                "step": "find_season",
                "reason": (
                    f"Кнопка {season}-го сезона не найдена в DOM плеера "
                    "(вызови desktop_ui(action='look_at_screen') чтобы увидеть меню плеера глазами)."
                ),
                "tab_id": tab_id,
                "url": page.get("url") or target_url,
                "page": page,
            }
        s_click = _click_with_retry(season_el["ref"], tab_id, page, wait_ms=650)
        if "error" in s_click:
            return {
                "status": "fallback_needed",
                "step": "click_season",
                "reason": s_click["error"],
                "tab_id": tab_id,
                "url": page.get("url") or target_url,
                "page": page,
            }
        if isinstance(s_click.get("page"), dict):
            page = s_click["page"]

    if int(episode) > 0 or int(relative) != 0:
        els = parse_dom_elements(str(page.get("elements_text") or ""))
        ep_el = (
            _find_episode_element(els, int(episode), int(season))
            if int(episode) > 0
            else _find_relative_episode_element(els, int(relative))
        )
        if ep_el is None:
            ep_trig = _find_episode_dropdown_trigger(els)
            if ep_trig is not None:
                et_click = _click_with_retry(ep_trig["ref"], tab_id, page, wait_ms=600)
                if "error" not in et_click and isinstance(et_click.get("page"), dict):
                    page = et_click["page"]
                    els = [e for e in parse_dom_elements(str(page.get("elements_text") or "")) if e["ref"] != ep_trig["ref"]]
                    ep_el = (
                        _find_episode_element(els, int(episode), int(season))
                        if int(episode) > 0
                        else _find_relative_episode_element(els, int(relative))
                    )
        if ep_el is None:
            def _find_ep(p: Any) -> Any:
                p_els = parse_dom_elements(str(p.get("elements_text") or "")) if isinstance(p, dict) else []
                return _find_episode_element(p_els, int(episode), int(season)) if int(episode) > 0 else _find_relative_episode_element(p_els, int(relative))

            page = _poll_scan(tab_id, lambda p: _find_ep(p) is not None, timeout=0.65, interval=0.13, initial_delay=0.14)
            els = parse_dom_elements(str(page.get("elements_text") or ""))
            ep_el = _find_ep(page)
        if ep_el is None:
            desc = f"{episode}-й" if int(episode) > 0 else ("следующей" if relative > 0 else "предыдущей")
            return {
                "status": "fallback_needed",
                "step": "find_episode",
                "reason": (
                    f"Кнопка {desc} серии не найдена в DOM плеера "
                    "(вызови desktop_ui(action='look_at_screen') чтобы увидеть меню плеера глазами)."
                ),
                "tab_id": tab_id,
                "url": page.get("url") or target_url,
                "page": page,
            }

        ep_click = _click_with_retry(ep_el["ref"], tab_id, page, wait_ms=700)
        if "error" in ep_click:
            return {
                "status": "fallback_needed",
                "step": "click_episode",
                "reason": ep_click["error"],
                "tab_id": tab_id,
                "page": page,
            }
        page = ep_click.get("page") if isinstance(ep_click.get("page"), dict) else page
        if len(page.get("videos") or []) == 0:
            page = _poll_scan(tab_id, lambda p: isinstance(p, dict) and bool(p.get("videos")), timeout=0.65, interval=0.13, initial_delay=0.14)

    if int(season) > 0 or int(episode) > 0:
        inspected = browser_inspect_player(tab_id=tab_id)
        if isinstance(inspected, dict) and inspected.get("status") == "ok":
            ins_s = int(inspected.get("season") or 0)
            ins_e = int(inspected.get("episode") or 0)
            if (int(season) > 0 and ins_s > 0 and ins_s != int(season)) or (
                int(episode) > 0 and ins_e > 0 and ins_e != int(episode)
            ):
                return {
                    "status": "unverified",
                    "verified": False,
                    "tab_id": tab_id,
                    "url": page.get("url") or target_url,
                    "current_season": ins_s,
                    "current_episode": ins_e,
                    "reason": (
                        f"Плеер остался на {ins_s or '?'}-м сезоне / {ins_e or '?'}-й серии — "
                        "переключение не подтвердилось."
                    ),
                }

    return {"status": "ok", "page": page, "method": "dom_clicks", "player_host": ""}


def _ensure_autoplay_started(tab_id: int) -> dict[str, Any]:
    """Ensure active player is playing & unmuted (with scroll-to-video + physical click retry on unstarted iframes)."""
    st = browser_video("status", tab_id=tab_id)
    if isinstance(st, dict) and st.get("found") and not st.get("paused") and (st.get("has_src") or int(st.get("ready_state") or 0) >= 2):
        video_res = st
    else:
        video_res = browser_video("play", tab_id=tab_id)
        if isinstance(video_res, dict) and video_res.get("paused") is True and not video_res.get("verified_playing"):
            browser_scroll("to_video", tab_id=tab_id)
            _poll_video_found(tab_id, timeout=0.45, initial_delay=0.12)
            video_res = browser_video("play", tab_id=tab_id)
    if isinstance(video_res, dict) and (video_res.get("muted") or float(video_res.get("volume", 1.0)) <= 0.01):
        um = browser_video("unmute", tab_id=tab_id)
        if isinstance(um, dict) and um.get("status") == "ok":
            video_res = {**video_res, "muted": bool(um.get("muted", False)), "volume": um.get("volume", 1.0)}
    return video_res


def switch_active_tab_episode(
    episode: int = 0,
    season: int = 0,
    from_start: bool = False,
    fullscreen: bool = False,
    relative: int = 0,
    translation: str = "",
    quality: float | None = None,
) -> dict[str, Any]:
    """Switch season, episode, dubbing, quality & fullscreen on the currently active browser tab."""
    tabs_res = browser_list_tabs(use_cache=False)
    tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
    active = next((t for t in tabs if t.get("active")), None)
    if not active or not active.get("id"):
        return {"status": "fallback_needed", "step": "active_tab", "reason": "Активная вкладка не найдена."}

    tab_id = int(active["id"])
    cur_url = str(active.get("url") or "")
    page = browser_scan_page(tab_id=tab_id, use_cache=False)
    if "error" in page:
        return {"status": "fallback_needed", "step": "scan_page", "reason": page["error"]}

    sel = _select_season_and_episode(tab_id=tab_id, page=page, target_url=cur_url, season=int(season), episode=int(episode), relative=int(relative), autoplay=True, translation=translation)
    if sel.get("status") != "ok":
        return sel
    page = sel["page"]

    video_res = _ensure_autoplay_started(tab_id)
    if from_start:
        video_res = _seek_from_start(tab_id)
    applied_q = 0
    if quality is not None:
        q_res = browser_video("quality", tab_id=tab_id, seconds=quality)
        if isinstance(q_res, dict) and q_res.get("status") == "ok":
            applied_q = int(q_res.get("quality") or 0)
    if fullscreen:
        video_res = browser_video("fullscreen", tab_id=tab_id)

    final_s = int(sel.get("verified_season") or season or 0)
    final_e = int(sel.get("verified_episode") or episode or 0)
    final_tr = str(sel.get("verified_translation") or translation or "").strip()
    if final_s > 0 or final_e > 0:
        _record_watch_progress_entry(url=str(page.get("url") or cur_url), title=str(page.get("title") or active.get("title") or ""), season=final_s, episode=final_e, current_time=float((video_res or {}).get("current_time") or 0.0), duration=float((video_res or {}).get("duration") or 0.0))

    return {"status": "ok", "tab_id": tab_id, "url": page.get("url") or cur_url, "season": final_s, "episode": final_e, "translation": final_tr, "quality": applied_q, "from_start": bool(from_start), "video": video_res}


def run_site_media_recipe(
    url: str,
    query: str = "",
    episode: int = 0,
    season: int = 0,
    autoplay: bool = True,
    fullscreen: bool = False,
    from_start: bool = False,
    translation: str = "",
    quality: float | None = None,
) -> dict[str, Any]:
    """Execute self-learning & self-healing site search -> item -> season -> episode -> verified play -> fullscreen."""
    target_url = (url or "").strip()
    dom_check = _extract_domain(target_url)
    if not target_url or any(g in dom_check for g in ("google.", "ya.ru", "yandex.")):
        saved_url = _pick_saved_media_site_url()
        if saved_url:
            target_url = saved_url

    recipes = load_site_recipes()
    domain = _extract_domain(target_url)
    recipe = recipes.get(domain, {"search_hints": ["поиск", "назван", "search"], "nav_skip": []})
    clean_query, season, episode = _sanitize_media_search_query(query, season=season, episode=episode)
    healed = False
    cached_used = False
    learned_item_title = ""

    reused_tid = _can_reuse_open_item_tab(domain, clean_query)
    if reused_tid:
        tab_id = reused_tid
        page = browser_scan_page(tab_id=tab_id, use_cache=False)
    else:
        tab_id = 0
        page = {}
        if clean_query:
            cached_hit = _lookup_cached_item(recipe, clean_query)
            if cached_hit is not None:
                c_key, c_entry = cached_hit
                c_url = str(c_entry.get("url") or "").strip()
                open_c = browser_open_url(url=c_url, scan_after=True)
                if "error" not in open_c and _is_healthy_item_page(open_c.get("page")):
                    tab_id = int(open_c.get("tab_id") or 0)
                    page = open_c["page"]
                    cached_used = True
                    learned_item_title = str(c_entry.get("title") or clean_query)
                    log_event("RECIPE_HIT", f"domain={domain} query='{clean_query}' -> {c_url}")
                else:
                    _forget_cached_item(recipes, domain, c_key)
                    healed = True
                    save_site_recipes(recipes)
                    log_event("RECIPE_HEAL", f"purged stale item domain={domain} key='{c_key}'")

        if not cached_used:
            open_res = browser_open_url(url=target_url, scan_after=True)
            if "error" in open_res:
                return {"status": "fallback_needed", "step": "open_url", "reason": open_res["error"]}

            tab_id = int(open_res.get("tab_id") or 0)
            page = open_res.get("page") if isinstance(open_res.get("page"), dict) else {}

            if clean_query:
                search_typed = False
                learned_search_sel = str(recipe.get("search_selector") or "").strip()
                if learned_search_sel:
                    sel_res = browser_run_selector(
                        selector=learned_search_sel,
                        action="type",
                        text=clean_query,
                        press_enter=True,
                        scan_after=True,
                        tab_id=tab_id,
                    )
                    if isinstance(sel_res, dict) and sel_res.get("ok"):
                        search_typed = True
                        if isinstance(sel_res.get("page"), dict):
                            page = sel_res["page"]
                    else:
                        recipe.pop("search_selector", None)
                        if isinstance(recipe.get("actions"), dict):
                            recipe["actions"].pop("search_input", None)
                        healed = True
                        log_event("RECIPE_HEAL", f"reset search_selector domain={domain}")

                if not search_typed:
                    els = parse_dom_elements(str(page.get("elements_text") or ""))
                    search_el = _find_search_input(els, list(recipe.get("search_hints") or []))
                    if search_el is None:
                        return {
                            "status": "fallback_needed",
                            "step": "find_search_input",
                            "reason": "Поле поиска не найдено в DOM.",
                            "tab_id": tab_id,
                            "page": page,
                        }

                    type_res = browser_type(
                        element_ref=search_el["ref"],
                        text=clean_query,
                        press_enter=True,
                        scan_after=True,
                        tab_id=tab_id,
                    )
                    if "error" in type_res:
                        return {
                            "status": "fallback_needed",
                            "step": "type_search",
                            "reason": type_res["error"],
                            "tab_id": tab_id,
                            "page": page,
                        }
                    if domain and type_res.get("css_selector"):
                        _learn_selector(recipes, domain, "search_input", str(type_res["css_selector"]))
                    page = type_res.get("page") if isinstance(type_res.get("page"), dict) else page

                els = parse_dom_elements(str(page.get("elements_text") or ""))
                link_el = _find_best_link(els, clean_query, list(recipe.get("nav_skip") or []))
                if link_el is None:
                    nav_skip = list(recipe.get("nav_skip") or [])
                    page = _poll_scan(
                        tab_id,
                        lambda p: isinstance(p, dict) and _find_best_link(parse_dom_elements(str(p.get("elements_text") or "")), clean_query, nav_skip) is not None,
                        timeout=0.60, interval=0.15, initial_delay=0.15, filter_query=clean_query[:24],
                    )
                    els = parse_dom_elements(str(page.get("elements_text") or ""))
                    link_el = _find_best_link(els, clean_query, nav_skip)

                if link_el is None:
                    stemmed_q = _ru_search_stem_query(clean_query)
                    if stemmed_q and _norm(stemmed_q) != _norm(clean_query):
                        search_el2 = _find_search_input(els, list(recipe.get("search_hints") or []))
                        if search_el2 is not None:
                            t2_res = browser_type(
                                element_ref=search_el2["ref"],
                                text=stemmed_q,
                                press_enter=True,
                                scan_after=True,
                                tab_id=tab_id,
                            )
                            if "error" not in t2_res and isinstance(t2_res.get("page"), dict):
                                page = t2_res["page"]
                                els = parse_dom_elements(str(page.get("elements_text") or ""))
                                link_el = _find_best_link(els, stemmed_q, list(recipe.get("nav_skip") or []))

                if link_el is None:
                    site_lbl = domain or "выбранном сайте"
                    return {
                        "status": "fallback_needed",
                        "step": "find_result_link",
                        "domain": domain,
                        "query": clean_query,
                        "reason": f"Ссылка для '{clean_query}' не найдена на {site_lbl}.",
                        "retry_hint": (
                            f"На {site_lbl} ничего не найдено по запросу '{clean_query}'. "
                            "Сначала проверь опечатки или сократи запрос (только основное название) и попробуй ещё 1 раз на этом же сайте. "
                            "Только если и повторный поиск пустой — ищи на другом сайте и прямо скажи пользователю, что переключилась на другой сайт."
                        ),
                        "tab_id": tab_id,
                        "page": page,
                    }

                click_res = browser_click(element_ref=link_el["ref"], scan_after=True, wait_after_ms=900, tab_id=tab_id)
                if "error" in click_res:
                    return {
                        "status": "fallback_needed",
                        "step": "click_result",
                        "reason": click_res["error"],
                        "tab_id": tab_id,
                        "page": page,
                    }
                page = click_res.get("page") if isinstance(click_res.get("page"), dict) else page
                learned_item_title = str(link_el.get("text") or clean_query)

    sel_method = ""
    player_host = ""
    final_tr = ""
    if int(season) > 0 or int(episode) > 0 or bool((translation or "").strip()):
        sel = _select_season_and_episode(tab_id=tab_id, page=page, target_url=target_url, season=int(season), episode=int(episode), autoplay=bool(autoplay), translation=translation)
        if sel.get("status") != "ok":
            return sel
        page = sel["page"]
        sel_method = str(sel.get("method") or "")
        player_host = str(sel.get("player_host") or "")
        final_tr = str(sel.get("verified_translation") or translation or "").strip()

    video_res: dict[str, Any] = {}
    if autoplay:
        video_res = _ensure_autoplay_started(tab_id)
        if from_start:
            video_res = _seek_from_start(tab_id)
    applied_q = 0
    if quality is not None:
        q_res = browser_video("quality", tab_id=tab_id, seconds=quality)
        if isinstance(q_res, dict) and q_res.get("status") == "ok":
            applied_q = int(q_res.get("quality") or 0)

    fs_method = ""
    if fullscreen:
        pref_fs = str((recipe.get("player") or {}).get("fullscreen_method") or "")
        video_res = browser_video("fullscreen", tab_id=tab_id, preferred_method=pref_fs)
        fs_trig = str(video_res.get("fullscreen_triggered") or "")
        if "button" in fs_trig:
            fs_method = "button"
        elif "key_f" in fs_trig:
            fs_method = "key_f"
        elif "double_click" in fs_trig:
            fs_method = "double_click"

    if (autoplay or fullscreen) and (not isinstance(video_res, dict) or video_res.get("status") == "no_video" or "error" in video_res):
        return {
            "status": "fallback_needed",
            "step": "video_control",
            "reason": str((video_res or {}).get("error") or "HTML5-плеер не обнаружен на странице."),
            "tab_id": tab_id,
            "url": page.get("url") or target_url,
            "page": page,
        }
    if fullscreen and not video_res.get("fullscreen"):
        return {
            "status": "fallback_needed",
            "step": "fullscreen",
            "reason": "Плеер не подтвердил переход в полноэкранный режим.",
            "tab_id": tab_id,
            "url": page.get("url") or target_url,
            "page": page,
            "video": video_res,
        }

    final_url = str(page.get("url") or target_url)
    if domain:
        recipes.setdefault(domain, dict(recipe))
        if clean_query and final_url.startswith(("http://", "https://")) and _extract_domain(final_url) == domain:
            item_path = (urlparse(final_url).path or "/").strip("/")
            if item_path and "do=search" not in final_url:
                _learn_item_url(
                    recipes,
                    domain,
                    clean_query,
                    final_url,
                    item_title=learned_item_title or str(page.get("title") or clean_query),
                )
        play_trig = str((video_res or {}).get("play_triggered") or "")
        _learn_player_profile(
            recipes,
            domain,
            player_host=player_host,
            select_method=sel_method,
            play_method=play_trig,
            fullscreen_method=fs_method,
            healed=healed,
        )
        recipes[domain]["last_success_ts"] = int(time.time())
        save_site_recipes(recipes)

    if int(season) > 0 or int(episode) > 0:
        _record_watch_progress_entry(
            url=final_url,
            title=learned_item_title or str(page.get("title") or clean_query),
            season=int(season),
            episode=int(episode),
            current_time=float((video_res or {}).get("current_time") or 0.0),
            duration=float((video_res or {}).get("duration") or 0.0),
        )

    return {"status": "ok", "domain": domain, "tab_id": tab_id, "url": final_url, "query": clean_query, "season": int(season), "episode": int(episode), "translation": final_tr, "quality": applied_q, "cached_hit": cached_used, "healed": healed, "video": video_res}
