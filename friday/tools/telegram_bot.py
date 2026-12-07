"""Two-way Telegram Bot PC <-> Phone Bridge (files, clipboard, links, inline remote & voice)."""

from __future__ import annotations

import io
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable

import httpx2
from PIL import Image

from friday.config import get_telegram_bot_owner_id, get_telegram_bot_token
from friday.core.groq_client import groq_transcribe_audio
from friday.core.security import is_sensitive_path
from friday.logger import log_event
from friday.network import get_httpx_client_kwargs, get_telegram_http_proxy, resolve_effective_proxy
from friday.tools.ayugram_bridge import is_ayugram_away_mode, pop_away_report, set_ayugram_away_mode
from friday.tools.briefing import build_briefing_summary
from friday.tools.browser_bridge import browser_list_tabs, browser_open_url, is_bridge_connected
from friday.tools.dev_and_timers import cancel_shutdown
from friday.tools.explorer_fs import get_explorer_context, resolve_user_path
from friday.tools.file_search import search_files
from friday.tools.pc_controls import (
    _copy_pil_to_clipboard,
    lock_screen,
    read_clipboard_image_png,
    read_clipboard_text,
    shutdown_now_safe,
    sleep_pc,
    write_clipboard_text,
)
from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_control
from friday.tools.ui_inspector import capture_active_window_screenshot
from friday.tools.windows_manager import control_system_media, open_url_in_browser
from friday.voice.deepgram_stt import deepgram_transcribe_wav

PHONE_DOWNLOADS_DIR: Path = Path.home() / "Downloads" / "FromPhone"
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
_MAX_MESSAGE_AGE_SEC = 90


def _get_bot_creds() -> tuple[str, int]:
    return get_telegram_bot_token().strip(), int(get_telegram_bot_owner_id() or 0)


def _tg_bot_httpx_kwargs() -> dict[str, Any]:
    if not resolve_effective_proxy("https://api.telegram.org"):
        tg_px = get_telegram_http_proxy()
        if tg_px:
            return get_httpx_client_kwargs("https://api.telegram.org", proxy_override=tg_px)
    return get_httpx_client_kwargs("https://api.telegram.org")


