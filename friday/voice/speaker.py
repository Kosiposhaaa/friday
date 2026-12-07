"""Hybrid low-latency voice engine: Edge-TTS (SvetlanaNeural) + Pedalboard AI FX & Gemini Live."""

from __future__ import annotations

import hashlib
import random
import re
import threading
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable

import edge_tts
import httpx2
import miniaudio
import numpy as np
import sounddevice as sd
from google import genai
from google.genai import types

from friday.config import (
    PROJECT_ROOT,
    get_fish_audio_api_key,
    get_fish_audio_model,
    get_fish_audio_voice_id,
    get_proxy_url,
    get_tts_engine,
    get_tts_speed,
    get_tts_voice,
    get_voice_api_key,
    is_tts_enabled,
)
from friday.core.latency_inspector import record_latency_tts
from friday.logger import log_event
from friday.network import build_genai_http_options
from friday.voice.tts_dsp import (
    TTS_SAMPLE_RATE,
    _apply_ai_voice_fx,
    _apply_edge_fade,
    _crossfade_boundary_pcm,
    _decode_gemini_audio,
    _get_ai_pedalboard,
    _load_wav,
    _resample_int16_mono,
    _save_wav,
    _time_stretch_pcm,
    _trim_leading_silence_pcm,
    _trim_silence_pcm,
    prune_tts_cache,
)
from friday.voice.tts_providers import (
    _build_edge_comm_kwargs,
    _get_shared_fish_client,
    _prewarm_fish_connection,
    _synth_edge_pcm,
    speak_segment as _impl_speak_segment,
    stream_edge_and_play as _impl_stream_edge_and_play,
    stream_edge_chunk_live as _impl_stream_edge_chunk_live,
    stream_fish_and_play as _impl_stream_fish_and_play,
    stream_live_and_play as _impl_stream_live_and_play,
    stream_pcm_24k as _impl_stream_pcm_24k,
    synth_fish_pcm as _impl_synth_fish_pcm,
    synth_gemini_pcm as _impl_synth_gemini_pcm,
    synth_tts_pcm as _impl_synth_tts_pcm,
)
from friday.voice.tts_stream_session import _SpeechStreamSession
from friday.voice.tts_text import (
    FILLER_PHRASES,
    INSTANT_CONFIRM_PHRASES,
    _CONFIRM_VARIANTS,
    _clean_for_speech,
    _compute_edge_rate,
    _match_case,
    _pacing_instruction,
    _prepare_russian_pronunciation,
    _resolve_edge_voice,
    _resolve_gemini_voice,
    _split_edge_chunks,
)

TTS_CACHE_DIR: Path = PROJECT_ROOT / "cache" / "tts"
TTS_CACHE_MAX_CHARS = 240
LIVE_AUDIO_MODEL = "gemini-2.5-flash-native-audio-latest"
TTS_MODEL = "gemini-2.5-flash-preview-tts"
GEMINI_VOICES = ("Kore", "Aoede", "Charon", "Fenrir", "Orus", "Puck")


