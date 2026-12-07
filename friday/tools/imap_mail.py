"""Multi-account IMAP mail reader (Yandex, Mail.ru, Rambler, Outlook, custom domains)."""

from __future__ import annotations

import email
from email.header import decode_header
import imaplib
import json
import re
import threading
from pathlib import Path
from typing import Any

from friday.config import DATA_DIR
from friday.core.storage_utils import atomic_write_json, migrate_legacy_data_file
from friday.core.vault import dpapi_decrypt, dpapi_encrypt
from friday.network import open_imap_ssl
from friday.tools.google_workspace import _extract_verification_codes

MAIL_ACCOUNTS_PATH: Path = DATA_DIR / "mail_accounts.json"
_LOCK = threading.Lock()

_DOMAIN_IMAP_MAP: dict[str, str] = {
    "gmail.com": "imap.gmail.com",
    "googlemail.com": "imap.gmail.com",
    "yandex.ru": "imap.yandex.ru",
    "yandex.com": "imap.yandex.ru",
    "ya.ru": "imap.yandex.ru",
    "mail.ru": "imap.mail.ru",
    "bk.ru": "imap.mail.ru",
    "inbox.ru": "imap.mail.ru",
    "list.ru": "imap.mail.ru",
    "rambler.ru": "imap.rambler.ru",
    "lenta.ru": "imap.rambler.ru",
    "outlook.com": "outlook.office365.com",
    "hotmail.com": "outlook.office365.com",
    "live.com": "outlook.office365.com",
}


