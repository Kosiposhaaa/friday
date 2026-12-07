"""Transactional Undo stack for Friday actions (shadow trash, closed tabs, clipboard history)."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any
import uuid

from friday.config import PROJECT_ROOT
from friday.core.event_bus import (
    TOPIC_UNDO_EXECUTED,
    TOPIC_UNDO_RECORDED,
    emit,
)
from friday.core.security import is_sensitive_path

SHADOW_TRASH_DIR: Path = PROJECT_ROOT / "cache" / "undo_shadow"
MAX_UNDO_ENTRIES: int = 30
MAX_SHADOW_BYTES: int = 25 * 1024 * 1024
_MAX_SHADOW_DIR_FILES: int = 500

_UNDO_ACTIVE = threading.local()


@dataclass(frozen=True)
class UndoEntry:
    """Single reversible action recorded on the transactional undo stack."""

    id: str
    kind: str
    summary: str
    payload: dict[str, Any]
    ts: float
    source: str = ""


def _remove_shadow_path(shadow_path_str: str) -> None:
    raw = (shadow_path_str or "").strip()
    if not raw:
        return
    p = Path(raw)
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink(missing_ok=True)
    except Exception:
        pass


def snapshot_path_for_undo(path: Path) -> str:
    """Copy a file or bounded directory into shadow trash before destructive changes."""
    try:
        target = Path(path)
    except Exception:
        return ""
    if not target.exists():
        return ""
    blocked, _ = is_sensitive_path(target)
    if blocked:
        return ""

    uid = uuid.uuid4().hex[:10]
    shadow_root = SHADOW_TRASH_DIR
    try:
        shadow_root.mkdir(parents=True, exist_ok=True)
        dest = shadow_root / f"{uid}_{target.name}"
        if target.is_file():
            if target.stat().st_size > MAX_SHADOW_BYTES:
                return ""
            shutil.copy2(str(target), str(dest))
            return str(dest)

        if target.is_dir():
            total_bytes = 0
            file_count = 0
            for dirpath, _dirnames, filenames in os.walk(target):
                for fname in filenames:
                    fpath = Path(dirpath) / fname
                    f_blocked, _ = is_sensitive_path(fpath)
                    if f_blocked:
                        return ""
                    file_count += 1
                    if file_count > _MAX_SHADOW_DIR_FILES:
                        return ""
                    try:
                        total_bytes += fpath.stat().st_size
                    except OSError:
                        return ""
                    if total_bytes > MAX_SHADOW_BYTES:
                        return ""
            shutil.copytree(str(target), str(dest))
            return str(dest)
    except Exception:
        return ""
    return ""


class UndoManager:
    """Thread-safe LIFO undo stack for reversible Friday actions."""

    def __init__(self, max_entries: int = MAX_UNDO_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._max_entries = max(1, int(max_entries))
        self._stack: list[UndoEntry] = []

    def record(
        self,
        kind: str,
        summary: str,
        payload: dict[str, Any],
        *,
        source: str = "",
    ) -> str:
        """Push a reversible action onto the stack unless currently inside an undo rollback."""
        if getattr(_UNDO_ACTIVE, "active", False):
            return ""
        entry = UndoEntry(
            id=uuid.uuid4().hex[:8],
            kind=str(kind or "").strip(),
            summary=str(summary or kind).strip(),
            payload=dict(payload or {}),
            ts=time.time(),
            source=str(source or ""),
        )
        evicted_shadow = ""
        with self._lock:
            self._stack.append(entry)
            if len(self._stack) > self._max_entries:
                old = self._stack.pop(0)
                evicted_shadow = str(old.payload.get("shadow_path") or "")
            stack_size = len(self._stack)
        if evicted_shadow:
            _remove_shadow_path(evicted_shadow)
        emit(
            TOPIC_UNDO_RECORDED,
            {
                "id": entry.id,
                "kind": entry.kind,
                "summary": entry.summary,
                "stack_size": stack_size,
            },
            source=entry.source or "undo",
        )
        return entry.id

    def list_history(self, limit: int = 10) -> dict[str, Any]:
        """Return newest-first list of reversible entries currently on the stack."""
        lim = max(1, min(30, int(limit or 10)))
        with self._lock:
            items = list(reversed(self._stack[-lim:]))
            total = len(self._stack)
        return {
            "status": "ok",
            "count": total,
            "items": [
                {
                    "id": e.id,
                    "kind": e.kind,
                    "summary": e.summary,
                    "source": e.source,
                    "ts": e.ts,
                }
                for e in items
            ],
        }

    def _execute_entry(self, entry: UndoEntry) -> tuple[bool, str]:
        p = entry.payload
        kind = entry.kind

        if kind == "fs_trash":
            orig = Path(str(p.get("path") or ""))
            shadow_s = str(p.get("shadow_path") or "")
            if not str(orig) or not shadow_s:
                return False, "Нет теневой копии для восстановления файла."
            blocked, reason = is_sensitive_path(orig)
            if blocked:
                return False, reason
            shadow_p = Path(shadow_s)
            if not shadow_p.exists():
                return False, f"Теневая копия для {orig.name} не найдена."
            if orig.exists():
                return False, f"Файл/папка {orig} уже существует — не перезаписываю."
            orig.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(shadow_p), str(orig))
            return True, f"Восстановила {orig.name}."

        if kind == "fs_write":
            orig = Path(str(p.get("path") or ""))
            if not str(orig):
                return False, "Не указан путь файла."
            blocked, reason = is_sensitive_path(orig)
            if blocked:
                return False, reason
            existed = bool(p.get("existed"))
            shadow_s = str(p.get("shadow_path") or "")
            if existed:
                if not shadow_s or not Path(shadow_s).exists():
                    return False, f"Не сохранилась прошлая версия файла {orig.name}."
                orig.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(shadow_s, str(orig))
                _remove_shadow_path(shadow_s)
                return True, f"Вернула прежнее содержимое {orig.name}."
            if orig.exists() and orig.is_file():
                orig.unlink()
                return True, f"Удалила созданный файл {orig.name}."
            return True, f"Файл {orig.name} уже отсутствует."

        if kind == "fs_move":
            src = Path(str(p.get("src") or ""))
            dst = Path(str(p.get("dst") or ""))
            for cand in (src, dst):
                blocked, reason = is_sensitive_path(cand)
                if blocked:
                    return False, reason
            if not dst.exists():
                return False, f"Перемещённый объект не найден: {dst}"
            if src.exists():
                return False, f"Исходный путь уже занят: {src}"
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            return True, f"Вернула {src.name} обратно."

        if kind == "fs_copy":
            dst = Path(str(p.get("dst") or ""))
            blocked, reason = is_sensitive_path(dst)
            if blocked:
                return False, reason
            if not dst.exists():
                return True, f"Копия {dst.name} уже удалена."
            if dst.is_dir():
                shutil.rmtree(dst)
            else:
                dst.unlink()
            return True, f"Удалила созданную копию {dst.name}."

        if kind == "fs_mkdir":
            target = Path(str(p.get("path") or ""))
            blocked, reason = is_sensitive_path(target)
            if blocked:
                return False, reason
            if not target.exists():
                return True, f"Папка {target.name} уже отсутствует."
            if not target.is_dir():
                return False, f"Ожидалась папка, но найден файл: {target}"
            try:
                target.rmdir()
                return True, f"Удалила пустую папку {target.name}."
            except OSError:
                return False, f"Папка {target.name} не пуста — не удаляю."

        if kind == "browser_close_tab":
            url = str(p.get("url") or "").strip()
            title = str(p.get("title") or "").strip()
            if not url:
                return False, "URL закрытой вкладки неизвестен."
            from friday.tools.browser_bridge import browser_open_url

            res = browser_open_url(url=url, force_new_tab=True)
            if isinstance(res, dict) and "error" in res:
                return False, str(res["error"])
            lbl = title[:50] if title else url[:60]
            return True, f"Открыла заново вкладку ({lbl})."

        if kind == "clipboard_write":
            prev_text = str(p.get("previous_text") or "")
            from friday.tools.clipboard_guard import mark_self_clipboard_write
            from friday.tools.pc_controls import write_clipboard_text

            mark_self_clipboard_write(prev_text)
            wr = write_clipboard_text(prev_text)
            if isinstance(wr, dict) and wr.get("status") == "ok":
                return True, "Вернула предыдущий текст в буфер обмена."
            return False, str((wr or {}).get("error") or "Не удалось восстановить буфер обмена.")

        return False, f"Неизвестный тип действия для отката: {kind}"

    def undo_last(self, steps: int = 1) -> dict[str, Any]:
        """Undo up to N most recent actions from the stack."""
        count = max(1, min(10, int(steps or 1)))
        popped: list[UndoEntry] = []
        with self._lock:
            for _ in range(count):
                if not self._stack:
                    break
                popped.append(self._stack.pop())
            remaining = len(self._stack)

        if not popped:
            return {
                "status": "empty",
                "undone": [],
                "remaining": 0,
                "message": "Нечего отменять — стек последних действий пуст.",
            }

        undone: list[dict[str, Any]] = []
        errors: list[str] = []
        prev_active = getattr(_UNDO_ACTIVE, "active", False)
        _UNDO_ACTIVE.active = True
        try:
            for entry in popped:
                try:
                    ok, msg = self._execute_entry(entry)
                except Exception as exc:
                    ok, msg = False, str(exc)
                item = {
                    "id": entry.id,
                    "kind": entry.kind,
                    "summary": entry.summary,
                    "ok": ok,
                    "message": msg,
                }
                undone.append(item)
                if not ok:
                    errors.append(msg)
        finally:
            _UNDO_ACTIVE.active = prev_active

        all_ok = len(errors) == 0
        summary_msg = undone[0]["message"] if len(undone) == 1 else "; ".join(u["message"] for u in undone)
        emit(
            TOPIC_UNDO_EXECUTED,
            {
                "status": "ok" if all_ok else "error",
                "undone": undone,
                "remaining": remaining,
                "message": summary_msg,
            },
            source="undo",
        )
        res: dict[str, Any] = {
            "status": "ok" if all_ok else "error",
            "undone": undone,
            "remaining": remaining,
            "message": summary_msg,
        }
        if not all_ok:
            res["error"] = "; ".join(errors)
        return res

    def clear(self) -> None:
        """Clear all undo entries and remove any stored shadow copies."""
        with self._lock:
            entries = list(self._stack)
            self._stack.clear()
        for entry in entries:
            _remove_shadow_path(str(entry.payload.get("shadow_path") or ""))


_UNDO = UndoManager()


def get_undo_manager() -> UndoManager:
    return _UNDO


def record_undo(
    kind: str,
    summary: str,
    payload: dict[str, Any],
    *,
    source: str = "",
) -> str:
    return _UNDO.record(kind, summary, payload, source=source)


def list_undo_history(limit: int = 10) -> dict[str, Any]:
    return _UNDO.list_history(limit=limit)


def undo_last_action(steps: int = 1) -> dict[str, Any]:
    return _UNDO.undo_last(steps=steps)


def clear_undo_history() -> None:
    _UNDO.clear()
