"""Structured personal user profile store (user_profile.json) for web autofill & bookings."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from friday.config import DATA_DIR
from friday.core.storage_utils import atomic_write_json, migrate_legacy_data_file

USER_PROFILE_PATH: Path = DATA_DIR / "user_profile.json"

PROFILE_FIELDS: tuple[tuple[str, str], ...] = (
    ("full_name", "ФИО / Имя"),
    ("phone", "Телефон"),
    ("email", "Email"),
    ("birth_date", "Дата рождения"),
    ("city", "Город"),
    ("address", "Адрес"),
    ("notes", "Предпочтения для записей и заказов"),
)

_FIELD_ALIASES: dict[str, str] = {
    "full_name": "full_name",
    "name": "full_name",
    "fio": "full_name",
    "имя": "full_name",
    "фио": "full_name",
    "фамилия": "full_name",
    "phone": "phone",
    "tel": "phone",
    "телефон": "phone",
    "номер": "phone",
    "номер телефона": "phone",
    "email": "email",
    "mail": "email",
    "почта": "email",
    "емейл": "email",
    "мейл": "email",
    "birth_date": "birth_date",
    "birthday": "birth_date",
    "dob": "birth_date",
    "дата рождения": "birth_date",
    "др": "birth_date",
    "день рождения": "birth_date",
    "city": "city",
    "город": "city",
    "address": "address",
    "адрес": "address",
    "улица": "address",
    "дом": "address",
    "notes": "notes",
    "preferences": "notes",
    "заметки": "notes",
    "предпочтения": "notes",
    "стрижка": "notes",
    "комментарий": "notes",
}


def normalize_phone(raw: str) -> str:
    """Normalize phone string while preserving leading '+' and digits."""
    clean = (raw or "").strip()
    if not clean:
        return ""
    has_plus = clean.startswith("+")
    digits = re.sub(r"\D", "", clean)
    if not digits:
        return ""
    if not has_plus and len(digits) == 11 and digits.startswith("8"):
        return "+7" + digits[1:]
    if has_plus:
        return "+" + digits
    return digits


def _empty_profile() -> dict[str, str]:
    return {key: "" for key, _ in PROFILE_FIELDS}


def _sanitize_profile(raw: dict[str, Any] | None, base: dict[str, str] | None = None) -> dict[str, str]:
    out = dict(base) if base else _empty_profile()
    if not isinstance(raw, dict):
        return out
    for key, _ in PROFILE_FIELDS:
        if key not in raw:
            continue
        val = str(raw.get(key) or "").strip()
        if key == "phone":
            val = normalize_phone(val)
        out[key] = val
    return out


def load_user_profile() -> dict[str, str]:
    """Load structured user profile from disk, returning empty defaults when missing."""
    migrate_legacy_data_file(USER_PROFILE_PATH)
    base = _empty_profile()
    if not USER_PROFILE_PATH.exists():
        return base
    try:
        raw = json.loads(USER_PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return base
    return _sanitize_profile(raw, base=base)


def save_user_profile(data: dict[str, Any], merge: bool = False) -> dict[str, Any]:
    """Persist structured user profile JSON to disk (merging when merge=True)."""
    base = load_user_profile() if merge else _empty_profile()
    saved = _sanitize_profile(data, base=base)
    atomic_write_json(USER_PROFILE_PATH, saved, trailing_newline=True)
    return {"status": "saved", "profile": saved}


def resolve_profile_field(field: str) -> str | None:
    """Map Russian/English field alias to canonical profile key."""
    clean = re.sub(r"[\s_-]+", " ", (field or "").strip().lower()).strip()
    if clean in _FIELD_ALIASES:
        return _FIELD_ALIASES[clean]
    underscored = clean.replace(" ", "_")
    return _FIELD_ALIASES.get(underscored)


def update_profile_field(field: str, value: str) -> dict[str, Any]:
    """Update a single field in user_profile.json using canonical key or Russian alias."""
    key = resolve_profile_field(field)
    if not key:
        valid = ", ".join(k for k, _ in PROFILE_FIELDS)
        return {"error": f"Неизвестное поле профиля '{field}'. Доступны: {valid}."}
    res = save_user_profile({key: value}, merge=True)
    return {"status": "saved", "field": key, "value": res["profile"][key]}


def get_autofill_map() -> dict[str, str]:
    """Return non-empty autofill values keyed by semantic form field type."""
    prof = load_user_profile()
    out = {k: v for k, v in prof.items() if v}
    full = prof.get("full_name", "").strip()
    if full:
        parts = [p for p in re.split(r"\s+", full) if p]
        if len(parts) == 1:
            out.setdefault("first_name", parts[0])
        elif len(parts) >= 2:
            # Russian forms often use either 'Имя Фамилия' or 'Фамилия Имя Отчество'
            if len(parts) >= 3:
                out.setdefault("last_name", parts[0])
                out.setdefault("first_name", parts[1])
            else:
                out.setdefault("first_name", parts[0])
                out.setdefault("last_name", parts[1])
    if prof.get("notes"):
        out.setdefault("comment", prof["notes"])
    return out


def format_user_profile_for_prompt() -> str:
    """Format filled and missing personal profile fields for web form & booking prompts."""
    prof = load_user_profile()
    filled: list[str] = []
    missing: list[str] = []
    for key, label in PROFILE_FIELDS:
        val = prof.get(key, "").strip()
        if val:
            filled.append(f"- {label} ({key}): {val}")
        elif key != "notes":
            missing.append(label)
    if not filled:
        return ""
    lines = ["\nЛичная карточка пользователя для автозаполнения форм и записей:", *filled]
    if missing:
        lines.append(f"- Пока не заполнены (спроси при необходимости): {', '.join(missing)}")
    return "\n".join(lines)
