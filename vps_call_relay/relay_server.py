"""Lightweight standalone VPS Telegram P2P Call Relay (zero numpy/TTS/LLM overhead, ~60 MB RAM)."""

from __future__ import annotations

import array
import asyncio
import base64
from collections import deque
import io
import json
import math
import os
from pathlib import Path
import time
from typing import Any

from aiohttp import WSMsgType, web
from telethon import TelegramClient
from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError

try:
    import qrcode
    import qrcode.image.svg
except Exception:  # pragma: no cover - optional fallback
    qrcode = None  # type: ignore[assignment]

from pytgcalls import PyTgCalls, filters
from pytgcalls.types import (
    CallConfig,
    ChatUpdate,
    Device,
    Direction,
    ExternalMedia,
    MediaStream,
    RecordStream,
)
from pytgcalls.types.raw import AudioParameters

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SESSION_PATH = DATA_DIR / "friday_call"
ACCOUNT_FILE = DATA_DIR / "account.json"

OUT_SAMPLE_RATE = 48000
OUT_FRAME_BYTES = 960  # 10 ms mono int16 PCM @ 48 kHz
IN_SAMPLE_RATE = 16000
_SILENCE_FRAME = b"\x00" * OUT_FRAME_BYTES


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _calc_pcm_rms_py(pcm_bytes: bytes) -> float:
    """Compute RMS amplitude for 16-bit signed little-endian mono PCM using Python stdlib only."""
    usable = (len(pcm_bytes) // 2) * 2
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if not samples:
        return 0.0
    acc = 0.0
    for s in samples:
        acc += float(s * s)
    return math.sqrt(acc / float(len(samples)))


def _sender_title(user: Any) -> str:
    first = str(getattr(user, "first_name", "") or "").strip()
    last = str(getattr(user, "last_name", "") or "").strip()
    full = " ".join(p for p in (first, last) if p).strip()
    if full:
        return full
    uname = str(getattr(user, "username", "") or "").strip()
    return f"@{uname}" if uname else str(getattr(user, "id", "Account"))


def _render_qr_svg(url: str) -> str:
    if qrcode is None:
        return ""
    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def _parse_int_set(raw: str) -> set[int]:
    out: set[int] = set()
    for part in (raw or "").replace(";", ",").split(","):
        s = part.strip()
        if s.lstrip("-").isdigit() and int(s) > 0:
            out.add(int(s))
    return out


class VpsCallRelay:
    """Telethon + PyTgCalls P2P server streaming audio & VAD turns over a single WebSocket."""

    def __init__(self, api_id: int, api_hash: str, token: str, allowed_callers: set[int]) -> None:
        self._api_id = api_id
        self._api_hash = api_hash
        self._token = token.strip()
        self._authorized_ids: set[int] = set(allowed_callers)

        self._ws: web.WebSocketResponse | None = None
        self._account: dict[str, Any] = {}
        self._client: TelegramClient | None = None
        self._calls: PyTgCalls | None = None
        self._calls_ready = False

        # QR state
        self._qr_state: dict[str, Any] = {"state": "idle", "message": ""}
        self._qr_task: asyncio.Task[Any] | None = None
        self._qr_pwd_event: asyncio.Event | None = None
        self._qr_pwd_value = ""

        # Active call state
        self._in_call = False
        self._call_state = "idle"
        self._active_chat_id: int | None = None
        self._pump_task: asyncio.Task[Any] | None = None
        self._out_segments: deque[list[Any]] = deque()
        self._speaking_until = 0.0

        # Incoming 16 kHz VAD state
        self._in_ambient_rms = 45.0
        self._in_pre_roll: list[bytes] = []
        self._in_rec_chunks: list[bytes] = []
        self._in_recording = False
        self._in_onset_streak = 0
        self._in_barge_streak = 0
        self._in_speech_samples = 0
        self._in_silence_samples = 0

    def _load_account_meta(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if ACCOUNT_FILE.is_file():
            try:
                data = json.loads(ACCOUNT_FILE.read_text(encoding="utf-8"))
                self._account = data if isinstance(data, dict) else {}
                return
            except Exception:
                pass
        self._account = {}

    def _save_account_meta(self, meta: dict[str, Any]) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._account = dict(meta)
        ACCOUNT_FILE.write_text(json.dumps(self._account, ensure_ascii=False, indent=2), encoding="utf-8")

    def _delete_account_files(self) -> None:
        self._account = {}
        for p in (
            ACCOUNT_FILE,
            SESSION_PATH.with_suffix(".session"),
            SESSION_PATH.with_suffix(".session-journal"),
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    async def _ws_send(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None or ws.closed:
            return
        try:
            await ws.send_json(payload)
        except Exception:
            pass

    def _status_payload(self) -> dict[str, Any]:
        return {
            "type": "status",
            "connected": bool(self._calls_ready and self._client is not None and self._client.is_connected()),
            "account": dict(self._account or {}),
            "in_call": self._in_call,
            "call_state": self._call_state,
            "active_chat_id": self._active_chat_id,
        }

    def _build_client(self) -> TelegramClient:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return TelegramClient(
            str(SESSION_PATH),
            self._api_id,
            self._api_hash,
            connection_retries=4,
            retry_delay=2,
            timeout=15,
        )

    async def start(self) -> None:
        self._load_account_meta()
        if SESSION_PATH.with_suffix(".session").is_file() and self._api_id > 0 and self._api_hash:
            await self._connect_saved_client()

    async def stop(self) -> None:
        await self._shutdown_clients()

    async def _shutdown_clients(self) -> None:
        await self._cleanup_call()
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

    async def _connect_saved_client(self) -> bool:
        if self._client is not None and self._client.is_connected() and self._calls_ready:
            return True
        if self._api_id <= 0 or not self._api_hash:
            return False
        client = self._build_client()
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
            await self._init_calls()
            return True
        except Exception as exc:
            print(f"[RELAY] connect_saved_client failed: {exc}", flush=True)
            try:
                await client.disconnect()
            except Exception:
                pass
            return False

    async def _init_calls(self) -> None:
        if self._client is None or (self._calls is not None and self._calls_ready):
            return
        calls = PyTgCalls(self._client)

        @calls.on_update(filters.chat_update(ChatUpdate.Status.INCOMING_CALL))
        async def _on_incoming(_c: Any, update: Any) -> None:
            cid = int(getattr(update, "chat_id", 0) or 0)
            if cid <= 0 or (self._authorized_ids and cid not in self._authorized_ids):
                print(f"[RELAY] Rejected incoming call from {cid}", flush=True)
                return
            if self._in_call:
                return
            print(f"[RELAY] Accepted incoming call from {cid}", flush=True)
            asyncio.create_task(self._begin_call(cid, incoming=True))

        @calls.on_update(filters.chat_update(ChatUpdate.Status.DISCARDED_CALL | ChatUpdate.Status.BUSY_CALL))
        async def _on_ended(_c: Any, update: Any) -> None:
            cid = int(getattr(update, "chat_id", 0) or 0)
            if self._active_chat_id == cid:
                print(f"[RELAY] Peer ended call chat_id={cid}", flush=True)
                await self._cleanup_call()
                await self._ws_send({"type": "call_state", "state": "idle", "chat_id": cid, "incoming": False})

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
        print(f"[RELAY] PyTgCalls ready for {self._account.get('name', '?')}", flush=True)
        await self._ws_send(self._status_payload())

    async def _cleanup_call(self) -> None:
        self._in_call = False
        self._call_state = "idle"
        self._active_chat_id = None
        pt = self._pump_task
        self._pump_task = None
        if pt is not None and not pt.done() and pt is not asyncio.current_task():
            pt.cancel()
        self._out_segments.clear()
        self._speaking_until = 0.0
        self._in_ambient_rms = 45.0
        self._in_pre_roll.clear()
        self._in_rec_chunks.clear()
        self._in_recording = False
        self._in_onset_streak = 0
        self._in_barge_streak = 0
        self._in_speech_samples = 0
        self._in_silence_samples = 0

    async def _audio_pump_loop(self, chat_id: int) -> None:
        next_tick = time.monotonic()
        try:
            while self._in_call and self._active_chat_id == chat_id and self._calls is not None:
                chunk = _SILENCE_FRAME
                if self._out_segments:
                    seg = self._out_segments[0]
                    uid, buf, done, updated_at = seg
                    if not done and (time.monotonic() - updated_at) > 5.0:
                        done = True
                        seg[2] = True
                    if buf:
                        raw = bytes(buf[:OUT_FRAME_BYTES])
                        del buf[:OUT_FRAME_BYTES]
                        if len(raw) < OUT_FRAME_BYTES:
                            if done:
                                raw += b"\x00" * (OUT_FRAME_BYTES - len(raw))
                                chunk = raw
                                self._speaking_until = max(self._speaking_until, time.monotonic() + 0.18)
                            else:
                                buf[:0] = raw
                        else:
                            chunk = raw
                            self._speaking_until = max(self._speaking_until, time.monotonic() + 0.18)
                    if not buf and done:
                        self._out_segments.popleft()
                        asyncio.create_task(self._ws_send({"type": "speak_done", "utterance_id": uid}))
                try:
                    await self._calls.send_frame(chat_id, Device.MICROPHONE, chunk)
                except Exception:
                    break
                next_tick += 0.010
                delay = next_tick - time.monotonic()
                if delay > 0.0:
                    await asyncio.sleep(delay)
                elif delay < -0.06:
                    next_tick = time.monotonic()
        except asyncio.CancelledError:
            pass

    def _on_incoming_pcm(self, cid: int, chunk: bytes) -> None:
        if not self._in_call:
            return
        n_samples = len(chunk) // 2
        if n_samples <= 0:
            return
        rms = _calc_pcm_rms_py(chunk)

        if self._out_segments or time.monotonic() < self._speaking_until:
            if self._in_recording:
                self._in_recording = False
                self._in_rec_chunks.clear()
                self._in_speech_samples = 0
                self._in_silence_samples = 0
            self._in_onset_streak = 0
            self._in_pre_roll.append(chunk)
            if len(self._in_pre_roll) > 25:
                self._in_pre_roll.pop(0)
            barge_thr = max(460.0, self._in_ambient_rms * 4.0)
            if rms >= barge_thr:
                self._in_barge_streak += 1
                if self._in_barge_streak >= 14:
                    self._out_segments.clear()
                    self._speaking_until = 0.0
                    self._in_barge_streak = 0
                    self._in_recording = True
                    self._in_rec_chunks = list(self._in_pre_roll)
                    self._in_pre_roll.clear()
                    self._in_speech_samples = sum(len(c) // 2 for c in self._in_rec_chunks)
                    self._in_silence_samples = 0
                    print(f"[RELAY] barge-in rms={rms:.0f} thr={barge_thr:.0f}", flush=True)
                    asyncio.create_task(self._ws_send({"type": "barge_in"}))
            else:
                self._in_barge_streak = 0
            return

        self._in_barge_streak = 0
        if not self._in_recording:
            thr = max(130.0, self._in_ambient_rms * 1.85)
            self._in_pre_roll.append(chunk)
            if len(self._in_pre_roll) > 25:
                self._in_pre_roll.pop(0)
            if rms >= thr:
                self._in_onset_streak += 1
                if self._in_onset_streak >= 3:
                    self._in_recording = True
                    self._in_rec_chunks = list(self._in_pre_roll)
                    self._in_pre_roll.clear()
                    self._in_onset_streak = 0
                    self._in_speech_samples = sum(len(c) // 2 for c in self._in_rec_chunks)
                    self._in_silence_samples = 0
            else:
                self._in_onset_streak = 0
                if rms < thr * 0.85:
                    self._in_ambient_rms = max(20.0, min(180.0, self._in_ambient_rms * 0.94 + rms * 0.06))
        else:
            thr = max(100.0, self._in_ambient_rms * 1.55)
            self._in_rec_chunks.append(chunk)
            if rms >= thr:
                self._in_speech_samples += n_samples
                self._in_silence_samples = 0
            else:
                self._in_silence_samples += n_samples

            enough_speech = self._in_speech_samples >= int(IN_SAMPLE_RATE * 0.20)
            if not enough_speech and self._in_silence_samples >= int(IN_SAMPLE_RATE * 0.65):
                self._in_rec_chunks.clear()
                self._in_recording = False
                self._in_speech_samples = 0
                self._in_silence_samples = 0
                return

            total_samples = sum(len(c) // 2 for c in self._in_rec_chunks)
            end_silence = self._in_silence_samples >= int(IN_SAMPLE_RATE * 0.50)
            max_cap = total_samples >= int(IN_SAMPLE_RATE * 14.0)
            if (enough_speech and end_silence) or max_cap:
                raw_pcm = b"".join(self._in_rec_chunks)
                self._in_rec_chunks.clear()
                self._in_recording = False
                self._in_speech_samples = 0
                self._in_silence_samples = 0
                dur = len(raw_pcm) / float(IN_SAMPLE_RATE * 2)
                avg_rms = _calc_pcm_rms_py(raw_pcm)
                print(
                    f"[RELAY] utterance dur={dur:.2f}s rms={avg_rms:.0f} ambient={self._in_ambient_rms:.0f}",
                    flush=True,
                )
                b64 = base64.b64encode(raw_pcm).decode("ascii")
                asyncio.create_task(self._ws_send({"type": "utterance", "chat_id": cid, "pcm_b64": b64}))

    async def _begin_call(self, target: int | str, *, incoming: bool) -> dict[str, Any]:
        if self._calls is None or not self._calls_ready or self._client is None:
            return {"ok": False, "error": "Аккаунт Пятницы на VPS не подключён."}
        if self._in_call:
            return {"ok": False, "error": "Звонок уже активен."}

        resolved_id = target
        if isinstance(target, str):
            ent = await self._client.get_entity(target)
            resolved_id = int(getattr(ent, "id", 0) or 0)
            if not resolved_id:
                return {"ok": False, "error": f"Не найден пользователь {target}"}
        assert isinstance(resolved_id, int)
        self._authorized_ids.add(resolved_id)

        self._call_state = "ringing" if not incoming else "connecting"
        self._active_chat_id = resolved_id
        await self._ws_send({"type": "call_state", "state": self._call_state, "chat_id": resolved_id, "incoming": incoming})
        try:
            await asyncio.wait_for(
                self._calls.play(
                    resolved_id,
                    MediaStream(
                        ExternalMedia.AUDIO,
                        audio_parameters=AudioParameters(OUT_SAMPLE_RATE, 1),
                        video_flags=MediaStream.Flags.IGNORE,
                    ),
                    config=CallConfig(timeout=45),
                ),
                timeout=50.0,
            )
            await asyncio.wait_for(
                self._calls.record(
                    resolved_id,
                    RecordStream(
                        audio=True,
                        audio_parameters=AudioParameters(IN_SAMPLE_RATE, 1),
                    ),
                ),
                timeout=10.0,
            )
        except Exception as exc:
            await self._cleanup_call()
            err = f"{exc}"
            await self._ws_send({"type": "call_state", "state": "idle", "chat_id": resolved_id, "error": err})
            return {"ok": False, "error": err}

        self._in_call = True
        self._active_chat_id = resolved_id
        self._call_state = "active"
        self._pump_task = asyncio.create_task(self._audio_pump_loop(resolved_id))
        await self._ws_send({"type": "call_state", "state": "active", "chat_id": resolved_id, "incoming": incoming})
        return {"ok": True, "chat_id": resolved_id}

    async def _qr_flow(self) -> None:
        if self._api_id <= 0 or not self._api_hash:
            await self._ws_send(
                {"type": "qr_state", "qr_state": {"state": "error", "message": "API ID / Hash не заданы на VPS."}}
            )
            return
        client = self._build_client()
        try:
            await asyncio.wait_for(client.connect(), timeout=15.0)
            if await client.is_user_authorized():
                me = await client.get_me()
                meta = {
                    "id": int(getattr(me, "id", 0) or 0),
                    "name": _sender_title(me),
                    "username": str(getattr(me, "username", "") or ""),
                    "connected_at": time.time(),
                }
                self._save_account_meta(meta)
                self._client = client
                await self._init_calls()
                await self._ws_send(
                    {
                        "type": "qr_state",
                        "account": meta,
                        "qr_state": {"state": "authorized", "message": f"Подключён: {_sender_title(me)}"},
                    }
                )
                return

            qr_login = await client.qr_login()
            deadline = time.monotonic() + 180.0
            while time.monotonic() < deadline:
                self._qr_state = {
                    "state": "waiting_scan",
                    "qr_svg": _render_qr_svg(qr_login.url),
                    "message": "Отсканируй QR со свободного Telegram-аккаунта Пятницы.",
                }
                await self._ws_send({"type": "qr_state", "qr_state": self._qr_state})
                try:
                    await qr_login.wait(timeout=26.0)
                    break
                except asyncio.TimeoutError:
                    await qr_login.recreate()
                except SessionPasswordNeededError:
                    self._qr_state = {"state": "needs_password", "message": "Введи облачный пароль (2FA):"}
                    await self._ws_send({"type": "qr_state", "qr_state": self._qr_state})
                    assert self._qr_pwd_event is not None
                    while True:
                        self._qr_pwd_event.clear()
                        await asyncio.wait_for(self._qr_pwd_event.wait(), timeout=120.0)
                        try:
                            await client.sign_in(password=self._qr_pwd_value)
                            break
                        except PasswordHashInvalidError:
                            self._qr_state = {"state": "needs_password", "message": "Неверный пароль 2FA. Ещё раз:"}
                            await self._ws_send({"type": "qr_state", "qr_state": self._qr_state})
                    break
            else:
                await self._ws_send({"type": "qr_state", "qr_state": {"state": "error", "message": "QR истёк."}})
                await client.disconnect()
                return

            me = await client.get_me()
            meta = {
                "id": int(getattr(me, "id", 0) or 0),
                "name": _sender_title(me),
                "username": str(getattr(me, "username", "") or ""),
                "connected_at": time.time(),
            }
            self._save_account_meta(meta)
            await self._shutdown_clients()
            self._client = client
            await self._init_calls()
            await self._ws_send(
                {
                    "type": "qr_state",
                    "account": meta,
                    "qr_state": {"state": "authorized", "message": f"Аккаунт подключён: {_sender_title(me)}!"},
                }
            )
        except asyncio.CancelledError:
            await self._ws_send({"type": "qr_state", "qr_state": {"state": "idle", "message": "Отменено."}})
            try:
                await client.disconnect()
            except Exception:
                pass
        except Exception as exc:
            await self._ws_send({"type": "qr_state", "qr_state": {"state": "error", "message": f"Ошибка QR: {exc}"}})
            try:
                await client.disconnect()
            except Exception:
                pass

    async def handle_ws_message(self, data: dict[str, Any]) -> None:
        mtype = str(data.get("type") or "").strip()
        if mtype == "hello":
            for uid in data.get("authorized_ids") or []:
                if str(uid).isdigit() and int(uid) > 0:
                    self._authorized_ids.add(int(uid))
            await self._ws_send(self._status_payload())
            return

        if mtype == "call":
            tgt = data.get("target")
            res = await self._begin_call(tgt, incoming=False)
            await self._ws_send({"type": "call_result", **res})
            return

        if mtype == "speak":
            raw_b64 = str(data.get("pcm_48k_b64") or "")
            uid = str(data.get("utterance_id") or "")
            if raw_b64 and self._in_call:
                try:
                    raw = base64.b64decode(raw_b64)
                    if raw:
                        self._out_segments.append([uid, bytearray(raw), True, time.monotonic()])
                except Exception:
                    pass
            else:
                await self._ws_send({"type": "speak_done", "utterance_id": uid})
            return

        if mtype == "speak_chunk":
            uid = str(data.get("utterance_id") or "")
            raw_b64 = str(data.get("pcm_48k_b64") or "")
            is_final = bool(data.get("final", False))
            if not self._in_call:
                if is_final:
                    await self._ws_send({"type": "speak_done", "utterance_id": uid})
                return
            raw = b""
            if raw_b64:
                try:
                    raw = base64.b64decode(raw_b64)
                except Exception:
                    raw = b""
            now_m = time.monotonic()
            for seg in self._out_segments:
                if seg[0] == uid:
                    if raw:
                        seg[1].extend(raw)
                    if is_final:
                        seg[2] = True
                    seg[3] = now_m
                    return
            if raw:
                self._out_segments.append([uid, bytearray(raw), is_final, now_m])
            elif is_final:
                await self._ws_send({"type": "speak_done", "utterance_id": uid})
            return

        if mtype == "speak_cancel":
            self._out_segments.clear()
            self._speaking_until = 0.0
            return

        if mtype == "hangup":
            cid = self._active_chat_id
            if self._calls is not None and cid is not None:
                try:
                    await self._calls.leave_call(cid)
                except Exception:
                    pass
            await self._cleanup_call()
            await self._ws_send({"type": "call_state", "state": "idle", "chat_id": cid})
            return

        if mtype == "qr_start":
            if self._qr_task is not None and not self._qr_task.done():
                await self._ws_send({"type": "qr_state", "qr_state": self._qr_state})
                return
            self._qr_pwd_event = asyncio.Event()
            self._qr_pwd_value = ""
            self._qr_task = asyncio.create_task(self._qr_flow())
            return

        if mtype == "qr_password":
            self._qr_pwd_value = str(data.get("password") or "")
            if self._qr_pwd_event is not None:
                self._qr_pwd_event.set()
            return

        if mtype == "qr_cancel":
            if self._qr_task is not None and not self._qr_task.done():
                self._qr_task.cancel()
            await self._ws_send({"type": "qr_state", "qr_state": {"state": "idle", "message": ""}})
            return

        if mtype == "disconnect":
            await self._shutdown_clients()
            self._delete_account_files()
            await self._ws_send(self._status_payload())
            return

    def _is_authorized_request(self, request: web.Request) -> bool:
        if not self._token:
            return True
        auth = request.headers.get("Authorization", "")
        if auth == f"Bearer {self._token}":
            return True
        if request.query.get("token", "") == self._token:
            return True
        return False

    async def ws_handler(self, request: web.Request) -> web.StreamResponse:
        if not self._is_authorized_request(request):
            return web.Response(status=401, text="Unauthorized")
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, heartbeat=20.0)
        await ws.prepare(request)
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = ws
        print(f"[RELAY] Laptop connected from {request.remote}", flush=True)
        await self._ws_send(self._status_payload())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        if isinstance(data, dict):
                            await self.handle_ws_message(data)
                    except Exception as exc:
                        print(f"[RELAY] msg error: {exc}", flush=True)
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            if self._ws is ws:
                self._ws = None
            print("[RELAY] Laptop disconnected", flush=True)
        return ws

    async def health_handler(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "calls_ready": self._calls_ready,
                "in_call": self._in_call,
                "call_state": self._call_state,
                "laptop_ws_connected": bool(self._ws is not None and not self._ws.closed),
                "account_name": self._account.get("name", ""),
            }
        )


async def _run_server() -> None:
    _load_dotenv(BASE_DIR / ".env")
    api_id = int(os.getenv("TELEGRAM_API_ID", "0") or 0)
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    token = os.getenv("FRIDAY_RELAY_TOKEN", "").strip()
    host = os.getenv("FRIDAY_RELAY_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("FRIDAY_RELAY_PORT", "18790") or 18790)
    allowed = _parse_int_set(os.getenv("FRIDAY_ALLOWED_CALLERS", ""))

    relay = VpsCallRelay(api_id=api_id, api_hash=api_hash, token=token, allowed_callers=allowed)
    app = web.Application()
    app.router.add_get("/ws", relay.ws_handler)
    app.router.add_get("/health", relay.health_handler)

    async def _on_startup(_app: web.Application) -> None:
        await relay.start()

    async def _on_cleanup(_app: web.Application) -> None:
        await relay.stop()

    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host=host, port=port)
    await site.start()
    print(f"[RELAY] Listening on http://{host}:{port} (/ws, /health)", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()


def main() -> None:
    try:
        asyncio.run(_run_server())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
