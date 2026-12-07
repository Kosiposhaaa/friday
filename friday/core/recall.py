"""Lightweight 100%-local SQLite FTS5 Recall (0 screenshots, 0 background tokens, privacy-safe)."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import psutil
import win32gui
import win32process

from friday.config import (
    DATA_DIR,
    get_recall_retention_days,
    is_recall_enabled,
    is_recall_pause_in_games,
)
from friday.core.storage_utils import migrate_legacy_data_file
from friday.core.text_utils import extract_url_domain
from friday.logger import log_event
from friday.tools.app_watcher import is_game_mode_active
from friday.tools.browser_bridge import _BRIDGE, browser_list_tabs, is_bridge_connected
from friday.tools.explorer_fs import get_explorer_context
from friday.tools.win32_utils import get_monitor_ltrb_for_hwnd

RECALL_DB_PATH: Path = DATA_DIR / "recall.db"

_RECALL_LOCK = threading.Lock()
_CURSOR_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()
_FTS5_OK: bool = True

_RECALL_CURSOR: dict[str, Any] = {
    "query": "",
    "candidates": [],
    "index": 0,
    "ts": 0.0,
}

_DEDUP_WINDOW_SEC = 600.0
_CURSOR_TTL_SEC = 900.0
_MAX_ROWS_DEFAULT = 20000

_NOISY_URL_QUERY_KEYS = frozenset({
    "sh",
    "fbclid",
    "gclid",
    "yclid",
    "ysclid",
    "from_global",
    "oos_search",
    "deny_category_prediction",
    "avtc",
    "avte",
    "avts",
    "asb",
    "asb2",
    "ref",
    "source",
    "_openstat",
})
_NOISY_URL_QUERY_PREFIXES = ("utm_",)

_IGNORED_WINDOW_TITLES = {
    "",
    "program manager",
    "task switching",
    "переключение задач",
    "windows input experience",
    "microsoft text input application",
    "пятница",
    "пятница — настройки",
    "friday",
    "friday — settings",
    "рабочий стол",
    "desktop",
}

_BLACKLIST_PROCS = (
    "keepass",
    "keepassxc",
    "1password",
    "bitwarden",
    "enpass",
    "dashlane",
    "lastpass",
    "credential",
    "mstsc",
)

_INCOGNITO_MARKERS = (
    "inprivate",
    "incognito",
    "инкогнито",
    "приватное окно",
    "private browsing",
    "tor browser",
    ".env",
    "credentials.json",
    "token.json",
    "id_rsa",
    "id_ed25519",
)

_BLACKLIST_DOMAINS = (
    # Russian & CIS banks / fintech / tax / govt
    "sber",
    "sberbank",
    "online.sberbank",
    "tbank",
    "tinkoff",
    "alfabank",
    "vtb.ru",
    "online.vtb",
    "gazprombank",
    "raiffeisen",
    "sovcombank",
    "psbank",
    "rshb",
    "mtsbank",
    "pochtabank",
    "uralsib",
    "open.ru",
    "mkb.ru",
    "otpbank",
    "rosbank",
    "homecredit",
    "rencredit",
    "akbars",
    "bspb",
    "unicredit",
    "citibank",
    "yoomoney",
    "qiwi",
    "webmoney",
    "finance.ozon",
    "pay.yandex",
    "bank.yandex",
    "mirpay",
    "finam",
    "bcs",
    "gosuslugi",
    "nalog.gov",
    "lkfl2.nalog",
    "cbr.ru",
    "kaspi",
    "halyk",
    "freedom",
    "bcc.kz",
    "jusan",
    "forte.kz",
    "privat24",
    "monobank",
    "oschadbank",
    # Global banks, neo-banks, payment gateways & crypto
    "paypal.com",
    "stripe.com",
    "revolut",
    "wise.com",
    "monzo",
    "n26.com",
    "chase.com",
    "bankofamerica",
    "wellsfargo",
    "hsbc",
    "barclays",
    "bunq",
    "adyen",
    "payoneer",
    "skrill",
    "neteller",
    "binance.com",
    "bybit.com",
    "okx.com",
    "coinbase.com",
    "kraken",
    "kucoin",
    "gate.io",
    "htx",
    "mexc",
    "bitget",
    "metamask",
    "phantom.app",
    "ledger.com",
    "trezor",
    "trustwallet",
    "exodus",
    "rabby",
    # Account & messaging portals
    "accounts.google",
    "id.vk.com",
    "passport.yandex",
    "web.telegram",
    "my.telegram",
)

_SENSITIVE_URL_PARTS = (
    "login",
    "signin",
    "sign-in",
    "auth",
    "oauth",
    "checkout",
    "payment",
    "oplata",
    "3ds",
    "password",
    "reset-password",
    "seed-phrase",
    "/bank",
    "/finance",
    "/wallet",
    "/billing",
)

_BANK_DOMAIN_RE = re.compile(
    r"(?:^|[.\-])(?:[a-z0-9\-]*bank[a-z0-9\-]*|ibanking|ebanking|onlinebank\w*|wallet|billing|oplata|kassa|acquiring|pay|payments|broker)(?:$|[.\-])",
    re.IGNORECASE,
)

_SENSITIVE_TITLE_MARKERS = (
    "интернет-банк",
    "онлайн-банк",
    "мобильный банк",
    "личный кабинет банка",
    "сбербанк онлайн",
    "альфа-онлайн",
    "втб онлайн",
    "т-банк",
    "тинькофф банк",
    "озон банк",
    "яндекс пэй",
    "яндекс банк",
    "онлайн-оплата",
    "оплата картой",
    "подтверждение платежа",
    "3d-secure",
    "3-d secure",
    "online banking",
    "internet banking",
    "mobile banking",
    "credit card payment",
    "seed phrase",
    "recovery phrase",
)

_VIDEO_PLAYER_PROCS = {
    "vlc.exe",
    "mpv.exe",
    "mpc-hc64.exe",
    "mpc-hc.exe",
    "potplayermini64.exe",
    "potplayermini.exe",
    "kmplayer.exe",
    "kodi.exe",
}

_BROWSER_PROCS = {
    "brave.exe",
    "chrome.exe",
    "msedge.exe",
    "browser.exe",
    "opera.exe",
    "firefox.exe",
    "vivaldi.exe",
    "arc.exe",
}

_SITE_ALIASES: dict[str, tuple[str, ...]] = {
    "ozon": ("озон", "ozon", "ozon.ru"),
    "wildberries": ("вб", "вайлдберриз", "валдберис", "wildberries", "wb"),
    "avito": ("авито", "avito"),
    "youtube": ("ютуб", "ютюб", "youtube", "youtu.be"),
    "github": ("гитхаб", "гит", "github"),
    "yandex": ("яндекс", "yandex", "ya.ru"),
    "market": ("яндекс маркет", "маркет", "market.yandex"),
    "dns": ("днс", "dns-shop"),
    "mvideo": ("мвидео", "mvideo"),
    "aliexpress": ("али", "алик", "алиэкспресс", "aliexpress"),
    "amazon": ("амазон", "amazon"),
    "vk": ("вк", "вконтакте", "vk.com"),
    "twitch": ("твич", "twitch"),
    "kinopoisk": ("кинопоиск", "kinopoisk"),
    "reddit": ("реддит", "reddit"),
    "steam": ("стим", "steam", "steampowered"),
    "habr": ("хабр", "habr"),
    "google": ("гугл", "google"),
}

_ALIAS_TO_KEY: dict[str, tuple[str, ...]] = {}
for _s_key, _s_words in _SITE_ALIASES.items():
    for _sw in _s_words:
        for _tok in re.findall(r"[a-zа-яё0-9]+", _sw.lower()):
            _ALIAS_TO_KEY.setdefault(_tok, _s_words)

_STOP_WORDS = {
    "помнишь",
    "вчера",
    "позавчера",
    "сегодня",
    "неделю",
    "назад",
    "смотрел",
    "смотрела",
    "открывал",
    "открывала",
    "искал",
    "искала",
    "читал",
    "читала",
    "видел",
    "видела",
    "заходил",
    "копался",
    "листал",
    "находил",
    "была",
    "было",
    "были",
    "открой",
    "найди",
    "покажи",
    "верни",
    "достань",
    "вспомни",
    "пожалуйста",
    "пятница",
    "friday",
    "там",
    "где",
    "что",
    "как",
    "какой",
    "какую",
    "какая",
    "про",
    "для",
    "через",
    "около",
    "после",
    "перед",
    "remember",
    "yesterday",
    "today",
    "open",
    "find",
    "show",
    "looked",
    "viewed",
    "saw",
    "visited",
    "was",
    "that",
    "this",
    "the",
    "from",
    "with",
    "about",
}

_RU_LONG_SUFFIXES = (
    "иями",
    "ями",
    "ами",
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ием",
    "ою",
    "ею",
    "ую",
    "юю",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ый",
    "ий",
    "ой",
    "ей",
    "ом",
    "ем",
    "ам",
    "ям",
    "ах",
    "ях",
    "ов",
    "ев",
)
_RU_SHORT_SUFFIXES = ("у", "ю", "е", "и", "а", "о", "ы", "я", "ь")
_EN_SUFFIXES = ("ing", "ed", "es", "s")


def _stem_word(word: str) -> str:
    """Lightweight RU/EN inflection stemmer so Russian cases match cleanly in FTS5."""
    w = (word or "").strip().lower().replace("ё", "е")
    if len(w) <= 3 or w.isdigit():
        return w
    if re.search(r"[а-я]", w):
        if len(w) >= 6:
            for suf in _RU_LONG_SUFFIXES:
                if w.endswith(suf) and len(w) - len(suf) >= 4:
                    return w[: -len(suf)]
        if len(w) >= 5:
            for suf in _RU_SHORT_SUFFIXES:
                if w.endswith(suf) and len(w) - len(suf) >= 4:
                    return w[: -len(suf)]
        return w
    for suf in _EN_SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def _tokenize(text: str) -> list[str]:
    clean = (text or "").lower().replace("ё", "е")
    return re.findall(r"[a-zа-я0-9]{2,}", clean)


def _extract_domain(url: str) -> str:
    return extract_url_domain(url, require_http=True)


def canonicalize_recall_url(url: str) -> str:
    """Strip fragments and noisy tracking query parameters so identical pages deduplicate cleanly."""
    raw = (url or "").strip()
    if not raw or not raw.lower().startswith(("http://", "https://")):
        return raw[:700]
    try:
        parsed = urlparse(raw)
        clean_params = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=False)
            if k.lower() not in _NOISY_URL_QUERY_KEYS
            and not any(k.lower().startswith(pref) for pref in _NOISY_URL_QUERY_PREFIXES)
        ]
        path = parsed.path or "/"
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        canon = urlunparse(
            (
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                path,
                "",
                urlencode(clean_params, doseq=True),
                "",
            )
        )
        return canon[:700]
    except Exception:
        return raw[:700]


def _scrub_sensitive_text(text: str) -> str:
    """Strip passwords, tokens, bearer headers, and card numbers before writing to recall.db."""
    out = (text or "").strip()
    if not out:
        return ""
    out = re.sub(r"(?i)\b(?:bearer|token|api[_-]?key|password|secret)\s*[:=]?\s*[A-Za-z0-9._\-/+=]{6,}", "[REDACTED]", out)
    out = re.sub(r"\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{16,})\b", "[REDACTED]", out)
    out = re.sub(r"\b(?:\d[ -]*?){13,19}\b", "[CARD]", out)
    return re.sub(r"\s+", " ", out).strip()


def is_private_context(app: str, title: str, url: str = "") -> bool:
    """Return True if an active window/page must NEVER be stored in Local Recall."""
    a_low = (app or "").strip().lower()
    t_low = (title or "").strip().lower()
    u_low = (url or "").strip().lower()
    dom = _extract_domain(u_low)

    if any(p in a_low for p in _BLACKLIST_PROCS):
        return True
    combined = f"{t_low} {u_low}"
    if any(m in combined for m in _INCOGNITO_MARKERS):
        return True
    if dom and (
        any(dom == b or dom.endswith("." + b) or b in dom for b in _BLACKLIST_DOMAINS)
        or _BANK_DOMAIN_RE.search(dom)
    ):
        return True
    if any(m in t_low for m in _SENSITIVE_TITLE_MARKERS):
        return True
    if u_low and any(part in u_low for part in _SENSITIVE_URL_PARTS):
        return True
    if u_low.startswith(("chrome://", "brave://", "edge://", "about:", "chrome-extension://")):
        return True
    return False


def _build_search_blob(app: str, domain: str, url: str, title: str, snippet: str) -> str:
    raw = " ".join(p for p in (app, domain, url, title, snippet) if p)
    tokens = _tokenize(raw)
    bag: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        for cand in (tok, _stem_word(tok)):
            if cand and cand not in seen:
                seen.add(cand)
                bag.append(cand)
        alias_group = _ALIAS_TO_KEY.get(tok)
        if alias_group:
            for al in alias_group:
                for at in _tokenize(al):
                    for cand in (at, _stem_word(at)):
                        if cand and cand not in seen:
                            seen.add(cand)
                            bag.append(cand)
    return " ".join(bag)[:2500]


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or RECALL_DB_PATH
    migrate_legacy_data_file(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(target), check_same_thread=False)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.OperationalError:
        pass
    return con


def _ensure_recall_db(db_path: Path | None = None) -> None:
    global _FTS5_OK
    target = db_path or RECALL_DB_PATH
    key = str(target.resolve())
    if key in _INITIALIZED_PATHS and target.exists():
        return
    with _RECALL_LOCK:
        if key in _INITIALIZED_PATHS and target.exists():
            return
        con = _connect(target)
        try:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS recall_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    last_seen_ts REAL NOT NULL,
                    kind TEXT NOT NULL,
                    app TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    snippet TEXT NOT NULL,
                    search_blob TEXT NOT NULL
                )
                """
            )
            con.execute("CREATE INDEX IF NOT EXISTS idx_recall_ts ON recall_events(last_seen_ts DESC)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_recall_url ON recall_events(domain, url)")
            try:
                con.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS recall_events_fts "
                    "USING fts5(event_id UNINDEXED, title, domain, url, snippet, search_blob)"
                )
                _FTS5_OK = True
            except sqlite3.OperationalError:
                _FTS5_OK = False
            con.commit()
            _INITIALIZED_PATHS.add(key)
        finally:
            con.close()


