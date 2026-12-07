"""Instant file search across Everything (es.exe) with a fast cached local index fallback."""

from __future__ import annotations

from datetime import datetime
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from friday.core.security import is_sensitive_path
from friday.tools.explorer_fs import resolve_user_path

_INDEX_LOCK = threading.Lock()
_INDEX_CACHE: tuple[float, list[tuple[str, str, str, bool, float]]] = (0.0, [])
_INDEX_TTL_SEC = 90.0
_SKIP_DIRS = {
    ".venv",
    "venv",
    "node_modules",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "cache",
    "$recycle.bin",
    "system volume information",
    "tts_cache",
}


def find_everything_es() -> str | None:
    """Locate Voidtools Everything CLI (es.exe) on PATH or standard install folders."""
    found = shutil.which("es") or shutil.which("es.exe")
    if found and os.path.isfile(found):
        return found
    candidates = [
        Path(os.getenv("ProgramFiles", "")) / "Everything" / "es.exe",
        Path(os.getenv("ProgramFiles(x86)", "")) / "Everything" / "es.exe",
        Path(os.getenv("LOCALAPPDATA", "")) / "Everything" / "es.exe",
        Path(os.getenv("USERPROFILE", "")) / "Everything" / "es.exe",
    ]
    for cand in candidates:
        if cand and cand.is_file():
            return str(cand)
    return None


def _norm(text: str) -> str:
    return (text or "").strip().lower().replace("ё", "е")


def _search_roots() -> list[Path]:
    home = Path.home()
    roots = [
        home / "Desktop",
        home / "Downloads",
        home / "Documents",
        home / "Pictures",
        home / "Videos",
        Path(r"C:\projects"),
    ]
    out: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        try:
            if r.is_dir():
                rs = str(r.resolve()).lower()
                if rs not in seen:
                    seen.add(rs)
                    out.append(r)
        except Exception:
            continue
    return out


def _build_local_index(max_depth: int = 4, max_entries: int = 12000) -> list[tuple[str, str, str, bool, float]]:
    entries: list[tuple[str, str, str, bool, float]] = []
    for root in _search_roots():
        root_depth = len(root.parts)
        for cur_dir, dirnames, filenames in os.walk(root):
            cur_path = Path(cur_dir)
            depth = len(cur_path.parts) - root_depth
            dirnames[:] = [
                d for d in dirnames
                if d.lower() not in _SKIP_DIRS and not d.startswith(".")
            ]
            if depth >= max_depth:
                dirnames[:] = []

            for dname in dirnames:
                full = str(cur_path / dname)
                try:
                    mt = os.path.getmtime(full)
                except OSError:
                    mt = 0.0
                entries.append((dname, _norm(dname), full, True, mt))
                if len(entries) >= max_entries:
                    return entries

            for fname in filenames:
                full = str(cur_path / fname)
                try:
                    mt = os.path.getmtime(full)
                except OSError:
                    mt = 0.0
                entries.append((fname, _norm(fname), full, False, mt))
                if len(entries) >= max_entries:
                    return entries
    return entries


def _get_local_index() -> list[tuple[str, str, str, bool, float]]:
    global _INDEX_CACHE
    now = time.time()
    with _INDEX_LOCK:
        ts, data = _INDEX_CACHE
        if data and (now - ts) <= _INDEX_TTL_SEC:
            return data
    fresh = _build_local_index()
    with _INDEX_LOCK:
        _INDEX_CACHE = (time.time(), fresh)
    return fresh


def _search_via_everything(es_exe: str, query: str, limit: int) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [es_exe, "-n", str(limit), query],
        capture_output=True,
        text=True,
        timeout=2.0,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        return []
    matches: list[dict[str, Any]] = []
    for line in (proc.stdout or "").splitlines():
        path_str = line.strip()
        if not path_str:
            continue
        p = Path(path_str)
        matches.append(
            {
                "name": p.name or path_str,
                "path": path_str,
                "dir": str(p.parent),
                "is_dir": p.is_dir(),
            }
        )
        if len(matches) >= limit:
            break
    return matches


