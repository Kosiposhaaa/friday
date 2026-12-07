"""Two-tier personal memory for TARS: human-editable profile.md + SQLite FTS5 memory.db."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from friday.config import DATA_DIR
from friday.core.episodes import format_episodes_for_prompt
from friday.core.skills import format_skills_catalog_for_prompt
from friday.core.storage_utils import (
    atomic_write_text,
    migrate_legacy_data_file,
)
from friday.core.user_profile import format_user_profile_for_prompt

PROFILE_PATH: Path = DATA_DIR / "profile.md"
MEMORY_DB_PATH: Path = DATA_DIR / "memory.db"
MEMORY_PATH: Path = DATA_DIR / "memory.json"

_DEFAULT_PROFILE = """# Профиль пользователя Пятницы

- Имя: Пользователь (укажи здесь своё имя и как к тебе обращаться)
- Основной браузер: Brave (или Chrome/Edge)
- Мессенджер: AyuGram (Telegram)
- Музыка: Spotify (десктоп)
"""

_DB_LOCK = threading.Lock()
_DB_READY = False
_FTS5_OK = True


def load_profile_md() -> str:
    """Read profile.md, creating a default user profile template if missing."""
    migrate_legacy_data_file(PROFILE_PATH)
    if not PROFILE_PATH.exists():
        atomic_write_text(PROFILE_PATH, _DEFAULT_PROFILE.strip() + "\n")
        return _DEFAULT_PROFILE.strip()
    try:
        return PROFILE_PATH.read_text(encoding="utf-8").strip()
    except Exception:
        return _DEFAULT_PROFILE.strip()


def save_profile_md(content: str) -> dict[str, Any]:
    """Save updated profile.md content."""
    migrate_legacy_data_file(PROFILE_PATH)
    clean = (content or "").strip() + "\n"
    atomic_write_text(PROFILE_PATH, clean)
    return {"status": "saved", "chars": len(clean)}


def _connect() -> sqlite3.Connection:
    migrate_legacy_data_file(MEMORY_DB_PATH)
    MEMORY_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(MEMORY_DB_PATH), check_same_thread=False)
    return con


def _ensure_db() -> None:
    global _DB_READY, _FTS5_OK
    if _DB_READY and MEMORY_DB_PATH.exists():
        return
    with _DB_LOCK:
        if _DB_READY and MEMORY_DB_PATH.exists():
            return
        con = _connect()
        try:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    key TEXT PRIMARY KEY,
                    fact TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'user',
                    updated_at REAL NOT NULL
                )
                """
            )
            try:
                con.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(key, fact)"
                )
                _FTS5_OK = True
            except sqlite3.OperationalError:
                _FTS5_OK = False

            # Migrate legacy memory.json on first initialization
            migrate_legacy_data_file(MEMORY_PATH)
            count_row = con.execute("SELECT COUNT(*) FROM facts").fetchone()
            existing_count = int(count_row[0]) if count_row else 0
            if existing_count == 0 and MEMORY_PATH.exists():
                try:
                    legacy = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
                    if isinstance(legacy, dict):
                        now = time.time()
                        for raw_k, raw_v in legacy.items():
                            k = str(raw_k).strip().lower()
                            v = str(raw_v).strip()
                            if not k or not v:
                                continue
                            con.execute(
                                "INSERT OR REPLACE INTO facts (key, fact, source, updated_at) VALUES (?, ?, ?, ?)",
                                (k, v, "migrated", now),
                            )
                            if _FTS5_OK:
                                con.execute("DELETE FROM facts_fts WHERE key = ?", (k,))
                                con.execute(
                                    "INSERT INTO facts_fts (key, fact) VALUES (?, ?)", (k, v)
                                )
                except Exception:
                    pass
            con.commit()
            _DB_READY = True
        finally:
            con.close()


def load_memories() -> dict[str, str]:
    """Load saved key -> fact pairs from SQLite memory.db ordered by newest first."""
    _ensure_db()
    with _DB_LOCK:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT key, fact FROM facts ORDER BY updated_at DESC"
            ).fetchall()
            return {str(r[0]): str(r[1]) for r in rows}
        finally:
            con.close()


def save_memory_fact(key: str, fact: str, source: str = "user") -> dict[str, Any]:
    """Save or update a personal memory note in SQLite + FTS5."""
    clean_key = (key or "").strip().lower()
    clean_fact = (fact or "").strip()
    if not clean_key or not clean_fact:
        return {"status": "error", "error": "Нужны непустые key и fact."}

    _ensure_db()
    now = time.time()
    with _DB_LOCK:
        con = _connect()
        try:
            con.execute(
                "INSERT OR REPLACE INTO facts (key, fact, source, updated_at) VALUES (?, ?, ?, ?)",
                (clean_key, clean_fact, source, now),
            )
            if _FTS5_OK:
                con.execute("DELETE FROM facts_fts WHERE key = ?", (clean_key,))
                con.execute(
                    "INSERT INTO facts_fts (key, fact) VALUES (?, ?)",
                    (clean_key, clean_fact),
                )
            total_row = con.execute("SELECT COUNT(*) FROM facts").fetchone()
            con.commit()
            total = int(total_row[0]) if total_row else 0
        finally:
            con.close()

    return {
        "status": "saved",
        "key": clean_key,
        "fact": clean_fact,
        "source": source,
        "total": total,
    }


