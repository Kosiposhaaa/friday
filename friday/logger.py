"""Thread-safe rotating file logger for Friday diagnostics (logs/friday.log)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from typing import Any

from friday.config import PROJECT_ROOT

LOG_DIR: Path = PROJECT_ROOT / "logs"
LOG_FILE: Path = LOG_DIR / "friday.log"

_SENSITIVE_KEY_PARTS = ("key", "token", "secret", "pass", "hash")
_LOCK = threading.Lock()
_LOGGER: logging.Logger | None = None


class _MillisFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        base = super().formatTime(record, "%Y-%m-%d %H:%M:%S")
        return f"{base}.{int(record.msecs):03d}"


def _get_logger() -> logging.Logger:
    global _LOGGER
    with _LOCK:
        if _LOGGER is not None:
            return _LOGGER
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger("friday.runtime")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        if not logger.handlers:
            handler = RotatingFileHandler(
                LOG_FILE,
                maxBytes=3 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(_MillisFormatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
        _LOGGER = logger
        return _LOGGER


def _sanitize_value(key: str, val: Any) -> str:
    low_k = (key or "").lower()
    if any(part in low_k for part in _SENSITIVE_KEY_PARTS):
        return "'<REDACTED>'"
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return str(val)
    if isinstance(val, bool):
        return "true" if val else "false"
    clean = str(val if val is not None else "").replace("\r", " ").replace("\n", " ").strip()
    if len(clean) > 240:
        clean = clean[:237] + "..."
    return repr(clean)


def log_event(tag: str, message: str = "", **fields: Any) -> None:
    """Write one compact structured line to logs/friday.log without ever raising or leaking secrets."""
    try:
        re_sub_tag = "".join(ch for ch in str(tag or "INFO").upper() if ch.isalnum() or ch in "_-") or "INFO"
        parts = [f"[{re_sub_tag}]"]
        clean_msg = str(message or "").replace("\r", " ").replace("\n", " ").strip()
        if clean_msg:
            if len(clean_msg) > 240:
                clean_msg = clean_msg[:237] + "..."
            parts.append(clean_msg)
        for k, v in fields.items():
            if v is None or v == "":
                continue
            parts.append(f"{k}={_sanitize_value(k, v)}")
        _get_logger().info(" ".join(parts))
    except Exception:
        pass


_ERROR_LINE_MARKERS = ("[err", "[warn", "_err]", "error", "fail", "traceback")


def read_recent_logs(limit: int = 80, only_errors: bool = False) -> list[str]:
    """Return recent lines from logs/friday.log, optionally filtered to warnings/errors."""
    if not LOG_FILE.is_file():
        return []
    try:
        lines = LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return []
    if only_errors:
        lines = [ln for ln in lines if any(m in ln.lower() for m in _ERROR_LINE_MARKERS)]
    cap = max(1, min(300, int(limit)))
    return lines[-cap:]