def _load_raw_accounts() -> dict[str, dict[str, Any]]:
    migrate_legacy_data_file(MAIL_ACCOUNTS_PATH)
    if not MAIL_ACCOUNTS_PATH.exists():
        return {}
    try:
        data = json.loads(MAIL_ACCOUNTS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_raw_accounts(data: dict[str, dict[str, Any]]) -> None:
    atomic_write_json(MAIL_ACCOUNTS_PATH, data, trailing_newline=True)


def _resolve_account_password(raw: dict[str, dict[str, Any]], acc_key: str) -> str:
    """Decrypt DPAPI password or transparently migrate legacy plaintext entries in-place."""
    info = raw.get(acc_key) or {}
    enc = str(info.get("password_enc") or "").strip()
    if enc:
        return dpapi_decrypt(enc)
    legacy_plain = str(info.get("password") or "")
    if legacy_plain:
        info["password_enc"] = dpapi_encrypt(legacy_plain)
        info.pop("password", None)
        _save_raw_accounts(raw)
        return legacy_plain
    return ""


def _infer_imap_host(email_addr: str) -> str:
    if "@" not in email_addr:
        return ""
    domain = email_addr.split("@", 1)[1].strip().lower()
    if domain in _DOMAIN_IMAP_MAP:
        return _DOMAIN_IMAP_MAP[domain]
    return f"imap.{domain}" if domain else ""


def list_imap_accounts() -> list[dict[str, Any]]:
    """Return masked IMAP account metadata (passwords are NEVER exposed)."""
    with _LOCK:
        raw = _load_raw_accounts()
    out: list[dict[str, Any]] = []
    for label, info in raw.items():
        if not isinstance(info, dict):
            continue
        out.append(
            {
                "label": label,
                "email": str(info.get("email", "")),
                "imap_host": str(info.get("imap_host", "")),
                "imap_port": int(info.get("imap_port", 993)),
            }
        )
    return out


def add_imap_account(
    label: str,
    email_addr: str,
    password: str,
    imap_host: str = "",
    imap_port: int = 993,
) -> dict[str, Any]:
    """Save an IMAP mail account in mail_accounts.json."""
    clean_label = (label or "").strip().lower()
    clean_email = (email_addr or "").strip()
    clean_pass = (password or "").strip()
    if not clean_label or not clean_email or not clean_pass:
        return {"error": "Нужны label, email и пароль приложения."}

    host = (imap_host or "").strip() or _infer_imap_host(clean_email)
    if not host:
        return {"error": "Не удалось определить IMAP-сервер по email. Укажи imap_host вручную."}

    with _LOCK:
        raw = _load_raw_accounts()
        raw[clean_label] = {
            "email": clean_email,
            "password_enc": dpapi_encrypt(clean_pass),
            "imap_host": host,
            "imap_port": int(imap_port or 993),
        }
        _save_raw_accounts(raw)

    return {
        "status": "saved",
        "label": clean_label,
        "email": clean_email,
        "imap_host": host,
        "imap_port": int(imap_port or 993),
    }


def delete_imap_account(label: str) -> dict[str, Any]:
    """Delete an IMAP account by label."""
    clean_label = (label or "").strip().lower()
    with _LOCK:
        raw = _load_raw_accounts()
        if clean_label in raw:
            del raw[clean_label]
            _save_raw_accounts(raw)
            return {"status": "deleted", "label": clean_label}
    return {"status": "not_found", "label": clean_label}


def _decode_mime_str(val: str) -> str:
    if not val:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(val):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except Exception:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return " ".join("".join(parts).split())


def _extract_body_snippet(msg: email.message.Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    text = "\n".join(plain_parts).strip()
    if not text and html_parts:
        text = re.sub(r"<[^>]+>", " ", "\n".join(html_parts))
    return " ".join(text.split())[:320]


def imap_read_recent(
    account: str = "",
    query: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """Read recent messages from a configured IMAP account (or first account if omitted)."""
    with _LOCK:
        raw = _load_raw_accounts()
        if not raw:
            return {
                "status": "no_accounts",
                "error": (
                    "Нет подключённых IMAP-ящиков. Добавь ящик в веб-панели "
                    "http://127.0.0.1:18766 (карточка «Google & Почта»)."
                ),
            }

        acc_key = (account or "").strip().lower()
        if not acc_key:
            acc_key = next(iter(raw.keys()))
        info = raw.get(acc_key)
        if not isinstance(info, dict):
            return {
                "status": "not_found",
                "error": f"IMAP-аккаунт '{account}' не найден. Доступны: {', '.join(raw.keys())}",
            }

        host = str(info["imap_host"])
        port = int(info.get("imap_port", 993))
        user_email = str(info["email"])
        try:
            password = _resolve_account_password(raw, acc_key)
        except Exception as exc:
            return {
                "status": "error",
                "account": acc_key,
                "error": f"Не удалось расшифровать пароль IMAP ({exc}). Пересохрани аккаунт в веб-панели.",
            }
        if not password:
            return {
                "status": "error",
                "account": acc_key,
                "error": "Пароль IMAP не задан. Пересохрани аккаунт в веб-панели.",
            }
    max_res = max(1, min(15, int(limit or 5)))
    q_low = (query or "").strip().lower()

    conn: imaplib.IMAP4_SSL | None = None
    try:
        conn = open_imap_ssl(host, port, timeout=12)
        conn.login(user_email, password)
        conn.select("INBOX", readonly=True)
        typ, data = conn.search(None, "ALL")
        if typ != "OK" or not data or not data[0]:
            return {"status": "ok", "account": acc_key, "count": 0, "messages": []}

        msg_ids = data[0].split()
        scan_count = max_res * 4 if q_low else max_res
        recent_ids = list(reversed(msg_ids[-scan_count:]))

        messages: list[dict[str, Any]] = []
        for mid in recent_ids:
            typ_f, msg_data = conn.fetch(mid, "(RFC822)")
            if typ_f != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2:
                    raw_bytes = part[1]
                    break
            if not raw_bytes:
                continue
            parsed = email.message_from_bytes(raw_bytes)
            subj = _decode_mime_str(parsed.get("Subject", "(без темы)"))
            frm = _decode_mime_str(parsed.get("From", ""))
            date = _decode_mime_str(parsed.get("Date", ""))
            snippet = _extract_body_snippet(parsed)
            if q_low and q_low not in f"{subj} {frm} {snippet}".lower():
                continue
            codes = _extract_verification_codes(f"{subj} {snippet}")
            entry: dict[str, Any] = {
                "from": frm,
                "date": date,
                "subject": subj,
                "snippet": snippet,
            }
            if codes:
                entry["codes"] = codes
            messages.append(entry)
            if len(messages) >= max_res:
                break

        return {
            "status": "ok",
            "account": acc_key,
            "email": user_email,
            "count": len(messages),
            "messages": messages,
        }
    except Exception as exc:
        return {"status": "error", "account": acc_key, "error": f"Ошибка IMAP ({host}): {exc}"}
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
