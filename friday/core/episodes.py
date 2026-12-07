"""Lightweight episodic memory in memory.db for past bookings, places, and orders."""

from __future__ import annotations

import datetime as _dt
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from friday.config import DATA_DIR
from friday.core.storage_utils import migrate_legacy_data_file

MEMORY_DB_PATH: Path = DATA_DIR / "memory.db"
_EP_LOCK = threading.Lock()


def _connect() -> sqlite3.Connection:
    migrate_legacy_data_file(MEMORY_DB_PATH)
    MEMORY_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(MEMORY_DB_PATH), check_same_thread=False)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            category TEXT NOT NULL,
            place TEXT NOT NULL,
            address TEXT NOT NULL DEFAULT '',
            service TEXT NOT NULL DEFAULT '',
            price TEXT NOT NULL DEFAULT '',
            contact TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT ''
        )
        """
    )
    return con


def record_episode(
    category: str,
    place: str,
    service: str = "",
    price: str = "",
    address: str = "",
    contact: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """Store a completed booking, service visit, or order in SQLite episodic history."""
    clean_place = (place or "").strip()
    clean_cat = (category or "общее").strip().lower() or "общее"
    if not clean_place:
        return {"error": "Укажи название места (place) для сохранения эпизода."}

    now = time.time()
    with _EP_LOCK:
        con = _connect()
        try:
            cur = con.execute(
                "INSERT INTO episodes (ts, category, place, address, service, price, contact, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    now,
                    clean_cat[:60],
                    clean_place[:160],
                    (address or "").strip()[:200],
                    (service or "").strip()[:160],
                    (price or "").strip()[:60],
                    (contact or "").strip()[:120],
                    (notes or "").strip()[:300],
                ),
            )
            con.commit()
            ep_id = int(cur.lastrowid or 0)
        finally:
            con.close()

    return {
        "status": "saved",
        "id": ep_id,
        "category": clean_cat,
        "place": clean_place,
        "service": (service or "").strip(),
    }


def search_episodes(query: str = "", limit: int = 6) -> list[dict[str, Any]]:
    """Search recorded places/services/notes, or return most recent episodes when query is empty."""
    lim = max(1, min(30, int(limit or 6)))
    clean = (query or "").strip().lower()
    with _EP_LOCK:
        con = _connect()
        try:
            rows = con.execute(
                "SELECT id, ts, category, place, address, service, price, contact, notes "
                "FROM episodes ORDER BY ts DESC, id DESC LIMIT ?",
                (100 if clean else lim,),
            ).fetchall()
        finally:
            con.close()

    tokens = [t for t in clean.split() if len(t) >= 2]
    out: list[dict[str, Any]] = []
    for row_id, ts, cat, place, addr, svc, price, contact, notes in rows:
        hay = f"{cat} {place} {addr} {svc} {price} {contact} {notes}".lower()
        if clean and clean not in hay:
            if not tokens or not any(tok in hay for tok in tokens):
                continue
        date_str = _dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y")
        out.append(
            {
                "id": int(row_id),
                "date": date_str,
                "category": str(cat),
                "place": str(place),
                "address": str(addr),
                "service": str(svc),
                "price": str(price),
                "contact": str(contact),
                "notes": str(notes),
            }
        )
        if len(out) >= lim:
            break
    return out


def format_episodes_for_prompt(limit: int = 6) -> str:
    """Format recent visits/bookings for one-shot recall ('туда же, куда в прошлый раз')."""
    if not MEMORY_DB_PATH.exists():
        return ""
    try:
        items = search_episodes(query="", limit=limit)
    except Exception:
        return ""
    if not items:
        return ""
    lines = ["\nНедавние записи и заказы пользователя:"]
    for ep in items:
        desc = f"- {ep['date']} [{ep['category']}] {ep['place']}"
        if ep["address"]:
            desc += f" ({ep['address']})"
        tail_parts = [p for p in (ep["service"], ep["price"], ep["contact"]) if p]
        if tail_parts:
            desc += " — " + ", ".join(tail_parts)
        lines.append(desc)
    return "\n".join(lines)
