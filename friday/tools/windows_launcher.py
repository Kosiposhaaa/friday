"""Fuzzy app matching, tray wake, shortcut discovery, and browser URL launching."""

from __future__ import annotations

import difflib
from pathlib import Path
import re
import subprocess
import time
from typing import Any
from urllib.parse import quote, unquote_to_bytes, urlsplit, urlunsplit

_CYR_TO_LAT: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "o",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh",
    "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "u", "я": "a",
}

_IGNORED_TRAY_TITLES = {
    "default ime",
    "msctfime ui",
    "gdi+ window",
    "просмотр медиа",
    "media viewer",
    "звонок",
    "call",
    "overlay",
    "tooltip",
}


def _phonetic_key(text: str) -> str:
    """Normalize Russian/English app names into a unified phonetic skeleton."""
    s = (text or "").strip().lower()
    if s.endswith(".exe"):
        s = s[:-4]
    s = s.replace("ayu", "au").replace("yu", "u").replace("ya", "a").replace("yo", "o")
    out: list[str] = []
    for ch in s:
        if ch in _CYR_TO_LAT:
            out.append(_CYR_TO_LAT[ch])
        elif ch == "y":
            out.append("i")
        elif "a" <= ch <= "z" or "0" <= ch <= "9":
            out.append(ch)
    joined = "".join(out)
    return re.sub(r"(.)\1+", r"\1", joined)


def _fuzzy_match(query: str, candidate: str) -> bool:
    """Check exact, phonetic, or typo-tolerant similarity between two app names."""
    q = (query or "").strip().lower()
    c = (candidate or "").strip().lower()
    if not q or not c:
        return False
    if q == c:
        return True

    kq = _phonetic_key(q)
    kc = _phonetic_key(c)
    if not kq or not kc:
        return False
    if kq == kc:
        return True
    if len(kq) >= 4 and (kq in kc or kc in kq):
        return True
    if len(kq) >= 4 and len(kc) >= 4:
        return difflib.SequenceMatcher(None, kq, kc).ratio() >= 0.82
    return False


def _resolve_alias(query: str) -> dict[str, Any]:
    """Find matching APP_ALIASES entry with exact and phonetic/fuzzy lookup."""
    import friday.tools.windows_manager as _wm

    q = query.strip().lower()
    if q in _wm.APP_ALIASES:
        return _wm.APP_ALIASES[q]
    for key, val in _wm.APP_ALIASES.items():
        if _fuzzy_match(q, key):
            return val
    return {}


def _is_pip_title(title: str) -> bool:
    low = (title or "").lower()
    return (
        "picture in picture" in low
        or "picture-in-picture" in low
        or "картинка в картинке" in low
    )


