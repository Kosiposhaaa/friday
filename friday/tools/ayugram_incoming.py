"""Incoming VIP notification + voice/video-note STT and Cameo trigger mixin for AyuGramBridge."""

from __future__ import annotations

import asyncio
from datetime import datetime
import time
from typing import Any

from friday.core.bg_pool import submit_bg


class AyuGramIncomingMixin:
    """VIP sender matching, voice transcription, and Cameo outgoing quote trigger handling."""

    @staticmethod
    def _match_vip(
        sender_name: str,
        username: str,
        vip_list: list[str],
        sender_id: int = 0,
    ) -> bool:
        import friday.tools.ayugram_bridge as _ab

        if not vip_list:
            return False
        if "*" in vip_list:
            return True
        hay = f"{sender_name} {username}".lower()
        uname_clean = (username or "").strip().lstrip("@").lower()
        sid = int(sender_id or 0)
        for needle in vip_list:
            clean = needle.strip()
            if not clean:
                continue
            if clean.isdigit() or (clean.startswith("-") and clean[1:].isdigit()):
                if sid and int(clean) == sid:
                    return True
                continue
            if clean.startswith("@"):
                if uname_clean and clean[1:].lower() == uname_clean:
                    return True
                continue
            if clean.lower() in hay or _ab._match_score(clean, sender_name, username) >= 65:
                return True
        return False

    def _attach_incoming_handler(self, label: str, client: Any) -> None:
        import friday.tools.ayugram_bridge as _ab

        if getattr(client, "_friday_vip_attached", False):
            return
        client._friday_vip_attached = True

        @client.on(_ab.events.NewMessage(incoming=True))
        async def _on_new_msg(event: Any) -> None:
            if not getattr(event, "is_private", False):
                return
            key = (label, int(getattr(event, "id", 0) or 0))
            if key in self._seen_incoming:
                return
            self._seen_incoming.add(key)
            if len(self._seen_incoming) > 200:
                self._seen_incoming = set(list(self._seen_incoming)[-100:])
            try:
                sender = await event.get_sender()
            except Exception:
                sender = None
            if sender is not None and getattr(sender, "bot", False):
                return
            sender_id = int(getattr(sender, "id", 0) or getattr(event, "sender_id", 0) or 0)
            display = _ab._sender_title(sender)
            uname = getattr(sender, "username", None) or ""
            vip_list = _ab.get_ayugram_vip_contacts()
            if not self._match_vip(display, uname, vip_list, sender_id=sender_id):
                return
            msg_txt = (getattr(event, "raw_text", None) or "").strip()
            is_voice = bool(getattr(event, "voice", None))
            is_vnote = bool(getattr(event, "video_note", None))
            transcribed = False
            duration_sec = 0

            if (is_voice or is_vnote) and _ab.is_ayugram_voice_transcribe():
                file_meta = getattr(event, "file", None)
                duration_sec = int(getattr(file_meta, "duration", 0) or 0)
                fsize = int(getattr(file_meta, "size", 0) or 0)
                if duration_sec <= 180 and fsize <= 8 * 1024 * 1024:
                    try:
                        media_bytes = await event.download_media(file=bytes)
                    except Exception:
                        media_bytes = None
                    if isinstance(media_bytes, (bytes, bytearray)) and media_bytes:
                        fname = "voice.ogg" if is_voice else "video_note.mp4"
                        mime = "audio/ogg" if is_voice else "video/mp4"

                        def _transcribe_tg_media(raw_bytes: bytes, f_name: str, m_type: str) -> str:
                            tr = _ab.groq_transcribe_audio(
                                raw_bytes,
                                filename=f_name,
                                mime_type=m_type,
                            )
                            if not tr:
                                tr = _ab.deepgram_transcribe_wav(raw_bytes, content_type=m_type)
                            return (tr or "").strip()

                        try:
                            clean_tr = await asyncio.to_thread(
                                _transcribe_tg_media, bytes(media_bytes), fname, mime
                            )
                            if clean_tr:
                                msg_txt = clean_tr
                                transcribed = True
                        except Exception as exc:
                            _ab.log_event("WARN", f"ayugram_voice_stt: {exc}")

            if not msg_txt:
                msg_txt = "[голосовое]" if is_voice else ("[видеокружок]" if is_vnote else "[медиа]")

            payload = {
                "sender": display,
                "sender_id": sender_id,
                "username": uname,
                "account": label,
                "text": msg_txt,
                "message_id": key[1],
                "ts": time.time(),
                "is_voice": bool(is_voice or is_vnote),
                "transcribed": transcribed,
                "duration_sec": duration_sec,
            }
            self._last_incoming = payload
            cb = self._on_incoming_cb
            if cb is not None:
                submit_bg("ayugram-vip", cb, dict(payload))

        @client.on(_ab.events.NewMessage(outgoing=True))
        async def _on_outgoing_msg(event: Any) -> None:
            if not _ab.is_ayugram_cameo_enabled():
                return
            cameo_list = _ab.get_ayugram_cameo_contacts()
            if not cameo_list:
                return
            msg_id = int(getattr(event, "id", 0) or 0)
            key = (label, msg_id)
            with self._lock:
                if msg_id <= 0 or key in self._seen_outgoing or key in self._cameo_sent_ids:
                    return
                self._seen_outgoing.add(key)
                if len(self._seen_outgoing) > 200:
                    self._seen_outgoing = set(list(self._seen_outgoing)[-100:])

            msg_obj = getattr(event, "message", None)
            entities = getattr(msg_obj, "entities", None) or []
            if any(isinstance(ent_item, _ab.MessageEntityBlockquote) for ent_item in entities):
                return

            raw_txt = (getattr(event, "raw_text", None) or "").strip()
            matched, clean_trigger = _ab.extract_chat_cameo_trigger(raw_txt)
            if not matched:
                return

            if bool(getattr(event, "is_channel", False)) and not bool(getattr(event, "is_group", False)):
                return

            try:
                chat = await event.get_chat()
            except Exception:
                chat = None
            if chat is not None and getattr(chat, "bot", False):
                return

            chat_id = int(getattr(event, "chat_id", 0) or getattr(chat, "id", 0) or 0)
            ent_id = int(getattr(chat, "id", 0) or 0)
            if chat_id == 0:
                return
            peer_title = _ab._sender_title(chat)
            peer_uname = getattr(chat, "username", None) or ""
            is_allowed = self._match_vip(peer_title, peer_uname, cameo_list, sender_id=ent_id) or (
                chat_id != ent_id and self._match_vip(peer_title, peer_uname, cameo_list, sender_id=chat_id)
            )
            if not is_allowed:
                return

            chat_key = (label, chat_id)
            now_ts = time.time()
            with self._lock:
                if chat_key in self._cameo_in_flight:
                    return
                if (now_ts - self._cameo_cooldown.get(chat_key, 0.0)) < 2.5:
                    return
                self._cameo_in_flight.add(chat_key)
                self._cameo_cooldown[chat_key] = now_ts

            recent_items: list[dict[str, Any]] = []
            try:
                peer_target = chat if chat is not None else chat_id
                async for m in client.iter_messages(peer_target, limit=14):
                    sender_label = "Я" if m.out else _ab._sender_title(await m.get_sender())
                    dt = m.date.strftime("%H:%M") if isinstance(m.date, datetime) else ""
                    m_txt = (m.text or m.message or "[медиа]").strip()[:300]
                    recent_items.append(
                        {"id": int(m.id), "time": dt, "from": sender_label, "out": bool(m.out), "text": m_txt}
                    )
                recent_items.reverse()
            except Exception as exc:
                _ab.log_event("WARN", f"ayugram_cameo_history {label}: {exc}")

            cb = self._on_cameo_cb
            if cb is None:
                self.clear_cameo_in_flight(label, chat_id)
                return

            payload = {
                "account": label,
                "chat_id": chat_id,
                "entity_id": ent_id,
                "peer_name": peer_title,
                "username": peer_uname,
                "is_group": bool(getattr(event, "is_group", False)),
                "message_id": msg_id,
                "text": clean_trigger,
                "recent_messages": recent_items,
                "ts": now_ts,
            }
            submit_bg("ayugram-cameo", cb, dict(payload))