def record_recall_event(
    kind: str,
    app: str,
    title: str,
    url: str = "",
    snippet: str = "",
    *,
    ts: float | None = None,
    db_path: Path | None = None,
) -> int:
    """Record a desktop/browser context event locally with dedup and privacy filtering."""
    clean_app = (app or "").strip()[:64]
    clean_title = _scrub_sensitive_text(title)[:240]
    clean_url = canonicalize_recall_url(url)[:700]
    if clean_title.lower() in _IGNORED_WINDOW_TITLES and not clean_url:
        return 0
    if is_private_context(clean_app, clean_title, clean_url):
        return 0

    clean_snippet = _scrub_sensitive_text(snippet)[:550]
    domain = _extract_domain(clean_url)
    now = float(ts) if ts is not None else time.time()
    blob = _build_search_blob(clean_app, domain, clean_url, clean_title, clean_snippet)
    if not blob:
        return 0

    _ensure_recall_db(db_path)
    with _RECALL_LOCK:
        con = _connect(db_path)
        try:
            if clean_url:
                row = con.execute(
                    "SELECT id, last_seen_ts, snippet, title FROM recall_events "
                    "WHERE url = ? ORDER BY last_seen_ts DESC LIMIT 1",
                    (clean_url,),
                ).fetchone()
            else:
                row = con.execute(
                    "SELECT id, last_seen_ts, snippet, title FROM recall_events "
                    "WHERE app = ? AND title = ? ORDER BY last_seen_ts DESC LIMIT 1",
                    (clean_app, clean_title),
                ).fetchone()

            if row and abs(now - float(row[1])) <= _DEDUP_WINDOW_SEC:
                ev_id = int(row[0])
                old_snip = str(row[2] or "")
                old_title = str(row[3] or "")
                new_snip = clean_snippet if len(clean_snippet) > len(old_snip) else old_snip
                new_title = clean_title if len(clean_title) >= len(old_title) else old_title
                new_blob = _build_search_blob(clean_app, domain, clean_url, new_title, new_snip)
                con.execute(
                    "UPDATE recall_events SET last_seen_ts = ?, title = ?, snippet = ?, search_blob = ? WHERE id = ?",
                    (max(now, float(row[1])), new_title, new_snip, new_blob, ev_id),
                )
                if _FTS5_OK:
                    con.execute("DELETE FROM recall_events_fts WHERE event_id = ?", (ev_id,))
                    con.execute(
                        "INSERT INTO recall_events_fts (event_id, title, domain, url, snippet, search_blob) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (ev_id, new_title, domain, clean_url, new_snip, new_blob),
                    )
                con.commit()
                return ev_id

            cur = con.execute(
                "INSERT INTO recall_events (ts, last_seen_ts, kind, app, domain, url, title, snippet, search_blob) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now, now, str(kind or "window")[:24], clean_app, domain, clean_url, clean_title, clean_snippet, blob),
            )
            ev_id = int(cur.lastrowid or 0)
            if _FTS5_OK and ev_id > 0:
                con.execute(
                    "INSERT INTO recall_events_fts (event_id, title, domain, url, snippet, search_blob) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (ev_id, clean_title, domain, clean_url, clean_snippet, blob),
                )
            con.commit()
            return ev_id
        finally:
            con.close()


