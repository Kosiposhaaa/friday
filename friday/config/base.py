"""Base paths, constants, .env loader/writer and mock-safe indirection helpers for Friday config."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent.parent
)
ENV_PATH = PROJECT_ROOT / ".env"
DATA_DIR = PROJECT_ROOT / "data"
MODELS_DIR = PROJECT_ROOT / "models"
VOSK_MODEL_DIR = MODELS_DIR / "vosk-model-small-ru-0.22"
DEFAULT_PROXY_URL = ""
DEFAULT_NET_MODE = "auto"
NET_MODES = ("auto", "proxy", "smartdns", "direct")
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_MAX_STEPS = 35
DEFAULT_UI_LANGUAGE = "ru"
DEFAULT_SPEECH_LANGUAGE = ""
FAST_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
]
SMART_MODELS = [
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
]
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
    "gemini-4-hydrogen",
]


def _active_env_path() -> Path:
    cfg_pkg = sys.modules.get("friday.config")
    return getattr(cfg_pkg, "ENV_PATH", ENV_PATH)


def _load_cfg() -> None:
    cfg_pkg = sys.modules.get("friday.config")
    if cfg_pkg is not None and hasattr(cfg_pkg, "load_config"):
        cfg_pkg.load_config()
    else:
        load_config()


def _upsert_env(key: str, value: str) -> None:
    cfg_pkg = sys.modules.get("friday.config")
    if cfg_pkg is not None and hasattr(cfg_pkg, "_upsert_env_var"):
        cfg_pkg._upsert_env_var(key, value)
    else:
        _upsert_env_var(key, value)


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        num = int(round(float(val)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


_ENV_LOCK = threading.RLock()
_ENV_BATCH_LOCAL = threading.local()


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically via unique temp file + fsync + os.replace with Windows retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        last_exc: PermissionError | None = None
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.02 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def _flush_env_updates(env_path: Path, updates: dict[str, str]) -> None:
    """Atomically apply one or more KEY=VALUE updates to env_path under _ENV_LOCK."""
    if not updates:
        return
    with _ENV_LOCK:
        lines: list[str] = []
        if env_path.exists():
            lines = env_path.read_text(encoding="utf-8").splitlines()

        seen: set[str] = set()
        new_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if "=" in stripped and not stripped.startswith("#"):
                k = stripped.split("=", 1)[0].strip()
                if k in updates:
                    new_lines.append(f"{k}={updates[k]}")
                    seen.add(k)
                    continue
            new_lines.append(line)

        for k, v in updates.items():
            if k not in seen:
                new_lines.append(f"{k}={v}")

        _atomic_write_text(env_path, "\n".join(new_lines) + "\n")


def load_config() -> None:
    """Load environment variables from the project's .env file."""
    if getattr(_ENV_BATCH_LOCAL, "depth", 0) > 0:
        return
    with _ENV_LOCK:
        env_path = _active_env_path()
        if env_path.exists():
            load_dotenv(env_path, override=True)


def _upsert_env_var(key: str, value: str) -> None:
    with _ENV_LOCK:
        env_path = _active_env_path()
        if (
            getattr(_ENV_BATCH_LOCAL, "depth", 0) > 0
            and getattr(_ENV_BATCH_LOCAL, "env_path", None) == env_path
        ):
            _ENV_BATCH_LOCAL.pending[key] = value
            os.environ[key] = value
            return
        _flush_env_updates(env_path, {key: value})
        os.environ[key] = value


@contextmanager
def env_write_batch() -> Iterator[None]:
    """Coalesce multiple _upsert_env_var calls on this thread into one atomic .env write."""
    depth = getattr(_ENV_BATCH_LOCAL, "depth", 0)
    if depth == 0:
        _ENV_BATCH_LOCAL.depth = 1
        _ENV_BATCH_LOCAL.env_path = _active_env_path()
        _ENV_BATCH_LOCAL.pending = {}
    else:
        _ENV_BATCH_LOCAL.depth = depth + 1
    try:
        yield
    finally:
        cur_depth = getattr(_ENV_BATCH_LOCAL, "depth", 1) - 1
        _ENV_BATCH_LOCAL.depth = max(0, cur_depth)
        if cur_depth <= 0:
            env_path = getattr(_ENV_BATCH_LOCAL, "env_path", None)
            pending = getattr(_ENV_BATCH_LOCAL, "pending", None)
            _ENV_BATCH_LOCAL.env_path = None
            _ENV_BATCH_LOCAL.pending = None
            if pending and env_path is not None:
                _flush_env_updates(env_path, pending)
