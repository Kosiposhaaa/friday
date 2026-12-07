"""Windows Explorer live context (active folder & selection) and native UTF-8 file helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

import pythoncom
import win32com.client
import win32gui

from friday.config import get_projects_dir
from friday.core.security import is_sensitive_path
from friday.core.undo import _remove_shadow_path, record_undo, snapshot_path_for_undo
from friday.tools.win32_utils import load_win32_dll

_shell32 = load_win32_dll("shell32")


def _block_if_sensitive(*paths: Path) -> dict[str, Any] | None:
    for p in paths:
        blocked, reason = is_sensitive_path(p)
        if blocked:
            return {"status": "blocked_secret", "error": reason}
    return None


def _known_folders() -> dict[str, Path]:
    home = Path.home()

    def _pick(name: str) -> Path:
        direct = home / name
        if direct.is_dir():
            return direct
        od = home / "OneDrive" / name
        return od if od.is_dir() else direct

    return {
        "desktop": _pick("Desktop"),
        "downloads": home / "Downloads",
        "documents": _pick("Documents"),
        "projects": get_projects_dir(),
        "videos": home / "Videos",
        "music": home / "Music",
        "pictures": _pick("Pictures"),
    }


def _url_to_local_path(location_url: str) -> str:
    if not location_url or not location_url.lower().startswith("file:"):
        return ""
    try:
        parsed = urlparse(location_url)
        raw = url2pathname(parsed.path or "")
        return os.path.normpath(raw) if raw else ""
    except Exception:
        return ""


def get_explorer_context() -> dict[str, Any]:
    """Read active/recent Windows Explorer folder and selected items via Shell COM (~3 ms)."""
    folders = _known_folders()
    projects_dir = get_projects_dir()
    projects: list[str] = []
    if projects_dir.is_dir():
        try:
            projects = sorted(p.name for p in projects_dir.iterdir() if p.is_dir())[:15]
        except Exception:
            projects = []

    active_folder = ""
    selected_items: list[str] = []
    selected_paths: list[str] = []
    open_folders: list[str] = []

    pythoncom.CoInitialize()
    try:
        fg_hwnd = win32gui.GetForegroundWindow()
        shell = win32com.client.Dispatch("Shell.Application")
        windows = shell.Windows()
        best_win = None
        fallback_win = None
        for idx in range(windows.Count):
            try:
                win = windows.Item(idx)
                loc = _url_to_local_path(str(getattr(win, "LocationURL", "") or ""))
                if not loc or not os.path.isdir(loc):
                    continue
                if loc not in open_folders:
                    open_folders.append(loc)
                if fallback_win is None:
                    fallback_win = (win, loc)
                if int(getattr(win, "HWND", 0) or 0) == int(fg_hwnd):
                    best_win = (win, loc)
                    break
            except Exception:
                continue

        chosen = best_win or fallback_win
        if chosen is not None:
            win_obj, active_folder = chosen
            try:
                doc = win_obj.Document
                sel = doc.SelectedItems()
                for s_idx in range(min(8, sel.Count)):
                    item = sel.Item(s_idx)
                    item_name = str(getattr(item, "Name", "") or "").strip()
                    item_path = str(getattr(item, "Path", "") or "").strip()
                    if item_name:
                        selected_items.append(item_name)
                    if item_path:
                        selected_paths.append(item_path)
            except Exception:
                pass
    except Exception:
        pass
    finally:
        pythoncom.CoUninitialize()

    return {
        "active_folder": active_folder,
        "selected_items": selected_items,
        "selected_paths": selected_paths,
        "open_folders": open_folders[:5],
        "desktop": str(folders["desktop"]),
        "downloads": str(folders["downloads"]),
        "documents": str(folders["documents"]),
        "projects": projects,
    }


def resolve_user_path(raw_path: str = "") -> Path:
    """Resolve user path aliases ('тут', 'на рабочем столе', 'в загрузках', 'проекты/...') cleanly."""
    clean = (raw_path or "").strip().strip("\"'")
    folders = _known_folders()

    def _default_base() -> Path:
        ctx = get_explorer_context()
        af = ctx.get("active_folder") or ""
        if af and os.path.isdir(af):
            return Path(af)
        return folders["desktop"]

    if not clean or clean.lower() in {"тут", "здесь", "сюда", "в этой папке", "текущая папка", "."}:
        return _default_base()

    norm = clean.replace("/", "\\")
    expanded = os.path.expandvars(os.path.expanduser(norm))
    abs_cand = Path(expanded)
    if abs_cand.is_absolute():
        return abs_cand

    # Strip leading Russian prepositions before matching known folder aliases
    norm_clean = re.sub(r"^(?:на|в|во)\s+(?:папк[еу]\s+)?", "", norm, flags=re.IGNORECASE).strip()
    parts = norm_clean.split("\\", 1)
    head = parts[0].strip().lower()
    rest = parts[1].lstrip("\\") if len(parts) > 1 else ""

    alias_map: dict[str, Path] = {
        "рабочий стол": folders["desktop"],
        "рабочем столе": folders["desktop"],
        "рабочего стола": folders["desktop"],
        "desktop": folders["desktop"],
        "загрузки": folders["downloads"],
        "загрузках": folders["downloads"],
        "загрузок": folders["downloads"],
        "downloads": folders["downloads"],
        "документы": folders["documents"],
        "документах": folders["documents"],
        "документов": folders["documents"],
        "documents": folders["documents"],
        "проекты": folders["projects"],
        "проектах": folders["projects"],
        "проектов": folders["projects"],
        "projects": folders["projects"],
        "видео": folders["videos"],
        "videos": folders["videos"],
        "музыка": folders["music"],
        "музыке": folders["music"],
        "music": folders["music"],
        "картинки": folders["pictures"],
        "картинках": folders["pictures"],
        "изображения": folders["pictures"],
        "изображениях": folders["pictures"],
        "pictures": folders["pictures"],
    }
    if head in alias_map:
        base = alias_map[head]
        return base / rest if rest else base

    return _default_base() / abs_cand


def fs_open(path: str = "") -> dict[str, Any]:
    """Open an existing folder or file in Windows Explorer / default app."""
    target = resolve_user_path(path)
    blocked = _block_if_sensitive(target)
    if blocked:
        return blocked
    if not target.exists():
        return {"error": f"Путь не найден: {target}"}
    try:
        os.startfile(str(target))
        return {
            "status": "ok",
            "opened": str(target),
            "is_dir": target.is_dir(),
        }
    except Exception as exc:
        return {"error": f"Не удалось открыть {target}: {exc}"}


def fs_list(path: str = "") -> dict[str, Any]:
    """List directories and files in a folder (defaults to open Explorer folder or Desktop)."""
    target = resolve_user_path(path)
    if not target.exists():
        return {"error": f"Путь не найден: {target}"}
    if not target.is_dir():
        return {"error": f"Это файл, а не папка: {target}"}
    try:
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        dirs = [p.name for p in entries if p.is_dir()]
        files = [p.name for p in entries if p.is_file()]
        return {
            "status": "ok",
            "path": str(target),
            "total_dirs": len(dirs),
            "total_files": len(files),
            "dirs": dirs[:25],
            "files": files[:40],
        }
    except Exception as exc:
        return {"error": f"Ошибка чтения папки {target}: {exc}"}


def fs_mkdir(path: str) -> dict[str, Any]:
    """Create a folder (plus parent directories if needed)."""
    target = resolve_user_path(path)
    existed = target.exists()
    try:
        target.mkdir(parents=True, exist_ok=True)
        if not existed:
            try:
                record_undo("fs_mkdir", f"создание папки {target.name}", {"path": str(target)}, source="explorer_fs")
            except Exception:
                pass
        return {"status": "ok", "created": str(target)}
    except Exception as exc:
        return {"error": f"Не удалось создать папку {target}: {exc}"}


def fs_write(path: str, content: str, append: bool = False) -> dict[str, Any]:
    """Write or append UTF-8 text to a file cleanly without PowerShell quoting issues."""
    target = resolve_user_path(path)
    blocked = _block_if_sensitive(target)
    if blocked:
        return blocked
    existed = target.exists() and target.is_file()
    shadow_path = ""
    if existed:
        try:
            shadow_path = snapshot_path_for_undo(target)
        except Exception:
            shadow_path = ""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        try:
            record_undo(
                "fs_write",
                f"запись файла {target.name}",
                {"path": str(target), "existed": existed, "shadow_path": shadow_path},
                source="explorer_fs",
            )
        except Exception:
            pass
        return {
            "status": "ok",
            "path": str(target),
            "bytes": len(content.encode("utf-8")),
            "appended": bool(append),
        }
    except Exception as exc:
        if shadow_path:
            _remove_shadow_path(shadow_path)
        return {"error": f"Не удалось записать файл {target}: {exc}"}


def fs_read(path: str, max_chars: int = 4000) -> dict[str, Any]:
    """Read UTF-8 file contents cleanly (up to max_chars)."""
    target = resolve_user_path(path)
    blocked = _block_if_sensitive(target)
    if blocked:
        return blocked
    if not target.exists():
        return {"error": f"Файл не найден: {target}"}
    if not target.is_file():
        return {"error": f"Это папка, а не файл: {target}"}
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
        limit = max(200, min(16000, int(max_chars)))
        return {
            "status": "ok",
            "path": str(target),
            "total_chars": len(text),
            "truncated": len(text) > limit,
            "content": text[:limit],
        }
    except Exception as exc:
        return {"error": f"Не удалось прочитать файл {target}: {exc}"}


def _resolve_dest_path(src_path: Path, dst_raw: str) -> Path:
    """Resolve destination path; bare names rename inside src_path.parent unless matching a folder alias."""
    clean = (dst_raw or "").strip().strip("\"'")
    cand = resolve_user_path(clean)
    if clean and "\\" not in clean and "/" not in clean and not Path(clean).is_absolute():
        known_aliases = {
            "рабочий стол", "рабочем столе", "desktop",
            "загрузки", "загрузках", "downloads",
            "документы", "документах", "documents",
            "проекты", "проектах", "projects",
            "видео", "videos", "музыка", "music", "картинки", "pictures",
        }
        if clean.lower() not in known_aliases:
            cand = src_path.parent / clean
    if cand.is_dir():
        return cand / src_path.name
    return cand


def fs_move(src: str, dst: str) -> dict[str, Any]:
    """Move or rename a file or folder cleanly."""
    if not (src or "").strip() or not (dst or "").strip():
        return {"error": "Укажи исходный (src) и целевой (dst) путь."}
    s_path = resolve_user_path(src)
    blocked = _block_if_sensitive(s_path)
    if blocked:
        return blocked
    if not s_path.exists():
        return {"error": f"Источник не найден: {s_path}"}
    d_path = _resolve_dest_path(s_path, dst)
    blocked_dst = _block_if_sensitive(d_path)
    if blocked_dst:
        return blocked_dst
    try:
        d_path.parent.mkdir(parents=True, exist_ok=True)
        moved = shutil.move(str(s_path), str(d_path))
        if not Path(moved).exists():
            return {"error": f"Не удалось подтвердить перемещение файла в {moved}."}
        try:
            record_undo(
                "fs_move",
                f"перемещение {s_path.name}",
                {"src": str(s_path), "dst": str(moved)},
                source="explorer_fs",
            )
        except Exception:
            pass
        return {"status": "ok", "src": str(s_path), "dst": str(moved)}
    except Exception as exc:
        return {"error": f"Не удалось переместить {s_path}: {exc}"}


def fs_copy(src: str, dst: str) -> dict[str, Any]:
    """Copy a file or folder cleanly without PowerShell quoting issues."""
    if not (src or "").strip() or not (dst or "").strip():
        return {"error": "Укажи исходный (src) и целевой (dst) путь."}
    s_path = resolve_user_path(src)
    blocked = _block_if_sensitive(s_path)
    if blocked:
        return blocked
    if not s_path.exists():
        return {"error": f"Источник не найден: {s_path}"}
    d_path = _resolve_dest_path(s_path, dst)
    blocked_dst = _block_if_sensitive(d_path)
    if blocked_dst:
        return blocked_dst
    dst_existed = d_path.exists()
    try:
        d_path.parent.mkdir(parents=True, exist_ok=True)
        if s_path.is_dir():
            shutil.copytree(str(s_path), str(d_path), dirs_exist_ok=True)
        else:
            shutil.copy2(str(s_path), str(d_path))
        if not dst_existed:
            try:
                record_undo(
                    "fs_copy",
                    f"копирование {s_path.name}",
                    {"src": str(s_path), "dst": str(d_path)},
                    source="explorer_fs",
                )
            except Exception:
                pass
        return {"status": "ok", "src": str(s_path), "dst": str(d_path)}
    except Exception as exc:
        return {"error": f"Не удалось скопировать {s_path}: {exc}"}


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.wintypes.HWND),
        ("wFunc", ctypes.wintypes.UINT),
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", ctypes.c_uint16),
        ("fAnyOperationsAborted", ctypes.wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.wintypes.LPCWSTR),
    ]


def fs_trash(path: str) -> dict[str, Any]:
    """Safely move a file or folder to Windows Recycle Bin."""
    if not (path or "").strip():
        return {"error": "Укажи path для удаления в Корзину."}
    target = resolve_user_path(path)
    blocked = _block_if_sensitive(target)
    if blocked:
        return blocked
    if len(target.parts) <= 1:
        return {"error": f"Запрещено удалять корневой диск: {target}"}
    if not target.exists():
        return {"error": f"Путь не найден: {target}"}
    shadow_path = ""
    try:
        shadow_path = snapshot_path_for_undo(target)
    except Exception:
        shadow_path = ""
    try:
        buf = ctypes.create_unicode_buffer(f"{target}\0\0")
        op = _SHFILEOPSTRUCTW()
        op.hwnd = 0
        op.wFunc = 3  # FO_DELETE
        op.pFrom = ctypes.addressof(buf)
        op.pTo = None
        # FOF_SILENT (0x4) | FOF_NOCONFIRMATION (0x10) | FOF_ALLOWUNDO (0x40) | FOF_NOERRORUI (0x400)
        op.fFlags = 0x0454
        rc = _shell32.SHFileOperationW(ctypes.byref(op))
        if rc != 0 or op.fAnyOperationsAborted:
            if shadow_path:
                _remove_shadow_path(shadow_path)
            return {"error": f"Не удалось отправить в Корзину (code={rc}): {target}"}
        if shadow_path:
            try:
                record_undo(
                    "fs_trash",
                    f"удаление {target.name}",
                    {"path": str(target), "shadow_path": shadow_path},
                    source="explorer_fs",
                )
            except Exception:
                pass
        return {"status": "ok", "trashed": str(target)}
    except Exception as exc:
        if shadow_path:
            _remove_shadow_path(shadow_path)
        return {"error": f"Ошибка удаления в Корзину {target}: {exc}"}
