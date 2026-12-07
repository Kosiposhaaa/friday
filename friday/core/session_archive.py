"""SQLite FTS5 cross-session dialog archive + Middle-Out context compressor."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from google.genai import types

from friday.config import DATA_DIR
from friday.core.storage_utils import migrate_legacy_data_file

ARCHIVE_DB_PATH: Path = DATA_DIR / "memory.db"

_ARCHIVE_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()
_FTS5_OK: bool = True


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or ARCHIVE_DB_PATH
    migrate_legacy_data_file(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(target), check_same_thread=False)


def _ensure_archive_db(db_path: Path | None = None) -> None:
    global _FTS5_OK
    target = db_path or ARCHIVE_DB_PATH
    key = str(target.resolve())
    if key in _INITIALIZED_PATHS and target.exists():
        return
    with _ARCHIVE_LOCK:
        if key in _INITIALIZED_PATHS and target.exists():
            return
        con = _connect(target)
        try:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS session_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    date_str TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'chat',
                    user_text TEXT NOT NULL,
                    assistant_text TEXT NOT NULL,
                    tools_used TEXT NOT NULL DEFAULT ''
                )
                """
            )
            try:
                con.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS session_turns_fts "
                    "USING fts5(turn_id UNINDEXED, user_text, assistant_text, tools_used)"
                )
                _FTS5_OK = True
            except sqlite3.OperationalError:
                _FTS5_OK = False
            con.commit()
            _INITIALIZED_PATHS.add(key)
        finally:
            con.close()


def archive_turn(
    user_text: str,
    assistant_text: str,
    *,
    source: str = "chat",
    tools_used: list[str] | None = None,
    db_path: Path | None = None,
) -> int:
    """Persist a completed user/assistant turn into SQLite FTS5 session archive."""
    u = (user_text or "").strip()
    a = (assistant_text or "").strip()
    if len(u) < 2 and len(a) < 2:
        return 0

    _ensure_archive_db(db_path)
    now = time.time()
    date_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    tools_csv = ", ".join(dict.fromkeys(str(t).strip() for t in (tools_used or []) if str(t).strip()))[:240]

    with _ARCHIVE_LOCK:
        con = _connect(db_path)
        try:
            cur = con.execute(
                "INSERT INTO session_turns (ts, date_str, source, user_text, assistant_text, tools_used) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now, date_str, str(source or "chat")[:32], u[:2000], a[:3000], tools_csv),
            )
            turn_id = int(cur.lastrowid or 0)
            if _FTS5_OK and turn_id > 0:
                con.execute(
                    "INSERT INTO session_turns_fts (turn_id, user_text, assistant_text, tools_used) "
                    "VALUES (?, ?, ?, ?)",
                    (turn_id, u[:2000], a[:3000], tools_csv),
                )
            con.commit()
            return turn_id
        finally:
            con.close()