def prune_recall(
    retention_days: int | None = None,
    max_rows: int = _MAX_ROWS_DEFAULT,
    *,
    db_path: Path | None = None,
) -> int:
    """Delete expired events older than retention_days and cap total rows."""
    _ensure_recall_db(db_path)
    days = int(retention_days) if retention_days is not None else get_recall_retention_days()
    cutoff = time.time() - max(1, days) * 86400.0
    removed = 0
    with _RECALL_LOCK:
        con = _connect(db_path)
        try:
            old_ids = [
                int(r[0])
                for r in con.execute("SELECT id FROM recall_events WHERE last_seen_ts < ?", (cutoff,)).fetchall()
            ]
            if old_ids:
                con.executemany("DELETE FROM recall_events WHERE id = ?", [(i,) for i in old_ids])
                if _FTS5_OK:
                    con.executemany("DELETE FROM recall_events_fts WHERE event_id = ?", [(i,) for i in old_ids])
                removed += len(old_ids)

            cnt = int(con.execute("SELECT COUNT(*) FROM recall_events").fetchone()[0])
            if cnt > max_rows:
                overflow_ids = [
                    int(r[0])
                    for r in con.execute(
                        "SELECT id FROM recall_events ORDER BY last_seen_ts DESC LIMIT -1 OFFSET ?",
                        (int(max_rows),),
                    ).fetchall()
                ]
                if overflow_ids:
                    con.executemany("DELETE FROM recall_events WHERE id = ?", [(i,) for i in overflow_ids])
                    if _FTS5_OK:
                        con.executemany("DELETE FROM recall_events_fts WHERE event_id = ?", [(i,) for i in overflow_ids])
                    removed += len(overflow_ids)
            con.commit()
        finally:
            con.close()
    return removed


