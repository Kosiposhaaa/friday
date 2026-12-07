"""Direct Google Workspace integration (Gmail, Calendar, Drive, Sheets) via OAuth2 + SOCKS5 proxy."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, UTC
from email.mime.text import MIMEText
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from friday.config import DATA_DIR
from friday.core.storage_utils import atomic_write_text, migrate_legacy_data_file
from friday.network import apply_global_proxy, build_httplib2_http, build_requests_session, get_proxy_url, get_requests_proxies

CREDENTIALS_PATH: Path = DATA_DIR / "credentials.json"
TOKEN_PATH: Path = DATA_DIR / "token.json"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]

_CODE_KEYWORD_RE = re.compile(
    r"(?:код|code|otp|pin|verification|confirm|подтвержд|парол)[^\d]{0,24}(\d{4,8})\b",
    re.IGNORECASE,
)


def _extract_verification_codes(text: str) -> list[str]:
    """Extract likely 4-8 digit OTP/confirmation codes from email subject or body."""
    raw = text or ""
    found: list[str] = []
    for match in _CODE_KEYWORD_RE.findall(raw):
        if match not in found:
            found.append(match)
    for num in re.findall(r"\b\d{4,8}\b", raw):
        # Skip obvious calendar years when not near a code keyword
        if 1990 <= int(num) <= 2040:
            continue
        if num not in found:
            found.append(num)
    return found[:5]


def _load_credentials() -> tuple[Any | None, str | None]:
    """Load and refresh cached OAuth2 user credentials if available."""
    migrate_legacy_data_file(CREDENTIALS_PATH)
    migrate_legacy_data_file(TOKEN_PATH)
    if not CREDENTIALS_PATH.is_file():
        return None, (
            f"Нет файла {CREDENTIALS_PATH}. Скачай OAuth Desktop client JSON в Google Cloud Console, "
            "сохрани как data/credentials.json и нажми «Войти в Google» в веб-панели (или /google)."
        )
    if not TOKEN_PATH.is_file():
        return None, (
            "Google ещё не авторизован (нет token.json). "
            "Нажми «Войти в Google» в веб-панели http://127.0.0.1:18766 или введи /google в консоли."
        )

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    import requests

    try:
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
    except Exception as exc:
        return None, f"Повреждён token.json ({exc}). Пройди авторизацию /google заново."

    if creds and creds.expired and creds.refresh_token:
        try:
            apply_global_proxy()
            sess = build_requests_session("https://oauth2.googleapis.com")
            creds.refresh(Request(session=sess))
            atomic_write_text(TOKEN_PATH, creds.to_json())
        except Exception as exc:
            return None, f"Не удалось обновить Google токен ({exc}). Повтори /google."

    if not creds or not creds.valid:
        return None, "Токен Google недействителен. Запусти /google для входа."
    return creds, None


def _build_authorized_http(creds: Any) -> Any:
    """Create proxy-aware AuthorizedHttp for googleapiclient (with auth + rdns=True)."""
    from google_auth_httplib2 import AuthorizedHttp

    http = build_httplib2_http(timeout=15)
    return AuthorizedHttp(creds, http=http)


def _get_service(api_name: str, version: str) -> tuple[Any | None, str | None]:
    creds, err = _load_credentials()
    if err or creds is None:
        return None, err
    from googleapiclient.discovery import build

    authed_http = _build_authorized_http(creds)
    svc = build(api_name, version, http=authed_http, cache_discovery=False)
    return svc, None


def google_auth_status(allow_network: bool = True) -> dict[str, Any]:
    """Check whether Google Workspace credentials.json and token.json are configured."""
    migrate_legacy_data_file(CREDENTIALS_PATH)
    migrate_legacy_data_file(TOKEN_PATH)
    has_creds = CREDENTIALS_PATH.is_file()
    has_token = TOKEN_PATH.is_file()
    if not has_creds:
        return {
            "status": "needs_credentials",
            "has_credentials": False,
            "has_token": has_token,
            "authenticated": False,
            "credentials_path": str(CREDENTIALS_PATH),
            "message": (
                "Положи OAuth credentials.json (Desktop App из Google Cloud Console) "
                f"в {CREDENTIALS_PATH}, затем запусти /google или кнопку в веб-панели."
            ),
        }
    if not has_token:
        return {
            "status": "needs_auth",
            "has_credentials": True,
            "has_token": False,
            "authenticated": False,
            "message": "credentials.json найден. Нажми «Войти в Google» в веб-панели или введи /google в консоли.",
        }
    if not allow_network:
        try:
            raw_tok = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
        except Exception as exc:
            return {
                "status": "auth_error",
                "has_credentials": True,
                "has_token": True,
                "authenticated": False,
                "message": f"Повреждён token.json ({exc}). Пройди авторизацию /google заново.",
            }
        has_secret = isinstance(raw_tok, dict) and bool(
            str(raw_tok.get("refresh_token") or "").strip()
            or str(raw_tok.get("token") or "").strip()
        )
        if not has_secret:
            return {
                "status": "auth_error",
                "has_credentials": True,
                "has_token": True,
                "authenticated": False,
                "message": "Токен Google недействителен. Запусти /google для входа.",
            }
        return {
            "status": "ok",
            "has_credentials": True,
            "has_token": True,
            "authenticated": True,
            "message": "Google Workspace подключён (Gmail, Calendar, Drive, Sheets).",
        }
    creds, err = _load_credentials()
    if err or creds is None:
        return {
            "status": "auth_error",
            "has_credentials": True,
            "has_token": True,
            "authenticated": False,
            "message": err or "Ошибка авторизации.",
        }
    return {
        "status": "ok",
        "has_credentials": True,
        "has_token": True,
        "authenticated": True,
        "message": "Google Workspace подключён (Gmail, Calendar, Drive, Sheets).",
    }


def google_connect_interactive() -> dict[str, Any]:
    """Run one-time browser OAuth2 consent flow and persist token.json."""
    migrate_legacy_data_file(CREDENTIALS_PATH)
    if not CREDENTIALS_PATH.is_file():
        return google_auth_status()

    from google_auth_oauthlib.flow import InstalledAppFlow

    apply_global_proxy()
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    atomic_write_text(TOKEN_PATH, creds.to_json())
    return {
        "status": "ok",
        "authenticated": True,
        "message": f"Google Workspace успешно подключён! Токен сохранён в {TOKEN_PATH.name}.",
    }


def gmail_read_recent(query: str = "", limit: int = 5) -> dict[str, Any]:
    """Read recent Gmail messages and extract any verification/OTP codes."""
    svc, err = _get_service("gmail", "v1")
    if err or svc is None:
        return {"status": "not_authenticated", "error": err}

    max_res = max(1, min(20, int(limit or 5)))
    resp = (
        svc.users()
        .messages()
        .list(userId="me", q=query.strip(), maxResults=max_res)
        .execute()
    )
    msgs_meta = resp.get("messages") or []
    items: list[dict[str, Any]] = []
    for meta in msgs_meta:
        msg_id = meta.get("id")
        if not msg_id:
            continue
        full = (
            svc.users()
            .messages()
            .get(
                userId="me",
                id=msg_id,
                format="metadata",
                metadataHeaders=["Subject", "From", "Date"],
            )
            .execute()
        )
        headers = {
            h.get("name", "").lower(): h.get("value", "")
            for h in (full.get("payload", {}).get("headers") or [])
        }
        subject = headers.get("subject", "(без темы)")
        snippet = full.get("snippet", "")
        codes = _extract_verification_codes(f"{subject} {snippet}")
        entry: dict[str, Any] = {
            "id": msg_id,
            "from": headers.get("from", ""),
            "date": headers.get("date", ""),
            "subject": subject,
            "snippet": snippet[:280],
        }
        if codes:
            entry["codes"] = codes
        items.append(entry)

    return {"status": "ok", "count": len(items), "query": query, "messages": items}


def gmail_send_email(
    to: str,
    subject: str,
    body: str,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Send an email via Gmail API (guardrail: requires confirmed=True after explicit user approval)."""
    clean_to = (to or "").strip()
    if not clean_to:
        return {"error": "Укажи email получателя (to)."}

    if not confirmed:
        return {
            "status": "blocked_needs_confirmation",
            "reason": "Отправка письма требует явного подтверждения пользователя (confirmed=True).",
            "to": clean_to,
            "subject": subject,
            "body_preview": (body or "")[:160],
        }

    svc, err = _get_service("gmail", "v1")
    if err or svc is None:
        return {"status": "not_authenticated", "error": err}

    msg = MIMEText(body or "", _charset="utf-8")
    msg["to"] = clean_to
    msg["subject"] = subject or "(без темы)"
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    sent = svc.users().messages().send(userId="me", body={"raw": raw}).execute()
    return {"status": "ok", "id": sent.get("id"), "to": clean_to, "subject": subject}


