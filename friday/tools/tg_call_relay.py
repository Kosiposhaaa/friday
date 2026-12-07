"""VPS WebSocket relay and QR account onboarding mixin for TelegramCallBridge."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from typing import Any

import aiohttp

from friday.core.storage_utils import atomic_write_json
from friday.network import build_aiohttp_kwargs


class TelegramCallRelayMixin:
    """Account metadata persistence, VPS relay WS loop, and QR login/2FA flow."""

    def _load_account_meta(self) -> None:
        import friday.tools.tg_call as _tc

        _tc.TG_CALL_DIR.mkdir(parents=True, exist_ok=True)
        if not _tc.TG_CALL_ACCOUNT_FILE.is_file():
            self._account = {}
            return
        try:
            data = json.loads(_tc.TG_CALL_ACCOUNT_FILE.read_text(encoding="utf-8"))
            self._account = data if isinstance(data, dict) else {}
        except Exception:
            self._account = {}

    def _save_account_meta(self, meta: dict[str, Any]) -> None:
        import friday.tools.tg_call as _tc

        _tc.TG_CALL_DIR.mkdir(parents=True, exist_ok=True)
        self._account = dict(meta)
        atomic_write_json(_tc.TG_CALL_ACCOUNT_FILE, self._account)

    def _delete_account_files(self) -> None:
        import friday.tools.tg_call as _tc

        self._account = {}
        for p in (
            _tc.TG_CALL_ACCOUNT_FILE,
            _tc.TG_CALL_SESSION_PATH.with_suffix(".session"),
            _tc.TG_CALL_SESSION_PATH.with_suffix(".session-journal"),
        ):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    async def _relay_send_json_async(self, payload: dict[str, Any]) -> bool:
        import friday.tools.tg_call as _tc

        ws = self._relay_ws
        if ws is None or ws.closed:
            return False
        try:
            await ws.send_json(payload)
            return True
        except Exception as exc:
            _tc.log_event("WARN", f"tg_call_relay_send: {exc}")
            return False

    async def _relay_ws_loop_async(self, relay_url: str) -> None:
        import friday.tools.tg_call as _tc

        assert self._stop_event is not None and self._reload_event is not None
        backoff = 2.0
        while not self._stop_event.is_set() and not self._reload_event.is_set():
            current_url = _tc.get_tg_call_relay_url()
            if not current_url:
                break
            token = _tc.get_tg_call_relay_token()
            headers: dict[str, str] = {}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            try:
                aio_kw = build_aiohttp_kwargs(current_url)
                ws_proxy = aio_kw.pop("proxy", None)
                async with aiohttp.ClientSession(**aio_kw) as session:
                    ws_kw: dict[str, Any] = {
                        "headers": headers,
                        "heartbeat": 20.0,
                        "max_msg_size": 16 * 1024 * 1024,
                        "timeout": aiohttp.ClientTimeout(total=15.0),
                    }
                    if ws_proxy:
                        ws_kw["proxy"] = ws_proxy
                    async with session.ws_connect(current_url, **ws_kw) as ws:
                        self._relay_ws = ws
                        self._relay_ws_connected = True
                        backoff = 2.0
                        _tc.log_event("TG_CALL_RELAY", f"connected url={current_url}")
                        await self._refresh_authorized_ids_async()
                        await ws.send_json(
                            {
                                "type": "hello",
                                "authorized_ids": sorted(self._authorized_ids),
                            }
                        )
                        async for msg in ws:
                            if self._stop_event.is_set() or self._reload_event.is_set():
                                break
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    data = json.loads(msg.data)
                                    if isinstance(data, dict):
                                        self._handle_relay_message(data)
                                except Exception as exc:
                                    _tc.log_event("WARN", f"tg_call_relay_msg: {exc}")
                            elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                _tc.log_event("WARN", f"tg_call_relay_ws: {exc}")
            finally:
                self._relay_ws = None
                self._relay_ws_connected = False
                self._calls_ready = False
                if self._in_call:
                    self._in_call = False
                    self._call_state = "idle"
                    self._active_chat_id = None
                self._relay_speak_done_event.set()
                fut = self._relay_call_future
                if fut is not None and not fut.done():
                    fut.set_result({"ok": False, "error": "Соединение с VPS-релеем прервалось."})

            if self._stop_event.is_set() or self._reload_event.is_set():
                break
            await self._wait_stop_or_reload_async(timeout_sec=backoff)
            backoff = min(8.0, backoff * 1.5)

    def _handle_relay_message(self, data: dict[str, Any]) -> None:
        import friday.tools.tg_call as _tc

        mtype = str(data.get("type", "")).strip()
        if mtype == "status":
            acc = data.get("account")
            if isinstance(acc, dict):
                self._account = dict(acc)
            self._calls_ready = bool(data.get("connected", False))
            self._in_call = bool(data.get("in_call", False))
            self._call_state = str(data.get("call_state") or "idle")
            cid = data.get("active_chat_id")
            self._active_chat_id = int(cid) if cid else None
            return

        if mtype == "qr_state":
            st = data.get("qr_state")
            if isinstance(st, dict):
                self._qr_state = dict(st)
            acc = data.get("account")
            if isinstance(acc, dict) and acc:
                self._account = dict(acc)
            if self._qr_state.get("state") == "authorized":
                self._calls_ready = True
            return

        if mtype == "call_state":
            state = str(data.get("state") or "idle")
            incoming = bool(data.get("incoming", False))
            cid = data.get("chat_id")
            self._call_state = state
            self._active_chat_id = int(cid) if cid else None
            if state == "active":
                self._in_call = True
                if not self._call_started_at:
                    self._call_started_at = time.time()
                _tc.log_event("TG_CALL_CONNECTED", f"relay=True chat_id={self._active_chat_id} incoming={incoming}")
                self._emit_event("system", "📞 Разговор в Telegram начался (VPS)")
                opening = ""
                if incoming:
                    uname = _tc.get_user_name()
                    opening = f"Да, {uname}, на связи! Слушаю тебя." if uname else "Да, на связи! Слушаю тебя."
                elif self._relay_pending_opening_text:
                    opening = self._relay_pending_opening_text
                    self._relay_pending_opening_text = ""
                if opening.strip():
                    threading.Thread(
                        target=self._speak_into_call,
                        args=(opening.strip(),),
                        name="friday-call-open",
                        daemon=True,
                    ).start()
            elif state in ("ringing", "connecting"):
                self._in_call = False
                self._emit_event("system", f"📞 {'Входящий звонок' if incoming else 'Звоню в Telegram (VPS)'}...")
            elif state == "idle":
                self._in_call = False
                self._call_started_at = 0.0
                self._active_chat_id = None
                self._relay_pending_opening_text = ""
                self._speak_cancel.set()
                self._relay_speak_done_event.set()
                err = str(data.get("error") or "").strip()
                if err:
                    self._emit_event("system", f"📵 Звонок не состоялся: {err}")
                if self._active_mission is not None:
                    threading.Thread(
                        target=self._finalize_active_mission,
                        args=(f"ended: {err}" if err else "peer_ended",),
                        name="friday-mission-finalize",
                        daemon=True,
                    ).start()
            return

        if mtype == "call_result":
            fut = self._relay_call_future
            if fut is not None and not fut.done():
                fut.set_result(
                    {
                        "ok": bool(data.get("ok", False)),
                        "chat_id": data.get("chat_id"),
                        "error": str(data.get("error") or ""),
                    }
                )
            return

        if mtype == "utterance":
            raw_b64 = str(data.get("pcm_b64") or "")
            if not raw_b64 or not self._in_call:
                return
            try:
                raw_pcm = base64.b64decode(raw_b64)
            except Exception:
                return
            if raw_pcm:
                threading.Thread(
                    target=self._handle_call_utterance,
                    args=(raw_pcm,),
                    name="friday-call-turn",
                    daemon=True,
                ).start()
            return

        if mtype == "speak_done":
            uid = str(data.get("utterance_id") or "")
            if not self._relay_expected_uid or uid == self._relay_expected_uid:
                self._relay_speak_done_event.set()
            return

        if mtype == "barge_in":
            self._speak_cancel.set()
            self._relay_speak_done_event.set()
            _tc.log_event("TG_CALL_BARGE_IN", "relay=True")
            return

    def qr_status(self) -> dict[str, Any]:
        return dict(self._qr_state)

    def start_qr(self) -> dict[str, Any]:
        """Start Telegram QR code onboarding for the dedicated Friday calling account."""
        import friday.tools.tg_call as _tc

        self._ensure_loop_started()
        assert self._loop is not None
        if _tc.get_tg_call_relay_url():
            if not self._relay_ws_connected:
                return {"ok": False, "error": "VPS-релей ещё не подключён. Проверь URL, токен и туннель."}
            self._qr_state = {"state": "starting", "message": "Запрашиваю QR у VPS..."}
            asyncio.run_coroutine_threadsafe(self._relay_send_json_async({"type": "qr_start"}), self._loop)
            return {"ok": True, **self._qr_state}

        if _tc.get_telegram_api_id() <= 0 or not _tc.get_telegram_api_hash():
            return {"ok": False, "error": "Сначала укажи Telegram API ID и API Hash в карточке AyuGram выше."}
        if self._qr_task is not None and not self._qr_task.done():
            return {"ok": True, **self._qr_state}

        self._qr_state = {"state": "starting", "message": "Генерирую QR-код..."}
        fut = asyncio.run_coroutine_threadsafe(self._spawn_qr_task_async(), self._loop)
        try:
            fut.result(timeout=4.0)
        except Exception as exc:
            self._qr_state = {"state": "error", "message": str(exc)}
            return {"ok": False, "error": str(exc)}
        return {"ok": True, **self._qr_state}

    async def _spawn_qr_task_async(self) -> None:
        self._qr_pwd_event = asyncio.Event()
        self._qr_pwd_value = ""
        self._qr_task = asyncio.create_task(self._qr_flow_async())

    async def _qr_flow_async(self) -> None:
        import friday.tools.tg_call as _tc

        client = self._build_client()
        if client is None:
            self._qr_state = {"state": "error", "message": "API ID / API Hash не заданы."}
            return
        self._qr_client = client
        try:
            await asyncio.wait_for(client.connect(), timeout=15.0)
            if await client.is_user_authorized():
                me = await client.get_me()
                self._save_account_meta(
                    {
                        "id": int(getattr(me, "id", 0) or 0),
                        "name": _tc._sender_title(me),
                        "username": str(getattr(me, "username", "") or ""),
                        "connected_at": time.time(),
                    }
                )
                self._client = client
                await self._init_calls_async()
                await self._refresh_authorized_ids_async()
                self._qr_state = {"state": "authorized", "message": f"Аккаунт подключён: {_tc._sender_title(me)}"}
                return

            from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError

            qr_login = await client.qr_login()
            deadline = time.monotonic() + 180.0
            while time.monotonic() < deadline:
                self._qr_state = {
                    "state": "waiting_scan",
                    "qr_svg": _tc._render_qr_svg(qr_login.url),
                    "message": "Отсканируй QR со свободного Telegram-аккаунта Пятницы (Настройки → Устройства → Подключить устройство).",
                }
                try:
                    await qr_login.wait(timeout=26.0)
                    break
                except TimeoutError:
                    await qr_login.recreate()
                    continue
                except SessionPasswordNeededError:
                    self._qr_state = {
                        "state": "needs_password",
                        "message": "Введи облачный пароль (2FA) от аккаунта Пятницы:",
                    }
                    assert self._qr_pwd_event is not None
                    while True:
                        self._qr_pwd_event.clear()
                        await asyncio.wait_for(self._qr_pwd_event.wait(), timeout=120.0)
                        try:
                            await client.sign_in(password=self._qr_pwd_value)
                            break
                        except PasswordHashInvalidError:
                            self._qr_state = {
                                "state": "needs_password",
                                "message": "Неверный пароль 2FA. Попробуй ещё раз:",
                            }
                    break
            else:
                self._qr_state = {"state": "error", "message": "Время сканирования QR истекло."}
                await client.disconnect()
                return

            me = await client.get_me()
            self._save_account_meta(
                {
                    "id": int(getattr(me, "id", 0) or 0),
                    "name": _tc._sender_title(me),
                    "username": str(getattr(me, "username", "") or ""),
                    "connected_at": time.time(),
                }
            )
            if self._client is not None and self._client is not client:
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
            self._client = client
            self._calls = None
            self._calls_ready = False
            await self._init_calls_async()
            await self._refresh_authorized_ids_async()
            self._qr_state = {
                "state": "authorized",
                "message": f"Аккаунт Пятницы подключён: {_tc._sender_title(me)}!",
            }
        except asyncio.CancelledError:
            self._qr_state = {"state": "idle", "message": "Отменено."}
            try:
                await client.disconnect()
            except Exception:
                pass
        except Exception as exc:
            self._qr_state = {"state": "error", "message": f"Ошибка QR: {exc}"}
            try:
                await client.disconnect()
            except Exception:
                pass
        finally:
            self._qr_client = None

    def submit_password(self, password: str) -> dict[str, Any]:
        import friday.tools.tg_call as _tc

        if not password:
            return {"ok": False, "error": "Пустой пароль."}
        if _tc.get_tg_call_relay_url():
            if not self._loop or not self._relay_ws_connected:
                return {"ok": False, "error": "VPS-релей не на связи."}
            asyncio.run_coroutine_threadsafe(
                self._relay_send_json_async({"type": "qr_password", "password": password}),
                self._loop,
            )
            return {"ok": True}
        self._qr_pwd_value = password
        if self._loop and self._qr_pwd_event is not None:
            self._loop.call_soon_threadsafe(self._qr_pwd_event.set)
        return {"ok": True}

    def cancel_qr(self) -> dict[str, Any]:
        import friday.tools.tg_call as _tc

        if _tc.get_tg_call_relay_url() and self._loop and self._relay_ws_connected:
            asyncio.run_coroutine_threadsafe(self._relay_send_json_async({"type": "qr_cancel"}), self._loop)
            self._qr_state = {"state": "idle", "message": ""}
            return {"ok": True}
        if self._loop and self._qr_task is not None and not self._qr_task.done():
            self._loop.call_soon_threadsafe(self._qr_task.cancel)
        self._qr_state = {"state": "idle", "message": ""}
        return {"ok": True}

    def disconnect_account(self) -> dict[str, Any]:
        import friday.tools.tg_call as _tc

        if _tc.get_tg_call_relay_url():
            if self._loop and self._relay_ws_connected:
                fut = asyncio.run_coroutine_threadsafe(
                    self._relay_send_json_async({"type": "disconnect"}),
                    self._loop,
                )
                try:
                    fut.result(timeout=3.0)
                except Exception:
                    pass
            self._account = {}
            self._calls_ready = False
            return {"ok": True}
        if self._loop and self._loop.is_running():
            fut = asyncio.run_coroutine_threadsafe(self._shutdown_clients_async(), self._loop)
            try:
                fut.result(timeout=4.0)
            except Exception:
                pass
        self._delete_account_files()
        return {"ok": True}
