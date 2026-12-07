"""Shared atomic file-writing helpers for state, config, and binary cache files."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any

LEGACY_ROOT_DATA_FILES: tuple[str, ...] = (
    "memory.db",
    "memory.json",
    "recall.db",
    "routines.json",
    "ui_cache.json",
    "user_profile.json",
    "mail_accounts.json",
    "profile.md",
    "token.json",
    "credentials.json",
)


def migrate_legacy_data_file(
    target: Path,
    *,
    legacy_root: Path | None = None,
    data_dir: Path | None = None,
) -> Path:
    """Move a single legacy root file into DATA_DIR on first access without overwriting."""
    if legacy_root is None or data_dir is None:
        from friday.config import DATA_DIR, PROJECT_ROOT

        root = legacy_root or PROJECT_ROOT
        ddir = data_dir or DATA_DIR
    else:
        root = legacy_root
        ddir = data_dir

    if target.parent != ddir:
        return target
    if target.exists():
        return target
    legacy = root / target.name
    if not legacy.is_file():
        return target

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(legacy), str(target))
        if target.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar_legacy = root / f"{legacy.name}{suffix}"
                sidecar_target = target.parent / f"{target.name}{suffix}"
                if sidecar_legacy.is_file() and not sidecar_target.exists():
                    shutil.move(str(sidecar_legacy), str(sidecar_target))
    except OSError as exc:
        try:
            from friday.logger import log_event

            log_event("WARN", f"migrate_legacy_data_file[{target.name}]: {exc}")
        except Exception:
            pass
    return target


def migrate_legacy_root_data(
    *,
    legacy_root: Path | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    """Migrate all known runtime data/DB/token files from project root into DATA_DIR."""
    if data_dir is None or legacy_root is None:
        from friday.config import DATA_DIR, PROJECT_ROOT

        root = legacy_root or PROJECT_ROOT
        ddir = data_dir or DATA_DIR
    else:
        root = legacy_root
        ddir = data_dir

    migrated: list[str] = []
    for filename in LEGACY_ROOT_DATA_FILES:
        target = ddir / filename
        existed_before = target.exists()
        migrate_legacy_data_file(target, legacy_root=root, data_dir=ddir)
        if not existed_before and target.exists():
            migrated.append(filename)
    return migrated


def atomic_write_bytes(path: Path | str, data: bytes) -> None:
    """Atomically write bytes via a unique temp file in the target directory."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()

        for attempt in range(5):
            try:
                os.replace(tmp_path, target)
                tmp_path = None
                return
            except PermissionError:
                if attempt >= 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def atomic_write_text(path: Path | str, content: str, *, encoding: str = "utf-8") -> None:
    """Atomically write UTF-8 (or specified encoding) text to disk."""
    atomic_write_bytes(path, content.encode(encoding))


def atomic_write_json(
    path: Path | str,
    data: Any,
    *,
    indent: int = 2,
    ensure_ascii: bool = False,
    trailing_newline: bool = False,
) -> None:
    """Serialize JSON in memory and atomically replace target file on disk."""
    payload = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent)
    if trailing_newline:
        payload += "\n"
    atomic_write_text(path, payload, encoding="utf-8")