def clear_recall(older_than_days: int | None = None, *, db_path: Path | None = None) -> dict[str, Any]:
    """Delete all Recall rows (or older than N days) and reclaim disk space."""
    _ensure_recall_db(db_path)
    with _RECALL_LOCK:
        con = _connect(db_path)
        try:
            if older_than_days is not None and int(older_than_days) > 0:
                cutoff = time.time() - int(older_than_days) * 86400.0
                ids = [
                    int(r[0])
                    for r in con.execute("SELECT id FROM recall_events WHERE last_seen_ts < ?", (cutoff,)).fetchall()
                ]
                con.executemany("DELETE FROM recall_events WHERE id = ?", [(i,) for i in ids])
                if _FTS5_OK and ids:
                    con.executemany("DELETE FROM recall_events_fts WHERE event_id = ?", [(i,) for i in ids])
                deleted = len(ids)
            else:
                deleted = int(con.execute("SELECT COUNT(*) FROM recall_events").fetchone()[0])
                con.execute("DELETE FROM recall_events")
                if _FTS5_OK:
                    con.execute("DELETE FROM recall_events_fts")
            con.commit()
            try:
                con.execute("VACUUM")
            except Exception:
                pass
        finally:
            con.close()
    with _CURSOR_LOCK:
        _RECALL_CURSOR.update({"query": "", "candidates": [], "index": 0, "ts": 0.0})
    return {"ok": True, "deleted": deleted}