def search_sessions(
    query: str,
    limit: int = 8,
    *,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Search historical turns using FTS5 prefix matching + LIKE fallback for Russian morphology."""
    _ensure_archive_db(db_path)
    clean = (query or "").strip()
    cap = max(1, min(30, int(limit or 8)))
    results: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    with _ARCHIVE_LOCK:
        con = _connect(db_path)
        try:
            if not clean:
                rows = con.execute(
                    "SELECT id, date_str, source, user_text, assistant_text, tools_used "
                    "FROM session_turns ORDER BY ts DESC, id DESC LIMIT ?",
                    (cap,),
                ).fetchall()
                return [
                    {
                        "id": int(r[0]),
                        "date_str": str(r[1]),
                        "source": str(r[2]),
                        "user_text": str(r[3]),
                        "assistant_text": str(r[4]),
                        "tools_used": str(r[5]),
                    }
                    for r in rows
                ]

            tokens = [t for t in re.findall(r"[\wа-яА-ЯёЁ]+", clean) if len(t) >= 2]
            if _FTS5_OK and tokens:
                fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:6])
                try:
                    rows = con.execute(
                        "SELECT s.id, s.date_str, s.source, s.user_text, s.assistant_text, s.tools_used "
                        "FROM session_turns_fts "
                        "JOIN session_turns s ON s.id = session_turns_fts.turn_id "
                        "WHERE session_turns_fts MATCH ? ORDER BY s.ts DESC, s.id DESC LIMIT ?",
                        (fts_expr, cap),
                    ).fetchall()
                    for r in rows:
                        tid = int(r[0])
                        if tid not in seen_ids:
                            seen_ids.add(tid)
                            results.append(
                                {
                                    "id": tid,
                                    "date_str": str(r[1]),
                                    "source": str(r[2]),
                                    "user_text": str(r[3]),
                                    "assistant_text": str(r[4]),
                                    "tools_used": str(r[5]),
                                }
                            )
                except sqlite3.OperationalError:
                    pass

            if len(results) < cap:
                terms = tokens or [clean]
                for term in terms[:4]:
                    pat = f"%{term.lower()}%"
                    rows = con.execute(
                        "SELECT id, date_str, source, user_text, assistant_text, tools_used "
                        "FROM session_turns "
                        "WHERE lower(user_text) LIKE ? OR lower(assistant_text) LIKE ? OR lower(tools_used) LIKE ? "
                        "ORDER BY ts DESC, id DESC LIMIT ?",
                        (pat, pat, pat, cap + len(seen_ids)),
                    ).fetchall()
                    for r in rows:
                        tid = int(r[0])
                        if tid not in seen_ids:
                            seen_ids.add(tid)
                            results.append(
                                {
                                    "id": tid,
                                    "date_str": str(r[1]),
                                    "source": str(r[2]),
                                    "user_text": str(r[3]),
                                    "assistant_text": str(r[4]),
                                    "tools_used": str(r[5]),
                                }
                            )
                            if len(results) >= cap:
                                break
                    if len(results) >= cap:
                        break
        finally:
            con.close()

    return results[:cap]


def get_session_archive_stats(db_path: Path | None = None) -> dict[str, Any]:
    """Return total archived turns count and latest turn timestamp string."""
    _ensure_archive_db(db_path)
    with _ARCHIVE_LOCK:
        con = _connect(db_path)
        try:
            cnt_row = con.execute("SELECT COUNT(*) FROM session_turns").fetchone()
            last_row = con.execute("SELECT date_str FROM session_turns ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
            return {
                "total_turns": int(cnt_row[0]) if cnt_row else 0,
                "latest_date": str(last_row[0]) if last_row else "",
            }
        finally:
            con.close()


def _item_role(item: Any) -> str:
    return str(item.get("role") if isinstance(item, dict) else getattr(item, "role", "") or "")


def _item_parts(item: Any) -> list[Any]:
    parts = item.get("parts") if isinstance(item, dict) else getattr(item, "parts", None)
    return list(parts or [])


def _is_plain_user_text_item(item: Any) -> bool:
    if _item_role(item) != "user":
        return False
    parts = _item_parts(item)
    if not parts:
        return False
    has_text = False
    for p in parts:
        if isinstance(p, dict):
            if p.get("function_response"):
                return False
            if p.get("text"):
                has_text = True
        else:
            if getattr(p, "function_response", None):
                return False
            if getattr(p, "text", None) and not getattr(p, "thought", False):
                has_text = True
    return has_text


def estimate_history_chars(history: list[Any]) -> int:
    """Estimate serialized character length of conversation history."""
    total = 0
    for item in history:
        for p in _item_parts(item):
            if isinstance(p, dict):
                total += len(str(p.get("text") or ""))
                if p.get("function_call"):
                    total += len(str(p["function_call"]))
                if p.get("function_response"):
                    total += len(str(p["function_response"]))
                continue
            txt = getattr(p, "text", None)
            if txt:
                total += len(str(txt))
            fc = getattr(p, "function_call", None)
            if fc:
                total += len(str(getattr(fc, "name", "") or "")) + len(str(getattr(fc, "args", "") or ""))
            fr = getattr(p, "function_response", None)
            if fr:
                total += len(str(getattr(fr, "name", "") or "")) + len(str(getattr(fr, "response", "") or ""))
    return total


def _summarize_middle_items(middle: list[Any]) -> str:
    lines: list[str] = []
    for item in middle:
        role = _item_role(item)
        for p in _item_parts(item):
            if isinstance(p, dict):
                txt = str(p.get("text") or "").strip().replace("\n", " ")
                fc = p.get("function_call")
                fr = p.get("function_response")
            else:
                txt = "" if getattr(p, "thought", False) else str(getattr(p, "text", "") or "").strip().replace("\n", " ")
                fc = getattr(p, "function_call", None)
                fr = getattr(p, "function_response", None)

            if fc:
                fname = fc.get("name") if isinstance(fc, dict) else getattr(fc, "name", "tool")
                fargs = fc.get("args") if isinstance(fc, dict) else getattr(fc, "args", {})
                act = fargs.get("action") if isinstance(fargs, dict) else ""
                lines.append(f"- шаг: {fname}({act or ''})")
            elif fr:
                r_obj = fr.get("response") if isinstance(fr, dict) else getattr(fr, "response", {})
                if isinstance(r_obj, dict) and r_obj.get("error"):
                    lines.append(f"  ошибка: {str(r_obj['error'])[:110]}")
            elif txt and not txt.startswith("[стар") and not txt.startswith("[Сжатая"):
                who = "Пользователь" if role == "user" else "Пятница"
                lines.append(f"- {who}: {txt[:160]}")

    if not lines:
        return ""
    # Deduplicate consecutive identical tool lines and enforce compact budget
    compact: list[str] = []
    for line in lines:
        if not compact or compact[-1] != line:
            compact.append(line)
    digest = "\n".join(compact[-28:])
    if len(digest) > 2200:
        digest = digest[:2200].rstrip() + "..."
    return digest


def compress_history_window(
    history: list[Any],
    *,
    max_chars: int = 36000,
    keep_head: int = 2,
    keep_tail: int = 10,
) -> tuple[list[Any], str]:
    """Middle-Out context compressor preserving head, recent tail, and tool-call pairing."""
    if len(history) <= keep_head + keep_tail + 2:
        return history, ""
    if estimate_history_chars(history) <= max_chars:
        return history, ""

    plain_user_indices = [i for i, item in enumerate(history) if _is_plain_user_text_item(item)]
    if len(plain_user_indices) < 3:
        return history, ""

    head_candidates = [i for i in plain_user_indices if i >= keep_head]
    head_end = head_candidates[0] if head_candidates else plain_user_indices[1]

    raw_tail = max(head_end + 2, len(history) - keep_tail)
    tail_candidates = [i for i in plain_user_indices if i >= raw_tail]
    if not tail_candidates:
        tail_candidates = [i for i in plain_user_indices if i > head_end]
    if not tail_candidates:
        return history, ""
    tail_start = tail_candidates[0]

    if tail_start <= head_end + 1:
        return history, ""

    middle = history[head_end:tail_start]
    digest = _summarize_middle_items(middle)
    if not digest:
        return history, ""

    summary_u = f"[Сжатая сводка середины диалога ({len(middle)} шагов)]\n{digest}"
    summary_m = "Приняла контекст предыдущих шагов, продолжаем."

    if isinstance(history[0], dict):
        mid_nodes: list[Any] = [
            {"role": "user", "parts": [{"text": summary_u}]},
            {"role": "model", "parts": [{"text": summary_m}]},
        ]
    else:
        mid_nodes = [
            types.Content(role="user", parts=[types.Part.from_text(text=summary_u)]),
            types.Content(role="model", parts=[types.Part.from_text(text=summary_m)]),
        ]

    return history[:head_end] + mid_nodes + history[tail_start:], digest
