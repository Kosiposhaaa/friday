"""Search New Tab shortcuts, bookmarks, and history across installed browsers."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from friday.tools.windows_manager import _phonetic_key

_BROWSER_KEY_ALIASES: dict[str, str] = {
    "brave": "brave",
    "брейв": "brave",
    "брэйв": "brave",
    "chrome": "chrome",
    "хром": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "эдж": "edge",
    "msedge": "edge",
    "yandex": "yandex",
    "яндекс": "yandex",
    "vivaldi": "vivaldi",
    "вивальди": "vivaldi",
    "opera": "opera",
    "опера": "opera",
}

_BROWSER_ORDER = ("brave", "chrome", "edge", "yandex", "vivaldi", "opera")
_STOP_WORDS = {"и", "в", "на", "с", "у", "из", "по", "о", "как", "то", "там", "тут"}


def _get_browser_roots() -> dict[str, Path]:
    local = Path(os.getenv("LOCALAPPDATA", ""))
    roaming = Path(os.getenv("APPDATA", ""))
    return {
        "brave": local / "BraveSoftware" / "Brave-Browser" / "User Data",
        "chrome": local / "Google" / "Chrome" / "User Data",
        "edge": local / "Microsoft" / "Edge" / "User Data",
        "yandex": local / "Yandex" / "YandexBrowser" / "User Data",
        "vivaldi": local / "Vivaldi" / "User Data",
        "opera": roaming / "Opera Software" / "Opera Stable",
    }


def _iter_profile_dirs(browser_filter: str = "") -> list[tuple[str, Path]]:
    roots = _get_browser_roots()
    clean_b = (browser_filter or "").strip().lower()
    target_key = _BROWSER_KEY_ALIASES.get(clean_b, "")

    if clean_b and not target_key:
        for k in _BROWSER_ORDER:
            if k in clean_b or clean_b in k:
                target_key = k
                break

    keys = [target_key] if target_key else list(_BROWSER_ORDER)
    profiles: list[tuple[str, Path]] = []

    for b_key in keys:
        root = roots.get(b_key)
        if not root or not root.exists():
            continue

        default_dir = root / "Default"
        if default_dir.is_dir():
            profiles.append((b_key, default_dir))
            for sub in sorted(root.iterdir()):
                if sub.is_dir() and sub.name.startswith("Profile "):
                    profiles.append((b_key, sub))
        elif (root / "Preferences").exists() or (root / "Bookmarks").exists() or (root / "History").exists():
            profiles.append((b_key, root))

    return profiles


def _tokenize_query(query: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    for raw in re.split(r"[\s,.;:!?/\\\-_\"'«»()]+", (query or "").strip().lower()):
        if not raw or raw in _STOP_WORDS:
            continue
        pk = _phonetic_key(raw)
        tokens.append((raw, pk))
    return tokens


def _match_score(text: str, url: str, tokens: list[tuple[str, str]]) -> int:
    if not tokens:
        return 0
    hay_raw = f"{text} {url}".lower()
    hay_phon = _phonetic_key(hay_raw)
    score = 0
    for raw_tok, pk_tok in tokens:
        if raw_tok in hay_raw:
            score += 2
        elif pk_tok and len(pk_tok) >= 3 and pk_tok in hay_phon:
            score += 1
        elif raw_tok in {"4к", "4k"} and ("4k" in hay_raw or "4к" in hay_raw):
            score += 2
    return score


def _read_new_tab_shortcuts(browser_name: str, prof_dir: Path) -> list[dict[str, str]]:
    pref_path = prof_dir / "Preferences"
    if not pref_path.exists():
        return []
    try:
        data = json.loads(pref_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []

    items: list[dict[str, Any]] = []
    cl_list = data.get("custom_links", {}).get("list", [])
    if isinstance(cl_list, list):
        items.extend(cl_list)
    ntp_list = data.get("ntp", {}).get("custom_links_list", [])
    if isinstance(ntp_list, list):
        items.extend(ntp_list)

    out: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "").strip()
        title = str(entry.get("title") or "").strip()
        if url.startswith(("http://", "https://")) and url not in seen_urls:
            seen_urls.add(url)
            out.append({"title": title or url, "url": url, "browser": browser_name})
    return out


def _read_bookmarks(browser_name: str, prof_dir: Path) -> list[dict[str, str]]:
    bm_path = prof_dir / "Bookmarks"
    if not bm_path.exists():
        return []
    try:
        data = json.loads(bm_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return []

    out: list[dict[str, str]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "url":
                url = str(node.get("url") or "").strip()
                name = str(node.get("name") or "").strip()
                if url.startswith(("http://", "https://")):
                    out.append({"title": name or url, "url": url, "browser": browser_name})
            for child in node.get("children", []):
                _walk(child)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    roots = data.get("roots", {})
    if isinstance(roots, dict):
        for root_val in roots.values():
            _walk(root_val)
    return out


def _search_history(
    browser_name: str,
    prof_dir: Path,
    tokens: list[tuple[str, str]],
) -> list[dict[str, Any]]:
    hist_path = prof_dir / "History"
    if not hist_path.exists() or not tokens:
        return []

    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".db")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    matches: list[dict[str, Any]] = []

    try:
        shutil.copy2(hist_path, tmp_path)
        con = sqlite3.connect(str(tmp_path), timeout=2.0)
        try:
            rows = con.execute(
                "SELECT url, title, visit_count FROM urls "
                "WHERE title IS NOT NULL AND title != '' "
                "ORDER BY visit_count DESC, last_visit_time DESC LIMIT 1500"
            ).fetchall()
        finally:
            con.close()

        for url, title, visit_count in rows:
            u = str(url or "").strip()
            t = str(title or "").strip()
            if len(t) < 2 or not u.startswith(("http://", "https://")):
                continue
            score = _match_score(t, u, tokens)
            if score > 0:
                matches.append(
                    {
                        "title": t[:120],
                        "url": u,
                        "visits": int(visit_count or 0),
                        "score": score,
                        "browser": browser_name,
                    }
                )
    except Exception:
        return []
    finally:
        tmp_path.unlink(missing_ok=True)

    return matches


def find_saved_sites(query: str = "", browser: str = "") -> dict[str, Any]:
    """Search New Tab shortcuts, bookmarks, and history in installed browsers (Brave, Chrome, Edge, etc.)."""
    profiles = _iter_profile_dirs(browser_filter=browser)
    if not profiles:
        return {
            "error": "Не найдены профили браузера для чтения закладок и плиток Новой вкладки.",
            "browser_filter": browser,
        }

    tokens = _tokenize_query(query)

    all_ntp: list[dict[str, str]] = []
    all_bookmarks: list[dict[str, str]] = []
    all_history: list[dict[str, Any]] = []

    seen_ntp_urls: set[str] = set()
    seen_bm_urls: set[str] = set()

    for b_name, prof_dir in profiles:
        for item in _read_new_tab_shortcuts(b_name, prof_dir):
            if item["url"] not in seen_ntp_urls:
                seen_ntp_urls.add(item["url"])
                all_ntp.append(item)

        for item in _read_bookmarks(b_name, prof_dir):
            if item["url"] not in seen_bm_urls:
                seen_bm_urls.add(item["url"])
                all_bookmarks.append(item)

        if tokens:
            all_history.extend(_search_history(b_name, prof_dir, tokens))

    # Always return all New Tab shortcuts, prioritizing matching ones first
    if tokens:
        all_ntp.sort(
            key=lambda x: _match_score(x["title"], x["url"], tokens),
            reverse=True,
        )

        bm_scored = [
            ( _match_score(b["title"], b["url"], tokens), b )
            for b in all_bookmarks
        ]
        bm_filtered = [
            b for sc, b in sorted(bm_scored, key=lambda pair: pair[0], reverse=True) if sc > 0
        ][:20]

        all_history.sort(key=lambda h: (h["score"], h["visits"]), reverse=True)
        hist_dedup: list[dict[str, Any]] = []
        seen_h_urls: set[str] = set()
        for h in all_history:
            if h["url"] not in seen_h_urls:
                seen_h_urls.add(h["url"])
                hist_dedup.append(
                    {
                        "title": h["title"],
                        "url": h["url"],
                        "visits": h["visits"],
                        "browser": h["browser"],
                    }
                )
            if len(hist_dedup) >= 12:
                break
    else:
        bm_filtered = all_bookmarks[:20]
        hist_dedup = []

    return {
        "query": query,
        "browsers_scanned": sorted({b for b, _ in profiles}),
        "new_tab_shortcuts": all_ntp,
        "bookmarks": bm_filtered,
        "history_matches": hist_dedup,
    }
