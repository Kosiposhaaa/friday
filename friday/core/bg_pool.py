"""Shared bounded background ThreadPoolExecutor with automatic error logging and clean shutdown."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import threading
from typing import Any
from collections.abc import Callable

from friday.logger import log_event

_MAX_BG_WORKERS = 6
_LOCK = threading.Lock()
_POOL: ThreadPoolExecutor | None = None
_SHUTTING_DOWN = False


def submit_bg(
    name: str,
    fn: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Future[Any] | None:
    """Submit a short non-realtime background task onto the shared bounded pool."""
    global _POOL
    with _LOCK:
        if _SHUTTING_DOWN:
            return None
        if _POOL is None:
            _POOL = ThreadPoolExecutor(
                max_workers=_MAX_BG_WORKERS,
                thread_name_prefix="friday-bg",
            )
        pool = _POOL

    def _runner() -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            log_event("WARN", f"bg[{name}]: {exc}")
            return None

    try:
        return pool.submit(_runner)
    except RuntimeError:
        return None


def shutdown_bg_pool(wait: bool = False) -> None:
    """Stop accepting new background tasks and shut down the shared executor."""
    global _POOL, _SHUTTING_DOWN
    with _LOCK:
        _SHUTTING_DOWN = True
        pool = _POOL
        _POOL = None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=True)


def reset_bg_pool() -> None:
    """Reset shutdown flag and pool state cleanly (for deterministic unit tests)."""
    global _POOL, _SHUTTING_DOWN
    with _LOCK:
        pool = _POOL
        _POOL = None
        _SHUTTING_DOWN = False
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
