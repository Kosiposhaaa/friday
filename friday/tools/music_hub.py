"""Universal Music Hub: Spicetify + Windows SMTC + Browser Music (Yandex/YT Music/SoundCloud/VK/Spotify)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from friday.config import DEFAULT_MUSIC_PRIORITY, get_music_priority
from friday.core.plugin_manager import is_plugin_enabled
from friday.tools.browser_bridge import browser_list_tabs, is_bridge_connected
from friday.tools.desktop_music_bridges import (
    aimp_control,
    desktop_bridge_now_playing,
    get_desktop_music_bridges_status,
    is_aimp_running,
    is_yandex_cdp_connected,
    is_ytm_desktop_connected,
    yandex_desktop_control,
    yandex_desktop_play,
    ytm_desktop_control,
    ytm_desktop_play,
)
from friday.tools.smtc_bridge import list_smtc_sessions, smtc_control
from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_control, spicetify_now_playing, spicetify_play
from friday.tools.web_forms import _call_ext
from friday.tools.windows_manager import (
    control_system_media,
    list_open_windows,
    open_url_in_browser,
    play_track_in_spotify,
)

MUSIC_PROVIDER_META: dict[str, dict[str, Any]] = {
    "spotify": {
        "id": "spotify",
        "name": "Spotify",
        "short": "Spotify",
        "color": "#1db954",
        "domains": ("open.spotify.com",),
        "search_url_tpl": "https://open.spotify.com/search/{q}",
        "home_url": "https://open.spotify.com/",
    },
    "yandex_music": {
        "id": "yandex_music",
        "name": "Яндекс Музыка",
        "short": "Яндекс Музыка",
        "color": "#ffcc00",
        "domains": ("music.yandex.ru", "music.yandex.com"),
        "search_url_tpl": "https://music.yandex.ru/search?text={q}",
        "home_url": "https://music.yandex.ru/",
    },
    "youtube_music": {
        "id": "youtube_music",
        "name": "YouTube Music",
        "short": "YT Music",
        "color": "#ff0033",
        "domains": ("music.youtube.com",),
        "search_url_tpl": "https://music.youtube.com/search?q={q}",
        "home_url": "https://music.youtube.com/",
    },
    "soundcloud": {
        "id": "soundcloud",
        "name": "SoundCloud",
        "short": "SoundCloud",
        "color": "#ff5500",
        "domains": ("soundcloud.com",),
        "search_url_tpl": "https://soundcloud.com/search/sounds?q={q}",
        "home_url": "https://soundcloud.com/",
    },
    "vk_music": {
        "id": "vk_music",
        "name": "VK Музыка",
        "short": "VK Музыка",
        "color": "#0077ff",
        "domains": ("vk.com", "vk.ru"),
        "search_url_tpl": "https://vk.com/audio?q={q}",
        "home_url": "https://vk.com/audio",
    },
    "apple_music": {
        "id": "apple_music",
        "name": "Apple Music",
        "short": "Apple Music",
        "color": "#fa243c",
        "domains": ("music.apple.com", "beta.music.apple.com"),
        "search_url_tpl": "https://music.apple.com/search?term={q}",
        "home_url": "https://music.apple.com/",
    },
}

_PROVIDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("yandex_music", re.compile(r"\b(?:яндекс\s*музык\w*|я\.?\s*музык\w*|yandex\s*music)\b", re.I)),
    ("youtube_music", re.compile(r"\b(?:ютуб\s*музык\w*|youtube\s*music|yt\s*music)\b", re.I)),
    ("soundcloud", re.compile(r"\b(?:саунд\s*клауд\w*|саундклауд\w*|soundcloud)\b", re.I)),
    ("vk_music", re.compile(r"\b(?:вк\s*музык\w*|vk\s*music|музык\w*\s+в\s*(?:вк|контакте)|в\s+вк)\b", re.I)),
    ("apple_music", re.compile(r"\b(?:apple\s*music|эпл\s*мьюзик\w*|эппл\s*музык\w*|apple\s*музык\w*)\b", re.I)),
    ("spotify", re.compile(r"\b(?:спотиф\w*|спотик\w*|spotify)\b", re.I)),
)

_STRIP_PROVIDER_RE = re.compile(
    r"(?:\b(?:в|на|через|из)\s+)?"
    r"(?:яндекс\s*музык\w*|я\.?\s*музык\w*|yandex\s*music|"
    r"ютуб\s*музык\w*|youtube\s*music|yt\s*music|"
    r"саунд\s*клауд\w*|саундклауд\w*|soundcloud|"
    r"вк\s*музык\w*|vk\s*music|вконтакте|вк|"
    r"apple\s*music|эпл\s*мьюзик\w*|эппл\s*музык\w*|apple\s*музык\w*|"
    r"спотиф\w*|спотик\w*|spotify)\b",
    re.I,
)


def provider_label(provider_id: str) -> str:
    """Return Russian/display name for a music provider ID."""
    meta = MUSIC_PROVIDER_META.get((provider_id or "").strip().lower())
    return str(meta["name"]) if meta else (provider_id or "Плеер")


def detect_provider_from_text(text: str) -> str:
    """Detect explicit music provider ID mentioned in a voice/chat command."""
    low = (text or "").strip().lower()
    if not low:
        return ""
    for prov_id, pat in _PROVIDER_PATTERNS:
        if pat.search(low):
            return prov_id
    return ""


def strip_provider_phrase(text: str) -> str:
    """Strip explicit provider words ('в яндекс музыке', 'на саундклауде', etc.) from track query."""
    cleaned = _STRIP_PROVIDER_RE.sub(" ", text or "")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" .,!?\"'-")
    return cleaned


def _classify_tab_provider(url: str) -> str:
    try:
        parsed = urlparse(str(url or ""))
    except Exception:
        return ""
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if not host:
        return ""
    if host in {"music.yandex.ru", "music.yandex.com"} or host.endswith(".music.yandex.ru"):
        return "yandex_music"
    if host == "music.youtube.com":
        return "youtube_music"
    if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
        return "soundcloud"
    if host in {"vk.com", "vk.ru"} or host.endswith(".vk.com") or host.endswith(".vk.ru"):
        if re.search(r"/(?:audio|music|artist|playlist)", parsed.path or "", re.I):
            return "vk_music"
        return ""
    if host == "open.spotify.com":
        return "spotify"
    if host in {"music.apple.com", "beta.music.apple.com"}:
        return "apple_music"
    return ""


def _list_browser_music_tabs(use_cache: bool = True) -> list[dict[str, Any]]:
    if not is_bridge_connected():
        return []
    tabs_res = browser_list_tabs(use_cache=use_cache)
    raw_tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
    out: list[dict[str, Any]] = []
    for t in raw_tabs:
        if not isinstance(t, dict):
            continue
        prov = _classify_tab_provider(str(t.get("url") or ""))
        if not prov:
            continue
        out.append(
            {
                "service": prov,
                "service_label": provider_label(prov),
                "tab_id": int(t.get("id") or 0),
                "active": bool(t.get("active")),
                "audible": bool(t.get("audible")),
                "title": str(t.get("title") or "").strip(),
                "url": str(t.get("url") or "").strip(),
            }
        )
    out.sort(key=lambda item: (1 if item["audible"] else 0, 1 if item["active"] else 0), reverse=True)
    return out


def _clean_tab_title(title: str, service: str) -> str:
    txt = (title or "").strip()
    txt = re.sub(
        r"\s*[—–|-]\s*(?:Яндекс\s*Музыка|YouTube\s*Music|SoundCloud|VK\s*Музыка|ВКонтакте|Apple\s*Music|Spotify|Web Player).*$",
        "",
        txt,
        flags=re.I,
    ).strip()
    if service == "yandex_music" and txt.lower() in {"яндекс музыка", "моя волна"}:
        return ""
    return txt


def _has_desktop_spotify() -> bool:
    for w in list_open_windows():
        if str(w.get("process_name") or "").lower() == "spotify.exe":
            return True
    appdata = os.getenv("APPDATA", "")
    local = os.getenv("LOCALAPPDATA", "")
    for cand in (
        Path(appdata) / "Spotify" / "Spotify.exe" if appdata else None,
        Path(local) / "Microsoft" / "WindowsApps" / "Spotify.exe" if local else None,
    ):
        if cand is not None and cand.is_file():
            return True
    return False


def _spicetify_ready() -> bool:
    return is_plugin_enabled("spicetify") and is_spicetify_connected()


def _format_bridge_snapshot(
    bridge: dict[str, Any],
    *,
    sessions: list[dict[str, Any]],
    players: list[dict[str, Any]],
) -> dict[str, Any]:
    art = str(bridge.get("artist") or "").strip()
    tit = str(bridge.get("title") or "").strip()
    plab = str(bridge.get("provider_label") or bridge.get("provider") or "Плеер")
    disp = f"{art} — {tit}" if art and tit else (tit or plab)
    return {
        "status": "ok",
        "source": str(bridge.get("source") or "desktop_bridge"),
        "is_playing": bool(bridge.get("is_playing")),
        "provider": str(bridge.get("provider") or ""),
        "provider_label": plab,
        "artist": art,
        "title": tit,
        "display": disp,
        "sessions": sessions,
        "players": players,
    }


def _desktop_bridge_play(provider: str, query: str) -> dict[str, Any] | None:
    if provider == "yandex_music" and is_yandex_cdp_connected():
        return yandex_desktop_play(query)
    if provider == "youtube_music" and is_ytm_desktop_connected():
        return ytm_desktop_play(query)
    return None


def _desktop_bridge_control(provider: str, action: str) -> dict[str, Any] | None:
    if provider == "yandex_music" and is_yandex_cdp_connected():
        return yandex_desktop_control(action)
    if provider == "youtube_music" and is_ytm_desktop_connected():
        return ytm_desktop_control(action)
    if provider == "aimp" and is_aimp_running():
        return aimp_control(action)
    return None


def get_music_now_playing(use_cache: bool = True, allow_blocking: bool = True) -> dict[str, Any]:
    """Return unified currently-playing info across Spicetify, desktop bridges, Windows SMTC, and browser tabs."""
    sp_data: dict[str, Any] = {}
    if _spicetify_ready():
        sp_raw = spicetify_now_playing()
        if isinstance(sp_raw, dict) and "error" not in sp_raw:
            sp_data = sp_raw

    bridge_players = desktop_bridge_now_playing(use_cache=use_cache)
    bridge_providers = {str(b.get("provider") or "") for b in bridge_players if b.get("provider")}

    smtc_sessions = list_smtc_sessions(use_cache=use_cache, allow_blocking=allow_blocking)
    music_tabs = _list_browser_music_tabs(use_cache=use_cache)

    # Enrich generic 'browser' SMTC sessions using open music tabs (audible first)
    audible_tab = next((t for t in music_tabs if t.get("audible")), None)
    fallback_tab = audible_tab or (music_tabs[0] if music_tabs else None)

    enriched_sessions: list[dict[str, Any]] = []
    for s in smtc_sessions:
        item = dict(s)
        if item.get("provider") == "browser" and fallback_tab is not None:
            item["provider"] = fallback_tab["service"]
            item["app_label"] = fallback_tab["service_label"]
            item["tab_id"] = fallback_tab["tab_id"]
        enriched_sessions.append(item)

    players: list[dict[str, Any]] = []
    if sp_data:
        art = str(sp_data.get("artist") or "").strip()
        tit = str(sp_data.get("title") or "").strip()
        disp = f"{art} — {tit}" if art and tit else (tit or "Spotify")
        players.append(
            {
                "app": "Spotify",
                "provider": "spotify",
                "window_title": disp,
                "likely_playing": bool(sp_data.get("is_playing")),
                "volume_percent": sp_data.get("volume_percent"),
                "liked": sp_data.get("liked"),
            }
        )

    for b in bridge_players:
        art = str(b.get("artist") or "").strip()
        tit = str(b.get("title") or "").strip()
        plab = str(b.get("source_label") or b.get("provider_label") or "Desktop")
        disp = f"{art} — {tit}" if art and tit else (tit or plab)
        players.append(
            {
                "app": plab,
                "provider": str(b.get("provider") or ""),
                "window_title": disp,
                "likely_playing": bool(b.get("is_playing")),
                "source": str(b.get("source") or ""),
            }
        )

    for s in enriched_sessions:
        if sp_data and s.get("provider") == "spotify":
            continue
        if s.get("provider") in bridge_providers:
            continue
        art = str(s.get("artist") or "").strip()
        tit = str(s.get("title") or "").strip()
        disp = f"{art} — {tit}" if art and tit else tit
        if not disp and s.get("provider") in MUSIC_PROVIDER_META:
            tab_match = next((t for t in music_tabs if t["service"] == s["provider"]), None)
            if tab_match:
                disp = _clean_tab_title(tab_match["title"], s["provider"])
        players.append(
            {
                "app": s.get("app_label") or "Плеер",
                "provider": s.get("provider") or "system",
                "window_title": disp or s.get("app_label") or "Плеер",
                "likely_playing": bool(s.get("is_playing")),
            }
        )

    if not players and music_tabs:
        top_tab = music_tabs[0]
        clean_t = _clean_tab_title(top_tab["title"], top_tab["service"])
        players.append(
            {
                "app": top_tab["service_label"],
                "provider": top_tab["service"],
                "window_title": clean_t or top_tab["service_label"],
                "likely_playing": bool(top_tab["audible"]),
            }
        )

    # Pick active primary snapshot
    if sp_data and bool(sp_data.get("is_playing")):
        art = str(sp_data.get("artist") or "").strip()
        tit = str(sp_data.get("title") or "").strip()
        disp = f"{art} — {tit}" if art and tit else (tit or "Spotify")
        return {
            "status": "ok",
            "source": "spicetify",
            "is_playing": True,
            "provider": "spotify",
            "provider_label": "Spotify",
            "artist": art,
            "title": tit,
            "display": disp,
            "liked": sp_data.get("liked"),
            "volume_percent": sp_data.get("volume_percent"),
            "sessions": enriched_sessions,
            "players": players,
        }

    playing_bridge = next((b for b in bridge_players if b.get("is_playing")), None)
    if playing_bridge:
        return _format_bridge_snapshot(playing_bridge, sessions=enriched_sessions, players=players)

    playing_smtc = next((s for s in enriched_sessions if s.get("is_playing")), None)
    if playing_smtc:
        art = str(playing_smtc.get("artist") or "").strip()
        tit = str(playing_smtc.get("title") or "").strip()
        disp = f"{art} — {tit}" if art and tit else (tit or str(playing_smtc.get("app_label") or "Плеер"))
        return {
            "status": "ok",
            "source": "smtc",
            "is_playing": True,
            "provider": str(playing_smtc.get("provider") or "system"),
            "provider_label": str(playing_smtc.get("app_label") or "Плеер"),
            "artist": art,
            "title": tit,
            "display": disp,
            "sessions": enriched_sessions,
            "players": players,
        }

    if audible_tab:
        clean_t = _clean_tab_title(audible_tab["title"], audible_tab["service"])
        return {
            "status": "ok",
            "source": "browser_tab",
            "is_playing": True,
            "provider": audible_tab["service"],
            "provider_label": audible_tab["service_label"],
            "artist": "",
            "title": clean_t,
            "display": clean_t or audible_tab["service_label"],
            "sessions": enriched_sessions,
            "players": players,
        }

    if sp_data:
        art = str(sp_data.get("artist") or "").strip()
        tit = str(sp_data.get("title") or "").strip()
        disp = f"{art} — {tit}" if art and tit else tit
        return {
            "status": "ok",
            "source": "spicetify",
            "is_playing": False,
            "provider": "spotify",
            "provider_label": "Spotify",
            "artist": art,
            "title": tit,
            "display": disp,
            "liked": sp_data.get("liked"),
            "volume_percent": sp_data.get("volume_percent"),
            "sessions": enriched_sessions,
            "players": players,
        }

    if bridge_players:
        return _format_bridge_snapshot(bridge_players[0], sessions=enriched_sessions, players=players)

    if enriched_sessions:
        first_s = next((s for s in enriched_sessions if s.get("current")), enriched_sessions[0])
        art = str(first_s.get("artist") or "").strip()
        tit = str(first_s.get("title") or "").strip()
        disp = f"{art} — {tit}" if art and tit else tit
        return {
            "status": "ok",
            "source": "smtc",
            "is_playing": False,
            "provider": str(first_s.get("provider") or "system"),
            "provider_label": str(first_s.get("app_label") or "Плеер"),
            "artist": art,
            "title": tit,
            "display": disp,
            "sessions": enriched_sessions,
            "players": players,
        }

    if music_tabs:
        t0 = music_tabs[0]
        clean_t = _clean_tab_title(t0["title"], t0["service"])
        return {
            "status": "ok",
            "source": "browser_tab",
            "is_playing": False,
            "provider": t0["service"],
            "provider_label": t0["service_label"],
            "artist": "",
            "title": clean_t,
            "display": clean_t,
            "sessions": enriched_sessions,
            "players": players,
        }

    return {
        "status": "ok",
        "source": "none",
        "is_playing": False,
        "provider": "",
        "provider_label": "",
        "artist": "",
        "title": "",
        "display": "",
        "sessions": [],
        "players": [],
    }


def get_music_hub_state(allow_blocking: bool = True) -> dict[str, Any]:
    """Return UI payload with ordered music providers, availability, and current track."""
    priority = get_music_priority()
    now_playing = get_music_now_playing(use_cache=True, allow_blocking=allow_blocking)
    sp_on = _spicetify_ready()
    bridge_status = get_desktop_music_bridges_status(use_cache=True)
    smtc_list = now_playing.get("sessions") or []
    tabs = _list_browser_music_tabs(use_cache=True)

    providers: list[dict[str, Any]] = []
    for idx, pid in enumerate(priority):
        meta = MUSIC_PROVIDER_META.get(pid, {"id": pid, "name": pid, "color": "#a1a1aa"})
        smtc_hit = next((s for s in smtc_list if s.get("provider") == pid), None)
        tab_hit = next((t for t in tabs if t.get("service") == pid), None)

        connected = False
        status_text = "через браузер"
        if pid == "spotify":
            if sp_on:
                connected = True
                status_text = "Spicetify в фоне"
            elif smtc_hit:
                connected = True
                status_text = "активен (SMTC)"
            elif tab_hit:
                connected = True
                status_text = "открыт в браузере"
            elif _has_desktop_spotify():
                connected = True
                status_text = "приложение установлено"
        elif pid == "yandex_music" and (bridge_status.get("yandex_cdp") or {}).get("connected"):
            connected = True
            status_text = "Desktop CDP в фоне"
        elif pid == "youtube_music" and (bridge_status.get("ytm_desktop") or {}).get("connected"):
            connected = True
            status_text = "Desktop API в фоне"
        else:
            if smtc_hit and smtc_hit.get("is_playing"):
                connected = True
                status_text = "играет сейчас"
            elif tab_hit and tab_hit.get("audible"):
                connected = True
                status_text = "играет во вкладке"
            elif tab_hit:
                connected = True
                status_text = "вкладка открыта"
            elif smtc_hit:
                connected = True
                status_text = "сессия SMTC"
            elif is_bridge_connected():
                status_text = "готов в браузере"

        providers.append(
            {
                "id": pid,
                "name": str(meta["name"]),
                "color": str(meta["color"]),
                "rank": idx + 1,
                "is_primary": idx == 0,
                "connected": connected,
                "status_text": status_text,
            }
        )

    return {
        "priority": priority,
        "providers": providers,
        "now_playing": now_playing,
        "desktop_bridges": bridge_status,
    }


def _play_in_web_provider(provider: str, query: str) -> dict[str, Any]:
    meta = MUSIC_PROVIDER_META[provider]
    clean_q = (query or "").strip()
    if is_bridge_connected():
        res = _call_ext("music_play", {"service": provider, "query": clean_q})
        if isinstance(res, dict) and "error" not in res and res.get("status") != "error":
            matched = str(res.get("matched") or res.get("title") or clean_q or meta["name"]).strip()
            return {
                **res,
                "status": "ok",
                "provider": provider,
                "provider_label": meta["name"],
                "query": clean_q,
                "matched": matched,
            }
        if isinstance(res, dict) and "error" in res and clean_q:
            # Fall through to open search URL directly if extension call failed transiently
            pass

    target_url = (
        meta["search_url_tpl"].format(q=quote(clean_q))
        if clean_q
        else str(meta["home_url"])
    )
    open_res = open_url_in_browser(target_url)
    return {
        "status": "ok",
        "source": "open_url",
        "provider": provider,
        "provider_label": meta["name"],
        "query": clean_q,
        "matched": clean_q or meta["name"],
        "url": target_url,
        "browser_open": open_res,
    }


def play_music(query: str, provider: str = "", add_to_queue: bool = False) -> dict[str, Any]:
    """Play a track/artist in the requested or highest-priority music service."""
    raw_q = (query or "").strip()
    explicit = (provider or "").strip().lower()
    if not explicit:
        detected = detect_provider_from_text(raw_q)
        if detected:
            explicit = detected
            stripped = strip_provider_phrase(raw_q)
            raw_q = stripped

    clean_q = raw_q or "любимые треки"
    priority = get_music_priority()
    candidates: list[str] = []
    if explicit in MUSIC_PROVIDER_META:
        candidates.append(explicit)
    for p in priority:
        if p not in candidates and p in MUSIC_PROVIDER_META:
            candidates.append(p)
    if not candidates:
        candidates = list(DEFAULT_MUSIC_PRIORITY)

    primary = candidates[0]
    if primary == "spotify":
        if _spicetify_ready():
            sp_res = spicetify_play(clean_q, add_to_queue=add_to_queue)
            if isinstance(sp_res, dict) and "error" not in sp_res:
                np = sp_res.get("now_playing") or {}
                art = str(np.get("artist") or "").strip()
                tit = str(np.get("title") or sp_res.get("matched") or clean_q).strip()
                matched = f"{art} — {tit}" if art else tit
                return {
                    "status": "ok",
                    "source": "spicetify",
                    "provider": "spotify",
                    "provider_label": "Spotify",
                    "query": clean_q,
                    "matched": matched,
                    "now_playing": matched,
                }
        if _has_desktop_spotify():
            desk_res = play_track_in_spotify(clean_q)
            if isinstance(desk_res, dict) and "error" not in desk_res:
                return {
                    **desk_res,
                    "provider": "spotify",
                    "provider_label": "Spotify",
                }
        return _play_in_web_provider("spotify", clean_q)

    desk_play = _desktop_bridge_play(primary, clean_q)
    if desk_play is not None and "error" not in desk_play:
        return desk_play

    return _play_in_web_provider(primary, clean_q)


def control_music(action: str, provider: str = "", steps: int = 1) -> dict[str, Any]:
    """Control playback (play/pause/toggle/next/prev/stop/like) across Spicetify, desktop bridges, browser tabs, SMTC, and system media."""
    act = (action or "toggle").strip().lower()
    act_norm = {"play_pause": "toggle", "next_track": "next", "prev_track": "prev", "previous": "prev"}.get(act, act)
    explicit = (provider or "").strip().lower()

    if explicit:
        if explicit == "spotify":
            if _spicetify_ready():
                sp_res = spicetify_control("toggle" if act_norm == "stop" else act_norm)
                if isinstance(sp_res, dict) and "error" not in sp_res:
                    return {"status": "ok", "source": "spicetify", "provider": "spotify", "provider_label": "Spotify", **sp_res}
            if act_norm != "like":
                smtc_res = smtc_control(act_norm, target_provider="spotify")
                if "error" not in smtc_res:
                    return smtc_res
            if is_bridge_connected():
                br_res = _call_ext("music_control", {"service": "spotify", "action": act_norm})
                if isinstance(br_res, dict) and "error" not in br_res:
                    return {**br_res, "provider": "spotify", "provider_label": "Spotify"}
            if act_norm != "like":
                return control_system_media(action=act, steps=steps)
            return {"error": "Spotify сейчас не активен для лайка."}

        desk_res = _desktop_bridge_control(explicit, act_norm)
        if desk_res is not None and "error" not in desk_res:
            return desk_res

        if explicit == "aimp":
            if act_norm != "like":
                smtc_res = smtc_control(act_norm, target_provider="aimp")
                if "error" not in smtc_res:
                    return smtc_res
            return desk_res or {"error": "AIMP не запущен."}

        if explicit in MUSIC_PROVIDER_META:
            if is_bridge_connected():
                br_res = _call_ext("music_control", {"service": explicit, "action": act_norm})
                if isinstance(br_res, dict) and "error" not in br_res:
                    return {**br_res, "provider": explicit, "provider_label": provider_label(explicit)}
            if act_norm != "like":
                smtc_res = smtc_control(act_norm, target_provider=explicit)
                if "error" not in smtc_res:
                    return smtc_res
                return control_system_media(action=act, steps=steps)
            return {"error": f"{provider_label(explicit)} не открыт в браузере для лайка."}

    # 1. Target currently active/playing source first
    sp_on = _spicetify_ready()
    sp_playing = False
    if sp_on:
        try:
            sp_playing = bool(spicetify_now_playing().get("is_playing"))
        except Exception:
            sp_playing = False

    if sp_on and sp_playing:
        sp_res = spicetify_control("toggle" if act_norm == "stop" else act_norm)
        if isinstance(sp_res, dict) and "error" not in sp_res:
            return {"status": "ok", "source": "spicetify", "provider": "spotify", "provider_label": "Spotify", **sp_res}

    bridge_players = desktop_bridge_now_playing(use_cache=False)
    playing_bridge = next((b for b in bridge_players if b.get("is_playing")), None)
    if playing_bridge is not None:
        desk_res = _desktop_bridge_control(str(playing_bridge.get("provider") or ""), act_norm)
        if desk_res is not None and "error" not in desk_res:
            return desk_res

    tabs = _list_browser_music_tabs(use_cache=False)
    audible_tab = next((t for t in tabs if t.get("audible")), None)
    if audible_tab is not None:
        br_res = _call_ext(
            "music_control",
            {"service": audible_tab["service"], "action": act_norm, "tab_id": audible_tab["tab_id"]},
        )
        if isinstance(br_res, dict) and "error" not in br_res:
            return {
                **br_res,
                "provider": audible_tab["service"],
                "provider_label": audible_tab["service_label"],
            }

    if act_norm != "like":
        smtc_sessions = list_smtc_sessions(use_cache=False)
        if any(s.get("is_playing") for s in smtc_sessions):
            smtc_res = smtc_control(act_norm)
            if "error" not in smtc_res:
                return smtc_res

    # 2. Nothing actively playing -> walk user priority
    for prov in get_music_priority():
        if prov == "spotify" and sp_on:
            sp_res = spicetify_control("toggle" if act_norm == "stop" else act_norm)
            if isinstance(sp_res, dict) and "error" not in sp_res:
                return {"status": "ok", "source": "spicetify", "provider": "spotify", "provider_label": "Spotify", **sp_res}
        desk_res = _desktop_bridge_control(prov, act_norm)
        if desk_res is not None and "error" not in desk_res:
            return desk_res
        tab_match = next((t for t in tabs if t.get("service") == prov), None)
        if tab_match is not None:
            br_res = _call_ext(
                "music_control",
                {"service": prov, "action": act_norm, "tab_id": tab_match["tab_id"]},
            )
            if isinstance(br_res, dict) and "error" not in br_res:
                return {**br_res, "provider": prov, "provider_label": provider_label(prov)}

    if is_aimp_running():
        aimp_res = _desktop_bridge_control("aimp", act_norm)
        if aimp_res is not None and "error" not in aimp_res:
            return aimp_res

    if act_norm == "like":
        return {"error": "Нет активного музыкального плеера для лайка."}

    smtc_res = smtc_control(act_norm)
    if "error" not in smtc_res:
        return smtc_res
    return control_system_media(action=act, steps=steps)