class _AdaptiveRawOutputStream:
    """Resampling / channel-adapting RawOutputStream wrapper for picky Windows audio drivers."""

    def __init__(
        self,
        raw_stream: sd.RawOutputStream,
        src_sr: int,
        dst_sr: int,
        src_ch: int,
        dst_ch: int,
    ) -> None:
        self._raw = raw_stream
        self._src_sr = max(8000, int(src_sr))
        self._dst_sr = max(8000, int(dst_sr))
        self._src_ch = 2 if int(src_ch) == 2 else 1
        self._dst_ch = 2 if int(dst_ch) == 2 else 1

    def __enter__(self) -> _AdaptiveRawOutputStream:
        self._raw.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._raw.__exit__(exc_type, exc, tb)

    def start(self) -> None:
        self._raw.start()

    def stop(self) -> None:
        self._raw.stop()

    def abort(self) -> None:
        self._raw.abort()

    def close(self) -> None:
        self._raw.close()

    def write(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        usable = len(pcm_bytes) - (len(pcm_bytes) % (2 * self._src_ch))
        if usable <= 0:
            return
        arr = np.frombuffer(pcm_bytes[:usable], dtype=np.int16)
        if arr.size == 0:
            return
        if self._src_ch == 2 and self._dst_ch == 1:
            mono = arr.reshape(-1, 2).astype(np.float32).mean(axis=1)
            data = mono
            work_ch = 1
        elif self._src_ch == 2 and self._dst_ch == 2:
            data = arr.reshape(-1, 2).astype(np.float32)
            work_ch = 2
        else:
            data = arr.astype(np.float32)
            work_ch = 1

        if self._dst_sr != self._src_sr:
            n_src = data.shape[0]
            if n_src >= 2:
                n_dst = max(1, int(round(n_src * float(self._dst_sr) / float(self._src_sr))))
                x_src = np.arange(n_src, dtype=np.float64)
                x_dst = np.arange(n_dst, dtype=np.float64) * (float(self._src_sr) / float(self._dst_sr))
                if work_ch == 2:
                    c0 = np.interp(x_dst, x_src, data[:, 0])
                    c1 = np.interp(x_dst, x_src, data[:, 1])
                    data = np.column_stack((c0, c1))
                else:
                    data = np.interp(x_dst, x_src, data)

        out = np.clip(np.round(data), -32768, 32767).astype(np.int16)
        if work_ch == 1 and self._dst_ch == 2:
            out = np.repeat(out, 2)
        self._raw.write(np.ascontiguousarray(out).tobytes())


class TarsSpeaker:
    """Streaming Gemini Live API (Charon/Fenrir) voice engine with 10 ms fillers & barge-in."""

    def __init__(
        self,
        on_speaking_change: Callable[[bool], None] | None = None,
        on_audio_level: Callable[[float], None] | None = None,
    ) -> None:
        self.on_speaking_change = on_speaking_change
        self.on_audio_level = on_audio_level
        self.enabled: bool = is_tts_enabled()
        self._speaking = False
        self._last_speech_end: float = 0.0
        self._current_text: str = ""
        self._last_spoken_text: str = ""
        self._cancel_event = threading.Event()
        self._gen_id = 0
        self._lock = threading.Lock()
        self._play_lock = threading.Lock()
        self._filler_pcm: dict[str, list[bytes]] = {}
        self._last_filler_choice: dict[str, int] = {}
        self._last_confirm_spoken: str = ""
        self._filler_timer: threading.Timer | None = None
        self._client: genai.Client | None = None
        self._fish_client: httpx2.Client | None = None
        self._fish_client_proxy: str = ""
        self._fish_client_lock = threading.Lock()
        self.reload_client()

    def _get_fish_client(self) -> httpx2.Client:
        """Return persistent HTTP keep-alive client for Fish Audio."""
        return _get_shared_fish_client()

    @staticmethod
    def _build_client(api_key: str) -> genai.Client | None:
        key = (api_key or "").strip()
        if not key:
            return None
        base_opts = build_genai_http_options(wait_proxy=False)
        http_opts = types.HttpOptions(
            api_version="v1beta",
            timeout=base_opts.timeout,
            client_args=base_opts.client_args,
            async_client_args=base_opts.async_client_args,
            retry_options=base_opts.retry_options,
        )
        return genai.Client(api_key=key, http_options=http_opts)

    def reload_client(self) -> None:
        """Rebuild the Gemini voice client from GEMINI_VOICE_API_KEY (or fallback GEMINI_API_KEY)."""
        self._client = self._build_client(get_voice_api_key())
        _prewarm_fish_connection()

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    @property
    def current_text(self) -> str:
        return self._current_text

    @property
    def recent_spoken_text(self) -> str:
        return self._current_text or (self._last_spoken_text if self.seconds_since_speech < 1.2 else "")

    @property
    def seconds_since_speech(self) -> float:
        if self._speaking:
            return 0.0
        if self._last_speech_end <= 0:
            return 9999.0
        return max(0.0, time.monotonic() - self._last_speech_end)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if not self.enabled:
            self.stop()

    def _emit_pcm_level(self, pcm_slice: bytes) -> None:
        if self.on_audio_level is None or not pcm_slice:
            return
        try:
            arr = np.frombuffer(pcm_slice[: len(pcm_slice) - (len(pcm_slice) % 2)], dtype=np.int16)
            if arr.size == 0:
                return
            rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
            self.on_audio_level(max(0.0, min(1.0, rms / 6200.0)))
        except Exception:
            pass

    def _set_speaking(self, state: bool) -> None:
        if self._speaking == state:
            return
        self._speaking = state
        if not state:
            self._last_speech_end = time.monotonic()
            if self._current_text:
                self._last_spoken_text = self._current_text
            self._current_text = ""
            if self.on_audio_level is not None:
                try:
                    self.on_audio_level(0.0)
                except Exception:
                    pass
        if self.on_speaking_change:
            try:
                self.on_speaking_change(state)
            except Exception:
                pass

    def _cache_path(self, text: str, engine: str | None = None, speed: float | None = None) -> Path:
        eng = (engine or get_tts_engine()).strip().lower()
        if eng == "edge":
            voice = _resolve_edge_voice()
            spd = get_tts_speed() if speed is None else float(speed)
            raw_key = f"edge_v3|{voice}|{spd:.2f}|{text}"
        elif eng == "fish" or eng.startswith("fish_"):
            vid = get_fish_audio_voice_id().strip() or "default"
            mdl = get_fish_audio_model().strip() or "s2.1-pro-free"
            raw_key = f"fish_v1|{mdl}|{vid}|{text}"
        else:
            voice = _resolve_gemini_voice()
            raw_key = f"gemini_v2|{voice}|{text}"
        key = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:16]
        return TTS_CACHE_DIR / f"{key}.wav"

    def _synth_gemini_pcm(self, text: str) -> bytes | None:
        return _impl_synth_gemini_pcm(self, text)

    def _synth_tts_pcm(self, text: str) -> bytes | None:
        """Synthesize clean 24 kHz mono PCM via active engine (Fish, Edge-TTS, or Gemini) with disk WAV cache."""
        return _impl_synth_tts_pcm(self, text)

    def warm_fillers_async(self) -> None:
        """Load cached WAV fillers & instant confirmations, generating missing ones once."""
        def _worker() -> None:
            self._filler_pcm.clear()
            self._last_filler_choice.clear()
            eng = get_tts_engine()
            spd = get_tts_speed()
            for kind, phrases in FILLER_PHRASES.items():
                loaded: list[bytes] = []
                for phrase in phrases:
                    cache_file = self._cache_path(phrase, engine=eng, speed=spd)
                    cached = _load_wav(cache_file)
                    if cached:
                        loaded.append(cached)
                        continue
                    if eng == "fish":
                        pcm = self._synth_fish_pcm(phrase)
                        if pcm:
                            _save_wav(cache_file, pcm)
                            loaded.append(pcm)
                        time.sleep(0.25)
                    else:
                        pcm = self._synth_tts_pcm(phrase)
                        if pcm:
                            loaded.append(pcm)
                if loaded:
                    self._filler_pcm[kind] = loaded
            if eng != "fish":
                for phrase in INSTANT_CONFIRM_PHRASES:
                    cache_file = self._cache_path(phrase, engine=eng, speed=spd)
                    if not _load_wav(cache_file):
                        self._synth_tts_pcm(phrase)
            try:
                prune_tts_cache(TTS_CACHE_DIR)
            except Exception:
                pass

        threading.Thread(target=_worker, name="tars-tts-fillers", daemon=True).start()

    def cancel_filler(self) -> None:
        """Cancel any scheduled delayed filler before it starts playing."""
        with self._lock:
            timer = self._filler_timer
            self._filler_timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def schedule_filler(self, kind: str = "thinking", delay_sec: float = 1.15) -> None:
        """Schedule a thinking filler after delay_sec (canceled automatically if reply arrives first)."""
        if not self.enabled:
            return
        self.cancel_filler()
        timer = threading.Timer(max(0.05, float(delay_sec)), self.play_filler, args=(kind,))
        timer.daemon = True
        with self._lock:
            self._filler_timer = timer
            timer.start()

    def stop(self) -> None:
        """Immediately halt any active voice stream (< 10 ms barge-in)."""
        self.cancel_filler()
        with self._lock:
            self._gen_id += 1
            self._cancel_event.set()
            if self._current_text:
                self._last_spoken_text = self._current_text
            self._current_text = ""
        self._set_speaking(False)

    @staticmethod
    def _open_raw_output_stream(channels: int = 1) -> tuple[Any, int]:
        from friday.voice.audio_devices import refresh_portaudio_if_output_changed

        refresh_portaudio_if_output_changed()
        want = 2 if int(channels) == 2 else 1
        native_sr = 48000
        try:
            info = sd.query_devices(kind="output")
            if isinstance(info, dict) and info.get("default_samplerate"):
                native_sr = max(8000, int(round(float(info["default_samplerate"]))))
        except Exception:
            native_sr = 48000

        raw_candidates: list[tuple[int, int]] = [(TTS_SAMPLE_RATE, want)]
        if want == 1:
            raw_candidates.append((TTS_SAMPLE_RATE, 2))
        raw_candidates.extend(
            [
                (native_sr, 2),
                (native_sr, 1),
                (48000, 2),
                (44100, 2),
                (48000, 1),
                (44100, 1),
            ]
        )
        candidates: list[tuple[int, int]] = []
        for cand in raw_candidates:
            if cand not in candidates:
                candidates.append(cand)

        last_exc: Exception | None = None
        for sr, ch in candidates:
            try:
                stream = sd.RawOutputStream(
                    samplerate=sr,
                    channels=ch,
                    dtype="int16",
                )
                if sr == TTS_SAMPLE_RATE and ch == want:
                    return stream, want
                log_event("WARN", f"tts_output_fallback sr={sr} ch={ch}")
                return _AdaptiveRawOutputStream(stream, TTS_SAMPLE_RATE, sr, want, ch), want
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("No usable audio output stream configuration found")

    def _play_pcm_blocking(
        self,
        pcm: bytes,
        gen_id: int,
        speed_override: float | None = None,
        allow_gen_advance: bool = False,
    ) -> None:
        if not pcm:
            return
        spd = speed_override if speed_override is not None else get_tts_speed()
        pcm = _time_stretch_pcm(pcm, spd)
        pcm = _apply_ai_voice_fx(pcm, TTS_SAMPLE_RATE, reset=True)
        pcm = _apply_edge_fade(pcm, fade_ms=10.0)
        with self._play_lock:
            if self._cancel_event.is_set() or (not allow_gen_advance and gen_id != self._gen_id):
                return
            self._set_speaking(True)
            try:
                stream, out_channels = self._open_raw_output_stream(1)
                play_buf = pcm
                slice_bytes = int(TTS_SAMPLE_RATE * 0.04) * 2 * out_channels
                with stream:
                    for off in range(0, len(play_buf), slice_bytes):
                        if self._cancel_event.is_set() or (not allow_gen_advance and gen_id != self._gen_id):
                            stream.abort()
                            return
                        sl = play_buf[off : off + slice_bytes]
                        self._emit_pcm_level(sl)
                        stream.write(sl)
            except Exception as exc:
                log_event("WARN", f"tts_play_error: {exc}")

    def _stream_edge_chunk_live(
        self,
        text: str,
        gen_id: int,
        speed: float,
        voice_name: str,
    ) -> bool:
        """Stream Edge-TTS MP3 chunks live into sounddevice as progressive decode succeeds."""
        return _impl_stream_edge_chunk_live(self, text, gen_id, speed, voice_name)

    def _stream_edge_and_play(
        self,
        text: str,
        gen_id: int,
    ) -> bool:
        """Stream Edge-TTS live for normal replies or parallel-prefetch chunks for long texts."""
        return _impl_stream_edge_and_play(self, text, gen_id)

    @staticmethod
    def _synth_fish_pcm(
        text: str,
        api_key: str = "",
        voice_id: str = "",
        model: str = "",
    ) -> bytes | None:
        """Synthesize 24 kHz 16-bit mono PCM via Fish Audio REST API."""
        return _impl_synth_fish_pcm(text, api_key=api_key, voice_id=voice_id, model=model)

    def _stream_fish_and_play(
        self,
        text: str,
        gen_id: int,
    ) -> bool:
        """Stream live 24 kHz PCM from Fish Audio over a persistent keep-alive HTTP client."""
        return _impl_stream_fish_and_play(self, text, gen_id)

    def _stream_live_and_play(
        self,
        text: str,
        gen_id: int,
    ) -> bool:
        """Stream audio from Gemini Live API directly to speakers as chunks arrive."""
        return _impl_stream_live_and_play(self, text, gen_id)

    def _vary_short_confirmation(self, text: str) -> str:
        """Rotate short confirmation words so repeated actions don't sound identical."""
        norm = re.sub(r"[.!?\s]+$", "", (text or "").strip().lower())
        variants = _CONFIRM_VARIANTS.get(norm)
        if not variants:
            return text
        pool = [v for v in variants if v != self._last_confirm_spoken] or list(variants)
        chosen = random.choice(pool)
        self._last_confirm_spoken = chosen
        return chosen

    def play_filler(self, kind: str = "thinking") -> None:
        """Play a pre-cached 10 ms acoustic filler without API calls."""
        if not self.enabled:
            return
        variants = self._filler_pcm.get(kind)
        if not variants:
            return
        if len(variants) > 1:
            last_idx = self._last_filler_choice.get(kind, -1)
            choices = [i for i in range(len(variants)) if i != last_idx]
            pick_idx = random.choice(choices)
            self._last_filler_choice[kind] = pick_idx
            pcm = variants[pick_idx]
        else:
            pcm = variants[0]
        eng = get_tts_engine()
        if eng == "edge":
            filler_speed = 1.0
        elif eng == "fish":
            filler_speed = get_tts_speed()
        else:
            filler_speed = max(0.72, min(1.25, get_tts_speed() * 0.88))
        with self._lock:
            self._gen_id += 1
            my_gen = self._gen_id
            self._cancel_event.clear()

        def _run() -> None:
            try:
                self._play_pcm_blocking(pcm, my_gen, speed_override=filler_speed, allow_gen_advance=True)
            finally:
                with self._lock:
                    if my_gen == self._gen_id:
                        self._set_speaking(False)

        threading.Thread(target=_run, name="tars-tts-filler", daemon=True).start()

    def _speak_segment(
        self,
        seg: str,
        my_gen: int,
    ) -> None:
        _impl_speak_segment(self, seg, my_gen)

    def synthesize_pcm_24k(self, text: str, *, apply_fx: bool = True) -> bytes | None:
        """Synthesize clean 24 kHz mono int16 PCM bytes for remote VoIP streaming (no local speaker output)."""
        clean = _clean_for_speech(text)
        if not clean:
            return None
        if len(clean) > 2200:
            cut = clean[:2200]
            last_dot = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
            clean = cut[: last_dot + 1] if last_dot > 120 else cut.rstrip() + "..."
        eng = get_tts_engine()
        spd = get_tts_speed()
        pcm = self._synth_tts_pcm(clean)
        if not pcm:
            return None
        if eng != "edge" and abs(spd - 1.0) >= 0.03:
            pcm = _time_stretch_pcm(pcm, spd)
        if apply_fx:
            pcm = _apply_ai_voice_fx(pcm, TTS_SAMPLE_RATE, reset=True)
        pcm = _apply_edge_fade(pcm, fade_ms=8.0)
        return pcm or None

    def stream_pcm_24k(
        self,
        text: str,
        *,
        apply_fx: bool = False,
        cancel_event: threading.Event | None = None,
    ):
        """Yield clean 24 kHz mono int16 PCM chunks as they arrive (streaming Fish Audio or fallback)."""
        return _impl_stream_pcm_24k(self, text, apply_fx=apply_fx, cancel_event=cancel_event)

    def speak(self, text: str) -> None:
        """Speak text via <10 ms WAV cache, Edge-TTS sentence stream, or Gemini Live."""
        if not self.enabled:
            return
        clean = _clean_for_speech(text)
        if not clean:
            return
        clean = self._vary_short_confirmation(clean)

        if len(clean) > 2400:
            cut = clean[:2400]
            last_dot = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
            clean = cut[: last_dot + 1] if last_dot > 120 else cut.rstrip() + "..."

        self.cancel_filler()
        with self._lock:
            self._gen_id += 1
            my_gen = self._gen_id
            self._current_text = clean
            self._cancel_event.clear()

        def _worker() -> None:
            t_tts = time.perf_counter()
            eng = get_tts_engine()
            tts_recorded = False
            try:
                if eng == "fish":
                    if self._stream_fish_and_play(clean, my_gen):
                        return
                    if self._cancel_event.is_set() or my_gen != self._gen_id:
                        return
                    if self._stream_edge_and_play(clean, my_gen):
                        return
                    if self._cancel_event.is_set() or my_gen != self._gen_id:
                        return
                    self._stream_live_and_play(clean, my_gen)
                    return
                if eng == "edge":
                    if len(clean) <= TTS_CACHE_MAX_CHARS:
                        cached = _load_wav(self._cache_path(clean, engine="edge", speed=get_tts_speed()))
                        if cached:
                            t_c = time.perf_counter()
                            self._play_pcm_blocking(
                                cached,
                                my_gen,
                                speed_override=1.0,
                            )
                            play_ms = (time.perf_counter() - t_c) * 1000
                            log_event("TTS", f"edge cached=True play_ms={play_ms:.0f} chars={len(clean)}")
                            record_latency_tts(play_ms, engine="edge", cached=True)
                            tts_recorded = True
                            return
                    if self._stream_edge_and_play(clean, my_gen):
                        return
                    if self._cancel_event.is_set() or my_gen != self._gen_id:
                        return
                    self._stream_live_and_play(clean, my_gen)
                    return

                if len(clean) > 95:
                    parts = re.split(r"(?<=[.!?])\s+", clean, maxsplit=1)
                    if len(parts) == 2 and 12 <= len(parts[0]) <= 180 and len(parts[1]) >= 12:
                        self._speak_segment(parts[0], my_gen)
                        self._speak_segment(parts[1], my_gen)
                        return
                self._speak_segment(clean, my_gen)
            finally:
                if not tts_recorded and not self._cancel_event.is_set():
                    record_latency_tts((time.perf_counter() - t_tts) * 1000.0, engine=eng, cached=False)
                with self._lock:
                    if my_gen == self._gen_id:
                        self._set_speaking(False)

        threading.Thread(target=_worker, name="tars-tts-speak", daemon=True).start()

    def start_stream(self) -> _SpeechStreamSession | None:
        """Open a live sentence-streaming TTS session so speech starts on the very first LLM sentence."""
        if not self.enabled:
            return None
        self.cancel_filler()
        with self._lock:
            self._gen_id += 1
            my_gen = self._gen_id
            self._current_text = ""
            self._cancel_event.clear()
        return _SpeechStreamSession(self, my_gen)


FridaySpeaker = TarsSpeaker
