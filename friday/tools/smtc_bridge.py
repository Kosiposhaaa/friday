"""Native Windows 10/11 SMTC (GlobalSystemMediaTransportControls) bridge without extra pip deps."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from typing import Any

from friday.config import get_music_priority
from friday.core.bg_pool import submit_bg

_CACHE_LOCK = threading.Lock()
_CACHE_TS: float = 0.0
_CACHE_TTL_SEC: float = 1.5
_CACHE_DATA: list[dict[str, Any]] = []
_REFRESH_IN_FLIGHT: bool = False

_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_SMTC_PRELUDE = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
[void][Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function AwaitWinRT($op, $resultType) {
  $m = $asTask.MakeGenericMethod($resultType)
  $netTask = $m.Invoke($null, @($op))
  $netTask.Wait(1800) | Out-Null
  $netTask.Result
}
$mgr = AwaitWinRT ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
$cur = $mgr.GetCurrentSession()
$sessions = $mgr.GetSessions()
"""

_SMTC_LIST_SCRIPT = _SMTC_PRELUDE + r"""
$out = @()
foreach ($s in $sessions) {
  try {
    $pb = $s.GetPlaybackInfo()
    $st = [string]$pb.PlaybackStatus
    $pr = $null
    try {
      $pr = AwaitWinRT ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
    } catch {}
    $out += [pscustomobject]@{
      app_id = [string]$s.SourceAppUserModelId
      status = $st
      is_playing = ($st -eq 'Playing')
      artist = if ($pr -and $pr.Artist) { [string]$pr.Artist } else { '' }
      title = if ($pr -and $pr.Title) { [string]$pr.Title } else { '' }
      current = [bool]($cur -and $s.SourceAppUserModelId -eq $cur.SourceAppUserModelId)
    }
  } catch {}
}
if ($out.Count -eq 0) {
  '[]'
} else {
  $out | ConvertTo-Json -Compress
}
"""


def _classify_smtc_app(app_id: str) -> tuple[str, str]:
    """Map Windows SourceAppUserModelId to normalized (provider_id, display_label)."""
    low = (app_id or "").strip().lower()
    if not low:
        return ("system", "Плеер")
    if "spotify" in low:
        return ("spotify", "Spotify")
    if "yandex" in low:
        return ("yandex_music", "Яндекс Музыка")
    if any(b in low for b in ("brave", "chrome", "msedge", "firefox", "opera", "vivaldi")):
        return ("browser", "Браузер")
    if "vlc" in low:
        return ("system", "VLC")
    if "aimp" in low:
        return ("system", "AIMP")
    if "foobar" in low:
        return ("system", "foobar2000")
    if "musicbee" in low:
        return ("system", "MusicBee")
    if "applemusic" in low or "itunes" in low:
        return ("system", "Apple Music")
    if "telegram" in low or "ayugram" in low:
        return ("system", "Telegram")
    stem = app_id.strip().rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    if "!" in stem:
        stem = stem.split("!", 1)[0]
    if stem.lower().endswith(".exe"):
        stem = stem[:-4]
    return ("system", stem or "Плеер")


def _run_ps(script: str, timeout: float = 2.6) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NoLogo", "-Command", "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATION_FLAGS,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def invalidate_smtc_cache() -> None:
    """Clear cached SMTC sessions snapshot."""
    global _CACHE_TS
    with _CACHE_LOCK:
        _CACHE_TS = 0.0


