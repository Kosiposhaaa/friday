"""VIP Away auto-reply state machine, per-sender cooldown, and message batching."""

from __future__ import annotations

from collections.abc import Callable
import threading
import time
from typing import Any

_away_lock = threading.Lock()
_away_mode: bool = False
_away_since: float = 0.0
_away_reason: str = ""
_away_log: list[dict[str, Any]] = []
_away_reply_timestamps: dict[str, list[float]] = {}
_away_pending_batches: dict[str, dict[str, Any]] = {}


def is_ayugram_away_mode() -> bool:
    """Return True when Friday VIP Away auto-reply mode is active."""
    with _away_lock:
        return bool(_away_mode)


def get_ayugram_away_reason() -> str:
    """Return optional user-provided status/reason for Away Mode."""
    with _away_lock:
        return str(_away_reason or "")


def set_ayugram_away_reason(reason: str) -> str:
    """Update Away Mode status/reason without clearing existing report history."""
    global _away_reason
    with _away_lock:
        _away_reason = (reason or "").strip()[:140]
        return _away_reason


def _cancel_pending_batches_locked() -> None:
    for entry in _away_pending_batches.values():
        t = entry.get("timer")
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
    _away_pending_batches.clear()


def set_ayugram_away_mode(enabled: bool, reason: str = "") -> dict[str, Any]:
    """Enable or disable VIP Away auto-reply mode."""
    global _away_mode, _away_since, _away_reason
    with _away_lock:
        _away_mode = bool(enabled)
        if _away_mode:
            _away_since = time.time()
            _away_reason = (reason or "").strip()[:140]
            _away_log.clear()
            _away_reply_timestamps.clear()
            _cancel_pending_batches_locked()
        else:
            _away_reason = ""
            _cancel_pending_batches_locked()
        return {
            "away_mode": _away_mode,
            "since": _away_since,
            "reason": _away_reason,
            "replies_count": len(_away_log),
        }


def should_auto_reply_sender(
    sender_key: str,
    cooldown_sec: float = 4.0,
    max_per_hour: int = 50,
) -> bool:
    """Guard against reply storms / loops with cooldown + hourly per-sender cap in Away mode."""
    key = (sender_key or "").strip().lower()
    if not key:
        return False
    now = time.time()
    cutoff = now - 3600.0
    with _away_lock:
        if not _away_mode:
            return False
        hist = [ts for ts in _away_reply_timestamps.get(key, []) if ts >= cutoff]
        if hist and (now - hist[-1]) < max(0.0, float(cooldown_sec)):
            _away_reply_timestamps[key] = hist
            return False
        if len(hist) >= max(1, int(max_per_hour)):
            _away_reply_timestamps[key] = hist
            return False
        hist.append(now)
        _away_reply_timestamps[key] = hist
        return True


def enqueue_away_message(
    sender_key: str,
    text: str,
    payload: dict[str, Any],
    on_flush: Callable[[dict[str, Any], str], None],
    delay_sec: float = 2.8,
) -> None:
    """Buffer rapid consecutive incoming messages from one sender before generating a single reply."""
    key = (sender_key or "").strip().lower()
    clean = (text or "").strip()
    if not key or not clean:
        return

    def _flush() -> None:
        with _away_lock:
            if not _away_mode:
                _away_pending_batches.pop(key, None)
                return
            entry = _away_pending_batches.pop(key, None)
            if not entry:
                return
            combined = "\n".join(entry.get("texts") or []).strip()
            latest_payload = dict(entry.get("payload") or {})
        if combined:
            on_flush(latest_payload, combined)

    with _away_lock:
        if not _away_mode:
            return
        entry = _away_pending_batches.get(key)
        if entry is None:
            entry = {"texts": [], "payload": {}, "timer": None}
            _away_pending_batches[key] = entry
        old_timer = entry.get("timer")
        if old_timer is not None:
            try:
                old_timer.cancel()
            except Exception:
                pass
        entry["texts"].append(clean)
        entry["payload"] = dict(payload)
        timer = threading.Timer(max(0.01, float(delay_sec)), _flush)
        timer.daemon = True
        entry["timer"] = timer
        timer.start()


def record_away_reply(sender: str, account: str, incoming_text: str, reply_text: str) -> None:
    """Record an auto-reply sent while Away mode was active for the return summary."""
    with _away_lock:
        _away_log.append(
            {
                "ts": time.time(),
                "sender": (sender or "Контакт").strip(),
                "account": (account or "").strip(),
                "incoming": (incoming_text or "").strip()[:300],
                "reply": (reply_text or "").strip()[:400],
            }
        )
        if len(_away_log) > 50:
            del _away_log[:-50]


def peek_away_report() -> list[dict[str, Any]]:
    """Return a copy of sent VIP auto-replies WITHOUT clearing history."""
    with _away_lock:
        return [dict(item) for item in _away_log]


def pop_away_report() -> list[dict[str, Any]]:
    """Return and clear the list of VIP auto-replies sent during Away mode."""
    with _away_lock:
        items = [dict(item) for item in _away_log]
        _away_log.clear()
        return items