def _unique_save_path(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    clean_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", (filename or "file.bin").strip()) or "file.bin"
    base = Path(clean_name).stem or "file"
    ext = Path(clean_name).suffix
    cand = directory / f"{base}{ext}"
    idx = 1
    while cand.exists():
        cand = directory / f"{base}_{idx}{ext}"
        idx += 1
    return cand


def _resolve_file_for_phone(path_or_query: str = "") -> Path | None:
    raw = (path_or_query or "").strip().strip("\"'")
    if not raw or raw.lower() in {"этот", "этот файл", "выделенный", "выделенный файл", "selected"}:
        try:
            ctx = get_explorer_context()
            for p_str in ctx.get("selected_paths") or []:
                p = Path(str(p_str))
                if p.is_file():
                    return p
            folder = str(ctx.get("active_folder") or "").strip()
            items = ctx.get("selected_items") or []
            if folder and items:
                p = Path(folder) / str(items[0])
                if p.is_file():
                    return p
        except Exception:
            pass
        return None

    cand = Path(raw).expanduser()
    if cand.is_file():
        return cand.resolve()

    try:
        res_p = resolve_user_path(raw)
        if res_p.is_file():
            return res_p.resolve()
    except Exception:
        pass

    try:
        sr = search_files(raw, limit=5)
        for m in sr.get("matches") or []:
            mp = Path(str(m.get("path") or ""))
            if mp.is_file():
                return mp
    except Exception:
        pass
    return None


def _build_remote_keyboard() -> dict[str, Any]:
    return {
        "keyboard": [
            [{"text": "📸 Скрин"}, {"text": "📊 Сводка"}, {"text": "📋 Буфер"}],
            [{"text": "⏮ Назад"}, {"text": "⏯ Пауза"}, {"text": "⏭ Вперёд"}],
            [{"text": "🔉 Тише"}, {"text": "🔊 Громче"}, {"text": "🔇 Мут"}],
            [{"text": "🤖 Автоответчик"}, {"text": "🔒 Лок"}, {"text": "😴 Сон"}, {"text": "⏻ Выкл"}, {"text": "🛑 Отмена"}],
            [{"text": "🛑 Выкл Пятницу"}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


_REPLY_BUTTON_MAP: dict[str, str] = {
    "📸 Скрин": "act:screen",
    "📊 Сводка": "act:status",
    "📋 Буфер": "act:clip",
    "⏮ Назад": "act:prev",
    "⏯ Пауза": "act:play_pause",
    "⏭ Вперёд": "act:next",
    "⏭ Трек": "act:next",
    "🔉 Тише": "act:vol_down",
    "🔊 Громче": "act:vol_up",
    "🔇 Мут": "act:mute",
    "🤖 Автоответчик": "act:away_toggle",
    "🛑 Выкл Пятницу": "act:stop_friday",
    "🔒 Лок": "act:lock",
    "🔒 Лок ПК": "act:lock",
    "😴 Сон": "act:sleep",
    "⏻ Выкл": "act:shutdown",
    "⏻ Выкл 15с": "act:shutdown",
    "🛑 Отмена": "act:cancel_power",
}


class TelegramRemoteBot:
    """Thread-safe Telegram Bot API long-polling daemon gated strictly by TELEGRAM_BOT_OWNER_ID."""

    def __init__(self, downloads_dir: Path | None = None) -> None:
        self._agent: Any = None
        self._stop_event = threading.Event()
        self._reload_event = threading.Event()
        self._active_client: httpx2.Client | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._offset = 0
        self._backlog_flushed = False
        self._started_at = 0.0
        self._running = False
        self._bot_username = ""
        self._commands_synced = False
        self._last_error = ""
        self._downloads_dir = downloads_dir or PHONE_DOWNLOADS_DIR
        self._on_incoming_cb: Callable[[dict[str, Any]], None] | None = None

    def set_incoming_callback(self, cb: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_incoming_cb = cb

    def _notify_incoming(self, payload: dict[str, Any]) -> None:
        cb = self._on_incoming_cb
        if cb is None:
            return
        try:
            cb(payload)
        except Exception:
            pass

    def start(self, agent: Any) -> None:
        self._agent = agent
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._started_at = time.time()
            self._backlog_flushed = False
            self._thread = threading.Thread(target=self._poll_loop, name="friday-tg-bot", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._running = False
        cl = self._active_client
        if cl is not None:
            try:
                cl.close()
            except Exception:
                pass

    def reload(self) -> None:
        """Reset bot state so updated token/owner/proxy applies immediately on next poll."""
        self._bot_username = ""
        self._commands_synced = False
        self._backlog_flushed = False
        self._offset = 0
        self._last_error = ""
        self._reload_event.set()
        cl = self._active_client
        if cl is not None:
            try:
                cl.close()
            except Exception:
                pass
        if self._agent is not None and (self._thread is None or not self._thread.is_alive()):
            self.start(self._agent)

    def status(self) -> dict[str, Any]:
        token, owner_id = _get_bot_creds()
        return {
            "configured": bool(token),
            "owner_set": owner_id > 0,
            "owner_id": owner_id if owner_id > 0 else 0,
            "running": self._running and bool(token),
            "username": self._bot_username,
            "last_error": self._last_error,
        }

    def _api_post(self, client: httpx2.Client, token: str, method: str, data: dict[str, Any]) -> dict[str, Any]:
        resp = client.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=data,
            timeout=28.0,
        )
        return resp.json()

    def _send_text(
        self,
        client: httpx2.Client,
        token: str,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        clean = (text or "").strip() or "Готово."
        if len(clean) > 3800:
            clean = clean[:3790] + "…"
        payload: dict[str, Any] = {"chat_id": chat_id, "text": clean}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if disable_notification:
            payload["disable_notification"] = True
        try:
            return self._api_post(client, token, "sendMessage", payload)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _delete_message(
        self,
        client: httpx2.Client,
        token: str,
        chat_id: int,
        message_id: int,
    ) -> None:
        if not message_id:
            return
        try:
            self._api_post(
                client,
                token,
                "deleteMessage",
                {"chat_id": chat_id, "message_id": int(message_id)},
            )
        except Exception:
            pass

    def _send_photo(
        self,
        client: httpx2.Client,
        token: str,
        chat_id: int,
        img_bytes: bytes,
        caption: str = "",
        filename: str = "screen.jpg",
        mime_type: str = "image/jpeg",
    ) -> dict[str, Any]:
        try:
            data = {"chat_id": str(chat_id)}
            if caption:
                data["caption"] = caption[:900]
            resp = client.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data=data,
                files={"photo": (filename, img_bytes, mime_type)},
                timeout=25.0,
            )
            return resp.json() if resp.status_code == 200 else {"ok": False, "error": resp.text[:200]}
        except Exception as exc:
            self._send_text(client, token, chat_id, f"Не удалось отправить картинку: {exc}")
            return {"ok": False, "error": str(exc)}

    def _send_document(
        self,
        client: httpx2.Client,
        token: str,
        chat_id: int,
        file_path: Path,
        caption: str = "",
    ) -> dict[str, Any]:
        if not file_path.is_file():
            return {"status": "not_found", "error": f"Файл не найден: {file_path}"}
        size = file_path.stat().st_size
        if size > _MAX_UPLOAD_BYTES:
            return {
                "status": "error",
                "error": f"Файл «{file_path.name}» больше лимита Telegram Bot API (50 МБ).",
            }
        try:
            raw_bytes = file_path.read_bytes()
            data = {"chat_id": str(chat_id)}
            if caption:
                data["caption"] = caption[:900]
            resp = client.post(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data=data,
                files={"document": (file_path.name, raw_bytes, "application/octet-stream")},
                timeout=45.0,
            )
            payload = resp.json() if resp.status_code == 200 else {}
            if payload.get("ok"):
                return {"status": "ok", "filename": file_path.name, "path": str(file_path), "size": size}
            return {
                "status": "error",
                "error": str(payload.get("description") or f"HTTP {resp.status_code}"),
            }
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    def _download_file_bytes(
        self,
        client: httpx2.Client,
        token: str,
        file_id: str,
        max_bytes: int = _MAX_DOWNLOAD_BYTES,
    ) -> tuple[bytes, str]:
        meta = self._api_post(client, token, "getFile", {"file_id": file_id})
        res = (meta.get("result") or {}) if isinstance(meta, dict) else {}
        fsize = int(res.get("file_size") or 0)
        if fsize > max_bytes:
            return b"", ""
        fpath = str(res.get("file_path") or "").strip()
        if not fpath:
            return b"", ""
        resp = client.get(f"https://api.telegram.org/file/bot{token}/{fpath}", timeout=30.0)
        if resp.status_code != 200:
            return b"", fpath
        raw = bytes(resp.content)
        if len(raw) > max_bytes:
            return b"", fpath
        return raw, fpath

    def _transcribe_phone_voice(self, audio_bytes: bytes, mime_type: str = "audio/ogg") -> str:
        tr = groq_transcribe_audio(
            audio_bytes,
            filename="voice.ogg" if "ogg" in mime_type else "video_note.mp4",
            mime_type=mime_type,
        )
        if tr:
            return tr.strip()
        tr2 = deepgram_transcribe_wav(audio_bytes, content_type=mime_type)
        if tr2:
            return tr2.strip()
        if self._agent is not None:
            try:
                return (self._agent.transcribe_audio(audio_bytes) or "").strip()
            except Exception:
                pass
        return ""

    def _send_clipboard_with_client(self, client: httpx2.Client, token: str, chat_id: int) -> dict[str, Any]:
        clip = read_clipboard_text()
        txt = str(clip.get("text") or "").strip()
        if txt:
            self._send_text(client, token, chat_id, f"📋 Буфер обмена ПК:\n{txt}")
            return {"status": "ok", "kind": "text", "chars": len(txt)}
        png = read_clipboard_image_png()
        if png:
            self._send_photo(
                client,
                token,
                chat_id,
                png,
                caption="📋 Картинка из буфера ПК",
                filename="clipboard.png",
                mime_type="image/png",
            )
            return {"status": "ok", "kind": "image", "bytes": len(png)}
        self._send_text(client, token, chat_id, "Буфер обмена ПК пуст.")
        return {"status": "empty", "error": "Буфер обмена ПК пуст."}

    def _handle_incoming_media(
        self,
        msg: dict[str, Any],
        client: httpx2.Client | None,
        token: str,
        chat_id: int,
    ) -> str | None:
        caption = str(msg.get("caption") or "").strip()
        cap_low = caption.lower()
        file_id = ""
        fname = ""
        is_photo = False

        if isinstance(msg.get("document"), dict):
            doc = msg["document"]
            file_id = str(doc.get("file_id") or "")
            fname = str(doc.get("file_name") or f"doc_{int(time.time())}.bin")
        elif isinstance(msg.get("photo"), list) and msg["photo"]:
            best = msg["photo"][-1]
            if isinstance(best, dict):
                file_id = str(best.get("file_id") or "")
                fname = f"photo_{time.strftime('%Y%m%d_%H%M%S')}.jpg"
                is_photo = True
        elif isinstance(msg.get("video"), dict):
            vid = msg["video"]
            file_id = str(vid.get("file_id") or "")
            fname = str(vid.get("file_name") or f"video_{time.strftime('%Y%m%d_%H%M%S')}.mp4")
        elif isinstance(msg.get("audio"), dict):
            aud = msg["audio"]
            file_id = str(aud.get("file_id") or "")
            fname = str(aud.get("file_name") or f"audio_{time.strftime('%Y%m%d_%H%M%S')}.mp3")

        if not file_id:
            return None
        if not (client and token):
            return None

        data, remote_path = self._download_file_bytes(client, token, file_id)
        if not data:
            err = "Не удалось скачать файл (возможно, размер превышает 20 МБ для бота)."
            self._send_text(client, token, chat_id, err)
            return err

        if "." not in fname and remote_path and "." in remote_path:
            fname += Path(remote_path).suffix

        saved_path = _unique_save_path(self._downloads_dir, fname)
        saved_path.write_bytes(data)

        notes: list[str] = []
        if ("в буфер" in cap_low or "clipboard" in cap_low) and (
            is_photo or saved_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
        ):
            try:
                img = Image.open(io.BytesIO(data))
                if _copy_pil_to_clipboard(img):
                    notes.append("скопировано в буфер ПК")
            except Exception:
                pass

        if "открой" in cap_low or "open" in cap_low:
            try:
                os.startfile(str(saved_path))
                notes.append("открыто на ПК")
            except Exception:
                pass

        self._notify_incoming({"kind": "file", "filename": saved_path.name, "path": str(saved_path)})
        extra = f" ({', '.join(notes)})" if notes else ""
        reply = f"📥 Сохранила на ПК{extra}:\n{saved_path}"
        self._send_text(client, token, chat_id, reply)
        return reply

    def handle_message(self, msg: dict[str, Any], client: httpx2.Client | None = None, token: str = "") -> str | None:
        """Process one incoming Telegram message; return reply string for tests / diagnostics."""
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        chat_id = int(chat.get("id") or 0)
        sender_id = int(sender.get("id") or chat_id or 0)
        if not chat_id or not sender_id:
            return None

        text = str(msg.get("text") or "").strip()
        owner_id = get_telegram_bot_owner_id()
        if owner_id <= 0:
            if text.lower().startswith(("/start", "/myid", "/id")):
                reply = (
                    f"Твой Telegram User ID: {sender_id}\n"
                    "Впиши его в веб-панели Пятницы (вкладка «Приложения»), чтобы разрешить управление ПК."
                )
                if client and token:
                    self._send_text(client, token, chat_id, reply)
                return reply
            return None

        if sender_id != owner_id:
            return None

        # Incoming files, photos, videos or audio from phone -> ~/Downloads/FromPhone
        if any(msg.get(k) for k in ("document", "photo", "video", "audio")):
            return self._handle_incoming_media(msg, client=client, token=token, chat_id=chat_id)

        # Voice or video-note command from phone
        if not text and (isinstance(msg.get("voice"), dict) or isinstance(msg.get("video_note"), dict)):
            if not (client and token):
                return None
            is_vnote = isinstance(msg.get("video_note"), dict)
            media_obj = msg["video_note"] if is_vnote else msg["voice"]
            fid = str(media_obj.get("file_id") or "")
            if fid:
                audio_bytes, _ = self._download_file_bytes(client, token, fid)
                if not audio_bytes:
                    self._send_text(client, token, chat_id, "Не удалось скачать голосовое сообщение.")
                    return None
                mime = "video/mp4" if is_vnote else "audio/ogg"
                text = self._transcribe_phone_voice(audio_bytes, mime_type=mime)
                if not text:
                    self._send_text(client, token, chat_id, "Не расслышала голосовое, повтори чётче.")
                    return None
                self._notify_incoming({"kind": "voice_cmd", "text": text[:80]})
                self._send_text(client, token, chat_id, f"🎙 {text}")
                text = re.sub(
                    r"^(?:(?:эй|слушай|привет)[,\s]+)?(?:пятниц\w*|пятничка|friday)[,\s]+",
                    "",
                    text.strip(),
                    flags=re.IGNORECASE,
                ).strip(" .,!?")

        if not text:
            return None

        low = text.lower().strip(" .,!?")
        if low in {"/start", "/help", "/menu", "/remote", "/пульт"}:
            reply = (
                "Пульт связи с домашним ПК закреплён снизу:\n"
                "• Кидай сюда любой файл/фото — сохраню в Загрузки/FromPhone (подпись «открой» сразу откроет, «в буфер» — скопирует фото)\n"
                "• Отправь ссылку — открою в браузере на ПК\n"
                "• /get <имя> или «скинь файл <имя>» — пришлю файл с ПК\n"
                "• /clip — получить буфер ПК; /clip <текст> — вставить в буфер ПК\n"
                "• /hide — скрыть нижнюю панель (вернуть — /menu)"
            )
            if client and token:
                self._send_text(client, token, chat_id, reply, reply_markup=_build_remote_keyboard())
            return reply

        if low in {"/hide", "/спрятать"}:
            reply = "Панель скрыта. Вернуть — /menu"
            if client and token:
                self._send_text(client, token, chat_id, reply, reply_markup={"remove_keyboard": True})
            return reply

        if text in _REPLY_BUTTON_MAP:
            action = _REPLY_BUTTON_MAP[text]
            if client and token and msg.get("message_id"):
                self._delete_message(client, token, chat_id, int(msg["message_id"]))
            feedback, already_sent = self._execute_remote_action(action, client, token, chat_id)
            need_reply = (not already_sent) and (
                action in {"act:shutdown", "act:cancel_power", "act:away_toggle", "act:stop_friday"}
                or "Не удалось" in feedback
            )
            if need_reply and client and token:
                self._send_text(client, token, chat_id, feedback, disable_notification=True)
            return feedback

        if low in {"/myid", "/id"}:
            reply = f"Твой ID подтверждён: {sender_id}"
            if client and token:
                self._send_text(client, token, chat_id, reply)
            return reply

        if low in {"/clip", "буфер", "что в буфере"}:
            if client and token:
                self._send_clipboard_with_client(client, token, chat_id)
                return "[clipboard]"
            clip = read_clipboard_text()
            return str(clip.get("text") or "Буфер обмена ПК пуст.")

        clip_set_m = re.match(r"^(?:/clip|в\s+буфер)\s+(.+)$", text, re.IGNORECASE | re.DOTALL)
        if clip_set_m:
            val = clip_set_m.group(1).strip()
            wres = write_clipboard_text(val)
            if wres.get("status") == "ok":
                self._notify_incoming({"kind": "clipboard", "text": val[:80]})
                reply = "📋 Скопировала в буфер обмена ПК."
            else:
                reply = str(wres.get("error") or "Не удалось записать в буфер ПК.")
            if client and token:
                self._send_text(client, token, chat_id, reply)
            return reply

        url_m = re.fullmatch(r"(?:открой\s+)?(https?://\S+)", text.strip(), re.IGNORECASE)
        if url_m:
            target_url = url_m.group(1).rstrip(".,);")
            if is_bridge_connected():
                browser_open_url(url=target_url, scan_after=False)
            else:
                open_url_in_browser(url=target_url)
            self._notify_incoming({"kind": "url", "url": target_url})
            reply = f"🌐 Открыла на ПК: {target_url}"
            if client and token:
                self._send_text(client, token, chat_id, reply)
            return reply

        get_m = re.match(
            r"^(?:/get|(?:скинь|отправь|пришли)\s+(?:(?:с\s+рабочего\s+стола|из\s+загрузок|с\s+компа|с\s+пк)\s+)?файл)\s+(.+)$",
            text.strip(" .,!?"),
            re.IGNORECASE,
        )
        if get_m:
            q = get_m.group(1).strip(" .,!?\"'")
            fpath = _resolve_file_for_phone(q)
            if fpath is None:
                reply = f"Файл «{q}» на ПК не найден."
                if client and token:
                    self._send_text(client, token, chat_id, reply)
                return reply
            if client and token:
                sres = self._send_document(client, token, chat_id, fpath, caption=f"📁 {fpath.name}")
                if sres.get("status") == "ok":
                    return f"[file:{fpath.name}]"
                err = str(sres.get("error") or "Не удалось отправить файл.")
                self._send_text(client, token, chat_id, err)
                return err
            return f"[file:{fpath.name}]"

        if re.fullmatch(
            r"/screen|скрин(?:шот)?(?:\s+экрана)?|(?:сделай|скинь|покажи|пришли)(?:\s+мне)?\s+скрин(?:шот)?(?:\s+экрана|\s+пк)?(?:\s*,.*)?",
            low,
        ):
            shot = capture_active_window_screenshot(full_screen=True)
            img = shot.get("_image_jpeg") if isinstance(shot, dict) else None
            if isinstance(img, (bytes, bytearray)) and img:
                if client and token:
                    self._send_photo(client, token, chat_id, bytes(img), caption="Экран ПК сейчас")
                return "[photo]"
            err = f"Не удалось сделать скрин: {shot.get('error', 'ошибка')}" if isinstance(shot, dict) else "Ошибка скрина"
            if client and token:
                self._send_text(client, token, chat_id, err)
            return err

        if low == "/status":
            res = build_briefing_summary()
            reply = str(res.get("summary") or "Готово.")
            if client and token:
                self._send_text(client, token, chat_id, reply)
            return reply

        if re.fullmatch(r"/stop_friday|/kill_friday|(?:выключи|останови|закрой|убей)\s+пятницу", low):
            reply, _ = self._execute_remote_action("act:stop_friday", client, token, chat_id)
            if client and token:
                self._send_text(client, token, chat_id, reply)
            return reply

        if re.fullmatch(r"/call|(?:позвони|набери)(?:\s+мне)?(?:\s+в\s+телег[уе])?", low):
            try:
                from friday.tools.tg_call import tg_call_owner

                cres = tg_call_owner()
                reply = (
                    "📞 Звоню тебе в Telegram!"
                    if cres.get("ok")
                    else str(cres.get("error") or "Не удалось позвонить.")
                )
            except Exception as exc:
                reply = f"Не удалось запустить звонок: {exc}"
            if client and token:
                self._send_text(client, token, chat_id, reply)
            return reply

        if self._agent is None:
            return None
        try:
            reply = str(self._agent.ask(text) or "").strip() or "Готово."
        except Exception as exc:
            reply = f"Ошибка выполнения: {exc}"
        if client and token:
            self._send_text(client, token, chat_id, reply)
        return reply

    @staticmethod
    def _schedule_process_exit(delay_sec: float = 0.8) -> None:
        """Terminate the entire Friday process cleanly after bot reply flushes."""
        def _exit_now() -> None:
            os._exit(0)

        t = threading.Timer(max(0.2, float(delay_sec)), _exit_now)
        t.daemon = True
        t.start()

    def _execute_remote_action(
        self,
        action: str,
        client: httpx2.Client | None,
        token: str,
        chat_id: int,
    ) -> tuple[str, bool]:
        """Execute a remote panel button action and return (feedback_text, already_sent_reply)."""
        if action == "act:screen":
            shot = capture_active_window_screenshot(full_screen=True)
            img = shot.get("_image_jpeg") if isinstance(shot, dict) else None
            if isinstance(img, (bytes, bytearray)) and img and client and token and chat_id:
                self._send_photo(client, token, chat_id, bytes(img), caption="Экран ПК")
                return "Скриншот отправлен", True
            return "Не удалось снять экран", False
        if action == "act:status":
            res = build_briefing_summary()
            summary = str(res.get("summary") or "Готово.")
            if client and token and chat_id:
                self._send_text(client, token, chat_id, summary)
                return "Сводка отправлена", True
            return summary, False
        if action == "act:clip":
            if client and token and chat_id:
                self._send_clipboard_with_client(client, token, chat_id)
                return "Буфер отправлен", True
            clip = read_clipboard_text()
            return str(clip.get("text") or "Буфер обмена ПК пуст."), False
        if action == "act:prev":
            if is_spicetify_connected():
                spicetify_control("prev")
            else:
                control_system_media("prev")
            return "⏮ Предыдущий трек", False
        if action == "act:play_pause":
            if is_spicetify_connected():
                spicetify_control("toggle")
            else:
                control_system_media("play_pause")
            return "⏯ Пауза / Плей", False
        if action == "act:next":
            if is_spicetify_connected():
                spicetify_control("next")
            else:
                control_system_media("next")
            return "⏭ Следующий трек", False
        if action == "act:mute":
            control_system_media("mute")
            return "🔇 Звук переключён", False
        if action == "act:away_toggle":
            new_state = not is_ayugram_away_mode()
            set_ayugram_away_mode(new_state, reason="удалённо с телефона")
            if new_state:
                return "🤖 Автоответчик включён", False
            report = pop_away_report()
            return f"🤖 Автоответчик выключен (ответов: {len(report)})", False
        if action == "act:stop_friday":
            set_ayugram_away_mode(False)
            log_event("REMOTE_STOP_FRIDAY", "shutdown requested from Telegram bot")
            self._schedule_process_exit(0.8)
            return "🛑 Выключаю Пятницу полностью. До связи!", False
        if action == "act:vol_up":
            control_system_media("volume_up", steps=3)
            return "🔊 Громче", False
        if action == "act:vol_down":
            control_system_media("volume_down", steps=3)
            return "🔉 Тише", False
        if action == "act:lock":
            lock_screen()
            return "🔒 Экран заблокирован", False
        if action == "act:sleep":
            sleep_pc()
            return "😴 Отправляю ПК в сон", False
        if action == "act:shutdown":
            shutdown_now_safe(delay_sec=15)
            return "⏻ Выключение ПК через 15 сек", False
        if action == "act:cancel_power":
            cancel_shutdown()
            return "🛑 Выключение отменено", False
        return "Готово.", False

    def handle_callback_query(
        self,
        cbq: dict[str, Any],
        client: httpx2.Client | None = None,
        token: str = "",
    ) -> str | None:
        """Handle inline remote control button clicks gated by TELEGRAM_BOT_OWNER_ID."""
        cb_id = str(cbq.get("id") or "")
        sender = cbq.get("from") or {}
        msg = cbq.get("message") or {}
        chat = msg.get("chat") or {}
        sender_id = int(sender.get("id") or 0)
        chat_id = int(chat.get("id") or sender_id or 0)
        owner_id = get_telegram_bot_owner_id()
        if owner_id <= 0 or sender_id != owner_id:
            return None

        data = str(cbq.get("data") or "").strip()
        feedback, _ = self._execute_remote_action(data, client, token, chat_id)

        if client and token and cb_id:
            try:
                self._api_post(
                    client,
                    token,
                    "answerCallbackQuery",
                    {"callback_query_id": cb_id, "text": feedback[:180]},
                )
            except Exception:
                pass
        return feedback

    def _flush_pending_updates(self, client: httpx2.Client, token: str) -> int:
        """Skip any offline Telegram updates queued while Friday was stopped or offline."""
        try:
            tail = self._api_post(
                client,
                token,
                "getUpdates",
                {
                    "offset": -1,
                    "timeout": 0,
                    "allowed_updates": ["message", "callback_query"],
                },
            )
        except Exception:
            return 0
        if not isinstance(tail, dict) or not tail.get("ok"):
            return 0
        items = tail.get("result") or []
        if items:
            last_uid = int(items[-1].get("update_id") or 0)
            if last_uid >= self._offset:
                self._offset = last_uid + 1
            try:
                self._api_post(
                    client,
                    token,
                    "getUpdates",
                    {
                        "offset": self._offset,
                        "timeout": 0,
                        "allowed_updates": ["message", "callback_query"],
                    },
                )
            except Exception:
                pass
        self._backlog_flushed = True
        return len(items)

    def _is_stale_message(self, msg: dict[str, Any], now_ts: float | None = None) -> bool:
        """Return True for offline messages sent before startup or older than _MAX_MESSAGE_AGE_SEC."""
        msg_ts = int(msg.get("date") or 0)
        if msg_ts <= 0:
            return False
        now = time.time() if now_ts is None else float(now_ts)
        if (now - msg_ts) > _MAX_MESSAGE_AGE_SEC:
            return True
        if self._started_at > 0 and msg_ts < (self._started_at - 3.0):
            return True
        return False

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            token = get_telegram_bot_token()
            if not token:
                self._running = False
                self._stop_event.wait(3.0)
                continue

            try:
                self._reload_event.clear()
                kwargs = _tg_bot_httpx_kwargs()
                with httpx2.Client(**kwargs, timeout=30.0) as client:
                    self._active_client = client
                    if not self._bot_username:
                        me = self._api_post(client, token, "getMe", {})
                        if me.get("ok") and isinstance(me.get("result"), dict):
                            self._bot_username = str(me["result"].get("username") or "")
                            self._last_error = ""
                        else:
                            self._last_error = str(me.get("description") or "Неверный токен бота")
                            self._running = False
                            self._stop_event.wait(6.0)
                            continue

                    if not self._commands_synced:
                        try:
                            self._api_post(
                                client,
                                token,
                                "setMyCommands",
                                {
                                    "commands": [
                                        {"command": "menu", "description": "Открыть нижний пульт ПК"},
                                        {"command": "screen", "description": "Скриншот экрана ПК"},
                                        {"command": "call", "description": "Позвонить тебе в Telegram"},
                                        {"command": "stop_friday", "description": "Полностью выключить Пятницу"},
                                        {"command": "status", "description": "Сводка, погода и нагрузка"},
                                        {"command": "clip", "description": "Буфер обмена ПК"},
                                        {"command": "get", "description": "Скачать файл с ПК"},
                                        {"command": "hide", "description": "Скрыть нижний пульт"},
                                    ]
                                },
                            )
                            self._commands_synced = True
                        except Exception as exc:
                            log_event("WARN", f"tg_bot_setMyCommands: {exc}")

                    if not self._backlog_flushed:
                        self._flush_pending_updates(client, token)

                    self._running = True
                    while not self._stop_event.is_set() and not self._reload_event.is_set():
                        if get_telegram_bot_token() != token:
                            self._backlog_flushed = False
                            self._offset = 0
                            break
                        upd = self._api_post(
                            client,
                            token,
                            "getUpdates",
                            {
                                "offset": self._offset,
                                "timeout": 20,
                                "allowed_updates": ["message", "callback_query"],
                            },
                        )
                        if not upd.get("ok"):
                            self._last_error = str(upd.get("description") or "getUpdates error")
                            time.sleep(3.0)
                            continue
                        self._last_error = ""
                        for item in upd.get("result") or []:
                            uid = int(item.get("update_id") or 0)
                            if uid >= self._offset:
                                self._offset = uid + 1
                            msg = item.get("message")
                            if isinstance(msg, dict) and not self._is_stale_message(msg):
                                self.handle_message(msg, client=client, token=token)
                            cbq = item.get("callback_query")
                            if isinstance(cbq, dict):
                                self.handle_callback_query(cbq, client=client, token=token)
            except Exception as exc:
                if self._reload_event.is_set() and not self._stop_event.is_set():
                    self._reload_event.clear()
                    continue
                self._running = False
                self._last_error = str(exc)[:140]
                log_event("WARN", f"tg_bot_poll: {self._last_error}")
                self._stop_event.wait(4.0)
            finally:
                self._active_client = None


_TG_BOT = TelegramRemoteBot()


def start_telegram_bot(agent: Any) -> None:
    _TG_BOT.start(agent)


def stop_telegram_bot() -> None:
    _TG_BOT.stop()


def reload_telegram_bot() -> None:
    _TG_BOT.reload()


def telegram_bot_status() -> dict[str, Any]:
    return _TG_BOT.status()


def set_phone_incoming_callback(cb: Callable[[dict[str, Any]], None] | None) -> None:
    _TG_BOT.set_incoming_callback(cb)


def send_text_to_phone(text: str) -> dict[str, Any]:
    """Send text or link from PC to the configured owner's Telegram bot chat."""
    token, owner_id = _get_bot_creds()
    if not token:
        return {"status": "not_configured", "error": "Telegram-бот не настроен (укажи токен в веб-панели)."}
    if owner_id <= 0:
        return {"status": "not_configured", "error": "Не указан Telegram User ID владельца (напиши боту /myid)."}
    clean = (text or "").strip()
    if not clean:
        return {"status": "error", "error": "Пустой текст для отправки на телефон."}
    try:
        with httpx2.Client(**_tg_bot_httpx_kwargs(), timeout=20.0) as client:
            res = _TG_BOT._send_text(client, token, owner_id, clean)
            if res.get("ok"):
                return {"status": "ok", "chars": len(clean)}
            return {"status": "error", "error": str(res.get("description") or res.get("error") or "Ошибка отправки")}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def send_file_to_phone(path_or_query: str = "", caption: str = "") -> dict[str, Any]:
    """Send a local file (explicit path, search query, or selected Explorer file) to the phone."""
    token, owner_id = _get_bot_creds()
    if not token:
        return {"status": "not_configured", "error": "Telegram-бот не настроен (укажи токен в веб-панели)."}
    if owner_id <= 0:
        return {"status": "not_configured", "error": "Не указан Telegram User ID владельца (напиши боту /myid)."}
    target = _resolve_file_for_phone(path_or_query)
    if target is None:
        return {
            "status": "not_found",
            "error": (
                f"Не нашла файл «{path_or_query}»."
                if path_or_query.strip()
                else "В Проводнике не выделен ни один файл."
            ),
        }
    blocked, reason = is_sensitive_path(target)
    if blocked:
        return {"status": "blocked_secret", "error": reason}
    try:
        with httpx2.Client(**_tg_bot_httpx_kwargs(), timeout=45.0) as client:
            return _TG_BOT._send_document(client, token, owner_id, target, caption=caption or f"📁 {target.name}")
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def send_clipboard_to_phone() -> dict[str, Any]:
    """Send current PC clipboard (text or image) to the phone."""
    token, owner_id = _get_bot_creds()
    if not token:
        return {"status": "not_configured", "error": "Telegram-бот не настроен."}
    if owner_id <= 0:
        return {"status": "not_configured", "error": "Не указан Telegram User ID владельца."}
    try:
        with httpx2.Client(**_tg_bot_httpx_kwargs(), timeout=25.0) as client:
            return _TG_BOT._send_clipboard_with_client(client, token, owner_id)
    except Exception as exc:
        return {"status": "error", "error": str(exc)}


def send_active_tab_to_phone() -> dict[str, Any]:
    """Send the active Brave/Chrome browser tab title & URL to the phone."""
    if not is_bridge_connected():
        return {"status": "error", "error": "Браузерный мост не подключён."}
    tabs_res = browser_list_tabs(use_cache=False)
    tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
    if not tabs:
        return {"status": "not_found", "error": "Нет открытых вкладок браузера."}
    active = next((t for t in tabs if t.get("active")), tabs[0])
    title = str(active.get("title") or "Вкладка").strip()
    url = str(active.get("url") or "").strip()
    if not url:
        return {"status": "not_found", "error": "У активной вкладки нет URL."}
    res = send_text_to_phone(f"🔗 {title}\n{url}")
    if res.get("status") == "ok":
        return {"status": "ok", "title": title, "url": url}
    return res


def send_screenshot_to_phone(active_window: bool = False, caption: str = "") -> dict[str, Any]:
    """Capture PC screen (or active window) and send it directly to the phone."""
    token, owner_id = _get_bot_creds()
    if not token:
        return {"status": "not_configured", "error": "Telegram-бот не настроен."}
    if owner_id <= 0:
        return {"status": "not_configured", "error": "Не указан Telegram User ID владельца."}
    shot = capture_active_window_screenshot(full_screen=not active_window)
    img = shot.get("_image_jpeg") if isinstance(shot, dict) else None
    if not isinstance(img, (bytes, bytearray)) or not img:
        return {"status": "error", "error": "Не удалось сделать скриншот."}
    cap = caption.strip() or (f"Окно: {shot.get('window', '')}" if active_window and shot.get("window") else "Экран ПК")
    try:
        with httpx2.Client(**_tg_bot_httpx_kwargs(), timeout=25.0) as client:
            res = _TG_BOT._send_photo(client, token, owner_id, bytes(img), caption=cap)
            if res.get("ok"):
                return {"status": "ok"}
            return {"status": "error", "error": str(res.get("description") or res.get("error") or "Ошибка отправки")}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
