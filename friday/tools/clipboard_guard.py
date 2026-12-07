"""Zero-token Windows Anti-Clipper guard: detects & reverts silent crypto/card clipboard hijacking."""

from __future__ import annotations

from collections import deque
import ctypes
import ctypes.wintypes
import re
import threading
import time
from typing import Any

import psutil

from friday.config import is_clipboard_guard_enabled, save_clipboard_guard_enabled
from friday.core.event_bus import (
    TOPIC_CLIPBOARD_HIJACK,
    TOPIC_NOTIFY_ALERT,
    emit,
)
from friday.tools.pc_controls import read_clipboard_text, write_clipboard_text
from friday.tools.win32_utils import load_win32_dll

_USER32 = load_win32_dll("user32")

_BTC_BECH32_RE = re.compile(r"^bc1[0-9a-z]{25,62}$", re.IGNORECASE)
_BTC_BASE58_RE = re.compile(r"^[13][a-km-zA-HJ-NP-Z1-9]{25,34}$")
_ETH_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_TRX_RE = re.compile(r"^T[1-9A-HJ-NP-Za-km-z]{33}$")
_TON_B64_RE = re.compile(r"^(?:UQ|EQ|kQ|0Q)[A-Za-z0-9_-]{46}$")
_TON_RAW_RE = re.compile(r"^-?[01]:[0-9a-fA-F]{64}$")
_LTC_RE = re.compile(r"^(?:ltc1[0-9a-z]{25,62}|[LM][a-km-zA-HJ-NP-Z1-9]{26,33})$", re.IGNORECASE)
_XMR_RE = re.compile(r"^[48][0-9AB][1-9A-HJ-NP-Za-km-z]{93}$")
_SOL_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
_CARD_RE = re.compile(r"^(?:\d[\s-]?){15,18}\d$")

_SECRET_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("gemini_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("groq_api_key", re.compile(r"\bgsk_[0-9A-Za-z]{20,}\b")),
    ("api_key", re.compile(r"\bsk-(?:proj-|ant-|or-v1-)?[0-9A-Za-z_-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("telegram_bot_token", re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")),
)

_KIND_LABELS_RU: dict[str, str] = {
    "btc": "BTC-кошелька",
    "eth": "ETH/EVM-кошелька",
    "trx": "TRON/USDT-кошелька",
    "ton": "TON-кошелька",
    "ltc": "LTC-кошелька",
    "xmr": "Monero-кошелька",
    "sol": "Solana-кошелька",
    "card": "номера карты",
}


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit():
        return False
    total = 0
    parity = len(digits) % 2
    for idx, ch in enumerate(digits):
        d = int(ch)
        if idx % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (total % 10) == 0


def classify_financial_token(text: str) -> tuple[str, str] | None:
    """Classify single-line clipboard text as a crypto address or Luhn-valid bank card."""
    raw = (text or "").strip()
    if not raw or len(raw) > 140 or "\n" in raw or "\r" in raw:
        return None

    if _BTC_BECH32_RE.fullmatch(raw):
        return ("btc", raw.lower())
    if _BTC_BASE58_RE.fullmatch(raw):
        return ("btc", raw)
    if _ETH_RE.fullmatch(raw):
        return ("eth", raw.lower())
    if _TRX_RE.fullmatch(raw):
        return ("trx", raw)
    if _TON_B64_RE.fullmatch(raw) or _TON_RAW_RE.fullmatch(raw):
        return ("ton", raw)
    if _LTC_RE.fullmatch(raw):
        norm = raw.lower() if raw.lower().startswith("ltc1") else raw
        return ("ltc", norm)
    if _XMR_RE.fullmatch(raw):
        return ("xmr", raw)
    if _SOL_RE.fullmatch(raw):
        has_upper = any("A" <= c <= "Z" for c in raw)
        has_lower = any("a" <= c <= "z" for c in raw)
        has_digit = any("0" <= c <= "9" for c in raw)
        if has_upper and has_lower and has_digit:
            return ("sol", raw)

    if _CARD_RE.fullmatch(raw):
        digits = re.sub(r"[\s-]+", "", raw)
        if 16 <= len(digits) <= 19 and digits[0] in {"2", "4", "5", "6"} and _luhn_valid(digits):
            return ("card", digits)

    return None


def mask_sensitive_token(kind: str, value: str) -> str:
    """Mask crypto wallet or card number so middle characters are never exposed."""
    clean = (value or "").strip()
    if kind == "card":
        digits = re.sub(r"\D+", "", clean)
        if len(digits) >= 8:
            return f"{digits[:4]} **** **** {digits[-4:]}"
        return "****"
    if len(clean) > 12:
        return f"{clean[:6]}...{clean[-4:]}"
    return "***"


def classify_clipboard_secret(text: str) -> tuple[str, str] | None:
    """Classify single-line clipboard text as a known API key / token secret, else None."""
    raw = (text or "").strip()
    if not raw or len(raw) > 256 or "\n" in raw or "\r" in raw:
        return None
    for kind, pat in _SECRET_TEXT_PATTERNS:
        m = pat.fullmatch(raw)
        if m:
            return (kind, m.group(0))
    return None


