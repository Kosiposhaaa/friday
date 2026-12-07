"""Google Gemini Live API streaming STT client using dedicated GEMINI_VOICE_API_KEY."""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections.abc import Callable

from google import genai
from google.genai import types

from friday.config import get_voice_api_key
from friday.network import build_genai_http_options

_GOOGLE_LIVE_STT_MODEL = "gemini-2.5-flash-native-audio-latest"
_IDLE_FINALIZE_SEC = 1.35


class GoogleLiveStreamer:
    """Persistent Gemini Live API streaming speech-to-text client using input_audio_transcription."""

    def __init__(
        self,
        on_live_result: Callable[[str, bool, bool], None],
        on_utterance_end: Callable[[str], None],
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.on_live_result = on_live_result
        self.on_utterance_end = on_utterance_end
        self.on_log = on_log

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._send_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=120)
        self._keywords: list[str] = []
        self._buf_text: str = ""
        self._last_tx_ts: float = 0.0
        self._connected: bool = False
        self._manager_thread: threading.Thread | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected and not self._stop_event.is_set()

    def clear_utterance(self) -> None:
        """Reset accumulated transcript buffer after command dispatch or timeout."""
        with self._lock:
            self._buf_text = ""
            self._last_tx_ts = 0.0

    def send_audio(self, pcm_16k: bytes) -> None:
        """Queue 16 kHz mono int16 PCM bytes for Gemini Live streaming."""
        if not pcm_16k or not self.is_connected:
            return
        try:
            self._send_queue.put_nowait(pcm_16k)
        except queue.Full:
            try:
                self._send_queue.get_nowait()
                self._send_queue.put_nowait(pcm_16k)
            except Exception:
                pass

    def start(self, keywords: list[str] | None = None) -> bool:
        """Start background Gemini Live WebSocket session using GEMINI_VOICE_API_KEY (or fallback key)."""
        if not get_voice_api_key().strip():
            return False
        self._keywords = list(keywords or [])
        with self._lock:
            if self._manager_thread is not None and self._manager_thread.is_alive():
                return True
            self._stop_event.clear()
            self._manager_thread = threading.Thread(
                target=self._run_loop, name="friday-google-live-stt", daemon=True
            )
            self._manager_thread.start()
        return True

    def stop(self) -> None:
        """Close Gemini Live session and stop background worker."""
        self._stop_event.set()
        self._connected = False
        try:
            self._send_queue.put_nowait(None)
        except queue.Full:
            pass
        t = self._manager_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        with self._lock:
            self._buf_text = ""
            self._last_tx_ts = 0.0

    def reload(self, keywords: list[str] | None = None) -> None:
        """Reconnect Gemini Live session cleanly (e.g. after key/wake-word change)."""
        self.stop()
        self.start(keywords=keywords)

    def _drain_send_queue(self) -> None:
        while not self._send_queue.empty():
            try:
                self._send_queue.get_nowait()
            except queue.Empty:
                break

    def _build_client(self) -> genai.Client | None:
        key = get_voice_api_key().strip()
        if not key:
            return None
        base_opts = build_genai_http_options()
        http_opts = types.HttpOptions(
            api_version="v1beta",
            timeout=base_opts.timeout,
            client_args=base_opts.client_args,
            async_client_args=base_opts.async_client_args,
        )
        return genai.Client(api_key=key, http_options=http_opts)

    def _append_chunk_text(self, piece: str) -> str:
        clean = piece or ""
        if not clean:
            return self._buf_text.strip()
        with self._lock:
            cur = self._buf_text
            if not cur:
                cur = clean.lstrip()
            elif clean.startswith((" ", ".", ",", "!", "?", ":", ";")) or cur.endswith(" "):
                cur = cur + clean
            else:
                cur = cur + " " + clean
            # Guard against unbounded growth during continuous listening
            if len(cur) > 500:
                cur = cur[-400:]
            self._buf_text = cur
            self._last_tx_ts = time.monotonic()
            return cur.strip()

    def _flush_buffer(self) -> str:
        with self._lock:
            txt = self._buf_text.strip()
            self._buf_text = ""
            self._last_tx_ts = 0.0
        return txt

    async def _session_once(self) -> None:
        client = self._build_client()
        if client is None:
            return

        kw_hint = ", ".join(k for k in self._keywords[:6] if k) or "Пятница"
        sys_inst = (
            "Ты молчаливый потоковый транскрибатор русской и английской речи. "
            f"Важные слова: {kw_hint}. Никогда не отвечай пользователю."
        )
        cfg = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=sys_inst,
        )

        async with client.aio.live.connect(model=_GOOGLE_LIVE_STT_MODEL, config=cfg) as session:
            self._connected = True
            self._drain_send_queue()
            conn_stop = asyncio.Event()

            async def _sender() -> None:
                while not self._stop_event.is_set() and not conn_stop.is_set():
                    try:
                        chunk = self._send_queue.get_nowait()
                    except queue.Empty:
                        # Check idle silence finalization while waiting for audio
                        with self._lock:
                            has_buf = bool(self._buf_text.strip())
                            idle_elapsed = (
                                (time.monotonic() - self._last_tx_ts)
                                if (has_buf and self._last_tx_ts > 0)
                                else 0.0
                            )
                        if has_buf and idle_elapsed >= _IDLE_FINALIZE_SEC:
                            final_txt = self._flush_buffer()
                            if final_txt:
                                try:
                                    self.on_live_result(final_txt, True, True)
                                except Exception:
                                    pass
                        await asyncio.sleep(0.04)
                        continue
                    if chunk is None:
                        break
                    await session.send_realtime_input(
                        audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                    )

            async def _receiver() -> None:
                async for msg in session.receive():
                    if self._stop_event.is_set() or conn_stop.is_set():
                        break
                    sc = getattr(msg, "server_content", None)
                    if sc is None:
                        continue
                    inp_tx = getattr(sc, "input_transcription", None)
                    piece = str(getattr(inp_tx, "text", "") or "") if inp_tx is not None else ""
                    if piece:
                        full = self._append_chunk_text(piece)
                        if full:
                            try:
                                self.on_live_result(full, False, False)
                            except Exception:
                                pass
                    if getattr(sc, "turn_complete", False):
                        final_txt = self._flush_buffer()
                        if final_txt:
                            try:
                                self.on_live_result(final_txt, True, True)
                            except Exception:
                                pass

            sender_task = asyncio.create_task(_sender())
            recv_task = asyncio.create_task(_receiver())
            try:
                _done, pending = await asyncio.wait(
                    {sender_task, recv_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                conn_stop.set()
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            finally:
                self._connected = False
                conn_stop.set()

    def _run_loop(self) -> None:
        backoff = 1.0
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while not self._stop_event.is_set():
                if not get_voice_api_key().strip():
                    break
                try:
                    t_start = time.monotonic()
                    loop.run_until_complete(self._session_once())
                    if (time.monotonic() - t_start) > 10.0:
                        backoff = 1.0
                except Exception as exc:
                    if self.on_log and not self._stop_event.is_set():
                        try:
                            self.on_log(f"[yellow]Google Live STT переподключение: {str(exc)[:100]}[/yellow]")
                        except Exception:
                            pass
                finally:
                    self._connected = False
                    self._flush_buffer()

                if self._stop_event.is_set():
                    break
                self._stop_event.wait(backoff)
                backoff = min(10.0, backoff * 2.0)
        finally:
            try:
                loop.close()
            except Exception:
                pass
