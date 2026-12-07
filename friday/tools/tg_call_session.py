"""Active call audio streaming, STT turn dispatch, and outbound missions for TelegramCallBridge."""

from __future__ import annotations

import asyncio
import base64
import re
import threading
import time
from typing import Any
import uuid


class TelegramCallSessionMixin:
    """In-call audio pump, VAD turn detection, TTS streaming, and outbound mission dialing."""

    def _speak_into_call(self, text: str) -> float:
        """Stream dry 24 kHz TTS -> click-free 48 kHz chunks into active VoIP call."""
        import friday.tools.tg_call as _tc

        clean = (text or "").strip()
        if not clean or self._speaker is None or not self._in_call:
            return 0.0

        self._speak_gen += 1
        my_gen = self._speak_gen
        self._speak_cancel.clear()

        if hasattr(self._speaker, "stream_pcm_24k"):
            chunk_iter = self._speaker.stream_pcm_24k(clean, apply_fx=False, cancel_event=self._speak_cancel)
        else:
            pcm_24k = self._speaker.synthesize_pcm_24k(clean, apply_fx=False)
            chunk_iter = iter([pcm_24k] if pcm_24k else [])

        t0 = time.perf_counter()
        ttfb_ms = 0.0
        total_48k_bytes = 0
        prev_s: int | None = None

        if self._relay_mode:
            if self._loop is None or not self._relay_ws_connected:
                return 0.0
            uid = uuid.uuid4().hex[:12]
            self._relay_expected_uid = uid
            self._relay_speak_done_event.clear()
            sent_any = False
            aborted = False
            try:
                for chunk_24k in chunk_iter:
                    if not self._in_call or self._speak_cancel.is_set() or my_gen != self._speak_gen or not self._relay_ws_connected:
                        aborted = True
                        break
                    pcm_48k, prev_s = _tc._upsample_24k_to_48k_stream(chunk_24k, prev_sample=prev_s)
                    if not pcm_48k:
                        continue
                    fut = asyncio.run_coroutine_threadsafe(
                        self._relay_send_json_async(
                            {
                                "type": "speak_chunk",
                                "utterance_id": uid,
                                "pcm_48k_b64": base64.b64encode(pcm_48k).decode("ascii"),
                                "final": False,
                            }
                        ),
                        self._loop,
                    )
                    if not fut.result(timeout=4.0):
                        aborted = True
                        break
                    if not sent_any:
                        sent_any = True
                        ttfb_ms = (time.perf_counter() - t0) * 1000.0
                    total_48k_bytes += len(pcm_48k)
            except Exception as exc:
                _tc.log_event("WARN", f"tg_call_speak_stream: {exc}")
                aborted = True

            if aborted and self._speak_cancel.is_set():
                if self._in_call and self._relay_ws_connected and self._loop is not None:
                    try:
                        asyncio.run_coroutine_threadsafe(
                            self._relay_send_json_async({"type": "speak_cancel"}),
                            self._loop,
                        )
                    except Exception:
                        pass
                self._relay_speak_done_event.set()
                return 0.0

            if sent_any and self._in_call and self._relay_ws_connected and self._loop is not None:
                try:
                    fut_end = asyncio.run_coroutine_threadsafe(
                        self._relay_send_json_async(
                            {
                                "type": "speak_chunk",
                                "utterance_id": uid,
                                "pcm_48k_b64": "",
                                "final": True,
                            }
                        ),
                        self._loop,
                    )
                    fut_end.result(timeout=4.0)
                except Exception:
                    self._relay_speak_done_event.set()
            else:
                self._relay_speak_done_event.set()

            dur = total_48k_bytes / float(_tc.OUT_SAMPLE_RATE * 2)
            if sent_any:
                _tc.log_event(
                    "TG_CALL_TTS",
                    f"ttfb_ms={ttfb_ms:.0f} total_ms={(time.perf_counter()-t0)*1000:.0f} dur_s={dur:.2f}",
                )
            return dur

        for chunk_24k in chunk_iter:
            if not self._in_call or self._speak_cancel.is_set() or my_gen != self._speak_gen:
                break
            pcm_48k, prev_s = _tc._upsample_24k_to_48k_stream(chunk_24k, prev_sample=prev_s)
            if not pcm_48k:
                continue
            if total_48k_bytes == 0:
                ttfb_ms = (time.perf_counter() - t0) * 1000.0
            total_48k_bytes += len(pcm_48k)
            with self._out_lock:
                self._out_pcm_buf.extend(pcm_48k)
                buf_dur = len(self._out_pcm_buf) / float(_tc.OUT_SAMPLE_RATE * 2)
                self._speaking_until = max(self._speaking_until, time.monotonic() + buf_dur + 0.20)
        return total_48k_bytes / float(_tc.OUT_SAMPLE_RATE * 2)

    def _wait_output_drained(self, timeout_sec: float = 6.0) -> None:
        import friday.tools.tg_call as _tc

        if self._relay_mode:
            self._relay_speak_done_event.wait(timeout=max(0.5, float(timeout_sec)))
            return
        deadline = time.monotonic() + max(0.5, float(timeout_sec))
        while self._in_call and time.monotonic() < deadline:
            with self._out_lock:
                rem = len(self._out_pcm_buf)
            if rem <= _tc.OUT_FRAME_BYTES:
                break
            _tc.time.sleep(0.05)

    async def _audio_pump_loop(self, chat_id: int) -> None:
        import friday.tools.tg_call as _tc

        next_tick = time.monotonic()
        frame_bytes = _tc.OUT_FRAME_BYTES
        try:
            while self._in_call and self._active_chat_id == chat_id and self._calls is not None:
                with self._out_lock:
                    if self._out_pcm_buf:
                        chunk = bytes(self._out_pcm_buf[:frame_bytes])
                        del self._out_pcm_buf[:frame_bytes]
                        if len(chunk) < frame_bytes:
                            chunk += b"\x00" * (frame_bytes - len(chunk))
                        self._speaking_until = max(self._speaking_until, time.monotonic() + 0.30)
                    else:
                        chunk = _tc._SILENCE_FRAME
                try:
                    await self._calls.send_frame(chat_id, _tc.Device.MICROPHONE, chunk)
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

    async def _cleanup_active_call_async(self) -> None:
        self._in_call = False
        self._call_state = "idle"
        self._active_chat_id = None
        self._call_started_at = 0.0
        pt = self._pump_task
        self._pump_task = None
        if pt is not None and not pt.done() and pt is not asyncio.current_task():
            pt.cancel()
        with self._out_lock:
            self._out_pcm_buf.clear()
            self._speaking_until = 0.0
        self._speak_cancel.set()
        self._in_ambient_rms = 45.0
        self._in_pre_roll.clear()
        self._in_rec_chunks.clear()
        self._in_recording = False
        self._in_onset_streak = 0
        self._in_speech_samples = 0
        self._in_silence_samples = 0
        self._in_processing = False
        if self._active_mission is not None:
            threading.Thread(
                target=self._finalize_active_mission,
                args=("peer_ended",),
                name="friday-mission-finalize",
                daemon=True,
            ).start()

    async def _begin_call_session_async(
        self,
        target: int | str,
        *,
        incoming: bool,
        opening_text: str,
    ) -> dict[str, Any]:
        import friday.tools.tg_call as _tc

        if self._calls is None or not self._calls_ready or self._client is None:
            return {"ok": False, "error": "Аккаунт Пятницы не подключён."}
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
        self._emit_event("system", f"📞 {'Входящий звонок' if incoming else 'Звоню в Telegram'}...")
        try:
            await asyncio.wait_for(
                self._calls.play(
                    resolved_id,
                    _tc.MediaStream(
                        _tc.ExternalMedia.AUDIO,
                        audio_parameters=_tc.AudioParameters(_tc.OUT_SAMPLE_RATE, 1),
                        video_flags=_tc.MediaStream.Flags.IGNORE,
                    ),
                    config=_tc.CallConfig(timeout=45),
                ),
                timeout=50.0,
            )
            await asyncio.wait_for(
                self._calls.record(
                    resolved_id,
                    _tc.RecordStream(
                        audio=True,
                        audio_parameters=_tc.AudioParameters(_tc.IN_SAMPLE_RATE, 1),
                    ),
                ),
                timeout=10.0,
            )
        except Exception as exc:
            await self._cleanup_active_call_async()
            self._emit_event("system", f"📵 Звонок не состоялся: {exc}")
            return {
                "ok": False,
                "error": (
                    "Звонок не соединился: в РФ для голосовых звонков Telegram нужен VPN (TUN), "
                    "SOCKS5-прокси с поддержкой UDP или VPS Relay (SmartDNS и tg-ws-proxy передают только чаты, но не UDP-звук звонков). "
                    f"Детали: {exc}"
                ),
            }

        self._in_call = True
        self._active_chat_id = resolved_id
        self._call_state = "active"
        self._call_started_at = time.time()
        self._pump_task = asyncio.create_task(self._audio_pump_loop(resolved_id))
        _tc.log_event("TG_CALL_CONNECTED", f"chat_id={resolved_id} incoming={incoming}")
        self._emit_event("system", "📞 Разговор в Telegram начался")

        if opening_text.strip():
            threading.Thread(
                target=self._speak_into_call,
                args=(opening_text.strip(),),
                name="friday-call-open",
                daemon=True,
            ).start()
        return {"ok": True, "chat_id": resolved_id}

    async def _begin_relay_call_async(self, target: int | str, opening_text: str) -> dict[str, Any]:
        if not self._relay_ws_connected or self._relay_ws is None:
            return {"ok": False, "error": "VPS-релей звонков не подключён."}
        if not self._calls_ready:
            return {"ok": False, "error": "Аккаунт Пятницы на VPS ещё не подключён. Отсканируй QR."}
        if self._in_call:
            return {"ok": False, "error": "Звонок уже активен."}

        assert self._loop is not None
        fut = self._loop.create_future()
        self._relay_call_future = fut
        self._relay_pending_opening_text = opening_text
        sent = await self._relay_send_json_async({"type": "call", "target": target})
        if not sent:
            self._relay_call_future = None
            self._relay_pending_opening_text = ""
            return {"ok": False, "error": "Не удалось отправить команду на VPS-релей."}
        try:
            return await asyncio.wait_for(fut, timeout=52.0)
        except TimeoutError:
            self._relay_pending_opening_text = ""
            return {"ok": False, "error": "Таймаут ожидания ответа на звонок (VPS Relay)."}
        finally:
            if self._relay_call_future is fut:
                self._relay_call_future = None

    def _on_incoming_pcm(self, _chat_id: int, chunk: bytes) -> None:
        import friday.tools.tg_call as _tc

        if not self._in_call or self._in_processing:
            return
        with self._out_lock:
            tts_active = bool(self._out_pcm_buf) or (time.monotonic() < self._speaking_until)
        if tts_active:
            return

        n_samples = len(chunk) // 2
        if n_samples <= 0:
            return
        rms = _tc._calc_pcm_rms(chunk)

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

            enough_speech = self._in_speech_samples >= int(_tc.IN_SAMPLE_RATE * 0.20)
            if not enough_speech and self._in_silence_samples >= int(_tc.IN_SAMPLE_RATE * 0.65):
                self._in_rec_chunks.clear()
                self._in_recording = False
                self._in_speech_samples = 0
                self._in_silence_samples = 0
                return

            total_samples = sum(len(c) // 2 for c in self._in_rec_chunks)
            end_silence = self._in_silence_samples >= int(_tc.IN_SAMPLE_RATE * 0.50)
            max_cap = total_samples >= int(_tc.IN_SAMPLE_RATE * 14.0)
            if (enough_speech and end_silence) or max_cap:
                raw_pcm = b"".join(self._in_rec_chunks)
                self._in_rec_chunks.clear()
                self._in_recording = False
                self._in_speech_samples = 0
                self._in_silence_samples = 0
                self._in_processing = True
                threading.Thread(
                    target=self._handle_call_utterance,
                    args=(raw_pcm,),
                    name="friday-call-turn",
                    daemon=True,
                ).start()

    def _transcribe_call_pcm(self, raw_pcm: bytes) -> str:
        import friday.tools.tg_call as _tc

        norm_pcm = _tc._normalize_call_pcm_16k(raw_pcm)
        if not norm_pcm:
            return ""
        wav = _tc._pcm16_to_wav_bytes(norm_pcm, sr=_tc.IN_SAMPLE_RATE)
        uname = _tc.get_user_name()
        v_parts = ["Пятница", uname, "привет, как дела, алло, слушай, расскажи, Spotify, AyuGram, Телеграм"]
        txt = (
            _tc.groq_transcribe_audio(
                wav,
                filename="call.wav",
                mime_type="audio/wav",
                vocab_prompt=", ".join(p for p in v_parts if p),
            )
            or ""
        )
        if not txt.strip():
            txt = _tc.deepgram_transcribe_wav(wav, content_type="audio/wav") or ""
        return txt.strip()

    def _handle_call_utterance(self, raw_pcm: bytes) -> None:
        import friday.tools.tg_call as _tc

        try:
            self._speak_cancel.set()
            with self._turn_lock:
                t_stt = time.perf_counter()
                text = self._transcribe_call_pcm(raw_pcm)
                stt_ms = (time.perf_counter() - t_stt) * 1000.0
                if not text or len(re.sub(r"[^а-яёa-z0-9]", "", text.lower())) < 2:
                    return
                _tc.log_event("TG_CALL_IN", f"{text[:180]} (stt_ms={stt_ms:.0f})")
                self._emit_event("user", f"📞 {text}")
                self._dispatch_call_text(text)
        except Exception as exc:
            _tc.log_event("WARN", f"tg_call_turn: {exc}")
        finally:
            self._in_processing = False

    def _dispatch_call_text(self, text: str) -> str:
        """Execute a transcribed call utterance and speak/send the response."""
        import friday.tools.tg_call as _tc

        cmd_kind = _tc._classify_call_special_command(text)
        if cmd_kind == "screenshot":
            res = _tc.send_screenshot_to_phone(caption="📸 Скриншот во время звонка")
            msg = (
                "Скинула скрин тебе в бота, смотри."
                if res.get("status") == "ok"
                else f"Не смогла отправить скрин: {res.get('error', 'проверь Telegram-бота')}"
            )
            self._emit_event("assistant", f"📞 {msg}")
            self._speak_into_call(msg)
            return msg

        if cmd_kind == "hangup":
            msg = "Хорошо, на связи!"
            self._emit_event("assistant", f"📞 {msg}")
            self._speak_into_call(msg)
            self._wait_output_drained(timeout_sec=6.0)
            self.hangup()
            return msg

        if cmd_kind == "sleep_and_hangup":
            msg = "Хорошо, отправляю ноутбук в сон. До связи!"
            self._emit_event("assistant", f"📞 {msg}")
            self._speak_into_call(msg)
            self._wait_output_drained(timeout_sec=7.0)
            self.hangup()
            _tc.time.sleep(1.5)
            _tc.sleep_pc_now()
            return msg

        mission = self._active_mission
        if mission is not None:
            reply, should_hangup = _tc.ask_call_mission(self._agent, mission, text)
            self._emit_event("assistant", f"📞 {reply}")
            self._speak_into_call(reply)
            if should_hangup:
                self._wait_output_drained(timeout_sec=7.0)
                self.hangup()
            return reply

        if self._agent is None:
            return ""
        t_llm = time.perf_counter()
        if hasattr(self._agent, "ask_call"):
            reply = str(self._agent.ask_call(text) or "").strip() or "Готово."
        else:
            reply = str(self._agent.ask(text) or "").strip() or "Готово."
        llm_ms = (time.perf_counter() - t_llm) * 1000.0
        _tc.log_event("TG_CALL_OUT", f"{reply[:180]} (llm_ms={llm_ms:.0f})")
        self._emit_event("assistant", f"📞 {reply}")
        self._speak_into_call(reply)
        return reply

    def call_owner(self, opening_text: str = "") -> dict[str, Any]:
        """Initiate an outgoing P2P Telegram voice call to the configured owner."""
        import friday.tools.tg_call as _tc

        self._ensure_loop_started()
        target = _tc._resolve_call_target_id(_tc.get_tg_call_target(), _tc.get_telegram_bot_owner_id())
        if target is None:
            return {
                "ok": False,
                "error": "Укажи @username / ID кому звонить в карточке звонков (или User ID в боте).",
            }
        assert self._loop is not None
        uname = _tc.get_user_name()
        default_intro = f"{uname}, привет! Я на связи, слушаю тебя." if uname else "Привет! Я на связи, слушаю тебя."
        intro = (opening_text or "").strip() or default_intro

        if _tc.get_tg_call_relay_url():
            fut = asyncio.run_coroutine_threadsafe(
                self._begin_relay_call_async(target, intro),
                self._loop,
            )
            try:
                return fut.result(timeout=55.0)
            except Exception as exc:
                return {"ok": False, "error": f"Не удалось дозвониться через VPS: {exc}"}

        _tc._ensure_pytgcalls_loaded()
        if not _tc._PYTGCALLS_AVAILABLE:
            return {"ok": False, "error": f"Модуль py-tgcalls не загружен: {_tc._PYTGCALLS_ERROR}"}
        if not self._calls_ready:
            fut_c = asyncio.run_coroutine_threadsafe(self._connect_saved_client_async(), self._loop)
            try:
                if not fut_c.result(timeout=12.0):
                    return {"ok": False, "error": "Аккаунт Пятницы не подключён. Сначала отсканируй QR."}
            except Exception as exc:
                return {"ok": False, "error": f"Ошибка подключения аккаунта: {exc}"}

        fut = asyncio.run_coroutine_threadsafe(
            self._begin_call_session_async(target, incoming=False, opening_text=intro),
            self._loop,
        )
        try:
            return fut.result(timeout=55.0)
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось дозвониться: {exc}"}

    def _resolve_mission_target(self, contact: str) -> int | str | None:
        import friday.tools.tg_call as _tc

        raw = (contact or "").strip()
        if not raw:
            return None
        if raw.lstrip("-").isdigit():
            return int(raw)
        if raw.startswith("@"):
            return raw.lstrip("@").strip() or None
        try:
            found = _tc.ayugram_find_contact(raw)
            matches = found.get("matches") if isinstance(found, dict) else None
            if isinstance(matches, list) and matches:
                top = matches[0]
                uname = str(top.get("username") or "").lstrip("@").strip()
                if uname:
                    return uname
                uid = top.get("id") or top.get("peer_id")
                if uid and str(uid).lstrip("-").isdigit():
                    return int(uid)
        except Exception:
            pass
        return raw

    def call_contact(
        self,
        contact: str,
        mission: str,
        opening_text: str = "",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Initiate an outbound mission call to a contact (gated by confirmation unless confirmed=True)."""
        import friday.tools.tg_call as _tc

        clean_contact = (contact or "").strip()
        clean_mission = " ".join((mission or "").split()).strip()
        if not clean_contact:
            return {"ok": False, "error": "Укажи контакт или @username кому позвонить."}
        if not clean_mission:
            return {"ok": False, "error": "Укажи цель звонка (о чём узнать или договориться)."}

        if not confirmed:
            gate = _tc.request_confirmation(
                "tg_call_mission",
                f"Позвонить {clean_contact}?",
                detail=f"Миссия: {clean_mission[:150]}",
            )
            if not gate.get("approved"):
                return {
                    "ok": False,
                    "status": "needs_confirmation",
                    "blocked_by": "confirm_gate",
                    "error": "Исходящий звонок контакту требует подтверждения пользователя.",
                }

        self._ensure_loop_started()
        target = self._resolve_mission_target(clean_contact)
        if target is None:
            return {"ok": False, "error": f"Не удалось найти контакт '{clean_contact}'."}

        mission_ctx = _tc.build_call_mission_context(
            contact=clean_contact,
            mission=clean_mission,
            owner_name=_tc.get_user_name(),
            opening_text=opening_text,
        )
        intro = str(mission_ctx["opening_text"])
        with self._mission_lock:
            self._active_mission = mission_ctx

        assert self._loop is not None
        if _tc.get_tg_call_relay_url():
            fut = asyncio.run_coroutine_threadsafe(
                self._begin_relay_call_async(target, intro),
                self._loop,
            )
            try:
                res = fut.result(timeout=55.0)
            except Exception as exc:
                self._finalize_active_mission(reason=f"dial_error: {exc}")
                return {"ok": False, "error": f"Не удалось дозвониться через VPS: {exc}"}
            if not res.get("ok"):
                self._finalize_active_mission(reason="not_answered")
            else:
                res["mission"] = clean_mission
                res["contact"] = clean_contact
            return res

        _tc._ensure_pytgcalls_loaded()
        if not _tc._PYTGCALLS_AVAILABLE:
            self._finalize_active_mission(reason="pytgcalls_unavailable")
            return {"ok": False, "error": f"Модуль py-tgcalls не загружен: {_tc._PYTGCALLS_ERROR}"}
        if not self._calls_ready:
            fut_c = asyncio.run_coroutine_threadsafe(self._connect_saved_client_async(), self._loop)
            try:
                if not fut_c.result(timeout=12.0):
                    self._finalize_active_mission(reason="account_not_connected")
                    return {"ok": False, "error": "Аккаунт Пятницы не подключён. Сначала отсканируй QR."}
            except Exception as exc:
                self._finalize_active_mission(reason=f"connect_error: {exc}")
                return {"ok": False, "error": f"Ошибка подключения аккаунта: {exc}"}

        fut = asyncio.run_coroutine_threadsafe(
            self._begin_call_session_async(target, incoming=False, opening_text=intro),
            self._loop,
        )
        try:
            res = fut.result(timeout=55.0)
        except Exception as exc:
            self._finalize_active_mission(reason=f"dial_error: {exc}")
            return {"ok": False, "error": f"Не удалось дозвониться: {exc}"}
        if not res.get("ok"):
            self._finalize_active_mission(reason="not_answered")
        else:
            res["mission"] = clean_mission
            res["contact"] = clean_contact
        return res

    def hangup(self) -> dict[str, Any]:
        """Terminate the active P2P call cleanly."""
        import friday.tools.tg_call as _tc

        self._speak_cancel.set()
        if self._active_mission is not None:
            threading.Thread(
                target=self._finalize_active_mission,
                args=("hangup",),
                name="friday-mission-finalize",
                daemon=True,
            ).start()
        if _tc.get_tg_call_relay_url():
            if self._loop and self._loop.is_running() and self._relay_ws_connected:
                fut = asyncio.run_coroutine_threadsafe(
                    self._relay_send_json_async({"type": "hangup"}),
                    self._loop,
                )
                try:
                    fut.result(timeout=3.0)
                except Exception:
                    pass
            self._in_call = False
            self._call_state = "idle"
            self._active_chat_id = None
            return {"ok": True}

        cid = self._active_chat_id
        if self._loop and self._loop.is_running() and self._calls is not None and cid is not None:
            async def _leave() -> None:
                try:
                    await self._calls.leave_call(cid)
                except Exception:
                    pass
                await self._cleanup_active_call_async()

            fut = asyncio.run_coroutine_threadsafe(_leave(), self._loop)
            try:
                fut.result(timeout=4.0)
            except Exception:
                pass
        return {"ok": True}
