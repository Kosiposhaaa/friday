"""Direct zero-focus background bridges for desktop music players.

Supports:
- Yandex Music Desktop (Electron Chrome DevTools Protocol on 127.0.0.1:9225)
- YouTube Music Desktop / Pear Desktop (REST API server on 127.0.0.1:26538)
- AIMP Desktop (Win32 WM_AIMP_COMMAND / WM_AIMP_PROPERTY IPC)
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from websockets.sync.client import connect as ws_connect

from friday.network import build_clean_subprocess_env

_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_HTTP_TIMEOUT = 0.4
_STATUS_CACHE_TTL = 3.0
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0)

WM_AIMP_COMMAND = 0x0475
WM_AIMP_PROPERTY = 0x0477
_AIMP_PROP_STATE = 0x04
_AIMP_COMMANDS: dict[str, int] = {
    "play": 15,
    "toggle": 16,
    "pause": 17,
    "stop": 18,
    "next": 19,
    "prev": 20,
}

_cache_lock = threading.Lock()
_bridge_cache: dict[str, tuple[float, Any]] = {}


def _yandex_cdp_port() -> int:
    try:
        return int(os.environ.get("FRIDAY_YANDEX_CDP_PORT", "9225"))
    except ValueError:
        return 9225


def _ytm_desktop_port() -> int:
    try:
        return int(os.environ.get("FRIDAY_YTM_DESKTOP_PORT", "26538"))
    except ValueError:
        return 26538


def _cache_get(key: str, *, use_cache: bool = True) -> tuple[bool, Any]:
    if not use_cache:
        return False, None
    now = time.monotonic()
    with _cache_lock:
        entry = _bridge_cache.get(key)
        if entry and (now - entry[0]) < _STATUS_CACHE_TTL:
            return True, entry[1]
    return False, None


def _cache_set(key: str, value: Any) -> Any:
    with _cache_lock:
        _bridge_cache[key] = (time.monotonic(), value)
    return value


def invalidate_bridge_cache() -> None:
    """Clear short-lived connection/status caches after player mutations."""
    with _cache_lock:
        _bridge_cache.clear()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = _HTTP_TIMEOUT,
) -> tuple[bool, Any]:
    req_headers = dict(headers or {})
    data_bytes: bytes | None = None
    if payload is not None:
        data_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif method.upper() == "POST":
        data_bytes = b""

    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return True, {}
            try:
                return True, json.loads(raw)
            except json.JSONDecodeError:
                return True, {"raw": raw}
    except urllib.error.HTTPError as exc:
        return False, {"error": f"HTTP {exc.code}"}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, {"error": str(exc)}


# ---------------------------------------------------------------------------
# Yandex Music Desktop (Electron CDP)
# ---------------------------------------------------------------------------

def find_yandex_music_exe() -> str | None:
    """Locate Yandex Music Desktop executable on Windows."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", "")
    prog_x86 = os.environ.get("ProgramFiles(x86)", "")
    candidates = [
        Path(local_app) / "Programs" / "YandexMusic" / "Яндекс Музыка.exe",
        Path(local_app) / "Programs" / "YandexMusic" / "Yandex Music.exe",
        Path(local_app) / "Yandex" / "YandexMusic" / "Яндекс Музыка.exe",
        Path(prog_files) / "YandexMusic" / "Яндекс Музыка.exe",
        Path(prog_x86) / "YandexMusic" / "Яндекс Музыка.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    for binary in ("Яндекс Музыка.exe", "Yandex Music.exe", "yandexmusic"):
        found = shutil.which(binary)
        if found:
            return found
    return None


def _list_yandex_cdp_targets(*, timeout: float = _HTTP_TIMEOUT) -> list[dict[str, Any]]:
    port = _yandex_cdp_port()
    ok, data = _http_json(f"http://127.0.0.1:{port}/json/list", timeout=timeout)
    if not ok or not isinstance(data, list):
        return []
    return [t for t in data if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


def _pick_yandex_cdp_target(targets: list[dict[str, Any]]) -> dict[str, Any] | None:
    for tgt in targets:
        url = str(tgt.get("url") or "").lower()
        if "music.yandex" in url or url.startswith("music://"):
            return tgt
    for tgt in targets:
        url = str(tgt.get("url") or "").lower()
        if not url.startswith("devtools://"):
            return tgt
    return targets[0] if targets else None


def is_yandex_cdp_connected(*, use_cache: bool = True) -> bool:
    """Return True if Yandex Music Desktop exposes an active CDP target."""
    hit, cached = _cache_get("yandex_cdp_connected", use_cache=use_cache)
    if hit:
        return bool(cached)
    connected = bool(_list_yandex_cdp_targets())
    return bool(_cache_set("yandex_cdp_connected", connected))


def launch_yandex_music_with_cdp(*, restart_if_running: bool = True) -> dict[str, Any]:
    """Launch Yandex Music Desktop with Electron remote debugging port enabled."""
    port = _yandex_cdp_port()
    if is_yandex_cdp_connected(use_cache=False):
        return {
            "status": "ok",
            "already_connected": True,
            "port": port,
            "message": f"Яндекс Музыка уже подключена по CDP (порт {port}).",
        }

    exe = find_yandex_music_exe()
    if not exe:
        return {"error": "Яндекс Музыка Desktop не найдена на ПК."}

    if sys.platform == "win32" and restart_if_running:
        exe_name = Path(exe).name
        for proc_name in {exe_name, "Яндекс Музыка.exe", "Yandex Music.exe"}:
            try:
                subprocess.run(
                    ["taskkill", "/IM", proc_name, "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=_CREATE_NO_WINDOW,
                    timeout=2.0,
                )
            except Exception:
                pass
        time.sleep(0.5)

    try:
        subprocess.Popen(
            [exe, f"--remote-debugging-port={port}"],
            env=build_clean_subprocess_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW | _DETACHED_PROCESS,
        )
    except OSError as exc:
        return {"error": f"Не удалось запустить Яндекс Музыку: {exc}"}

    deadline = time.monotonic() + 4.5
    while time.monotonic() < deadline:
        if _list_yandex_cdp_targets(timeout=0.35):
            invalidate_bridge_cache()
            return {
                "status": "ok",
                "port": port,
                "exe": exe,
                "message": f"Яндекс Музыка запущена с CDP на порту {port}.",
            }
        time.sleep(0.35)

    invalidate_bridge_cache()
    return {
        "status": "pending",
        "port": port,
        "exe": exe,
        "message": f"Яндекс Музыка запускается (порт CDP {port}). Проверьте подключение через пару секунд.",
    }


def yandex_cdp_eval(js_expr: str, *, timeout: float = 2.5) -> Any:
    """Evaluate a JavaScript expression inside Yandex Music Desktop via CDP."""
    targets = _list_yandex_cdp_targets(timeout=_HTTP_TIMEOUT)
    target = _pick_yandex_cdp_target(targets)
    if not target:
        return None
    ws_url = str(target["webSocketDebuggerUrl"])
    payload = {
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {
            "expression": js_expr,
            "returnByValue": True,
            "awaitPromise": True,
        },
    }
    try:
        with ws_connect(ws_url, proxy=None, open_timeout=1.5, close_timeout=1.0) as ws:
            ws.send(json.dumps(payload))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                raw = ws.recv(timeout=max(0.2, deadline - time.monotonic()))
                msg = json.loads(raw)
                if msg.get("id") == 1:
                    result = (msg.get("result") or {}).get("result") or {}
                    return result.get("value")
    except Exception:
        return None
    return None


_YANDEX_NOW_PLAYING_JS = r"""
(() => {
  const txt = (selList) => {
    for (const s of selList) {
      const el = document.querySelector(s);
      const t = (el && el.textContent || "").trim();
      if (t) return t;
    }
    return "";
  };
  const ms = navigator.mediaSession || {};
  const meta = ms.metadata || {};
  const title = (meta.title || "").trim() || txt([
    '[data-test-id="TRACK_TITLE"]',
    '[class*="Meta_title"]',
    '[class*="PlayerBarDesktop"] a[href*="/track/"]',
  ]);
  const artist = (meta.artist || "").trim() || txt([
    '[data-test-id="SEPARATED_ARTISTS_LIST"]',
    '[class*="Meta_artists"]',
    '[class*="PlayerBarDesktop"] a[href*="/artist/"]',
  ]);
  const album = (meta.album || "").trim();
  const hasPauseBtn = !!document.querySelector('[data-test-id="PAUSE_BUTTON"], button[aria-label*="Пауза" i], button[aria-label*="Pause" i]');
  const hasPlayBtn = !!document.querySelector('[data-test-id="PLAY_BUTTON"], button[aria-label*="Воспроизвести" i], button[aria-label*="Play" i]');
  const audio = document.querySelector("audio");
  let isPlaying = false;
  if (ms.playbackState === "playing") isPlaying = true;
  else if (ms.playbackState === "paused") isPlaying = false;
  else if (hasPauseBtn && !hasPlayBtn) isPlaying = true;
  else if (audio) isPlaying = !audio.paused;
  return { title, artist, album, is_playing: isPlaying };
})()
""".strip()


def yandex_desktop_now_playing(*, use_cache: bool = True) -> dict[str, Any] | None:
    """Read current track state directly from Yandex Music Desktop over CDP."""
    hit, cached = _cache_get("yandex_now_playing", use_cache=use_cache)
    if hit:
        return dict(cached) if isinstance(cached, dict) else None

    if not is_yandex_cdp_connected(use_cache=use_cache):
        return _cache_set("yandex_now_playing", None)

    data = yandex_cdp_eval(_YANDEX_NOW_PLAYING_JS)
    if not isinstance(data, dict) or not (data.get("title") or data.get("artist")):
        return _cache_set("yandex_now_playing", None)

    info = {
        "title": str(data.get("title") or "").strip(),
        "artist": str(data.get("artist") or "").strip(),
        "album": str(data.get("album") or "").strip(),
        "is_playing": bool(data.get("is_playing", False)),
        "provider": "yandex_music",
        "provider_label": "Яндекс Музыка",
        "source": "yandex_desktop_cdp",
        "source_label": "Яндекс Музыка (Desktop)",
        "can_play_pause": True,
        "can_next": True,
        "can_prev": True,
        "can_like": True,
    }
    return dict(_cache_set("yandex_now_playing", info))


def yandex_desktop_control(action: str) -> dict[str, Any]:
    """Send background playback control directly to Yandex Music Desktop via CDP."""
    act = (action or "toggle").strip().lower()
    if not is_yandex_cdp_connected(use_cache=False):
        return {"error": "Яндекс Музыка Desktop не подключена по CDP."}

    js = f"""
(() => {{
  const act = {json.dumps(act)};
  const clickAny = (sels) => {{
    for (const s of sels) {{
      const el = document.querySelector(s);
      if (el) {{ el.click(); return true; }}
    }}
    return false;
  }};
  if (act === "play") {{
    if (clickAny(['[data-test-id="PLAY_BUTTON"]', 'button[aria-label*="Воспроизвести" i]', 'button[aria-label*="Play" i]'])) return {{ ok: true }};
    const a = document.querySelector("audio");
    if (a && a.paused) {{ a.play(); return {{ ok: true }}; }}
  }} else if (act === "pause") {{
    if (clickAny(['[data-test-id="PAUSE_BUTTON"]', 'button[aria-label*="Пауза" i]', 'button[aria-label*="Pause" i]'])) return {{ ok: true }};
    const a = document.querySelector("audio");
    if (a && !a.paused) {{ a.pause(); return {{ ok: true }}; }}
  }} else if (act === "toggle") {{
    if (clickAny([
      '[data-test-id="PAUSE_BUTTON"]',
      '[data-test-id="PLAY_BUTTON"]',
      '[class*="PlayerBarDesktop"] button[aria-label*="Пауз" i]',
      '[class*="PlayerBarDesktop"] button[aria-label*="Воспроизвед" i]',
      'button[aria-label*="Play" i]',
      'button[aria-label*="Pause" i]',
    ])) return {{ ok: true }};
    const a = document.querySelector("audio");
    if (a) {{ if (a.paused) a.play(); else a.pause(); return {{ ok: true }}; }}
  }} else if (act === "next") {{
    if (clickAny(['[data-test-id="NEXT_TRACK_BUTTON"]', 'button[aria-label*="Следующ" i]', 'button[aria-label*="Next" i]'])) return {{ ok: true }};
  }} else if (act === "prev") {{
    if (clickAny(['[data-test-id="PREVIOUS_TRACK_BUTTON"]', 'button[aria-label*="Предыдущ" i]', 'button[aria-label*="Previous" i]'])) return {{ ok: true }};
  }} else if (act === "like") {{
    if (clickAny(['[data-test-id="LIKE_BUTTON"]', '[class*="PlayerBarDesktop"] button[aria-label*="Нравится" i]', 'button[aria-label*="Like" i]'])) return {{ ok: true }};
  }} else if (act === "dislike") {{
    if (clickAny(['[data-test-id="DISLIKE_BUTTON"]', 'button[aria-label*="Не нравится" i]', 'button[aria-label*="Не рекомендовать" i]'])) return {{ ok: true }};
  }} else if (act === "mute") {{
    if (clickAny(['[data-test-id="MUTE_BUTTON"]', 'button[aria-label*="Выключить звук" i]', 'button[aria-label*="Mute" i]'])) return {{ ok: true }};
    const a = document.querySelector("audio");
    if (a) {{ a.muted = !a.muted; return {{ ok: true }}; }}
  }} else if (act === "volume_up" || act === "volume_down") {{
    const a = document.querySelector("audio");
    if (a) {{
      const delta = act === "volume_up" ? 0.1 : -0.1;
      a.volume = Math.max(0, Math.min(1, Number(a.volume || 0.7) + delta));
      return {{ ok: true, volume: Math.round(a.volume * 100) }};
    }}
  }}
  return {{ ok: false, error: "Кнопка управления не найдена в интерфейсе Яндекс Музыки." }};
}})()
""".strip()
    res = yandex_cdp_eval(js)
    invalidate_bridge_cache()
    if isinstance(res, dict) and res.get("ok"):
        out: dict[str, Any] = {
            "status": "ok",
            "action": act,
            "provider": "yandex_music",
            "provider_label": "Яндекс Музыка",
            "source": "yandex_desktop_cdp",
        }
        if "volume" in res:
            out["volume"] = res["volume"]
        return out
    return {"error": (res or {}).get("error") or "Не удалось выполнить команду в Яндекс Музыке Desktop."}


def yandex_desktop_play(query: str) -> dict[str, Any]:
    """Search and play a track inside Yandex Music Desktop via CDP."""
    q = (query or "").strip()
    if not is_yandex_cdp_connected(use_cache=False):
        return {"error": "Яндекс Музыка Desktop не подключена по CDP."}
    if not q:
        return yandex_desktop_control("play")

    search_js = f"""
(() => {{
  const q = {json.dumps(q)};
  const input = document.querySelector('[data-test-id="SEARCH_INPUT"], input[type="search"], input[placeholder*="Поиск" i]');
  if (input) {{
    input.focus();
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
    if (setter) setter.call(input, q);
    else input.value = q;
    input.dispatchEvent(new Event('input', {{ bubbles: true }}));
    input.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }}));
    return {{ navigated: false, submitted: true }};
  }}
  window.location.href = 'https://music.yandex.ru/search?text=' + encodeURIComponent(q);
  return {{ navigated: true, submitted: true }};
}})()
""".strip()
    nav_res = yandex_cdp_eval(search_js)
    if not isinstance(nav_res, dict) or not nav_res.get("submitted"):
        return {"error": "Не удалось отправить поисковый запрос в Яндекс Музыку Desktop."}

    time.sleep(1.3 if nav_res.get("navigated") else 0.9)
    play_js = r"""
(() => {
  const sels = [
    '[data-test-id="BEST_RESULTS"] [data-test-id="PLAY_BUTTON"]',
    '[data-test-id="SEARCH_RESULTS"] [data-test-id="PLAY_BUTTON"]',
    '[data-test-id="TRACK_LIST"] [data-test-id="PLAY_BUTTON"]',
    'main button[aria-label*="Воспроизвести" i]',
    'main button[aria-label*="Play" i]',
  ];
  for (const s of sels) {
    const btn = document.querySelector(s);
    if (btn) { btn.click(); return { ok: true, selector: s }; }
  }
  return { ok: false };
})()
""".strip()
    play_res = yandex_cdp_eval(play_js)
    invalidate_bridge_cache()
    if isinstance(play_res, dict) and play_res.get("ok"):
        return {
            "status": "ok",
            "provider": "yandex_music",
            "provider_label": "Яндекс Музыка",
            "source": "yandex_desktop_cdp",
            "query": q,
            "matched": q,
            "clicked": True,
        }
    return {
        "status": "ok",
        "provider": "yandex_music",
        "provider_label": "Яндекс Музыка",
        "source": "yandex_desktop_cdp",
        "query": q,
        "clicked": False,
        "message": f"Открыла поиск «{q}» в Яндекс Музыке Desktop.",
    }


# ---------------------------------------------------------------------------
# YouTube Music Desktop (th-ch/youtube-music / Pear Desktop API server)
# ---------------------------------------------------------------------------

def _ytm_headers() -> dict[str, str]:
    token = os.environ.get("FRIDAY_YTM_DESKTOP_TOKEN", "").strip()
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _ytm_base_url() -> str:
    return f"http://127.0.0.1:{_ytm_desktop_port()}"


def is_ytm_desktop_connected(*, use_cache: bool = True) -> bool:
    """Return True if YouTube Music Desktop API server responds on 127.0.0.1."""
    hit, cached = _cache_get("ytm_desktop_connected", use_cache=use_cache)
    if hit:
        return bool(cached)
    ok, data = _http_json(f"{_ytm_base_url()}/api/v1/song", headers=_ytm_headers())
    connected = bool(ok and isinstance(data, dict))
    return bool(_cache_set("ytm_desktop_connected", connected))


def ytm_desktop_now_playing(*, use_cache: bool = True) -> dict[str, Any] | None:
    """Read current song metadata from YouTube Music Desktop API server."""
    hit, cached = _cache_get("ytm_now_playing", use_cache=use_cache)
    if hit:
        return dict(cached) if isinstance(cached, dict) else None

    ok, data = _http_json(f"{_ytm_base_url()}/api/v1/song", headers=_ytm_headers())
    if not ok or not isinstance(data, dict):
        return _cache_set("ytm_now_playing", None)

    title = str(data.get("title") or "").strip()
    artist = str(data.get("artist") or data.get("author") or "").strip()
    if not title and not artist:
        return _cache_set("ytm_now_playing", None)

    info = {
        "title": title,
        "artist": artist,
        "album": str(data.get("album") or "").strip(),
        "is_playing": not bool(data.get("isPaused", True)),
        "provider": "youtube_music",
        "provider_label": "YouTube Music",
        "source": "ytm_desktop_api",
        "source_label": "YouTube Music (Desktop)",
        "can_play_pause": True,
        "can_next": True,
        "can_prev": True,
        "can_like": True,
    }
    return dict(_cache_set("ytm_now_playing", info))


_YTM_ACTION_ENDPOINTS: dict[str, str] = {
    "play": "/api/v1/play",
    "pause": "/api/v1/pause",
    "toggle": "/api/v1/toggle-play",
    "next": "/api/v1/next",
    "prev": "/api/v1/previous",
    "like": "/api/v1/like",
    "dislike": "/api/v1/dislike",
    "mute": "/api/v1/toggle-mute",
}


def ytm_desktop_control(action: str) -> dict[str, Any]:
    """Send background playback command to YouTube Music Desktop API."""
    act = (action or "toggle").strip().lower()
    base = _ytm_base_url()
    hdrs = _ytm_headers()

    if act in ("volume_up", "volume_down"):
        ok_get, vol_data = _http_json(f"{base}/api/v1/volume", headers=hdrs)
        cur = 50
        if ok_get and isinstance(vol_data, dict):
            try:
                cur = int(vol_data.get("state", vol_data.get("volume", 50)))
            except (TypeError, ValueError):
                cur = 50
        new_vol = min(100, cur + 10) if act == "volume_up" else max(0, cur - 10)
        ok_set, res = _http_json(
            f"{base}/api/v1/volume",
            method="POST",
            payload={"volume": new_vol},
            headers=hdrs,
        )
        invalidate_bridge_cache()
        if ok_set:
            return {
                "status": "ok",
                "action": act,
                "volume": new_vol,
                "provider": "youtube_music",
                "provider_label": "YouTube Music",
                "source": "ytm_desktop_api",
            }
        return {"error": (res or {}).get("error") or "Ошибка изменения громкости YouTube Music Desktop."}

    endpoint = _YTM_ACTION_ENDPOINTS.get(act)
    if not endpoint:
        return {"error": f"Действие '{act}' не поддерживается YouTube Music Desktop API."}

    ok, res = _http_json(f"{base}{endpoint}", method="POST", headers=hdrs)
    invalidate_bridge_cache()
    if not ok:
        return {"error": (res or {}).get("error") or "YouTube Music Desktop не ответил."}
    return {
        "status": "ok",
        "action": act,
        "provider": "youtube_music",
        "provider_label": "YouTube Music",
        "source": "ytm_desktop_api",
    }


def _extract_ytm_video_id(node: Any) -> str | None:
    if isinstance(node, dict):
        vid = node.get("videoId")
        if isinstance(vid, str) and vid.strip():
            return vid.strip()
        for val in node.values():
            found = _extract_ytm_video_id(val)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _extract_ytm_video_id(item)
            if found:
                return found
    return None


def ytm_desktop_play(query: str) -> dict[str, Any]:
    """Search and queue/play a track in YouTube Music Desktop via REST API."""
    q = (query or "").strip()
    if not q:
        return ytm_desktop_control("play")

    base = _ytm_base_url()
    hdrs = _ytm_headers()
    ok, res = _http_json(
        f"{base}/api/v1/search",
        method="POST",
        payload={"query": q},
        headers=hdrs,
        timeout=2.5,
    )
    if not ok:
        return {"error": (res or {}).get("error") or "YouTube Music Desktop не ответил на поиск."}

    vid = _extract_ytm_video_id(res)
    if not vid:
        return {"error": f"Не удалось найти «{q}» в YouTube Music Desktop."}

    ok_q, q_res = _http_json(
        f"{base}/api/v1/queue",
        method="POST",
        payload={"videoId": vid, "insertPosition": "INSERT_AFTER_CURRENT_VIDEO"},
        headers=hdrs,
        timeout=1.5,
    )
    if not ok_q:
        return {"error": (q_res or {}).get("error") or "Не удалось добавить трек в очередь YouTube Music Desktop."}

    # Jump to inserted track & start playback
    _http_json(f"{base}/api/v1/next", method="POST", headers=hdrs)
    _http_json(f"{base}/api/v1/play", method="POST", headers=hdrs)
    invalidate_bridge_cache()
    return {
        "status": "ok",
        "provider": "youtube_music",
        "provider_label": "YouTube Music",
        "source": "ytm_desktop_api",
        "query": q,
        "matched": q,
        "video_id": vid,
    }


# ---------------------------------------------------------------------------
# AIMP Desktop (Win32 WM_AIMP_COMMAND IPC)
# ---------------------------------------------------------------------------

_user32_lib: Any = None


def _get_user32() -> Any:
    global _user32_lib
    if _user32_lib is None and sys.platform == "win32":
        _user32_lib = ctypes.WinDLL("user32", use_last_error=True)
    return _user32_lib


def _find_aimp_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    try:
        user32 = _get_user32()
        return int(user32.FindWindowW("AIMP2_RemoteInfo", None) or 0) if user32 else 0
    except Exception:
        return 0


def _read_aimp_window_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        user32 = _get_user32()
        if not user32:
            return ""
        hwnd = int(user32.FindWindowW("TAIMPMainForm", None) or 0)
        if not hwnd:
            return ""
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


def is_aimp_running() -> bool:
    """Return True if AIMP RemoteInfo IPC window exists."""
    return _find_aimp_hwnd() != 0


def aimp_now_playing() -> dict[str, Any] | None:
    """Read current AIMP playback status and track title via Win32 IPC."""
    hwnd = _find_aimp_hwnd()
    if not hwnd or sys.platform != "win32":
        return None

    is_playing = False
    try:
        user32 = _get_user32()
        state_res = ctypes.c_size_t(0)
        ok = user32.SendMessageTimeoutW(
            hwnd,
            WM_AIMP_PROPERTY,
            (_AIMP_PROP_STATE << 16),
            0,
            0x0002,  # SMTO_ABORTIFHUNG
            300,
            ctypes.byref(state_res),
        )
        if ok:
            is_playing = int(state_res.value) == 2
    except Exception:
        pass

    raw_title = _read_aimp_window_title()
    clean = raw_title[:-7].strip() if raw_title.endswith(" - AIMP") else raw_title
    if not clean or clean.upper() == "AIMP":
        if not is_playing:
            return None
        clean = "AIMP"

    artist = ""
    title = clean
    for sep in (" — ", " - "):
        if sep in clean:
            left, right = clean.split(sep, 1)
            artist, title = left.strip(), right.strip()
            break

    return {
        "title": title,
        "artist": artist,
        "album": "",
        "is_playing": is_playing,
        "provider": "aimp",
        "provider_label": "AIMP",
        "source": "aimp_ipc",
        "source_label": "AIMP (Desktop)",
        "can_play_pause": True,
        "can_next": True,
        "can_prev": True,
        "can_like": False,
    }


def aimp_control(action: str) -> dict[str, Any]:
    """Control AIMP Desktop in background via WM_AIMP_COMMAND."""
    act = (action or "toggle").strip().lower()
    hwnd = _find_aimp_hwnd()
    if not hwnd or sys.platform != "win32":
        return {"error": "AIMP не запущен."}

    cmd = _AIMP_COMMANDS.get(act)
    if cmd is None:
        return {"error": f"Действие '{act}' не поддерживается AIMP IPC."}

    try:
        user32 = _get_user32()
        res = ctypes.c_size_t(0)
        ok = user32.SendMessageTimeoutW(
            hwnd,
            WM_AIMP_COMMAND,
            cmd,
            0,
            0x0002,  # SMTO_ABORTIFHUNG
            300,
            ctypes.byref(res),
        )
        invalidate_bridge_cache()
        if not ok:
            return {"error": "AIMP не ответил на IPC-команду."}
        return {
            "status": "ok",
            "action": act,
            "provider": "aimp",
            "provider_label": "AIMP",
            "source": "aimp_ipc",
        }
    except Exception as exc:
        return {"error": f"Ошибка AIMP IPC: {exc}"}


# ---------------------------------------------------------------------------
# Aggregated Status & Discovery
# ---------------------------------------------------------------------------

def desktop_bridge_now_playing(*, use_cache: bool = True) -> list[dict[str, Any]]:
    """Collect now-playing snapshots from active desktop music bridges."""
    players: list[dict[str, Any]] = []
    for reader in (yandex_desktop_now_playing, ytm_desktop_now_playing):
        try:
            item = reader(use_cache=use_cache)
            if item:
                players.append(item)
        except Exception:
            pass
    try:
        aimp_item = aimp_now_playing()
        if aimp_item:
            players.append(aimp_item)
    except Exception:
        pass
    return players


def get_desktop_music_bridges_status(*, use_cache: bool = True) -> dict[str, Any]:
    """Return connection and availability status for desktop music bridges."""
    hit, cached = _cache_get("desktop_bridges_status", use_cache=use_cache)
    if hit and isinstance(cached, dict):
        return dict(cached)

    status = {
        "yandex_cdp": {
            "connected": is_yandex_cdp_connected(use_cache=use_cache),
            "installed": find_yandex_music_exe() is not None,
            "port": _yandex_cdp_port(),
            "label": "Яндекс Музыка (Desktop CDP)",
        },
        "ytm_desktop": {
            "connected": is_ytm_desktop_connected(use_cache=use_cache),
            "port": _ytm_desktop_port(),
            "label": "YouTube Music (Desktop API)",
        },
        "aimp": {
            "connected": is_aimp_running(),
            "label": "AIMP (Desktop IPC)",
        },
    }
    return dict(_cache_set("desktop_bridges_status", status))