def _pick_browser_window(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not candidates:
        return None
    for win in candidates:
        if not _is_pip_title(win.get("title", "")):
            return win
    return candidates[0]


def _find_matching_window(app_name: str, windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    import friday.tools.windows_manager as _wm

    query = app_name.strip().lower()
    alias = _resolve_alias(query)
    is_browser_query = bool(alias.get("is_browser")) or query in {
        "chrome", "firefox", "edge", "opera", "brave", "vivaldi", "yandex",
    }

    if alias:
        proc_targets = {p.lower() for p in alias.get("processes", [])}
        proc_matches = [w for w in windows if w["process_name"].lower() in proc_targets]
        if proc_matches:
            return _pick_browser_window(proc_matches) if is_browser_query else proc_matches[0]

        if alias.get("is_browser"):
            browser_matches = [w for w in windows if w["process_name"].lower() in _wm.BROWSER_PROCESSES]
            if browser_matches:
                return _pick_browser_window(browser_matches)

        title_targets = [t.lower() for t in alias.get("titles", [])]
        title_matches: list[dict[str, Any]] = []
        for win in windows:
            if not is_browser_query and win["process_name"].lower() in _wm.BROWSER_PROCESSES:
                continue
            title_low = win["title"].lower()
            if any(t in title_low for t in title_targets):
                if not is_browser_query:
                    return win
                title_matches.append(win)
        if title_matches:
            return _pick_browser_window(title_matches)

    generic_proc_matches: list[dict[str, Any]] = []
    for win in windows:
        proc_low = win["process_name"].lower()
        if not is_browser_query and proc_low in _wm.BROWSER_PROCESSES:
            continue
        proc_stem = proc_low.removesuffix(".exe")
        if query == proc_stem or query in proc_stem or _fuzzy_match(query, proc_stem):
            if not is_browser_query:
                return win
            generic_proc_matches.append(win)
    if generic_proc_matches:
        return _pick_browser_window(generic_proc_matches)

    generic_title_matches: list[dict[str, Any]] = []
    for win in windows:
        if not is_browser_query and win["process_name"].lower() in _wm.BROWSER_PROCESSES:
            continue
        if query in win["title"].lower():
            if not is_browser_query:
                return win
            generic_title_matches.append(win)
    if generic_title_matches:
        return _pick_browser_window(generic_title_matches)
    return None


def _wake_running_tray_app(app_name: str, alias: dict[str, Any]) -> dict[str, Any] | None:
    """Wake a running app minimized to the system tray cleanly via its exe IPC first."""
    import friday.tools.windows_manager as _wm

    query = app_name.strip().lower()
    is_browser_query = bool(alias.get("is_browser")) or query in {
        "chrome", "firefox", "edge", "opera", "brave", "vivaldi", "yandex",
    }
    proc_targets = {p.lower() for p in alias.get("processes", [])}

    matched_pids: list[int] = []
    exe_path: str | None = None

    for proc in _wm.psutil.process_iter(["pid", "name", "exe"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if not pname:
                continue
            if not is_browser_query and pname in _wm.BROWSER_PROCESSES:
                continue
            pstem = pname.removesuffix(".exe")
            if pname in proc_targets or _fuzzy_match(query, pstem):
                matched_pids.append(int(proc.info["pid"]))
                if not exe_path:
                    cand_exe = proc.info.get("exe") or ""
                    if cand_exe and _wm.os.path.isfile(cand_exe):
                        exe_path = cand_exe
        except Exception:
            continue

    if not matched_pids:
        return None

    pid_set = set(matched_pids)

    def _find_existing_pid_windows() -> list[int]:
        found: list[int] = []

        def _collect_pid_windows(hwnd: int, _extra: Any) -> bool:
            if _wm.is_own_window(hwnd):
                return True
            try:
                _, pid = _wm.win32process.GetWindowThreadProcessId(hwnd)
                if pid not in pid_set:
                    return True
                title = (_wm.win32gui.GetWindowText(hwnd) or "").strip()
                if not title or title.lower() in _IGNORED_TRAY_TITLES:
                    return True
                ex_style = _wm.win32gui.GetWindowLong(hwnd, _wm.win32con.GWL_EXSTYLE)
                is_app_win = bool(ex_style & _wm.win32con.WS_EX_APPWINDOW)
                if (ex_style & _wm.win32con.WS_EX_TOOLWINDOW) and not is_app_win:
                    return True
                rect = (
                    _wm.win32gui.GetWindowPlacement(hwnd)[4]
                    if _wm.win32gui.IsIconic(hwnd)
                    else _wm.win32gui.GetWindowRect(hwnd)
                )
                if (rect[2] - rect[0]) >= 250 and (rect[3] - rect[1]) >= 250:
                    found.append(hwnd)
            except Exception:
                pass
            return True

        _wm.win32gui.EnumWindows(_collect_pid_windows, None)
        if is_browser_query and len(found) > 1:
            found.sort(key=lambda h: 1 if _is_pip_title(_wm.win32gui.GetWindowText(h) or "") else 0)
        return found

    def _focus_candidate_hwnd(hwnd: int, result_status: str) -> dict[str, Any] | None:
        try:
            if not _wm.win32gui.IsWindowVisible(hwnd):
                _wm.win32gui.ShowWindow(hwnd, _wm.win32con.SW_SHOW)
            if _wm.win32gui.IsIconic(hwnd):
                _wm.win32gui.ShowWindow(hwnd, _wm.win32con.SW_RESTORE)
            focused = _wm.force_focus_window(hwnd)
            if _wm.win32gui.IsWindowVisible(hwnd) or focused:
                _wm.set_last_external_hwnd(hwnd)
                return {
                    "status": result_status,
                    "focused": focused,
                    "hwnd": hwnd,
                    "title": (_wm.win32gui.GetWindowText(hwnd) or "").strip(),
                    "process_name": _wm._get_process_name(hwnd),
                }
        except Exception:
            return None
        return None

    if is_browser_query:
        for hwnd in _find_existing_pid_windows():
            res = _focus_candidate_hwnd(hwnd, "focused_existing")
            if res is not None:
                return res

    if exe_path:
        try:
            _wm.os.startfile(exe_path)
            deadline = time.perf_counter() + 2.0
            while time.perf_counter() < deadline:
                time.sleep(0.08)
                current_windows = _wm.list_open_windows()
                woken = _find_matching_window(app_name, current_windows)
                if woken:
                    focused = _wm.force_focus_window(woken["hwnd"])
                    if focused:
                        _wm.set_last_external_hwnd(woken["hwnd"])
                    return {
                        "status": "woken_from_tray",
                        "focused": focused,
                        "hwnd": woken["hwnd"],
                        "title": woken["title"],
                        "process_name": woken["process_name"],
                    }
        except Exception:
            pass

    for hwnd in _find_existing_pid_windows():
        res = _focus_candidate_hwnd(hwnd, "woken_from_tray")
        if res is not None:
            return res

    return None


def _shortcut_search_dirs() -> list[Path]:
    import friday.tools.windows_manager as _wm

    dirs: list[Path] = []
    for env_var, sub in (
        ("ProgramData", Path("Microsoft/Windows/Start Menu/Programs")),
        ("APPDATA", Path("Microsoft/Windows/Start Menu/Programs")),
        ("USERPROFILE", Path("Desktop")),
    ):
        base = _wm.os.getenv(env_var)
        if base:
            path = Path(base) / sub
            if path.exists():
                dirs.append(path)
    return dirs


def _find_shortcut_or_exe(terms: list[str]) -> str | None:
    import friday.tools.windows_manager as _wm

    lowered = [t.lower() for t in terms if t]
    for base_dir in _shortcut_search_dirs():
        try:
            for item in base_dir.rglob("*.lnk"):
                stem = item.stem.lower()
                if any(term in stem for term in lowered):
                    return str(item)
        except Exception:
            continue

    local_programs = _wm.os.getenv("LOCALAPPDATA")
    if local_programs:
        prog_dir = Path(local_programs) / "Programs"
        if prog_dir.exists():
            for folder in prog_dir.iterdir():
                if folder.is_dir() and any(term in folder.name.lower() for term in lowered):
                    for exe in folder.glob("*.exe"):
                        return str(exe)
    return None


def focus_or_open_app(app_name: str) -> dict[str, Any]:
    """Focus an already-running app/browser window or launch it if closed."""
    import friday.tools.windows_manager as _wm

    windows = _wm.list_open_windows()
    existing = _find_matching_window(app_name, windows)
    if existing:
        focused = _wm.force_focus_window(existing["hwnd"])
        if focused:
            _wm.set_last_external_hwnd(existing["hwnd"])
        return {
            "status": "focused_existing",
            "focused": focused,
            "hwnd": existing["hwnd"],
            "title": existing["title"],
            "process_name": existing["process_name"],
        }

    query = app_name.strip().lower()
    alias = _resolve_alias(query)

    tray_woken = _wake_running_tray_app(app_name, alias)
    if tray_woken:
        return tray_woken

    launch_target: str | None = alias.get("system_cmd")
    if not launch_target:
        search_terms = list(alias.get("shortcuts", [])) + list(alias.get("titles", [])) + [query]
        launch_target = _find_shortcut_or_exe(search_terms)

    if not launch_target and query.endswith(".exe"):
        launch_target = query

    if not launch_target:
        return {
            "status": "not_found",
            "message": f"Не найдено открытое окно или ярлык для '{app_name}'.",
        }

    before_hwnds = {w["hwnd"] for w in windows}
    try:
        _wm.os.startfile(launch_target)
    except Exception as exc:
        return {
            "status": "launch_error",
            "target": launch_target,
            "error": str(exc),
        }

    deadline = time.perf_counter() + 2.5
    while time.perf_counter() < deadline:
        time.sleep(0.2)
        current_windows = _wm.list_open_windows()
        new_match = _find_matching_window(app_name, current_windows)
        if new_match and new_match["hwnd"] not in before_hwnds:
            focused = _wm.force_focus_window(new_match["hwnd"])
            if focused:
                _wm.set_last_external_hwnd(new_match["hwnd"])
            return {
                "status": "launched_and_focused",
                "focused": focused,
                "hwnd": new_match["hwnd"],
                "title": new_match["title"],
                "process_name": new_match["process_name"],
            }

    return {
        "status": "launched",
        "target": launch_target,
        "message": "Приложение запущено, но окно ещё прогружается.",
    }


def _get_exe_for_hwnd(hwnd: int) -> str | None:
    import friday.tools.windows_manager as _wm

    try:
        _, pid = _wm.win32process.GetWindowThreadProcessId(hwnd)
        if pid <= 0:
            return None
        exe_path = _wm.psutil.Process(pid).exe()
        return exe_path if exe_path and _wm.os.path.isfile(exe_path) else None
    except Exception:
        return None


def _find_browser_exe(browser_name: str) -> str | None:
    import friday.tools.windows_manager as _wm

    query = (browser_name or "").strip().lower()
    alias = _resolve_alias(query)
    proc_targets = {p.lower() for p in alias.get("processes", [])}
    if not proc_targets and query:
        cand = query if query.endswith(".exe") else f"{query}.exe"
        if cand in _wm.BROWSER_PROCESSES:
            proc_targets.add(cand)

    for proc in _wm.psutil.process_iter(["name", "exe"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            exe_path = proc.info.get("exe") or ""
            if not exe_path or not _wm.os.path.isfile(exe_path):
                continue
            if pname in proc_targets or (query and _fuzzy_match(query, pname.removesuffix(".exe"))):
                if pname in _wm.BROWSER_PROCESSES:
                    return exe_path
        except Exception:
            continue

    local = _wm.os.getenv("LOCALAPPDATA", "")
    pf = _wm.os.getenv("ProgramFiles", r"C:\Program Files")
    pf86 = _wm.os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    known_paths = {
        "brave.exe": [
            Path(pf) / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(pf86) / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(local) / "BraveSoftware/Brave-Browser/Application/brave.exe",
        ],
        "chrome.exe": [
            Path(pf) / "Google/Chrome/Application/chrome.exe",
            Path(pf86) / "Google/Chrome/Application/chrome.exe",
            Path(local) / "Google/Chrome/Application/chrome.exe",
        ],
        "msedge.exe": [
            Path(pf86) / "Microsoft/Edge/Application/msedge.exe",
            Path(pf) / "Microsoft/Edge/Application/msedge.exe",
        ],
        "browser.exe": [
            Path(local) / "Yandex/YandexBrowser/Application/browser.exe",
        ],
        "firefox.exe": [
            Path(pf) / "Mozilla Firefox/firefox.exe",
            Path(pf86) / "Mozilla Firefox/firefox.exe",
        ],
    }
    for proc_name in proc_targets:
        for cand_path in known_paths.get(proc_name, []):
            if cand_path.is_file():
                return str(cand_path)

    return None


def has_corrupted_percent_encoding(raw_url: str) -> bool:
    """Return True if raw_url has malformed %XX sequences or non-UTF-8 percent-encoded bytes."""
    clean = (raw_url or "").strip()
    if not clean or "%" not in clean:
        return False
    probe = clean if "://" in clean else f"https://{clean}"
    parts = urlsplit(probe)
    for part in (parts.path, parts.query, parts.fragment):
        if "%" not in part:
            continue
        if re.search(r"%(?![0-9A-Fa-f]{2})", part):
            return True
        try:
            unquote_to_bytes(part).decode("utf-8")
        except UnicodeDecodeError:
            return True
    return False


def _normalize_and_encode_url(raw_url: str) -> str:
    """Ensure URL has a scheme and safely UTF-8 percent-encode non-ASCII chars/spaces."""
    clean = (raw_url or "").strip()
    if "://" not in clean:
        clean = f"https://{clean}"

    parts = urlsplit(clean)
    encoded_path = quote(parts.path, safe="/:@!$&'()*+,;=-._~%")
    encoded_query = quote(parts.query, safe="=&/:@!$'()*+,;-._~?%")
    encoded_frag = quote(parts.fragment, safe="/?:@!$&'()*+,;=-._~%")
    return urlunsplit((parts.scheme, parts.netloc, encoded_path, encoded_query, encoded_frag))


def open_url_in_browser(url: str, browser: str = "") -> dict[str, Any]:
    """Open URL reliably as a new tab in an open/requested browser via native IPC."""
    import friday.tools.windows_manager as _wm

    if has_corrupted_percent_encoding(url):
        return {
            "error": (
                "URL содержит битую percent-кодировку вместо корректного UTF-8. "
                "Передавай обычный русский текст в URL без ручного %D0%... кодирования."
            )
        }
    clean_url = _normalize_and_encode_url(url)

    windows = _wm.list_open_windows()
    browser_win: dict[str, Any] | None = None
    exe_path: str | None = None

    clean_browser = (browser or "").strip()
    if clean_browser:
        browser_win = _find_matching_window(clean_browser, windows)
        if browser_win:
            exe_path = _get_exe_for_hwnd(browser_win["hwnd"])
        if not exe_path:
            exe_path = _find_browser_exe(clean_browser)
    else:
        browser_win = next(
            (w for w in windows if w["process_name"].lower() in _wm.BROWSER_PROCESSES),
            None,
        )
        if browser_win:
            exe_path = _get_exe_for_hwnd(browser_win["hwnd"])

    if exe_path and _wm.os.path.isfile(exe_path):
        try:
            subprocess.Popen([exe_path, clean_url])
        except Exception:
            _wm.os.startfile(clean_url)
            return {"status": "opened_default_browser", "url": clean_url}

        if browser_win:
            _wm.force_focus_window(browser_win["hwnd"])
            _wm.set_last_external_hwnd(browser_win["hwnd"])
            return {
                "status": "opened_in_browser",
                "browser": browser_win["process_name"],
                "window_title": browser_win["title"],
                "url": clean_url,
            }

        deadline = time.perf_counter() + 2.0
        target_name = clean_browser or _wm.os.path.basename(exe_path)
        while time.perf_counter() < deadline:
            time.sleep(0.2)
            cur_wins = _wm.list_open_windows()
            match = _find_matching_window(target_name, cur_wins)
            if match:
                _wm.force_focus_window(match["hwnd"])
                _wm.set_last_external_hwnd(match["hwnd"])
                return {
                    "status": "opened_in_browser",
                    "browser": match["process_name"],
                    "window_title": match["title"],
                    "url": clean_url,
                }

        return {
            "status": "opened_in_browser",
            "browser": _wm.os.path.basename(exe_path),
            "url": clean_url,
        }

    _wm.os.startfile(clean_url)
    return {
        "status": "opened_default_browser",
        "url": clean_url,
    }
