"""Full-duplex 1-on-1 Telegram P2P VoIP calling via local py-tgcalls or VPS WebSocket Relay."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import importlib.util
from pathlib import Path
import threading
import time
from typing import Any

from friday.config import (
    PROJECT_ROOT,
    get_telegram_api_hash,
    get_telegram_api_id,
    get_telegram_bot_owner_id,
    get_tg_call_relay_token,
    get_tg_call_relay_url,
    get_tg_call_target,
)
from friday.core.call_chat import (
    ask_call_mission,
    build_call_mission_context,
    summarize_call_mission,
)
from friday.core.confirm_gate import request_confirmation
from friday.core.groq_client import groq_transcribe_audio
from friday.core.memory import get_user_name
from friday.logger import log_event
from friday.network import build_telethon_client_proxy_kwargs
from friday.tools.ayugram_bridge import (
    _parse_telethon_proxy,
    _render_qr_svg,
    _sender_title,
    ayugram_find_contact,
)
from friday.tools.pc_controls import sleep_pc_now
from friday.tools.telegram_bot import send_screenshot_to_phone, send_text_to_phone
from friday.tools.tg_call_audio import (
    IN_SAMPLE_RATE,
    OUT_FRAME_BYTES,
    OUT_SAMPLE_RATE,
    _HANGUP_RE,
    _SCREENSHOT_RE,
    _SILENCE_FRAME,
    _SLEEP_AND_HANGUP_RE,
    _calc_pcm_rms,
    _classify_call_special_command,
    _get_scipy_resample_poly,
    _normalize_call_pcm_16k,
    _pcm16_to_wav_bytes,
    _resolve_call_target_id,
    _upsample_24k_to_48k_pcm,
    _upsample_24k_to_48k_stream,
)
from friday.tools.tg_call_relay import TelegramCallRelayMixin
from friday.tools.tg_call_session import TelegramCallSessionMixin
from friday.voice.deepgram_stt import deepgram_transcribe_wav

PyTgCalls: Any = None
filters: Any = None
CallConfig: Any = None
ChatUpdate: Any = None
Device: Any = None
Direction: Any = None
ExternalMedia: Any = None
MediaStream: Any = None
RecordStream: Any = None
AudioParameters: Any = None

_PYTGCALLS_LOCK = threading.Lock()
_PYTGCALLS_LOADED = False
try:
    _PYTGCALLS_AVAILABLE = bool(importlib.util.find_spec("pytgcalls"))
    _PYTGCALLS_ERROR = "" if _PYTGCALLS_AVAILABLE else "pytgcalls не установлен"
except Exception as _exc:
    _PYTGCALLS_AVAILABLE = False
    _PYTGCALLS_ERROR = str(_exc)


def _ensure_pytgcalls_loaded() -> bool:
    """Lazily import py-tgcalls / ntgcalls (~31 MB native DLLs) only when P2P call is needed."""
    global PyTgCalls, filters, CallConfig, ChatUpdate, Device, Direction
    global ExternalMedia, MediaStream, RecordStream, AudioParameters
    global _PYTGCALLS_LOADED, _PYTGCALLS_AVAILABLE, _PYTGCALLS_ERROR
    with _PYTGCALLS_LOCK:
        if _PYTGCALLS_LOADED:
            return _PYTGCALLS_AVAILABLE
        try:
            from pytgcalls import PyTgCalls as _PyTgCalls, filters as _filters
            from pytgcalls.types import (
                CallConfig as _CallConfig,
                ChatUpdate as _ChatUpdate,
                Device as _Device,
                Direction as _Direction,
                ExternalMedia as _ExternalMedia,
                MediaStream as _MediaStream,
                RecordStream as _RecordStream,
            )
            from pytgcalls.types.raw import AudioParameters as _AudioParameters

            PyTgCalls = _PyTgCalls
            filters = _filters
            CallConfig = _CallConfig
            ChatUpdate = _ChatUpdate
            Device = _Device
            Direction = _Direction
            ExternalMedia = _ExternalMedia
            MediaStream = _MediaStream
            RecordStream = _RecordStream
            AudioParameters = _AudioParameters
            _PYTGCALLS_AVAILABLE = True
            _PYTGCALLS_ERROR = ""
        except Exception as exc:  # pragma: no cover - defensive fallback
            PyTgCalls = None
            filters = None
            _PYTGCALLS_AVAILABLE = False
            _PYTGCALLS_ERROR = str(exc)
        _PYTGCALLS_LOADED = True
        return _PYTGCALLS_AVAILABLE

TG_CALL_DIR: Path = PROJECT_ROOT / "data" / "tg_call"
TG_CALL_ACCOUNT_FILE: Path = TG_CALL_DIR / "account.json"
TG_CALL_SESSION_PATH: Path = TG_CALL_DIR / "friday_call"


class TelegramCallBridge(TelegramCallRelayMixin, TelegramCallSessionMixin):
    """Thread-safe P2P Telegram VoIP engine (local Telethon/py-tgcalls OR VPS WebSocket Relay)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._stop_event: asyncio.Event | None = None
        self._reload_event: asyncio.Event | None = None

        self._agent: Any = None
        self._speaker: Any = None
        self._on_event: Callable[[str, str], None] | None = None

        self._account: dict[str, Any] = {}
        self._client: Any = None
        self._calls: Any = None
        self._calls_ready = False
        self._authorized_ids: set[int] = set()

        # VPS relay state
        self._relay_mode = bool(get_tg_call_relay_url())
        self._relay_ws: Any = None
        self._relay_ws_connected = False
        self._relay_call_future: asyncio.Future[Any] | None = None
        self._relay_pending_opening_text = ""
        self._relay_speak_done_event = threading.Event()
        self._relay_speak_done_event.set()
        self._relay_expected_uid = ""

        # QR onboarding state
        self._qr_state: dict[str, Any] = {"state": "idle", "message": ""}
        self._qr_client: Any = None
        self._qr_task: asyncio.Task[Any] | None = None
        self._qr_pwd_event: asyncio.Event | None = None
        self._qr_pwd_value = ""

        # Active P2P call state
        self._in_call = False
        self._active_chat_id: int | None = None
        self._call_state = "idle"
        self._call_started_at = 0.0
        self._pump_task: asyncio.Task[Any] | None = None
        self._out_lock = threading.Lock()
        self._out_pcm_buf = bytearray()
        self._speaking_until = 0.0
        self._turn_lock = threading.Lock()
        self._speak_gen = 0
        self._speak_cancel = threading.Event()

        # Incoming audio VAD turn detector (used in local mode)
        self._in_ambient_rms = 45.0
        self._in_pre_roll: list[bytes] = []
        self._in_rec_chunks: list[bytes] = []
        self._in_recording = False
        self._in_onset_streak = 0
        self._in_speech_samples = 0
        self._in_silence_samples = 0
        self._in_processing = False

        # Autonomous outbound mission ('call & negotiate') state
        self._mission_lock = threading.Lock()
        self._active_mission: dict[str, Any] | None = None
        self._last_missions: list[dict[str, Any]] = []
        self._on_mission_done: Callable[[dict[str, Any]], None] | None = None

    def set_mission_done_callback(self, cb: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_mission_done = cb

    def _finalize_active_mission(self, reason: str = "completed") -> dict[str, Any] | None:
        with self._mission_lock:
            mission = self._active_mission
            if not mission or mission.get("finalized"):
                return None
            mission["finalized"] = True
            self._active_mission = None

        summary = summarize_call_mission(self._agent, mission)
        report = {
            "contact": str(mission.get("contact") or ""),
            "mission": str(mission.get("mission") or ""),
            "reason": reason,
            "summary": summary,
            "turns": int(mission.get("turns") or 0),
            "finished_at": time.strftime("%H:%M"),
            "transcript": list(mission.get("transcript") or [])[-12:],
        }
        with self._mission_lock:
            self._last_missions.insert(0, report)
            self._last_missions = self._last_missions[:10]

        try:
            send_text_to_phone(f"📞 Итог звонка ({report['contact']}):\n\n{summary}")
        except Exception:
            pass
        cb = self._on_mission_done
        if cb is not None:
            try:
                cb(report)
            except Exception:
                pass
        return report

    def _emit_event(self, kind: str, text: str) -> None:
        cb = self._on_event
        if cb is not None and text.strip():
            try:
                cb(kind, text)
            except Exception:
                pass

    def _ensure_loop_started(self) -> None:
        with self._lock:
            if self._started and self._thread is not None and self._thread.is_alive():
                return
            self._load_account_meta()
            ready = threading.Event()
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(ready,),
                name="friday-tg-call",
                daemon=True,
            )
            self._started = True
            self._thread.start()
        ready.wait(timeout=4.0)

    def start(
        self,
        agent: Any = None,
        speaker: Any = None,
        on_event: Callable[[str, str], None] | None = None,
    ) -> None:
        """Start background Telethon + PyTgCalls P2P loop or VPS Relay WS loop."""
        self._agent = agent
        self._speaker = speaker
        self._on_event = on_event
        self._ensure_loop_started()

    def stop(self) -> None:
        """Stop active call, disconnect PyTgCalls/Telethon/Relay, and shut down worker thread."""
        loop = self._loop
        if loop and self._stop_event is not None and loop.is_running():
            loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._started = False

    def reload(self) -> None:
        """Switch cleanly between local mode and VPS Relay mode without restarting Friday."""
        self._relay_mode = bool(get_tg_call_relay_url())
        self._ensure_loop_started()
        loop = self._loop
        if loop and self._reload_event is not None and loop.is_running():
            async def _trigger() -> None:
                ws = self._relay_ws
                if ws is not None and not ws.closed:
                    try:
                        await ws.close()
                    except Exception:
                        pass
                await self._shutdown_clients_async()
                if self._reload_event is not None:
                    self._reload_event.set()

            asyncio.run_coroutine_threadsafe(_trigger(), loop)

    def _run_loop(self, ready: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        self._reload_event = asyncio.Event()
        ready.set()
        try:
            loop.run_until_complete(self._main_async())
        finally:
            try:
                loop.run_until_complete(self._shutdown_clients_async())
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _wait_stop_or_reload_async(self, timeout_sec: float = 2.0) -> bool:
        """Wait up to timeout_sec for stop or reload event; return True if triggered."""
        assert self._stop_event is not None and self._reload_event is not None
        t_stop = asyncio.create_task(self._stop_event.wait())
        t_rel = asyncio.create_task(self._reload_event.wait())
        try:
            done, pending = await asyncio.wait(
                {t_stop, t_rel},
                timeout=timeout_sec,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            return bool(done)
        except Exception:
            for t in (t_stop, t_rel):
                if not t.done():
                    t.cancel()
            return False

    async def _main_async(self) -> None:
        assert self._stop_event is not None and self._reload_event is not None
        while not self._stop_event.is_set():
            self._reload_event.clear()
            relay_url = get_tg_call_relay_url()
            await self._refresh_authorized_ids_async()
            if relay_url:
                self._relay_mode = True
                self._calls_ready = False
                self._in_call = False
                self._call_state = "idle"
                self._active_chat_id = None
                await self._relay_ws_loop_async(relay_url)
            else:
                self._relay_mode = False
                self._relay_ws_connected = False
                self._relay_ws = None
                session_file = TG_CALL_SESSION_PATH.with_suffix(".session")
                if session_file.is_file() and get_telegram_api_id() > 0 and get_telegram_api_hash():
                    await self._connect_saved_client_async()
                while not self._stop_event.is_set() and not self._reload_event.is_set():
                    if get_tg_call_relay_url():
                        break
                    await self._wait_stop_or_reload_async(timeout_sec=2.0)
                    await self._refresh_authorized_ids_async()

    async def _shutdown_clients_async(self) -> None:
        await self._cleanup_active_call_async()
        if self._calls is not None and self._active_chat_id is not None:
            try:
                await self._calls.leave_call(self._active_chat_id)
            except Exception:
                pass
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
        self._calls = None
        self._calls_ready = False
        self._client = None

    def _build_client(self) -> Any:
        api_id = get_telegram_api_id()
        api_hash = get_telegram_api_hash()
        if api_id <= 0 or not api_hash:
            return None
        from telethon import TelegramClient

        TG_CALL_DIR.mkdir(parents=True, exist_ok=True)
        return TelegramClient(
            str(TG_CALL_SESSION_PATH),
            api_id,
            api_hash,
            connection_retries=3,
            retry_delay=2,
            timeout=15,
            **build_telethon_client_proxy_kwargs(),
        )

    async def _connect_saved_client_async(self) -> bool:
        if self._client is not None and self._client.is_connected() and self._calls_ready:
            return True
        client = self._build_client()
        if client is None:
            return False
        try:
            await asyncio.wait_for(client.connect(), timeout=15.0)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=8.0):
                await client.disconnect()
                return False
            me = await client.get_me()
            self._save_account_meta(
                {
                    "id": int(getattr(me, "id", 0) or 0),
                    "name": _sender_title(me),
                    "username": str(getattr(me, "username", "") or ""),
                    "connected_at": time.time(),
                }
            )
            self._client = client
            await self._init_calls_async()
            await self._refresh_authorized_ids_async()
            return True
        except Exception as exc:
            log_event("WARN", f"tg_call_connect: {exc}")
            try:
                await client.disconnect()
            except Exception:
                pass
            return False

    async def _init_calls_async(self) -> None:
        _ensure_pytgcalls_loaded()
        if not _PYTGCALLS_AVAILABLE or PyTgCalls is None or self._client is None:
            return
        if self._calls is not None and self._calls_ready:
            return
        calls = PyTgCalls(self._client)

        @calls.on_update(filters.chat_update(ChatUpdate.Status.INCOMING_CALL))
        async def _on_incoming_call(_c: Any, update: Any) -> None:
            cid = int(getattr(update, "chat_id", 0) or 0)
            if not self._is_authorized_caller(cid):
                log_event("TG_CALL_REJECT", f"unauthorized caller_id={cid}")
                return
            if self._in_call:
                return
            log_event("TG_CALL_INCOMING", f"accepted caller_id={cid}")
            uname = get_user_name()
            asyncio.create_task(
                self._begin_call_session_async(
                    cid,
                    incoming=True,
                    opening_text=f"Да, {uname}, на связи! Слушаю тебя." if uname else "Да, на связи! Слушаю тебя.",
                )
            )

        @calls.on_update(filters.chat_update(ChatUpdate.Status.DISCARDED_CALL | ChatUpdate.Status.BUSY_CALL))
        async def _on_call_ended(_c: Any, update: Any) -> None:
            cid = int(getattr(update, "chat_id", 0) or 0)
            if self._active_chat_id == cid:
                log_event("TG_CALL_END", f"peer_ended chat_id={cid}")
                await self._cleanup_active_call_async()

        @calls.on_update(filters.stream_frame(Direction.INCOMING, Device.MICROPHONE | Device.SPEAKER))
        async def _on_frames(_c: Any, update: Any) -> None:
            cid = int(getattr(update, "chat_id", 0) or 0)
            if not self._in_call or cid != self._active_chat_id:
                return
            for fr in getattr(update, "frames", ()) or ():
                raw = getattr(fr, "frame", b"")
                if raw:
                    self._on_incoming_pcm(cid, bytes(raw))

        await calls.start()
        self._calls = calls
        self._calls_ready = True
        log_event("TG_CALL_READY", f"account={self._account.get('name', '?')}")

    async def _refresh_authorized_ids_async(self) -> None:
        allowed: set[int] = set()
        owner_id = int(get_telegram_bot_owner_id() or 0)
        if owner_id > 0:
            allowed.add(owner_id)
        tgt = _resolve_call_target_id(get_tg_call_target(), owner_id)
        if isinstance(tgt, int) and tgt > 0:
            allowed.add(tgt)
        elif isinstance(tgt, str) and tgt and self._client is not None and self._client.is_connected():
            try:
                ent = await self._client.get_entity(tgt)
                eid = int(getattr(ent, "id", 0) or 0)
                if eid > 0:
                    allowed.add(eid)
            except Exception:
                pass
        if allowed:
            self._authorized_ids = allowed

    def _is_authorized_caller(self, caller_id: int) -> bool:
        """Authorize incoming caller against configured TELEGRAM_BOT_OWNER_ID / FRIDAY_TG_CALL_TARGET."""
        cid = int(caller_id or 0)
        if cid <= 0:
            return False
        owner_id = int(get_telegram_bot_owner_id() or 0)
        if owner_id > 0 and cid == owner_id:
            return True
        tgt = _resolve_call_target_id(get_tg_call_target(), owner_id)
        if isinstance(tgt, int) and tgt > 0 and cid == tgt:
            return True
        return cid in self._authorized_ids

    def status(self) -> dict[str, Any]:
        """Return live Telegram Call account & P2P call status for Web Control Panel."""
        relay_url = get_tg_call_relay_url()
        acc = dict(self._account or {})
        if relay_url:
            connected = bool(self._relay_ws_connected and self._calls_ready)
            configured = bool(acc.get("id"))
        else:
            connected = bool(self._calls_ready and self._client is not None and self._client.is_connected())
            configured = bool(TG_CALL_SESSION_PATH.with_suffix(".session").is_file())
        return {
            "mode": "vps_relay" if relay_url else "local",
            "relay_url": relay_url,
            "relay_token_set": bool(get_tg_call_relay_token()),
            "relay_connected": bool(self._relay_ws_connected),
            "available": True if relay_url else _PYTGCALLS_AVAILABLE,
            "error": "" if relay_url else (_PYTGCALLS_ERROR if not _PYTGCALLS_AVAILABLE else ""),
            "configured": configured,
            "connected": connected,
            "account": acc,
            "in_call": self._in_call,
            "call_state": self._call_state,
            "active_chat_id": self._active_chat_id,
            "target": get_tg_call_target(),
            "resolved_target": _resolve_call_target_id(get_tg_call_target(), get_telegram_bot_owner_id()),
            "active_mission": (
                {
                    "contact": self._active_mission.get("contact"),
                    "mission": self._active_mission.get("mission"),
                    "turns": self._active_mission.get("turns"),
                }
                if self._active_mission
                else None
            ),
            "last_missions": list(self._last_missions[:6]),
        }


_TG_CALL = TelegramCallBridge()


def start_tg_call_bridge(
    agent: Any = None,
    speaker: Any = None,
    on_event: Callable[[str, str], None] | None = None,
) -> None:
    _TG_CALL.start(agent=agent, speaker=speaker, on_event=on_event)


def stop_tg_call_bridge() -> None:
    _TG_CALL.stop()


def tg_call_reload() -> None:
    _TG_CALL.reload()


def tg_call_status() -> dict[str, Any]:
    return _TG_CALL.status()


def tg_call_owner(opening_text: str = "") -> dict[str, Any]:
    return _TG_CALL.call_owner(opening_text=opening_text)


def tg_call_contact(
    contact: str,
    mission: str,
    opening_text: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    return _TG_CALL.call_contact(
        contact=contact,
        mission=mission,
        opening_text=opening_text,
        confirmed=confirmed,
    )


def set_tg_call_mission_callback(cb: Callable[[dict[str, Any]], None] | None) -> None:
    _TG_CALL.set_mission_done_callback(cb)


def tg_call_hangup() -> dict[str, Any]:
    return _TG_CALL.hangup()


def tg_call_qr_start() -> dict[str, Any]:
    return _TG_CALL.start_qr()


def tg_call_qr_password(password: str) -> dict[str, Any]:
    return _TG_CALL.submit_password(password)


def tg_call_qr_cancel() -> dict[str, Any]:
    return _TG_CALL.cancel_qr()


def tg_call_qr_status() -> dict[str, Any]:
    return _TG_CALL.qr_status()


def tg_call_reload() -> None:
    """Reload TelegramCallBridge network/relay/account state without restarting Friday."""
    _TG_CALL.reload()


def tg_call_disconnect() -> dict[str, Any]:
    return _TG_CALL.disconnect_account()
