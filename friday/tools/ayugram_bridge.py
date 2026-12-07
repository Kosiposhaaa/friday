"""Multi-account AyuGram bridge via Telethon MTProto (SOCKS5 + QR/2FA login) & AyuGram.exe launcher."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
import threading
from typing import Any

_TELETHON_NAMES = {
    "TelegramClient",
    "events",
    "PasswordHashInvalidError",
    "SessionPasswordNeededError",
    "SaveDraftRequest",
    "MessageEntityBlockquote",
}
_TELETHON_LOCK = threading.Lock()
_TELETHON_LOADED = False


def _ensure_telethon_loaded() -> None:
    """Lazily import Telethon (~27 MB) only when AyuGram MTProto sessions or symbols are accessed."""
    global _TELETHON_LOADED
    if _TELETHON_LOADED:
        return
    with _TELETHON_LOCK:
        if _TELETHON_LOADED:
            return
        from telethon import TelegramClient as _TelegramClient, events as _events
        from telethon.errors import (
            PasswordHashInvalidError as _PasswordHashInvalidError,
            SessionPasswordNeededError as _SessionPasswordNeededError,
        )
        from telethon.tl.functions.messages import SaveDraftRequest as _SaveDraftRequest
        from telethon.tl.types import MessageEntityBlockquote as _MessageEntityBlockquote

        g = globals()
        g.setdefault("TelegramClient", _TelegramClient)
        g.setdefault("events", _events)
        g.setdefault("PasswordHashInvalidError", _PasswordHashInvalidError)
        g.setdefault("SessionPasswordNeededError", _SessionPasswordNeededError)
        g.setdefault("SaveDraftRequest", _SaveDraftRequest)
        g.setdefault("MessageEntityBlockquote", _MessageEntityBlockquote)
        _TELETHON_LOADED = True


def __getattr__(name: str) -> Any:
    if name in _TELETHON_NAMES:
        _ensure_telethon_loaded()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

from friday.config import (
    PROJECT_ROOT,
    get_ayugram_away_signature,
    get_ayugram_cameo_contacts,
    get_ayugram_exe_path,
    get_ayugram_vip_contacts,
    get_telegram_api_hash,
    get_telegram_api_id,
    is_ayugram_cameo_enabled,
    is_ayugram_confirm_send,
    is_ayugram_vip_voice,
    is_ayugram_voice_transcribe,
)
from friday.core.groq_client import groq_transcribe_audio
from friday.logger import log_event
from friday.tools.ayugram_auth import AyuGramAuthMixin
from friday.tools.ayugram_away import (
    _away_lock,
    _away_log,
    _away_mode,
    _away_pending_batches,
    _away_reason,
    _away_reply_timestamps,
    _away_since,
    _cancel_pending_batches_locked,
    enqueue_away_message,
    get_ayugram_away_reason,
    is_ayugram_away_mode,
    peek_away_report,
    pop_away_report,
    record_away_reply,
    set_ayugram_away_mode,
    set_ayugram_away_reason,
    should_auto_reply_sender,
)
from friday.tools.ayugram_incoming import AyuGramIncomingMixin
from friday.tools.ayugram_messaging import AyuGramMessagingMixin
from friday.tools.ayugram_utils import (
    _build_telethon_proxy_kwargs,
    _clean_window_title,
    _detect_desktop_ayugram_window,
    _match_score,
    _parse_telethon_proxy,
    _render_qr_svg,
    _ru_stem,
    _sender_title,
    _slugify,
    _translit,
    extract_chat_cameo_trigger,
    format_cameo_blockquote_html,
)
from friday.voice.deepgram_stt import deepgram_transcribe_wav

SESSIONS_DIR: Path = PROJECT_ROOT / "data" / "ayugram_sessions"
ACCOUNTS_FILE: Path = SESSIONS_DIR / "accounts.json"


class AyuGramBridge(AyuGramAuthMixin, AyuGramIncomingMixin, AyuGramMessagingMixin):
    """Thread-safe multi-account Telegram MTProto client manager synced with desktop AyuGram."""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._started = False
        self._stop_event: asyncio.Event | None = None

        self._accounts: dict[str, dict[str, Any]] = {}
        self._clients: dict[str, Any] = {}
        self._dialogs_cache: dict[str, tuple[float, list[tuple[Any, str, str, int]]]] = {}
        self._last_pending_send: dict[str, Any] | None = None
        self._last_draft: dict[str, Any] | None = None
        self._last_sent_msg: dict[str, Any] = {}
        self._on_incoming_cb: Callable[[dict[str, Any]], None] | None = None
        self._on_cameo_cb: Callable[[dict[str, Any]], None] | None = None
        self._last_incoming: dict[str, Any] | None = None
        self._seen_incoming: set[tuple[str, int]] = set()
        self._seen_outgoing: set[tuple[str, int]] = set()
        self._cameo_sent_ids: set[tuple[str, int]] = set()
        self._cameo_in_flight: set[tuple[str, int]] = set()
        self._cameo_cooldown: dict[tuple[str, int], float] = {}

        # Active QR onboarding state
        self._qr_state: dict[str, Any] = {"state": "idle", "message": ""}
        self._qr_client: Any = None
        self._qr_login: Any = None
        self._qr_task: asyncio.Task[Any] | None = None
        self._qr_label: str = ""
        self._qr_session_name: str = ""
        self._watchdog_last_warn: dict[str, float] = {}

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        self._load_accounts_meta()

        ready = threading.Event()

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._stop_event = asyncio.Event()

            async def _main() -> None:
                ready.set()
                await self._connect_saved_accounts()
                assert self._stop_event is not None
                wd_task = asyncio.create_task(self._watchdog_loop(25.0))
                try:
                    await self._stop_event.wait()
                finally:
                    wd_task.cancel()
                    try:
                        await wd_task
                    except asyncio.CancelledError:
                        pass
                await self._disconnect_all()

            try:
                loop.run_until_complete(_main())
            finally:
                loop.close()

        self._thread = threading.Thread(target=_runner, name="friday-ayugram-mtproto", daemon=True)
        self._thread.start()
        ready.wait(timeout=2.0)

    def stop(self) -> None:
        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        with self._lock:
            self._started = False

    def _run_coro(self, coro: Any, timeout: float = 15.0) -> Any:
        if not self._started or self._loop is None:
            self.start()
        assert self._loop is not None
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def _build_client(self, session_name: str) -> Any:
        api_id = get_telegram_api_id()
        api_hash = get_telegram_api_hash()
        if not api_id or not api_hash:
            raise ValueError("TELEGRAM_API_ID / TELEGRAM_API_HASH не заданы.")
        SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
        sess_path = str(SESSIONS_DIR / session_name)
        _ensure_telethon_loaded()
        return globals()["TelegramClient"](
            sess_path,
            api_id,
            api_hash,
            device_model="AyuGram Friday",
            system_version="Windows 11",
            app_version="1.0",
            **_build_telethon_proxy_kwargs(),
        )

    def set_incoming_callback(self, cb: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_incoming_cb = cb

    def set_cameo_callback(self, cb: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_cameo_cb = cb

    def clear_cameo_in_flight(self, account: str, chat_id: int) -> None:
        with self._lock:
            self._cameo_in_flight.discard((str(account or ""), int(chat_id or 0)))

    def get_last_incoming(self) -> dict[str, Any] | None:
        return dict(self._last_incoming) if self._last_incoming else None

    def _match_account_labels(self, account: str, candidates: list[str]) -> list[str]:
        """Match Russian/English account aliases (e.g. 'личном', 'основной', 'рабочий') to labels."""
        req = (account or "").strip().lower()
        if not req:
            return list(candidates)
        exact = [k for k in candidates if k.lower() == req]
        if exact:
            return exact

        req_stem = _ru_stem(req)
        req_tr = _translit(req_stem or req)
        want_personal = any(w in req for w in ("личн", "основн", "мейн", "main", "персон"))
        want_work = any(w in req for w in ("рабоч", "ворк", "work"))

        matched: list[str] = []
        for lbl in candidates:
            lbl_low = lbl.lower()
            meta = self._accounts.get(lbl) or {}
            m_name = str(meta.get("name") or "").lower()
            m_user = str(meta.get("username") or "").lower()
            hay = f"{lbl_low} {m_name} {m_user}"
            if req in hay or (req_stem and len(req_stem) >= 3 and req_stem in hay) or (req_tr and len(req_tr) >= 3 and req_tr in _translit(hay)):
                matched.append(lbl)
                continue
            if want_personal and any(w in lbl_low for w in ("личн", "основ", "main", "personal")):
                matched.append(lbl)
                continue
            if want_work and any(w in lbl_low for w in ("рабоч", "work")):
                matched.append(lbl)
                continue
        return matched

    def _resolve_account_label(self, account: str = "") -> str:
        """Resolve an account name or Russian alias ('на личном') to an account label."""
        if not (account or "").strip():
            return ""
        pool = list(self._clients.keys()) or list(self._accounts.keys())
        hits = self._match_account_labels(account, pool)
        if not hits and self._accounts:
            hits = self._match_account_labels(account, list(self._accounts.keys()))
        return hits[0] if hits else ""

    def _select_clients(self, account: str = "") -> list[tuple[str, Any]]:
        if not (account or "").strip():
            return list(self._clients.items())
        labels = self._match_account_labels(account, list(self._clients.keys()))
        return [(lbl, self._clients[lbl]) for lbl in labels if lbl in self._clients]

    def get_status(self) -> dict[str, Any]:
        self._load_accounts_meta()
        exe_path = get_ayugram_exe_path()
        accs: list[dict[str, Any]] = []
        for lbl, meta in self._accounts.items():
            accs.append(
                {
                    "label": lbl,
                    "name": meta.get("name", ""),
                    "username": meta.get("username", ""),
                    "connected": lbl in self._clients,
                }
            )
        return {
            "status": "ok",
            "has_api_creds": bool(get_telegram_api_id() and get_telegram_api_hash()),
            "connected_count": len(self._clients),
            "accounts": accs,
            "confirm_send": is_ayugram_confirm_send(),
            "vip_contacts": ", ".join(get_ayugram_vip_contacts()),
            "vip_voice": is_ayugram_vip_voice(),
            "voice_transcribe": is_ayugram_voice_transcribe(),
            "away_mode": is_ayugram_away_mode(),
            "away_replies_count": len(peek_away_report()),
            "away_reason": get_ayugram_away_reason(),
            "away_signature": get_ayugram_away_signature(),
            "cameo_enabled": is_ayugram_cameo_enabled(),
            "cameo_contacts": ", ".join(get_ayugram_cameo_contacts()),
            "exe_path": exe_path,
            "exe_exists": os.path.isfile(exe_path),
        }


_AYUGRAM = AyuGramBridge()


def start_ayugram_bridge() -> None:
    _AYUGRAM.start()


def stop_ayugram_bridge() -> None:
    _AYUGRAM.stop()


def ayugram_status() -> dict[str, Any]:
    return _AYUGRAM.get_status()


def ayugram_start_qr(label: str = "") -> dict[str, Any]:
    return _AYUGRAM.start_qr_login(label=label)


def ayugram_qr_status() -> dict[str, Any]:
    return _AYUGRAM.get_qr_status()


def ayugram_qr_password(password: str) -> dict[str, Any]:
    return _AYUGRAM.submit_qr_password(password=password)


def ayugram_qr_cancel() -> dict[str, Any]:
    return _AYUGRAM.cancel_qr_login()


def ayugram_remove_account(label: str) -> dict[str, Any]:
    return _AYUGRAM.remove_account(label=label)


def ayugram_reload() -> None:
    _AYUGRAM.reload_connections()


def ayugram_find_contact(query: str, account: str = "") -> dict[str, Any]:
    return _AYUGRAM.find_contact(query=query, account=account)


def ayugram_read_unread(account: str = "", limit: int = 6, include_groups: bool = False) -> dict[str, Any]:
    return _AYUGRAM.read_unread(account=account, limit=limit, include_groups=include_groups)


def ayugram_read_chat(contact: str, account: str = "", limit: int = 8) -> dict[str, Any]:
    return _AYUGRAM.read_chat(contact=contact, account=account, limit=limit)


def ayugram_save_draft(contact: str, text: str, account: str = "") -> dict[str, Any]:
    return _AYUGRAM.save_draft(contact=contact, text=text, account=account)


def ayugram_clear_draft(contact: str = "", account: str = "") -> dict[str, Any]:
    return _AYUGRAM.clear_draft(contact=contact, account=account)


def ayugram_send_message(
    contact: str,
    text: str,
    account: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    return _AYUGRAM.send_message(contact=contact, text=text, account=account, confirmed=confirmed)


def ayugram_open_chat(contact: str = "", account: str = "") -> dict[str, Any]:
    return _AYUGRAM.open_in_ayugram(contact=contact, account=account)


def ayugram_delete_message(
    contact: str = "",
    account: str = "",
    message_id: int = 0,
    for_everyone: bool = True,
) -> dict[str, Any]:
    return _AYUGRAM.delete_message(
        contact=contact,
        account=account,
        message_id=message_id,
        for_everyone=for_everyone,
    )


def ayugram_edit_message(
    contact: str = "",
    text: str = "",
    account: str = "",
    message_id: int = 0,
) -> dict[str, Any]:
    return _AYUGRAM.edit_message(
        contact=contact,
        text=text,
        account=account,
        message_id=message_id,
    )


def set_ayugram_incoming_callback(cb: Callable[[dict[str, Any]], None] | None) -> None:
    _AYUGRAM.set_incoming_callback(cb)


def set_ayugram_cameo_callback(cb: Callable[[dict[str, Any]], None] | None) -> None:
    _AYUGRAM.set_cameo_callback(cb)


def clear_ayugram_cameo_in_flight(account: str, chat_id: int) -> None:
    _AYUGRAM.clear_cameo_in_flight(account, chat_id)


def ayugram_send_cameo_quote(
    account: str,
    chat_id: int,
    text: str,
    reply_to_msg_id: int = 0,
) -> dict[str, Any]:
    return _AYUGRAM.send_cameo_quote(
        account=account,
        chat_id=chat_id,
        text=text,
        reply_to_msg_id=reply_to_msg_id,
    )


def get_last_incoming_ayugram() -> dict[str, Any] | None:
    return _AYUGRAM.get_last_incoming()