def redact_secrets_in_text(text: str) -> tuple[str, list[str]]:
    """Mask API keys, tokens, crypto wallets, and Luhn cards before exposing text to LLM/chat."""
    raw = str(text or "")
    if not raw.strip():
        return raw, []

    found: list[str] = []
    out = raw
    for kind, pat in _SECRET_TEXT_PATTERNS:

        def _repl(match: re.Match[str], secret_kind: str = kind) -> str:
            val = match.group(0)
            found.append(secret_kind)
            prefix = val[:4] if len(val) >= 10 else "***"
            suffix = val[-4:] if len(val) >= 10 else ""
            preview = f"{prefix}...{suffix}" if suffix else "***"
            return f"[СКРЫТО:{secret_kind} {preview}]"

        out = pat.sub(_repl, out)

    fin = classify_financial_token(out)
    if fin is not None:
        fin_kind, fin_val = fin
        found.append(fin_kind)
        out = f"[СКРЫТО:{fin_kind} {mask_sensitive_token(fin_kind, fin_val)}]"

    uniq = list(dict.fromkeys(found))
    return out, uniq


def _get_clipboard_sequence_number() -> int:
    try:
        return int(_USER32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def _get_window_pid(hwnd: int) -> int:
    if not hwnd:
        return 0
    try:
        pid = ctypes.wintypes.DWORD(0)
        _USER32.GetWindowThreadProcessId(ctypes.wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value or 0)
    except Exception:
        return 0


def _get_fg_and_owner_pids() -> tuple[int, int]:
    try:
        fg_hwnd = int(_USER32.GetForegroundWindow() or 0)
        owner_hwnd = int(_USER32.GetClipboardOwner() or 0)
        return _get_window_pid(fg_hwnd), _get_window_pid(owner_hwnd)
    except Exception:
        return 0, 0


def _resolve_process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        return str(psutil.Process(pid).name() or "")
    except Exception:
        return ""


class ClipboardGuard:
    """Monitors Windows clipboard sequence changes for silent crypto/card hijacking."""

    def __init__(
        self,
        *,
        poll_interval_sec: float = 0.15,
        bg_hijack_window_sec: float = 2.5,
        fg_hijack_window_sec: float = 0.45,
        alert_cooldown_sec: float = 4.0,
        auto_restore: bool = True,
    ) -> None:
        self.poll_interval_sec = max(0.05, float(poll_interval_sec))
        self.bg_hijack_window_sec = float(bg_hijack_window_sec)
        self.fg_hijack_window_sec = float(fg_hijack_window_sec)
        self.alert_cooldown_sec = float(alert_cooldown_sec)
        self.auto_restore = bool(auto_restore)

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_seq: int = -1
        # (kind, raw_text, norm_value, mono_ts, fg_pid)
        self._last_seen: tuple[str, str, str, float, int | None] | None = None
        # list of (text, expires_mono)
        self._self_writes: list[tuple[str, float]] = []
        self._blocked_count: int = 0
        self._alerts: deque[dict[str, Any]] = deque(maxlen=20)
        self._last_alert_key: tuple[str, str] | None = None
        self._last_alert_mono: float = 0.0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set())

    def mark_self_write(self, text: str, ttl_sec: float = 2.0) -> None:
        """Mark text as intentionally written by Friday so it is never flagged as a hijack."""
        if text is None:
            return
        now = time.monotonic()
        with self._lock:
            self._self_writes = [(t, exp) for t, exp in self._self_writes if exp > now]
            self._self_writes.append((str(text), now + max(0.2, float(ttl_sec))))

    def _consume_self_write(self, text: str, now: float) -> bool:
        self._self_writes = [(t, exp) for t, exp in self._self_writes if exp > now]
        for idx, (t, _exp) in enumerate(self._self_writes):
            if t == text:
                del self._self_writes[idx]
                return True
        return False

    def reset_state(self) -> None:
        """Reset transient detection state and alert history (useful in tests)."""
        with self._lock:
            self._last_seen = None
            self._self_writes.clear()
            self._blocked_count = 0
            self._alerts.clear()
            self._last_alert_key = None
            self._last_alert_mono = 0.0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": is_clipboard_guard_enabled(),
                "running": self.is_running,
                "blocked_count": self._blocked_count,
                "recent_alerts": list(self._alerts),
            }

    def evaluate_clipboard(
        self,
        text: str,
        *,
        now_mono: float | None = None,
        fg_pid: int | None = None,
        owner_pid: int | None = None,
    ) -> dict[str, Any] | None:
        """Evaluate new clipboard text and return an alert dict if hijacking is detected."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        classified = classify_financial_token(text)

        alert_to_emit: dict[str, Any] | None = None
        notify_msg = ""

        with self._lock:
            if self._consume_self_write(text, now):
                if classified is not None:
                    self._last_seen = (classified[0], text, classified[1], now, fg_pid)
                else:
                    self._last_seen = None
                return None

            if classified is None:
                self._last_seen = None
                return None

            kind, norm = classified
            prev = self._last_seen
            if prev is not None:
                prev_kind, prev_raw, prev_norm, prev_mono, prev_fg_pid = prev
                if prev_kind == kind and prev_norm != norm:
                    dt = max(0.0, now - prev_mono)
                    is_bg_owner = (
                        owner_pid is None
                        or owner_pid == 0
                        or (fg_pid is not None and fg_pid != 0 and owner_pid != fg_pid)
                    )
                    if (is_bg_owner and dt <= self.bg_hijack_window_sec) or (dt <= self.fg_hijack_window_sec):
                        self._blocked_count += 1
                        restored = False
                        if self.auto_restore:
                            self.mark_self_write(prev_raw)
                            wr = write_clipboard_text(prev_raw)
                            restored = isinstance(wr, dict) and wr.get("status") == "ok"
                            try:
                                from friday.tools.semantic_clipboard import _push_history

                                _push_history(prev_raw)
                            except Exception:
                                pass

                        suspect_proc = _resolve_process_name(int(owner_pid or 0))
                        alert = {
                            "kind": kind,
                            "original_masked": mask_sensitive_token(kind, prev_raw),
                            "hijacked_masked": mask_sensitive_token(kind, text),
                            "restored": restored,
                            "dt_ms": round(dt * 1000.0, 1),
                            "owner_pid": int(owner_pid or 0),
                            "suspect_process": suspect_proc,
                            "ts": time.time(),
                        }
                        self._alerts.append(alert)
                        self._last_seen = (prev_kind, prev_raw, prev_norm, now, prev_fg_pid)

                        alert_key = (kind, norm)
                        if (
                            self._last_alert_key != alert_key
                            or (now - self._last_alert_mono) >= self.alert_cooldown_sec
                        ):
                            self._last_alert_key = alert_key
                            self._last_alert_mono = now
                            alert_to_emit = dict(alert)
                            lbl = _KIND_LABELS_RU.get(kind, "реквизита")
                            if restored:
                                notify_msg = (
                                    f"Перехвачена подмена {lbl} ({alert['hijacked_masked']}) — "
                                    f"вернула исходный ({alert['original_masked']})."
                                )
                            else:
                                notify_msg = (
                                    f"Внимание: обнаружена подмена {lbl} в буфере "
                                    f"({alert['original_masked']} -> {alert['hijacked_masked']})!"
                                )
                        # Emit outside lock below
                        result_alert = dict(alert)
                    else:
                        self._last_seen = (kind, text, norm, now, fg_pid)
                        return None
                else:
                    self._last_seen = (kind, text, norm, now, fg_pid)
                    return None
            else:
                self._last_seen = (kind, text, norm, now, fg_pid)
                return None

        if alert_to_emit is not None:
            emit(TOPIC_CLIPBOARD_HIJACK, alert_to_emit, source="clipboard_guard")
            emit(
                TOPIC_NOTIFY_ALERT,
                {
                    "text": notify_msg,
                    "level": "error",
                    "source": "clipboard_guard",
                    "speak": True,
                    "auto_hide_ms": 9000,
                },
                source="clipboard_guard",
            )
        return result_alert

    def _run_loop(self) -> None:
        self._last_seq = _get_clipboard_sequence_number()
        while not self._stop_event.wait(self.poll_interval_sec):
            seq = _get_clipboard_sequence_number()
            if seq == self._last_seq or seq == 0:
                continue
            self._last_seq = seq
            fg_pid, owner_pid = _get_fg_and_owner_pids()
            clip = read_clipboard_text()
            if clip.get("status") != "ok":
                with self._lock:
                    self._last_seen = None
                continue
            txt = str(clip.get("text") or "")
            self.evaluate_clipboard(txt, fg_pid=fg_pid, owner_pid=owner_pid)
            self._last_seq = _get_clipboard_sequence_number()

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            th = threading.Thread(target=self._run_loop, name="friday-clipboard-guard", daemon=True)
            self._thread = th
            th.start()
            return True

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            th = self._thread
            self._thread = None
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.0)


_GUARD = ClipboardGuard()


def get_clipboard_guard() -> ClipboardGuard:
    return _GUARD


def mark_self_clipboard_write(text: str) -> None:
    _GUARD.mark_self_write(text)


def start_clipboard_guard() -> bool:
    if not is_clipboard_guard_enabled():
        return False
    return _GUARD.start()


def stop_clipboard_guard() -> None:
    _GUARD.stop()


def get_clipboard_guard_status() -> dict[str, Any]:
    return _GUARD.status()


def set_clipboard_guard_enabled(enabled: bool) -> dict[str, Any]:
    save_clipboard_guard_enabled(bool(enabled))
    if enabled:
        _GUARD.start()
    else:
        _GUARD.stop()
    return _GUARD.status()