def search_files(query: str, limit: int = 8) -> dict[str, Any]:
    """Search files/folders across Everything CLI (if installed) or cached local user-folders index."""
    clean = (query or "").strip(" .,!?\"'")
    if not clean:
        return {"status": "error", "error": "Укажи название файла или папки для поиска."}

    lim = max(1, min(25, int(limit or 8)))
    es_exe = find_everything_es()
    if es_exe:
        try:
            hits = _search_via_everything(es_exe, clean, lim)
            if hits:
                return {
                    "status": "ok",
                    "backend": "everything",
                    "query": clean,
                    "count": len(hits),
                    "matches": hits,
                }
        except Exception:
            pass

    q_norm = _norm(clean)
    toks = [t for t in re.findall(r"[a-zа-я0-9_.-]+", q_norm) if t]
    if not toks:
        return {"status": "not_found", "backend": "local_index", "query": clean, "count": 0, "matches": []}

    scored: list[tuple[int, float, dict[str, Any]]] = []
    for name, name_norm, full_path, is_dir, mtime in _get_local_index():
        path_norm = _norm(full_path)
        if not all(tok in name_norm or tok in path_norm for tok in toks):
            continue
        stem = _norm(Path(name).stem)
        score = 40
        if q_norm == name_norm or q_norm == stem:
            score = 100
        elif name_norm.startswith(q_norm) or stem.startswith(q_norm):
            score = 88
        elif q_norm in name_norm:
            score = 76
        elif all(tok in name_norm for tok in toks):
            score = 68
        if not is_dir:
            score += 4
        p_obj = Path(full_path)
        scored.append(
            (
                score,
                mtime,
                {
                    "name": name,
                    "path": full_path,
                    "dir": str(p_obj.parent),
                    "is_dir": is_dir,
                },
            )
        )

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    top_matches = [item[2] for item in scored[:lim]]
    return {
        "status": "ok" if top_matches else "not_found",
        "backend": "local_index",
        "query": clean,
        "count": len(top_matches),
        "matches": top_matches,
    }


def search_and_open_file(query: str) -> dict[str, Any]:
    """Find best matching file/folder and open it immediately with default Windows handler."""
    res = search_files(query=query, limit=5)
    matches = res.get("matches") or []
    if not matches:
        return {
            "status": "not_found",
            "backend": res.get("backend", "local_index"),
            "query": query,
            "error": f"Файл по запросу «{query}» не найден.",
        }
    best = matches[0]
    target = str(best["path"])
    blocked, reason = is_sensitive_path(target)
    if blocked:
        return {"status": "blocked_secret", "path": target, "error": reason}
    try:
        os.startfile(target)
    except Exception as exc:
        return {"status": "error", "path": target, "error": str(exc)}
    return {
        "status": "ok",
        "backend": res.get("backend", "local_index"),
        "opened": target,
        "name": best["name"],
    }


_DEFAULT_TEXT_EXTS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css", ".md", ".txt",
    ".json", ".toml", ".yaml", ".yml", ".rs", ".ini", ".cfg", ".log", ".bat", ".ps1",
}