def _format_rel_time(ts_val: float) -> str:
    now_lt = time.localtime()
    ev_lt = time.localtime(ts_val)
    hhmm = time.strftime("%H:%M", ev_lt)
    today_date = (now_lt.tm_year, now_lt.tm_yday)
    ev_date = (ev_lt.tm_year, ev_lt.tm_yday)
    if ev_date == today_date:
        return f"сегодня {hhmm}"
    yest_lt = time.localtime(time.time() - 86400.0)
    if ev_date == (yest_lt.tm_year, yest_lt.tm_yday):
        return f"вчера {hhmm}"
    return time.strftime("%d.%m %H:%M", ev_lt)


def _format_event_row(row: tuple[Any, ...], score: float = 0.0) -> dict[str, Any]:
    ev_id, ts_v, last_ts, kind, app, dom, url, title, snippet = row[:9]
    return {
        "id": int(ev_id),
        "ts": float(last_ts or ts_v),
        "when": _format_rel_time(float(last_ts or ts_v)),
        "kind": str(kind),
        "app": str(app),
        "domain": str(dom),
        "url": str(url),
        "title": str(title),
        "snippet": str(snippet)[:260],
        "score": round(score, 2),
    }


def _parse_time_window(query: str, days: int | None) -> tuple[list[str], float]:
    low = (query or "").lower().replace("ё", "е")
    win_days = days
    if win_days is None:
        if any(k in low for k in ("позавчера", "day before yesterday")):
            win_days = 3
        elif any(k in low for k in ("вчера", "yesterday")):
            win_days = 2
        elif any(k in low for k in ("сегодня", "today")):
            win_days = 1
        elif any(k in low for k in ("недел", "last week")):
            win_days = 8
    since_ts = (time.time() - max(1, int(win_days)) * 86400.0) if win_days is not None else 0.0

    tokens: list[str] = []
    seen: set[str] = set()
    for tok in _tokenize(low):
        if tok in _STOP_WORDS:
            continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens, since_ts


def _expand_query_groups(tokens: list[str]) -> list[list[str]]:
    """Expand each token into (token, stem, site-aliases) OR-group for high recall."""
    groups: list[list[str]] = []
    for tok in tokens:
        opts: list[str] = []
        seen: set[str] = set()
        for c in (tok, _stem_word(tok)):
            if c and c not in seen:
                seen.add(c)
                opts.append(c)
        if tok in _ALIAS_TO_KEY:
            for al in _ALIAS_TO_KEY[tok]:
                for at in _tokenize(al):
                    for c in (at, _stem_word(at)):
                        if c and c not in seen:
                            seen.add(c)
                            opts.append(c)
        groups.append(opts)
    return groups


def has_active_recall_cursor() -> bool:
    """Return True if a multi-candidate Recall query was recently run (allows 'другая/не то' follow-ups)."""
    with _CURSOR_LOCK:
        cands = _RECALL_CURSOR.get("candidates") or []
        ts_v = float(_RECALL_CURSOR.get("ts") or 0.0)
        return bool(cands) and (time.monotonic() - ts_v) <= _CURSOR_TTL_SEC