def calendar_list_events(days: int = 7, limit: int = 10) -> dict[str, Any]:
    """List upcoming Google Calendar events for the next N days."""
    svc, err = _get_service("calendar", "v3")
    if err or svc is None:
        return {"status": "not_authenticated", "error": err}

    now = datetime.now(UTC)
    time_max = now + timedelta(days=max(1, min(60, int(days or 7))))
    resp = (
        svc.events()
        .list(
            calendarId="primary",
            timeMin=now.isoformat(),
            timeMax=time_max.isoformat(),
            maxResults=max(1, min(30, int(limit or 10))),
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )
    events = []
    for ev in resp.get("items") or []:
        start = ev.get("start", {})
        events.append(
            {
                "id": ev.get("id"),
                "summary": ev.get("summary", "(без названия)"),
                "start": start.get("dateTime") or start.get("date") or "",
                "location": ev.get("location", ""),
            }
        )
    return {"status": "ok", "count": len(events), "events": events}


def calendar_add_event(
    summary: str,
    start_iso: str,
    duration_minutes: int = 60,
    description: str = "",
) -> dict[str, Any]:
    """Create a Google Calendar event with popup reminder so pushes reach phones and PC."""
    clean_sum = (summary or "").strip()
    if not clean_sum or not (start_iso or "").strip():
        return {"error": "Нужны summary и start_iso (например '2026-11-27T18:00:00')."}

    svc, err = _get_service("calendar", "v3")
    if err or svc is None:
        return {"status": "not_authenticated", "error": err}

    raw_iso = start_iso.strip()
    if raw_iso.endswith("Z"):
        raw_iso = raw_iso[:-1] + "+00:00"
    start_dt = datetime.fromisoformat(raw_iso)
    if start_dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        start_dt = start_dt.replace(tzinfo=local_tz)
    end_dt = start_dt + timedelta(minutes=max(5, int(duration_minutes or 60)))

    event_body = {
        "summary": clean_sum,
        "description": description or "",
        "start": {"dateTime": start_dt.isoformat()},
        "end": {"dateTime": end_dt.isoformat()},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": 15}],
        },
    }
    created = svc.events().insert(calendarId="primary", body=event_body).execute()
    return {
        "status": "ok",
        "id": created.get("id"),
        "summary": created.get("summary"),
        "start": created.get("start", {}).get("dateTime"),
        "html_link": created.get("htmlLink", ""),
    }


