"""Watch-progress bookmarking and playback resume helpers for site media recipes."""

from __future__ import annotations

import json
from pathlib import Path
import re
import time
from typing import Any

from friday.core.storage_utils import atomic_write_json
from friday.tools.site_recipes_dom import _norm, _ru_stem_word, _tokens


def _clean_media_title(raw_title: str) -> str:
    s = str(raw_title or "")
    s = re.sub(r"\s*[-–—|]\s*(?:Brave|Google Chrome|Microsoft Edge)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\bсмотреть\s+онлайн\b.*$", "", s, flags=re.IGNORECASE)
    s = re.sub(
        r"\((?:[CС]ериал|[Фф]ильм|[Мм]ультсериал|[Мм]ультфильм|[Аа]ниме)?[^)]*\b\d{4}\b[^)]*\)",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"\b(?:в\s+4k|4k\s+uhd|4k|uhd|hd\s+1080|бесплатно)\b", "", s, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", s).strip(" -–—|.,!?") or "Сериал"


def _upsert_watch_progress_item(
    data: dict[str, Any],
    *,
    url: str,
    title: str,
    season: int,
    episode: int,
    current_time: float,
    duration: float,
) -> tuple[str, dict[str, Any]]:
    """Insert or update watch progress, deduplicating any stale entry sharing the same URL."""
    clean_title = _clean_media_title(title)
    key = _norm(clean_title) or url
    items = data.setdefault("items", {})
    if not isinstance(items, dict):
        items = {}
        data["items"] = items

    url_norm = str(url or "").strip().rstrip("/")
    stale_keys = [
        k for k, v in items.items()
        if k != key and isinstance(v, dict) and str(v.get("url") or "").strip().rstrip("/") == url_norm
    ]
    for sk in stale_keys:
        items.pop(sk, None)

    entry = {
        "title": clean_title,
        "url": str(url or "").strip(),
        "season": int(season),
        "episode": int(episode),
        "current_time": round(float(current_time or 0.0), 1),
        "duration": round(float(duration or 0.0), 1),
        "saved_at": int(time.time()),
    }
    items[key] = entry
    data["_last"] = key
    return key, entry


def load_watch_progress(path: Path | None = None) -> dict[str, Any]:
    import friday.tools.site_recipes as _sr

    target = path or _sr.WATCH_PROGRESS_PATH
    try:
        if target.is_file():
            raw = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception:
        pass
    return {"_last": "", "items": {}}


def save_watch_progress_store(data: dict[str, Any], path: Path | None = None) -> None:
    import friday.tools.site_recipes as _sr

    target = path or _sr.WATCH_PROGRESS_PATH
    atomic_write_json(target, data)


def _record_watch_progress_entry(
    url: str,
    title: str,
    season: int,
    episode: int,
    current_time: float = 0.0,
    duration: float = 0.0,
) -> None:
    clean_url = str(url or "").strip()
    if not clean_url.startswith(("http://", "https://")) or (season <= 0 and episode <= 0):
        return
    try:
        data = load_watch_progress()
        _upsert_watch_progress_item(
            data,
            url=clean_url,
            title=title,
            season=season,
            episode=episode,
            current_time=current_time,
            duration=duration,
        )
        save_watch_progress_store(data)
    except Exception:
        pass


def save_active_watch_progress(
    custom_title: str = "",
    *,
    store_path: Path | None = None,
) -> dict[str, Any]:
    """Bookmark the currently playing tab URL, title, season, episode, and timestamp."""
    import friday.tools.site_recipes as _sr

    info = _sr.browser_inspect_player()
    if "error" in info:
        return {"status": "error", "error": str(info["error"])}
    url = str(info.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"status": "error", "error": "Открой страницу с сериалом или фильмом в браузере."}

    title = custom_title.strip() or _clean_media_title(str(info.get("title") or ""))
    season = int(info.get("season") or 0)
    episode = int(info.get("episode") or 0)
    cur_time = float(info.get("current_time") or 0.0)
    duration = float(info.get("duration") or 0.0)

    data = load_watch_progress(store_path)
    _, entry = _upsert_watch_progress_item(
        data,
        url=url,
        title=title,
        season=season,
        episode=episode,
        current_time=cur_time,
        duration=duration,
    )
    save_watch_progress_store(data, store_path)
    return {"status": "ok", **entry}


def get_watch_progress(query: str = "", *, store_path: Path | None = None) -> dict[str, Any]:
    """Retrieve a saved watch bookmark by stemmed title tokens or last watched."""
    data = load_watch_progress(store_path)
    items = data.get("items") or {}
    if not isinstance(items, dict) or not items:
        return {"status": "not_found", "error": "Я ещё не запоминала, на чём ты остановился."}

    clean_q = (query or "").strip()
    if not clean_q:
        last_k = str(data.get("_last") or "")
        entry = items.get(last_k)
        if not isinstance(entry, dict):
            entry = max(items.values(), key=lambda x: float(x.get("saved_at") or 0) if isinstance(x, dict) else 0)
        return {"status": "ok", **entry} if isinstance(entry, dict) else {"status": "not_found", "error": "Закладок пока нет."}

    q_stems = {_ru_stem_word(t) for t in _tokens(clean_q)}
    best: tuple[tuple[int, float], dict[str, Any]] | None = None
    for k, entry in items.items():
        if not isinstance(entry, dict):
            continue
        hay = _norm(f"{k} {entry.get('title', '')}")
        h_stems = {_ru_stem_word(t) for t in _tokens(hay)}
        score = sum(1 for s in q_stems if s in hay or s in h_stems)
        saved_at = float(entry.get("saved_at") or 0.0)
        if score > 0 and (best is None or (score, saved_at) > best[0]):
            best = ((score, saved_at), entry)
    if best is None:
        return {"status": "not_found", "error": f"Не нашла сохранённую серию для «{clean_q}»."}
    return {"status": "ok", **best[1]}


def resume_watch_progress(
    query: str = "",
    fullscreen: bool = False,
    *,
    store_path: Path | None = None,
) -> dict[str, Any]:
    """Open saved media bookmark, restore season/episode, seek to saved minute (-3s), and play."""
    import friday.tools.site_recipes as _sr

    saved = get_watch_progress(query, store_path=store_path)
    if saved.get("status") != "ok":
        return saved

    url = str(saved.get("url") or "").strip()
    season = int(saved.get("season") or 0)
    episode = int(saved.get("episode") or 0)
    cur_t = max(0.0, float(saved.get("current_time") or 0.0) - 3.0)

    open_res = _sr.browser_open_url(url=url, scan_after=True)
    if "error" in open_res:
        return {"status": "error", "error": str(open_res["error"])}
    tab_id = int(open_res.get("tab_id") or 0)
    page = open_res.get("page") if isinstance(open_res.get("page"), dict) else {}

    if season > 0 or episode > 0:
        sel = _sr._select_season_and_episode(
            tab_id=tab_id,
            page=page,
            target_url=url,
            season=season,
            episode=episode,
        )
        if sel.get("status") not in {"ok", None}:
            return sel

    if cur_t > 3.0:
        time.sleep(0.45)
        _sr.browser_video("seek", tab_id=tab_id, seconds=cur_t)
    vid = _sr.browser_video("play", tab_id=tab_id)
    if fullscreen:
        vid = _sr.browser_video("fullscreen", tab_id=tab_id)
    return {
        "status": "ok",
        "title": saved.get("title"),
        "season": season,
        "episode": episode,
        "current_time": cur_t,
        "video": vid,
    }