def search_recall(
    query: str,
    *,
    days: int | None = None,
    limit: int = 8,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Search Local Recall using FTS5 + RU/EN stems + domain aliases + recency ranking."""
    _ensure_recall_db(db_path)
    clean_q = (query or "").strip()
    cap = max(1, min(20, int(limit or 8)))
    tokens, since_ts = _parse_time_window(clean_q, days)
    groups = _expand_query_groups(tokens)

    if not groups:
        rec = recent_recall(limit=cap, days=days or 7, db_path=db_path)
        with _CURSOR_LOCK:
            _RECALL_CURSOR.update(
                {"query": clean_q, "candidates": rec, "index": 0, "ts": time.monotonic()}
            )
        return {
            "status": "ok",
            "query": clean_q,
            "count": len(rec),
            "matches": rec,
            "has_more": len(rec) > 1,
        }

    fts_terms: list[str] = []
    for grp in groups[:6]:
        terms_g = [f"{re.sub(r'[^a-zа-я0-9]', '', t)}*" for t in grp if len(t) >= 2]
        if terms_g:
            fts_terms.append("(" + " OR ".join(terms_g[:5]) + ")")
    fts_expr = " OR ".join(fts_terms)

    rows_by_id: dict[int, tuple[Any, ...]] = {}
    with _RECALL_LOCK:
        con = _connect(db_path)
        try:
            if _FTS5_OK and fts_expr:
                try:
                    raw = con.execute(
                        "SELECT e.id, e.ts, e.last_seen_ts, e.kind, e.app, e.domain, e.url, e.title, e.snippet, e.search_blob "
                        "FROM recall_events e "
                        "JOIN recall_events_fts f ON e.id = f.event_id "
                        "WHERE recall_events_fts MATCH ? AND e.last_seen_ts >= ? "
                        "ORDER BY e.last_seen_ts DESC LIMIT 120",
                        (fts_expr, since_ts),
                    ).fetchall()
                    for r in raw:
                        rows_by_id[int(r[0])] = r
                except sqlite3.OperationalError:
                    pass

            if len(rows_by_id) < 20:
                like_clauses: list[str] = []
                like_args: list[Any] = [since_ts]
                for grp in groups[:6]:
                    for cand in grp[:4]:
                        if len(cand) >= 2:
                            like_clauses.append("(e.search_blob LIKE ? OR LOWER(e.title) LIKE ? OR LOWER(e.url) LIKE ?)")
                            pat = f"%{cand}%"
                            like_args.extend([pat, pat, pat])
                if like_clauses:
                    sql = (
                        "SELECT e.id, e.ts, e.last_seen_ts, e.kind, e.app, e.domain, e.url, e.title, e.snippet, e.search_blob "
                        "FROM recall_events e "
                        f"WHERE e.last_seen_ts >= ? AND ({' OR '.join(like_clauses)}) "
                        "ORDER BY e.last_seen_ts DESC LIMIT 120"
                    )
                    for r in con.execute(sql, like_args).fetchall():
                        rows_by_id.setdefault(int(r[0]), r)
        finally:
            con.close()

    now_ts = time.time()
    scored: list[tuple[float, dict[str, Any]]] = []
    seen_targets: set[str] = set()

    # Score candidate rows by matched token groups, title/domain/product hits, and freshness
    sorted_rows = sorted(rows_by_id.values(), key=lambda x: float(x[2] or 0.0), reverse=True)
    for row in sorted_rows:
        url_s = str(row[6] or "")
        title_s = str(row[7] or "")
        canon = url_s or f"{row[4]}::{title_s}"
        if canon in seen_targets:
            continue

        dom_low = str(row[5] or "").lower()
        title_low = title_s.lower().replace("ё", "е")
        snip_low = str(row[8] or "").lower().replace("ё", "е")
        url_low = url_s.lower()
        blob_low = str(row[9] or "").lower()

        matched_groups = 0
        title_hits = 0
        domain_hits = 0
        for grp in groups:
            hit_blob = any(c in blob_low or c in title_low or c in snip_low or c in url_low for c in grp)
            if hit_blob:
                matched_groups += 1
                if any(c in title_low for c in grp):
                    title_hits += 1
                if dom_low and any(c in dom_low for c in grp):
                    domain_hits += 1

        if matched_groups == 0:
            continue

        age_hours = max(0.0, (now_ts - float(row[2] or now_ts)) / 3600.0)
        recency_bonus = max(0.0, 4.0 - min(4.0, age_hours / 48.0))
        product_bonus = (
            2.5
            if any(seg in url_low for seg in ("/product", "/item", "/tovar", "/dp/", "/watch", "/p/"))
            else 0.0
        )
        search_page_penalty = -1.5 if ("/search" in url_low and product_bonus == 0.0) else 0.0
        snippet_bonus = 1.0 if len(snip_low) >= 40 else 0.0
        score = (
            matched_groups * 10.0
            + title_hits * 4.0
            + domain_hits * 5.0
            + product_bonus
            + snippet_bonus
            + recency_bonus
            + search_page_penalty
        )
        seen_targets.add(canon)
        scored.append((score, _format_event_row(row, score=score)))

    scored.sort(key=lambda pair: (pair[0], pair[1]["ts"]), reverse=True)
    matches = [item for _, item in scored[:cap]]

    with _CURSOR_LOCK:
        _RECALL_CURSOR.update(
            {
                "query": clean_q,
                "candidates": matches,
                "index": 0,
                "ts": time.monotonic(),
            }
        )
    return {
        "status": "ok",
        "query": clean_q,
        "count": len(matches),
        "matches": matches,
        "has_more": len(matches) > 1,
    }


def next_recall_candidate() -> dict[str, Any]:
    """Advance to the next ranked candidate when the user says 'не то, другую'."""
    with _CURSOR_LOCK:
        ts_v = float(_RECALL_CURSOR.get("ts") or 0.0)
        cands = list(_RECALL_CURSOR.get("candidates") or [])
        if not cands or (time.monotonic() - ts_v) > _CURSOR_TTL_SEC:
            return {
                "status": "empty",
                "message": "Нет активного списка прошлых совпадений. Уточни, что именно открыть из истории.",
            }
        next_idx = int(_RECALL_CURSOR.get("index") or 0) + 1
        if next_idx >= len(cands):
            return {
                "status": "exhausted",
                "message": "Других подходящих вариантов из того поиска больше не осталось.",
                "shown_count": len(cands),
            }
        _RECALL_CURSOR["index"] = next_idx
        _RECALL_CURSOR["ts"] = time.monotonic()
        cand = cands[next_idx]
        remaining = cands[next_idx + 1 : next_idx + 4]
        return {
            "status": "ok",
            "query": _RECALL_CURSOR.get("query") or "",
            "candidate": cand,
            "position": next_idx + 1,
            "total": len(cands),
            "remaining": len(cands) - next_idx - 1,
            "remaining_preview": [
                {"title": r.get("title"), "domain": r.get("domain"), "when": r.get("when"), "url": r.get("url")}
                for r in remaining
            ],
        }


def recent_recall(limit: int = 12, days: int = 2, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return the most recent deduplicated Local Recall events."""
    _ensure_recall_db(db_path)
    cap = max(1, min(30, int(limit or 12)))
    since_ts = time.time() - max(1, int(days or 2)) * 86400.0
    with _RECALL_LOCK:
        con = _connect(db_path)
        try:
            rows = con.execute(
                "SELECT id, ts, last_seen_ts, kind, app, domain, url, title, snippet "
                "FROM recall_events WHERE last_seen_ts >= ? "
                "ORDER BY last_seen_ts DESC LIMIT ?",
                (since_ts, cap * 4),
            ).fetchall()
        finally:
            con.close()

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        raw_u = str(row[6] or "")
        canon = canonicalize_recall_url(raw_u) or raw_u or f"{row[4]}::{row[7]}"
        if canon in seen:
            continue
        seen.add(canon)
        out.append(_format_event_row(row))
        if len(out) >= cap:
            break
    return out


def get_recall_stats(*, db_path: Path | None = None) -> dict[str, Any]:
    """Return count, DB size in KB, timestamps, and latest 10 unique items for Web Panel."""
    target = db_path or RECALL_DB_PATH
    _ensure_recall_db(target)
    with _RECALL_LOCK:
        con = _connect(target)
        try:
            cnt, min_ts, max_ts = con.execute(
                "SELECT COUNT(*), MIN(ts), MAX(last_seen_ts) FROM recall_events"
            ).fetchone()
        finally:
            con.close()
    size_kb = round(target.stat().st_size / 1024.0, 1) if target.exists() else 0.0
    return {
        "count": int(cnt or 0),
        "size_kb": size_kb,
        "oldest_ts": float(min_ts or 0.0),
        "newest_ts": float(max_ts or 0.0),
        "recent": recent_recall(limit=10, days=max(1, get_recall_retention_days()), db_path=target),
    }


def _is_fullscreen_window(hwnd: int) -> bool:
    try:
        if not hwnd or not win32gui.IsWindowVisible(hwnd):
            return False
        left, top_y, right, bottom = win32gui.GetWindowRect(hwnd)
        w = right - left
        h = bottom - top_y
        if w <= 0 or h <= 0:
            return False
        mon = get_monitor_ltrb_for_hwnd(hwnd)
        if mon is not None:
            sw = mon[2] - mon[0]
            sh = mon[3] - mon[1]
        else:
            sw = win32gui.GetSystemMetrics(0)
            sh = win32gui.GetSystemMetrics(1)
        return w >= sw - 8 and h >= sh - 8
    except Exception:
        return False


def _is_video_url(url: str) -> bool:
    u = (url or "").lower()
    return any(
        m in u
        for m in (
            "youtube.com/watch",
            "youtu.be/",
            "twitch.tv/",
            "kinopoisk.ru/film",
            "kinopoisk.ru/series",
            "netflix.com/watch",
            "vk.com/video",
            "okko.tv",
            "wink.ru",
        )
    )


class RecallWatcher:
    """Ultra-lightweight daemon (~0.02% CPU, 0 screenshots) capturing active context every 6s."""

    def __init__(self, poll_sec: float = 6.0) -> None:
        self.poll_sec = poll_sec
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_state_key: str = ""
        self._paused_media_key: str = ""
        self._dwell_tab_key: str = ""
        self._dwell_ticks: int = 0
        self._enriched_urls: dict[str, float] = {}
        self._last_prune_ts: float = 0.0
        self._last_hwnd: int = 0
        self._last_title: str = ""
        self._last_proc: str = ""

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, name="friday-recall-watcher", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=1.5)

    def _run(self) -> None:
        while not self._stop_event.wait(self.poll_sec):
            try:
                self._tick()
            except Exception as exc:
                log_event("WARN", f"recall_tick: {exc}")

    def _tick(self) -> None:
        if not is_recall_enabled():
            return

        now_m = time.monotonic()
        if (now_m - self._last_prune_ts) >= 21600.0:
            self._last_prune_ts = now_m
            try:
                prune_recall()
            except Exception:
                pass

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if (
            hwnd == self._last_hwnd
            and title == self._last_title
            and self._last_proc
            and self._last_proc not in _BROWSER_PROCS
            and self._last_proc != "explorer.exe"
        ):
            return

        proc = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid:
                proc = (psutil.Process(pid).name() or "").strip().lower()
        except Exception:
            proc = ""
        self._last_hwnd = hwnd
        self._last_title = title
        self._last_proc = proc

        # Game auto-pause: record 1 entry per game session, then sleep with 0 overhead
        if is_recall_pause_in_games() and is_game_mode_active():
            g_key = f"game:{proc}:{title[:60]}"
            if self._paused_media_key != g_key:
                self._paused_media_key = g_key
                record_recall_event("game", proc or "game", title or proc, snippet="Игровая сессия")
            return

        is_fs = _is_fullscreen_window(hwnd)
        if is_recall_pause_in_games() and proc in _VIDEO_PLAYER_PROCS and is_fs:
            v_key = f"video:{proc}:{title[:80]}"
            if self._paused_media_key != v_key:
                self._paused_media_key = v_key
                record_recall_event("media", proc, title, snippet="Полноэкранный видеоплеер")
            return

        if proc in _BROWSER_PROCS and is_bridge_connected():
            tabs_res = browser_list_tabs(use_cache=True)
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            active_tab = next((t for t in tabs if t.get("active")), None) or (tabs[0] if tabs else None)
            if active_tab:
                tab_url = str(active_tab.get("url") or "").strip()
                tab_title = str(active_tab.get("title") or title or "").strip()
                tab_id = int(active_tab.get("id") or 0)
                is_aud = bool(active_tab.get("audible"))

                if is_recall_pause_in_games() and is_fs and (is_aud or _is_video_url(tab_url)):
                    m_key = f"fs_web:{tab_url[:140]}"
                    if self._paused_media_key != m_key:
                        self._paused_media_key = m_key
                        record_recall_event("media", proc, tab_title, url=tab_url, snippet="Полноэкранное видео")
                    return

                self._paused_media_key = ""
                if tab_url:
                    tab_key = f"{tab_id}:{tab_url}"
                    if tab_key != self._dwell_tab_key:
                        self._dwell_tab_key = tab_key
                        self._dwell_ticks = 0
                        record_recall_event("browser", proc, tab_title, url=tab_url)
                    else:
                        self._dwell_ticks += 1
                        last_enr = float(self._enriched_urls.get(tab_url, 0.0))
                        if (
                            self._dwell_ticks == 1
                            and (now_m - last_enr) >= 600.0
                            and not is_private_context(proc, tab_title, tab_url)
                            and not _is_video_url(tab_url)
                        ):
                            self._enriched_urls[tab_url] = now_m
                            if len(self._enriched_urls) > 250:
                                self._enriched_urls.clear()
                            txt_res = _BRIDGE.call("read_text", {"max_chars": 450, "tab_id": tab_id}, timeout=2.5)
                            snip = str(txt_res.get("text") or "") if isinstance(txt_res, dict) else ""
                            if snip.strip():
                                record_recall_event("browser", proc, tab_title, url=tab_url, snippet=snip)
                    return

        self._paused_media_key = ""
        if proc == "explorer.exe":
            try:
                exp = get_explorer_context()
                af = str(exp.get("active_folder") or "").strip()
                if af and f"exp:{af}" != self._last_state_key:
                    self._last_state_key = f"exp:{af}"
                    record_recall_event("folder", proc, title or af, url=af, snippet=f"Папка Проводника: {af}")
                return
            except Exception:
                pass

        state_key = f"{proc}:{title[:100]}"
        if state_key != self._last_state_key and title:
            self._last_state_key = state_key
            rec_kind = "browser" if proc in _BROWSER_PROCS else "window"
            record_recall_event(rec_kind, proc or "desktop", title)


_WATCHER: RecallWatcher | None = None
_WATCHER_LOCK = threading.Lock()


def start_recall_watcher() -> None:
    """Start background Local Recall watcher (no-op if already running)."""
    global _WATCHER
    with _WATCHER_LOCK:
        if _WATCHER is None:
            _WATCHER = RecallWatcher()
        _WATCHER.start()


def stop_recall_watcher() -> None:
    """Stop background Local Recall watcher cleanly on app shutdown."""
    global _WATCHER
    with _WATCHER_LOCK:
        if _WATCHER is not None:
            _WATCHER.stop()
            _WATCHER = None
