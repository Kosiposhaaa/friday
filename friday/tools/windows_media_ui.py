"""Spotify desktop automation and currently playing media inspection helpers."""

from __future__ import annotations

import time
from typing import Any


def get_now_playing_info() -> dict[str, Any]:
    """Inspect real currently playing media across Spicetify and desktop players."""
    import friday.tools.windows_manager as _wm

    try:
        from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_now_playing

        if is_spicetify_connected():
            sp = spicetify_now_playing()
            if "error" not in sp:
                title = str(sp.get("title") or "").strip()
                artist = str(sp.get("artist") or "").strip()
                label = f"{artist} - {title}" if artist and title else (title or "Spotify")
                return {
                    "status": "ok",
                    "source": "spicetify",
                    "spicetify": sp,
                    "players": [
                        {
                            "app": "Spotify",
                            "window_title": label,
                            "likely_playing": bool(sp.get("is_playing")),
                            "volume_percent": sp.get("volume_percent"),
                            "liked": sp.get("liked"),
                        }
                    ],
                }
    except Exception:
        pass

    media_procs = {
        "spotify.exe": "Spotify",
        "yandexmusic.exe": "Яндекс Музыка",
        "aimp.exe": "AIMP",
        "vlc.exe": "VLC",
        "foobar2000.exe": "foobar2000",
        "musicbee.exe": "MusicBee",
    }
    players: list[dict[str, Any]] = []
    for w in _wm.list_open_windows():
        proc = (w.get("process_name") or "").lower()
        if proc in media_procs:
            title = (w.get("title") or "").strip()
            is_playing = title.lower() not in {"spotify", "spotify premium", "spotify free", "яндекс музыка", "vlc media player"}
            players.append(
                {
                    "app": media_procs[proc],
                    "window_title": title,
                    "likely_playing": is_playing,
                }
            )
    return {
        "status": "ok",
        "players": players,
        "hint": (
            "Заголовок окна Spotify показывает '<Исполнитель> - <Трек>' когда играет, "
            "и 'Spotify Premium/Free' когда на паузе."
        ),
    }


def play_track_in_spotify(query: str) -> dict[str, Any]:
    """Play a track/artist/playlist in Spotify via background Spicetify bridge first, with window fallback."""
    import friday.tools.windows_manager as _wm

    clean_query = (query or "").strip()
    if not clean_query:
        return {"error": "Укажи название трека или исполнителя для поиска в Spotify."}

    sp_connected = False
    try:
        from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_play

        sp_connected = bool(is_spicetify_connected())
        if sp_connected:
            sp_res = spicetify_play(clean_query, add_to_queue=False)
            if "error" not in sp_res:
                np = sp_res.get("now_playing") or {}
                artist = str(np.get("artist") or "").strip()
                title = str(np.get("title") or sp_res.get("matched") or clean_query).strip()
                now_str = f"{artist} — {title}" if artist else title
                return {
                    "status": "ok",
                    "source": "spicetify",
                    "query": clean_query,
                    "matched": sp_res.get("matched") or now_str,
                    "now_playing": now_str,
                    "likely_playing": bool(np.get("is_playing", True)),
                    "verified_changed": True,
                }
            return {
                "status": "error",
                "source": "spicetify",
                "query": clean_query,
                "error": str(sp_res["error"]),
            }
    except Exception as exc:
        if sp_connected:
            return {
                "status": "error",
                "source": "spicetify",
                "query": clean_query,
                "error": f"Ошибка Spicetify: {exc}",
            }

    before_info = get_now_playing_info()
    before_spotify = next((p for p in before_info["players"] if p["app"] == "Spotify"), None)
    before_title = before_spotify["window_title"] if before_spotify else ""

    open_res = _wm.focus_or_open_app("spotify")
    if open_res.get("status") in {"not_found", "launch_error"}:
        return {"error": f"Не удалось открыть десктопный Spotify: {open_res}"}

    spotify_hwnd = int(open_res.get("hwnd") or 0)
    focus_deadline = time.perf_counter() + (1.8 if open_res.get("status") in {"launched_and_focused", "launched", "woken_from_tray"} else 1.0)
    while time.perf_counter() < focus_deadline:
        fg = _wm.win32gui.GetForegroundWindow()
        if spotify_hwnd and fg == spotify_hwnd:
            break
        if _wm._get_process_name(fg).lower() == "spotify.exe":
            break
        if spotify_hwnd:
            _wm.force_focus_window(spotify_hwnd)
        else:
            win = _wm._find_matching_window("spotify", _wm.list_open_windows())
            if win:
                spotify_hwnd = int(win["hwnd"])
                _wm.force_focus_window(spotify_hwnd)
        time.sleep(0.15)

    if open_res.get("status") in {"launched_and_focused", "launched", "woken_from_tray"}:
        time.sleep(0.6)
    else:
        time.sleep(0.15)

    _wm.send_hotkey_combo("ctrl+k", ensure_target=False)
    time.sleep(0.35)
    _wm.paste_text_fast(clean_query)
    time.sleep(0.75)
    _wm.send_hotkey_combo("enter", ensure_target=False)

    after_spotify: dict[str, Any] | None = None
    after_title = ""
    likely_playing = False
    changed = False
    poll_deadline = time.perf_counter() + 1.8
    while time.perf_counter() < poll_deadline:
        time.sleep(0.25)
        after_info = get_now_playing_info()
        after_spotify = next((p for p in after_info["players"] if p["app"] == "Spotify"), None)
        after_title = after_spotify["window_title"] if after_spotify else ""
        likely_playing = bool(after_spotify and after_spotify.get("likely_playing"))
        changed = bool(after_title and after_title != before_title)
        if likely_playing and changed:
            break

    verified_ok = bool(likely_playing and (changed or not before_title or before_title.lower().startswith("spotify")))

    return {
        "status": "ok" if verified_ok else "unverified",
        "query": clean_query,
        "before_title": before_title,
        "now_playing": after_title or "(не определено)",
        "likely_playing": likely_playing,
        "verified_changed": changed,
        "hint": (
            "Если verified_changed=false или now_playing не совпадает с запросом — "
            "НЕ ври что трек включился; вызови look_at_screen() чтобы увидеть экран Spotify и кликнуть нужный трек."
        ),
    }