def delete_memory_fact(key: str) -> dict[str, Any]:
    """Delete a memory note by key from SQLite + FTS5."""
    clean_key = (key or "").strip().lower()
    if not clean_key:
        return {"status": "not_found", "key": clean_key}

    _ensure_db()
    with _DB_LOCK:
        con = _connect()
        try:
            cur = con.execute("DELETE FROM facts WHERE key = ?", (clean_key,))
            if _FTS5_OK:
                con.execute("DELETE FROM facts_fts WHERE key = ?", (clean_key,))
            total_row = con.execute("SELECT COUNT(*) FROM facts").fetchone()
            con.commit()
            deleted = cur.rowcount > 0
            total = int(total_row[0]) if total_row else 0
        finally:
            con.close()

    if deleted:
        return {"status": "deleted", "key": clean_key, "total": total}
    return {"status": "not_found", "key": clean_key}


def search_memories(query: str, limit: int = 8) -> list[dict[str, str]]:
    """Search saved facts via SQLite FTS5 with LIKE substring fallback for partial Russian queries."""
    clean = (query or "").strip()
    if not clean:
        items = load_memories()
        return [{"key": k, "fact": v} for k, v in list(items.items())[:limit]]

    _ensure_db()
    results: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    tokens = [t for t in re.findall(r"[\wа-яА-ЯёЁ]+", clean) if len(t) >= 2]

    with _DB_LOCK:
        con = _connect()
        try:
            if _FTS5_OK and tokens:
                fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:6])
                try:
                    rows = con.execute(
                        "SELECT f.key, f.fact, f.source FROM facts_fts "
                        "JOIN facts f ON f.key = facts_fts.key "
                        "WHERE facts_fts MATCH ? LIMIT ?",
                        (fts_expr, int(limit)),
                    ).fetchall()
                    for k, v, src in rows:
                        if k not in seen_keys:
                            seen_keys.add(k)
                            results.append({"key": str(k), "fact": str(v), "source": str(src)})
                except sqlite3.OperationalError:
                    pass

            if len(results) < limit:
                need = int(limit) - len(results)
                like_terms = tokens or [clean]
                for term in like_terms[:4]:
                    pat = f"%{term.lower()}%"
                    rows = con.execute(
                        "SELECT key, fact, source FROM facts "
                        "WHERE lower(key) LIKE ? OR lower(fact) LIKE ? "
                        "ORDER BY updated_at DESC LIMIT ?",
                        (pat, pat, need + len(seen_keys)),
                    ).fetchall()
                    for k, v, src in rows:
                        if k not in seen_keys:
                            seen_keys.add(k)
                            results.append({"key": str(k), "fact": str(v), "source": str(src)})
                            if len(results) >= limit:
                                break
                    if len(results) >= limit:
                        break
        finally:
            con.close()

    return results[:limit]


def format_memories_for_prompt() -> str:
    """Format Tier-1 profile.md + top 25 Tier-2 SQLite facts into a compact prompt block."""
    profile = load_profile_md()
    if len(profile) > 4500:
        profile = profile[:4500].rstrip() + "\n..."

    user_prof_block = format_user_profile_for_prompt()
    episodes_block = format_episodes_for_prompt()
    skills_block = format_skills_catalog_for_prompt()
    facts = load_memories()
    top_facts = list(facts.items())[:25]

    parts: list[str] = []
    if profile:
        parts.append("\n" + profile)
    if user_prof_block:
        parts.append(user_prof_block)
    if episodes_block:
        parts.append(episodes_block)
    if skills_block:
        parts.append(skills_block)
    if top_facts:
        lines = ["\nПамять фактов и контактов пользователя (используй сразу):"]
        for key, fact in top_facts:
            lines.append(f"- {key}: {fact}")
        parts.append("\n".join(lines))
    return "\n".join(parts)


def get_user_name(default: str = "") -> str:
    """Extract preferred user name dynamically from profile.md (returns default if unset or generic)."""
    profile = load_profile_md()
    if not profile:
        return default
    for raw_line in profile.splitlines():
        line = raw_line.strip()
        if re.match(r"^[-*]\s*имя\s*:", line, re.IGNORECASE):
            val = re.sub(r"^[-*]\s*имя\s*:\s*", "", line, flags=re.IGNORECASE).strip()
            pref_m = re.search(
                r"(?:обращайся(?:\s+ко\s+мне)?\s+только|зови(?:\s+меня)?|называй(?:\s+меня)?)\s*[«\"']?([А-ЯЁA-Z][а-яёa-zA-Z0-9_-]{1,24})",
                val,
                re.IGNORECASE,
            )
            if pref_m:
                cand = pref_m.group(1).strip()
                if cand.lower() not in {"пользователь", "user"}:
                    return cand
            first_m = re.match(r"^([А-ЯЁA-Z][а-яёa-zA-Z0-9_-]{1,24})", val)
            if first_m:
                cand = first_m.group(1).strip()
                if cand.lower() not in {"пользователь", "user"}:
                    return cand
    m_intro = re.search(r"меня\s+зовут\s+([А-ЯЁA-Z][а-яёa-zA-Z0-9_-]{1,24})", profile, re.IGNORECASE)
    if m_intro:
        cand = m_intro.group(1).strip()
        if cand.lower() not in {"пользователь", "user"}:
            return cand
    return default