def _fetch_smtc_sessions_uncached() -> list[dict[str, Any]] | None:
    """Execute Windows SMTC PowerShell query and parse active sessions."""
    try:
        rc, out, _ = _run_ps(_SMTC_LIST_SCRIPT, timeout=2.6)
        if rc != 0 or not out:
            return None
        parsed = json.loads(out)
    except Exception:
        return None

    raw_items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    sessions: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        app_id = str(item.get("app_id") or "").strip()
        provider, app_label = _classify_smtc_app(app_id)
        sessions.append(
            {
                "app_id": app_id,
                "provider": provider,
                "app_label": app_label,
                "status": str(item.get("status") or ""),
                "is_playing": bool(item.get("is_playing")),
                "artist": str(item.get("artist") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "current": bool(item.get("current")),
            }
        )
    return sessions


def _refresh_smtc_cache_sync() -> list[dict[str, Any]]:
    """Refresh cached SMTC sessions synchronously and clear in-flight flag."""
    global _CACHE_TS, _CACHE_DATA, _REFRESH_IN_FLIGHT
    try:
        sessions = _fetch_smtc_sessions_uncached()
        if sessions is None:
            return []
        with _CACHE_LOCK:
            _CACHE_DATA = [dict(item) for item in sessions]
            _CACHE_TS = time.monotonic()
        return sessions
    finally:
        with _CACHE_LOCK:
            _REFRESH_IN_FLIGHT = False


def list_smtc_sessions(use_cache: bool = True, allow_blocking: bool = True) -> list[dict[str, Any]]:
    """Return active Windows SMTC media sessions with playback status and metadata."""
    global _REFRESH_IN_FLIGHT
    now = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            if (now - _CACHE_TS) < _CACHE_TTL_SEC:
                return [dict(item) for item in _CACHE_DATA]
            if not allow_blocking:
                snapshot = [dict(item) for item in _CACHE_DATA]
                if not _REFRESH_IN_FLIGHT:
                    _REFRESH_IN_FLIGHT = True
                    if submit_bg("smtc-refresh", _refresh_smtc_cache_sync) is None:
                        _REFRESH_IN_FLIGHT = False
                return snapshot

    return _refresh_smtc_cache_sync()


def _pick_target_session(
    sessions: list[dict[str, Any]],
    action: str,
    target_provider: str = "",
    priority: list[str] | None = None,
) -> dict[str, Any] | None:
    if not sessions:
        return None
    tgt = (target_provider or "").strip().lower()
    if tgt:
        for s in sessions:
            if s.get("provider") == tgt or tgt in str(s.get("app_id") or "").lower():
                return s
        return None

    playing = [s for s in sessions if s.get("is_playing")]
    if action == "pause":
        if playing:
            return playing[0]
        return next((s for s in sessions if s.get("current")), sessions[0])

    if playing:
        return playing[0]

    order = priority if priority is not None else get_music_priority()
    for prov in order:
        for s in sessions:
            if s.get("provider") == prov:
                return s
    return next((s for s in sessions if s.get("current")), sessions[0])


_WINRT_METHODS: dict[str, str] = {
    "play": "TryPlayAsync",
    "pause": "TryPauseAsync",
    "toggle": "TryTogglePlayPauseAsync",
    "play_pause": "TryTogglePlayPauseAsync",
    "next": "TrySkipNextAsync",
    "prev": "TrySkipPreviousAsync",
    "previous": "TrySkipPreviousAsync",
    "stop": "TryStopAsync",
}


def smtc_control(
    action: str,
    target_provider: str = "",
    priority: list[str] | None = None,
) -> dict[str, Any]:
    """Send background SMTC transport command directly to a Windows media session."""
    act = (action or "").strip().lower()
    method = _WINRT_METHODS.get(act)
    if not method:
        return {"error": f"Неизвестная SMTC-команда: {action}"}

    sessions = list_smtc_sessions(use_cache=False)
    target = _pick_target_session(sessions, act, target_provider=target_provider, priority=priority)
    if not target:
        return {"error": "Нет активных медиа-сессий Windows (SMTC)."}

    target_app_id = str(target.get("app_id") or "")
    target_app_json = json.dumps(target_app_id, ensure_ascii=False)
    script = (
        _SMTC_PRELUDE
        + f"\n$targetId = {target_app_json}\n"
        + f"$methodName = '{method}'\n"
        + r"""
$target = $sessions | Where-Object { $_.SourceAppUserModelId -eq $targetId } | Select-Object -First 1
if (-not $target) {
  '{"ok":false,"error":"Сессия не найдена"}'
  exit 0
}
$ok = $false
try {
  $op = $target.$methodName.Invoke()
  $ok = [bool](AwaitWinRT $op ([bool]))
} catch {
  $ok = $false
}
[pscustomobject]@{ ok = $ok; app_id = [string]$target.SourceAppUserModelId } | ConvertTo-Json -Compress
"""
    )

    try:
        rc, out, err = _run_ps(script, timeout=2.8)
        invalidate_smtc_cache()
        if rc != 0 or not out:
            return {"error": err or "Ошибка вызова SMTC."}
        res = json.loads(out)
        if not res.get("ok"):
            return {"error": str(res.get("error") or f"Плеер {target['app_label']} не принял команду {act}.")}
        return {
            "status": "ok",
            "source": "smtc",
            "action": act,
            "app_id": target_app_id,
            "provider": target.get("provider") or "system",
            "app_label": target.get("app_label") or "Плеер",
            "title": target.get("title") or "",
            "artist": target.get("artist") or "",
        }
    except Exception as exc:
        return {"error": f"Ошибка SMTC: {exc}"}