def search_file_contents(
    query: str,
    path: str = "",
    extensions: str = "",
    limit: int = 12,
) -> dict[str, Any]:
    """Search for substring matches inside UTF-8 code and text files."""
    needle = (query or "").strip()
    if len(needle) < 2:
        return {"status": "error", "error": "Укажи поисковую строку (минимум 2 символа)."}
    needle_low = needle.lower()
    lim = max(1, min(30, int(limit or 12)))

    allowed_exts = set(_DEFAULT_TEXT_EXTS)
    if (extensions or "").strip():
        custom = {
            ("." + ext.strip().lstrip(".").lower())
            for ext in re.split(r"[\s,;]+", extensions.strip())
            if ext.strip()
        }
        if custom:
            allowed_exts = custom

    if (path or "").strip():
        cand = resolve_user_path(path)
        if cand.is_file():
            blocked, reason = is_sensitive_path(cand)
            if blocked:
                return {"status": "blocked_secret", "error": reason}
        if not cand.exists():
            return {"status": "error", "error": f"Путь не найден: {cand}"}
        roots = [cand]
    else:
        home = Path.home()
        roots = [r for r in (Path(r"C:\projects"), home / "Documents", home / "Desktop") if r.is_dir()]

    matches: list[dict[str, Any]] = []
    scanned_files = 0
    max_files = 3500

    for root in roots:
        if root.is_file():
            files_iter = [root]
        else:
            def _iter_dir(r: Path):
                for cur, dirs, files in os.walk(r):
                    dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
                    for f in files:
                        yield Path(cur) / f
            files_iter = _iter_dir(root)

        for fpath in files_iter:
            if len(matches) >= lim or scanned_files >= max_files:
                break
            if is_sensitive_path(fpath)[0]:
                continue
            if fpath.suffix.lower() not in allowed_exts and not root.is_file():
                continue
            try:
                if fpath.stat().st_size > 1_048_576:
                    continue
                scanned_files += 1
                with fpath.open("r", encoding="utf-8", errors="ignore") as fh:
                    for idx, line in enumerate(fh, start=1):
                        if needle_low in line.lower():
                            matches.append(
                                {
                                    "file": str(fpath),
                                    "name": fpath.name,
                                    "line": idx,
                                    "snippet": line.strip()[:140],
                                }
                            )
                            break
            except OSError:
                continue
        if len(matches) >= lim or scanned_files >= max_files:
            break

    return {
        "status": "ok" if matches else "not_found",
        "query": needle,
        "count": len(matches),
        "scanned_files": scanned_files,
        "matches": matches,
    }


def get_recent_files(folder: str = "", limit: int = 12) -> dict[str, Any]:
    """Return the most recently modified files in folder (or Downloads + Desktop + Documents)."""
    lim = max(1, min(30, int(limit or 12)))
    if (folder or "").strip():
        target = resolve_user_path(folder)
        if not target.is_dir():
            return {"status": "error", "error": f"Папка не найдена: {target}"}
        roots = [target]
    else:
        home = Path.home()
        roots = [r for r in (home / "Downloads", home / "Desktop", home / "Documents") if r.is_dir()]

    found: list[tuple[float, Path, int]] = []
    seen: set[str] = set()
    now = time.time()
    for root in roots:
        for cur, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and not d.startswith(".")]
            depth = len(Path(cur).parts) - len(root.parts)
            if depth >= 3:
                dirs[:] = []
            for fname in files:
                if fname.startswith(".") or fname.lower() in {"desktop.ini", "thumbs.db"}:
                    continue
                fp = Path(cur) / fname
                key = str(fp).lower()
                if key in seen:
                    continue
                seen.add(key)
                try:
                    st = fp.stat()
                except OSError:
                    continue
                found.append((st.st_mtime, fp, st.st_size))

    found.sort(key=lambda item: item[0], reverse=True)
    today = datetime.fromtimestamp(now).date()
    out: list[dict[str, Any]] = []
    for mt, fp, size_b in found[:lim]:
        dt = datetime.fromtimestamp(mt)
        mod_lbl = dt.strftime("%H:%M") if dt.date() == today else dt.strftime("%d.%m %H:%M")
        out.append(
            {
                "name": fp.name,
                "path": str(fp),
                "dir": str(fp.parent),
                "size_kb": round(size_b / 1024.0, 1),
                "modified": mod_lbl,
            }
        )

    return {
        "status": "ok" if out else "not_found",
        "count": len(out),
        "files": out,
    }


def reveal_in_explorer(path: str) -> dict[str, Any]:
    """Highlight an existing file or folder inside Windows Explorer (/select)."""
    raw = (path or "").strip()
    if not raw:
        return {"status": "error", "error": "Укажи путь к файлу или папке."}
    target = resolve_user_path(raw)
    if not target.exists():
        return {"status": "error", "error": f"Путь не найден: {target}"}
    try:
        subprocess.Popen(["explorer.exe", f"/select,{target}"])
        return {"status": "ok", "revealed": str(target)}
    except Exception as exc:
        return {"status": "error", "error": f"Не удалось открыть в Проводнике: {exc}"}