def drive_find_files(query: str, limit: int = 10) -> dict[str, Any]:
    """Search files and spreadsheets on Google Drive by name."""
    svc, err = _get_service("drive", "v3")
    if err or svc is None:
        return {"status": "not_authenticated", "error": err}

    q_safe = (query or "").strip().replace("\\", "\\\\").replace("'", "\\'")
    q_expr = f"name contains '{q_safe}' and trashed = false" if q_safe else "trashed = false"
    resp = (
        svc.files()
        .list(
            q=q_expr,
            pageSize=max(1, min(25, int(limit or 10))),
            fields="files(id, name, mimeType, webViewLink, modifiedTime)",
        )
        .execute()
    )
    files = resp.get("files") or []
    return {"status": "ok", "count": len(files), "files": files}


def sheets_append_row(
    spreadsheet_id: str,
    values_json: str,
    range_name: str = "A1",
) -> dict[str, Any]:
    """Append a row (JSON array) to a Google Sheet."""
    sid = (spreadsheet_id or "").strip()
    if not sid:
        return {"error": "Укажи spreadsheet_id таблицы."}
    try:
        row = json.loads(values_json)
        if not isinstance(row, list):
            return {"error": "values_json должен быть JSON-массивом, например '[\"Имя\", 100]'."}
    except Exception as exc:
        return {"error": f"Невалидный JSON в values_json: {exc}"}

    svc, err = _get_service("sheets", "v4")
    if err or svc is None:
        return {"status": "not_authenticated", "error": err}

    res = (
        svc.spreadsheets()
        .values()
        .append(
            spreadsheetId=sid,
            range=range_name or "A1",
            valueInputOption="USER_ENTERED",
            body={"values": [row]},
        )
        .execute()
    )
    updates = res.get("updates", {})
    return {
        "status": "ok",
        "spreadsheet_id": sid,
        "updated_range": updates.get("updatedRange", ""),
        "updated_rows": updates.get("updatedRows", 1),
    }
