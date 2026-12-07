"""Microphone listener with offline Vosk wake-word ('Пятница'), Alt+V trigger, and adaptive VAD."""

from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque
from typing import Any
from collections.abc import Callable

import sounddevice as sd

from friday.config import (
    VOSK_MODEL_DIR,
    get_audio_mode,
    get_deepgram_api_key,
    get_dialog_window_sec,
    get_mic_device,
    get_stt_provider,
    get_voice_api_key,
    get_voiceprint_threshold,
    get_wake_engine,
    get_wake_sensitivity,
    get_wake_words,
    is_aec_enabled,
    is_voiceprint_enabled,
    is_wake_word_enabled,
)
from friday.core.confirm_gate import get_pending_confirmation
from friday.core.prewarm import prewarm_from_partial_text
from friday.logger import log_event
from friday.tools.audio_control import duck_audio, restore_audio
from friday.tools.browser_bridge import browser_list_tabs, is_bridge_connected
from friday.tools.pc_controls import has_pending_power_action
from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_now_playing
from friday.voice.aec_engine import WasapiAecProcessor
from friday.voice.audio_utils import (
    BLOCK_SIZE,
    SAMPLE_RATE,
    STOP_WORDS,
    _CHIME_CACHE,
    _CHIME_LOCK,
    _COMMON_RU_STOP_WORDS,
    _DIALOG_DISMISS_RE,
    _DIALOG_MEDIA_BLOCK_RE,
    _INSTANT_SHORT_WORDS,
    _LIVE_UNFINISHED_TAIL,
    _POWER_CANCEL_PHRASES,
    _POWER_STOP_WORDS,
    _StreamingAGC,
    _TARS_VOSK_PHONETIC_ALIASES,
    _UNFINISHED_WORDS,
    _boost_chunk_for_vad,
    _calc_rms,
    _compute_silence_cutoff,
    _downsample_to_16k,
    _edit_distance_le1,
    _filter_for_wake,
    _find_stop_word_in_text,
    _is_power_cancel_text,
    _looks_unfinished_live,
    _normalize_pcm_for_stt,
    _pcm_to_wav,
    _play_chime_async, to_windows_short_path,
    _resolve_wasapi_default_input,
    _soft_note,
    _synthesize_chime_wav,
    get_active_mic_label,
    is_pure_stop_command,
    list_input_devices,
    play_confirm_chime,
    should_open_dialog_window,
)
from friday.voice.deepgram_stt import (
    DeepgramLiveStreamer,
    _OBLIQUE_FRIDAY,
    deepgram_transcribe_wav,
    extract_wake_command,
    has_attention_prefix,
)
from friday.voice.gigaam_stt import gigaam_transcribe_wav, is_gigaam_installed
from friday.voice.google_live_stt import GoogleLiveStreamer
from friday.voice.listener_live_stt import (
    cancel_dg_flush_timer as _impl_cancel_dg_flush_timer,
    check_dg_arm_timeout as _impl_check_dg_arm_timeout,
    dispatch_deepgram_wake as _impl_dispatch_deepgram_wake,
    dispatch_live_command as _impl_dispatch_live_command,
    ensure_live_stt_started as _impl_ensure_live_stt_started,
    flush_pending_dg as _impl_flush_pending_dg,
    on_dg_live_result as _impl_on_dg_live_result,
    on_dg_utterance_end as _impl_on_dg_utterance_end,
    resolve_live_stt_target as _impl_resolve_live_stt_target,
    stop_deepgram_live as _impl_stop_deepgram_live,
    stream_to_dg_live as _impl_stream_to_dg_live,
)
from friday.voice.listener_recording import (
    cancel_recording as _impl_cancel_recording,
    finalize_recording as _impl_finalize_recording,
    start_recording as _impl_start_recording,
    transcribe_local_vosk as _impl_transcribe_local_vosk,
    trigger_cancel as _impl_trigger_cancel,
)
from friday.voice.listener_wake import (
    arm_live_from_local_wake as _impl_arm_live_from_local_wake,
    build_wake_grammar as _impl_build_wake_grammar,
    decode_pre_roll_local_vosk as _impl_decode_pre_roll_local_vosk,
    dispatch_busy_stop_check as _impl_dispatch_busy_stop_check,
    feed_recognizer_words as _impl_feed_recognizer_words,
    feed_vosk_stop as _impl_feed_vosk_stop,
    match_confirmed as _impl_match_confirmed,
    process_idle_rest_wake as _impl_process_idle_rest_wake,
    should_load_oww_wake as _impl_should_load_oww_wake,
    should_use_neural_wake as _impl_should_use_neural_wake,
    try_local_vosk_wake as _impl_try_local_vosk_wake,
    verify_local_vosk_wake as _impl_verify_local_vosk_wake,
    verify_neural_wake_trigger as _impl_verify_neural_wake_trigger,
    verify_owner_voice as _impl_verify_owner_voice,
)
from friday.voice.voiceprint import VoiceprintEngine
from friday.voice.wake_vad import (
    NeuralWakeVad,
    find_custom_wake_joblib,
    find_custom_wake_onnx,
)
from friday.voice.wasapi_comm_mic import WasapiCommunicationsInputStream

vosk: Any = None


def _get_vosk() -> Any:
    global vosk
    if vosk is None:
        import vosk as _v
        _v.SetLogLevel(-1)
        vosk = _v
    return vosk


class VoiceListener:
    """Background mic stream supporting WASAPI/WebRTC, Deepgram Nova-2, openWakeWord, and Alt+V."""

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        on_status: Callable[[str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        wake_enabled: bool | None = None,
        device: int | None = None,
        speaker: Any = None,
        on_direct_text: Callable[[str], None] | None = None,
        on_cancel: Callable[[], None] | None = None,
        on_dictation: Callable[[bytes], None] | None = None,
        on_audio_level: Callable[[float], None] | None = None,
        is_task_active: Callable[[], bool] | None = None,
    ) -> None:
        self.on_utterance = on_utterance
        self.on_direct_text = on_direct_text
        self.on_status = on_status
        self.on_log = on_log
        self.wake_enabled = is_wake_word_enabled() if wake_enabled is None else wake_enabled
        self.device = get_mic_device() if device is None else device
        self.speaker = speaker
        self.on_cancel = on_cancel
        self.on_dictation = on_dictation
        self.on_audio_level = on_audio_level
        self.is_task_active = is_task_active
        self._last_emitted_audio_lvl: float = 0.0

        self._audio_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=250)
        self._stream: sd.RawInputStream | None = None
        self._stream_rate: int = SAMPLE_RATE
        self._external_pcm_until: float = 0.0
        self._stop_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

        self._model: Any = None
        self._recognizer: Any = None
        self._wake_recognizer: Any = None
        self._neural: NeuralWakeVad | None = None
        self._model_lock = threading.Lock()

        self._busy = False
        self._training_paused = False
        self._recording = False
        self._from_wake = False
        self._from_dialog = False
        self._dictation_mode = False
        self._turn_gen: int = 0
        self._rec_chunks: list[bytes] = []
        self._pre_roll: deque[bytes] = deque(maxlen=14)
        self._ambient_rms = 18.0
        self._speech_chunks = 0
        self._silence_chunks = 0
        self._total_rec_chunks = 0
        self._last_partial_words: list[str] = []
        self._dialog_until: float = 0.0
        self._dialog_window_sec: float = 0.0
        self._dialog_speech_streak = 0
        self._suppress_next_dialog: bool = False
        self._force_next_dialog: bool = False
        self._dialog_suppressed_until: float = 0.0
        self._dialog_opened_at: float = 0.0
        self._barge_streak = 0
        self._wake_hit_streak = 0
        self._stop_hit_streak = 0
        self._stop_vosk_tail = 0
        self._busy_stop_chunks: list[bytes] = []
        self._busy_stop_speech: int = 0
        self._busy_stop_sil: int = 0
        self._busy_stop_checking: bool = False
        self._pending_wake: tuple[int, float, str] | None = None
        self._dg_wake_chunks: list[bytes] = []
        self._pending_dg_wake_chunks: list[bytes] | None = None
        self._dg_speech_chunks: int = 0
        self._dg_sil_chunks: int = 0
        self._dg_checking: bool = False
        self._dg_live: DeepgramLiveStreamer | None = None
        self._google_live: GoogleLiveStreamer | None = None
        self._gigaam_live: Any = None
        self._dg_live_armed: bool = False
        self._dg_armed_until: float = 0.0
        self._dg_stream_tail: int = 0
        self._dg_agc = _StreamingAGC()
        self._dg_pending_parts: list[str] = []
        self._dg_live_latest_cmd: str = ""
        self._dg_last_speech_ts: float = 0.0
        self._last_idle_speech_ts: float = 0.0
        self._dg_last_text: str = ""
        self._dg_wake_interim_streak: int = 0
        self._dg_flush_timer: threading.Timer | None = None
        self._dg_lock = threading.Lock()
        self.last_local_transcript: str = ""
        self._wake_words: set[str] = set(get_wake_words())
        self._speaker_ring: deque[bytes] = deque(maxlen=22)
        self._voiceprint = VoiceprintEngine()
        self._aec = WasapiAecProcessor()

    def _build_wake_grammar(self) -> str:
        return _impl_build_wake_grammar(self)

    @property
    def is_deepgram_live_connected(self) -> bool:
        """True when persistent Deepgram Nova-3 WebSocket stream is online."""
        return bool(self._dg_live is not None and self._dg_live.is_connected)

    @property
    def is_google_live_connected(self) -> bool:
        """True when persistent Google Gemini Live streaming STT is online."""
        return bool(self._google_live is not None and self._google_live.is_connected)

    @property
    def is_gigaam_live_connected(self) -> bool:
        """True when local GigaAM-v4 streaming ONNX worker is online."""
        return bool(self._gigaam_live is not None and self._gigaam_live.is_connected)

    @property
    def _active_live_streamer(self) -> Any:
        """Return whichever live streaming STT client is currently connected."""
        for st in (self._google_live, self._dg_live, self._gigaam_live):
            if st is not None and st.is_connected:
                return st
        return None

    def _stop_deepgram_live(self) -> None:
        _impl_stop_deepgram_live(self)

    def _ensure_live_stt_started(self) -> None:
        _impl_ensure_live_stt_started(self)

    def _ensure_deepgram_live_started(self) -> None:
        self._ensure_live_stt_started()

    def reload_wake_words(self) -> None:
        """Reload dynamic wake words from .env and refresh wake recognizers & live stream."""
        self._wake_words = set(get_wake_words())
        if self.wake_enabled:
            active = self._active_live_streamer
            if active is not None:
                active.reload(keywords=list(self._wake_words))
            else:
                self._ensure_live_stt_started()
        with self._model_lock:
            if self._model is not None:
                try:
                    rec = _get_vosk().KaldiRecognizer(self._model, SAMPLE_RATE, self._build_wake_grammar())
                    rec.SetWords(True)
                    self._wake_recognizer = rec
                except Exception:
                    pass

    def suppress_dialog_window(self, seconds: float = 2.5) -> None:
        """Suppress automatic dialog window opening for a grace window (e.g. after cancel/blocked action)."""
        self._suppress_next_dialog = True
        self._force_next_dialog = False
        self._dialog_suppressed_until = max(
            float(getattr(self, "_dialog_suppressed_until", 0.0)),
            time.monotonic() + max(0.0, float(seconds)),
        )
        self.close_dialog_window()

    def configure_dialog_followup(self, last_command: str, last_reply: str = "") -> None:
        """Record whether follow-up listening should open after the assistant's reply."""
        self._force_next_dialog = bool((last_reply or "").strip().endswith("?"))
        self._suppress_next_dialog = not should_open_dialog_window(last_command, last_reply)
        if self._suppress_next_dialog and not self._force_next_dialog:
            self.suppress_dialog_window(2.0)
        elif time.monotonic() >= float(getattr(self, "_dialog_suppressed_until", 0.0)):
            self._dialog_suppressed_until = 0.0

    def open_dialog_window(self, seconds: int | None = None, *, force: bool = False) -> bool:
        """Keep mic attentive for follow-up commands without repeating wake word when appropriate."""
        sec = get_dialog_window_sec() if seconds is None else int(seconds)
        if sec <= 0:
            self.close_dialog_window()
            return False
        now_m = time.monotonic()
        is_forced = bool(force or getattr(self, "_force_next_dialog", False))
        suppressed = bool(
            getattr(self, "_suppress_next_dialog", False)
            or now_m < float(getattr(self, "_dialog_suppressed_until", 0.0))
        )
        self._force_next_dialog = False
        self._suppress_next_dialog = False
        if (suppressed and not is_forced) or (not is_forced and self._is_any_task_active()):
            self.close_dialog_window()
            return False
        if not force and self._dialog_until > now_m and (now_m - float(getattr(self, "_dialog_opened_at", 0.0))) < 0.6:
            return True
        if not is_forced and get_audio_mode() == "speakers":
            if is_bridge_connected():
                try:
                    tabs_res = browser_list_tabs(use_cache=False)
                    tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
                    if any(isinstance(t, dict) and t.get("audible") for t in tabs):
                        self.close_dialog_window()
                        return False
                except Exception:
                    pass
            if is_spicetify_connected():
                try:
                    sp = spicetify_now_playing()
                    if isinstance(sp, dict) and sp.get("is_playing"):
                        self.close_dialog_window()
                        return False
                except Exception:
                    pass
        self._dialog_window_sec = float(sec)
        self._dialog_until = now_m + sec
        self._dialog_opened_at = now_m
        self._dialog_speech_streak = 0
        log_event("DIALOG_OPEN", sec=sec, forced=is_forced)
        return True

    def close_dialog_window(self) -> None:
        self._dialog_until = 0.0
        self._dialog_window_sec = 0.0
        self._dialog_speech_streak = 0

    def _emit_status(self, text: str) -> None:
        if self.on_status:
            try:
                self.on_status(text)
            except Exception:
                pass

    def _emit_log(self, text: str) -> None:
        if self.on_log:
            try:
                self.on_log(text)
            except Exception:
                pass

    def start(self) -> bool:
        """Start audio capture stream, optional WASAPI AEC, and background wake/VAD loop."""
        self._stop_event.clear()
        if is_aec_enabled():
            self._aec.start()
        if self._worker_thread is None or not self._worker_thread.is_alive():
            self._worker_thread = threading.Thread(target=self._process_loop, name="friday-voice", daemon=True)
            self._worker_thread.start()

        if self.wake_enabled and _impl_resolve_live_stt_target() == "none":
            threading.Thread(target=self._ensure_vosk_loaded, name="friday-vosk-loader", daemon=True).start()
        else:
            threading.Thread(target=self._ensure_neural_loaded, name="friday-neural-loader", daemon=True).start()

        if self._voiceprint.is_enrolled:
            threading.Thread(
                target=self._voiceprint.preload, name="friday-voiceprint-loader", daemon=True
            ).start()

        self._ensure_deepgram_live_started()
        return self._open_stream()

    def stop(self) -> None:
        """Stop microphone capture, WASAPI AEC, restore ducked audio, and stop worker."""
        self._stop_event.set()
        self._stop_deepgram_live()
        self._aec.stop()
        self._close_stream()
        restore_audio()
        try:
            self._audio_queue.put_nowait(("stop", None))
        except queue.Full:
            pass

    def set_aec_enabled(self, enabled: bool) -> bool:
        """Enable or disable WASAPI Loopback + WebRTC AEC dynamically."""
        return self._aec.set_enabled(bool(enabled))

    def get_aec_status(self) -> dict[str, Any]:
        """Return live WASAPI Loopback + WebRTC AEC status."""
        return self._aec.status()

    def set_wake_enabled(self, enabled: bool) -> None:
        """Enable or disable always-on wake-word detection."""
        self.wake_enabled = bool(enabled)
        if self.wake_enabled and _impl_resolve_live_stt_target() == "none":
            threading.Thread(
                target=self._ensure_vosk_loaded, name="friday-vosk-loader", daemon=True
            ).start()
        self._ensure_deepgram_live_started()

    def pause_for_training(self) -> None:
        """Temporarily close microphone stream during custom wake-word recording."""
        self._training_paused = True
        self._stop_deepgram_live()
        self._aec.stop()
        if self._recording:
            self._cancel_recording("__IDLE__")
        self._close_stream()
        while not self._audio_queue.empty():
            try:
                self._audio_queue.get_nowait()
            except queue.Empty:
                break
        self._reset_recognizers()

    def resume_after_training(self) -> None:
        """Restore microphone stream after custom wake-word recording."""
        self._training_paused = False
        self._reset_recognizers()
        if is_aec_enabled():
            self._aec.start()
        self._ensure_deepgram_live_started()
        if not self._stop_event.is_set() and self._stream is None:
            self._open_stream()

    def restart_stream(self, device_index: int | None) -> bool:
        """Switch input microphone device and reopen the stream."""
        self.device = device_index
        self._close_stream()
        if self._training_paused:
            return True
        return self._open_stream()

    def trigger_hotkey(self) -> None:
        """Toggle voice capture on Alt+V without stealing window focus."""
        if self._training_paused:
            return
        try:
            self._audio_queue.put_nowait(("hotkey", None))
        except queue.Full:
            pass

    def trigger_dictation_hotkey(self) -> None:
        """Toggle Super-Dictation voice-to-text capture on Alt+X."""
        if self._training_paused:
            return
        try:
            self._audio_queue.put_nowait(("dictation_hotkey", None))
        except queue.Full:
            pass

    def _should_load_oww_wake(self) -> bool:
        return _impl_should_load_oww_wake(self)

    def _should_use_neural_wake(self, wake_engine: str) -> bool:
        return _impl_should_use_neural_wake(self, wake_engine)

    def _ensure_neural_loaded(self, load_wake: bool | None = None) -> None:
        need = self._should_load_oww_wake() if load_wake is None else bool(load_wake)
        with self._model_lock:
            if self._neural is None:
                try:
                    self._neural = NeuralWakeVad(load_wake=need)
                except Exception:
                    self._neural = None
            elif need and not self._neural.wake_ready:
                self._neural.reload(load_wake=True)

    def reload_wake_engine(self) -> None:
        """Reload openWakeWord / Google Live / Deepgram live streamer if settings changed."""
        need = self._should_load_oww_wake()
        if self._neural is not None:
            self._neural.reload(load_wake=need)
        else:
            self._ensure_neural_loaded(load_wake=need)
        self._stop_deepgram_live()
        self._ensure_live_stt_started()

    def reload_voiceprint(self) -> None:
        """Reload stored owner voiceprint profile and warm ONNX extractor in background."""
        self._voiceprint.reload_profile()
        if self._voiceprint.is_enrolled:
            threading.Thread(
                target=self._voiceprint.preload, name="friday-voiceprint-reload", daemon=True
            ).start()

    def get_voiceprint_status(self) -> dict[str, Any]:
        """Return diagnostic snapshot of local speaker verification state."""
        return self._voiceprint.status()

    def _verify_owner_voice(
        self,
        source: str,
        pcm_override: bytes | None = None,
        *,
        threshold_offset: float = 0.0,
        allow_short: bool = False,
    ) -> bool:
        return _impl_verify_owner_voice(
            self, source, pcm_override, threshold_offset=threshold_offset, allow_short=allow_short
        )

    def _decode_pre_roll_local_vosk(self, chunks: list[bytes]) -> str:
        return _impl_decode_pre_roll_local_vosk(self, chunks)

    def _verify_local_vosk_wake(self) -> bool:
        return _impl_verify_local_vosk_wake(self)

    def get_wake_status(self) -> dict[str, Any]:
        """Return live wake-word engine status (tars.onnx / tars_custom.joblib / hey_jarvis)."""
        if self._neural is not None:
            return self._neural.status()
        custom_onnx = find_custom_wake_onnx()
        if custom_onnx is not None:
            return {
                "available": False,
                "vad_ready": False,
                "wake_ready": False,
                "active_model": custom_onnx.name,
                "has_custom_tars": True,
                "custom_path": str(custom_onnx),
            }
        custom_joblib = find_custom_wake_joblib()
        return {
            "available": False,
            "vad_ready": False,
            "wake_ready": False,
            "active_model": f"{custom_joblib.name} (твой голос)" if custom_joblib else "hey_jarvis",
            "has_custom_tars": custom_joblib is not None,
            "custom_path": str(custom_joblib) if custom_joblib else "",
        }

    def _ensure_vosk_loaded(self) -> None:
        self._ensure_neural_loaded(load_wake=None)
        with self._model_lock:
            if self._recognizer is not None:
                return
            if not VOSK_MODEL_DIR.exists():
                self._emit_log(
                    f"[yellow]Модель Vosk не найдена ({VOSK_MODEL_DIR}). "
                    "Голосовая кнопка Alt+V работает, но активация по имени «Пятница» недоступна.[/yellow]"
                )
                return
            try:
                v_mod = _get_vosk()
                self._model = v_mod.Model(to_windows_short_path(VOSK_MODEL_DIR))
                self._recognizer = v_mod.KaldiRecognizer(self._model, SAMPLE_RATE)
                wake_rec = v_mod.KaldiRecognizer(self._model, SAMPLE_RATE, self._build_wake_grammar())
                wake_rec.SetWords(True)
                self._wake_recognizer = wake_rec
            except Exception as exc:
                self._emit_log(f"[yellow]Ошибка загрузки Vosk: {exc}[/yellow]")

    def _open_stream(self) -> bool:
        candidates: list[tuple[int | None, int]] = []
        if self.device is None:
            try:
                comm_stream = WasapiCommunicationsInputStream(callback=self._audio_callback)
                comm_stream.start()
                self._stream = comm_stream  # type: ignore[assignment]
                self._stream_rate = comm_stream.sample_rate
                log_event("MIC", f"wasapi_communications_active sr={self._stream_rate}")
                return True
            except Exception as exc:
                log_event("WARN", f"wasapi_comm_fallback: {exc}")
            wasapi = _resolve_wasapi_default_input()
            if wasapi is not None:
                candidates.append(wasapi)
            candidates.append((None, SAMPLE_RATE))
        else:
            candidates.append((self.device, SAMPLE_RATE))
            try:
                dev = sd.query_devices(self.device)
                native_sr = int(round(float(dev.get("default_samplerate", SAMPLE_RATE))))
                if native_sr > 0 and native_sr != SAMPLE_RATE:
                    candidates.append((self.device, native_sr))
            except Exception:
                pass

        last_exc: Exception | None = None
        for dev_idx, sr in candidates:
            try:
                blk = max(160, int(round(sr * 0.1)))
                self._stream_rate = sr
                self._stream = sd.RawInputStream(
                    samplerate=sr,
                    blocksize=blk,
                    dtype="int16",
                    channels=1,
                    device=dev_idx,
                    callback=self._audio_callback,
                )
                self._stream.start()
                return True
            except Exception as exc:
                last_exc = exc
                self._stream = None

        self._emit_log(
            f"[yellow]Микрофон недоступен ({last_exc}). Проверь устройства командой `/mic`.[/yellow]"
        )
        self._stream = None
        return False

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _audio_callback(
        self,
        indata: bytes,
        _frames: int,
        _time_info: Any,
        _status: Any,
    ) -> None:
        if (
            self._stop_event.is_set()
            or self._training_paused
            or time.monotonic() < self._external_pcm_until
        ):
            return
        try:
            pcm_16k = _downsample_to_16k(bytes(indata), self._stream_rate)
            self._audio_queue.put_nowait(("audio", pcm_16k))
        except queue.Full:
            pass

    def feed_external_pcm(self, pcm_bytes: bytes) -> None:
        """Accept 16 kHz int16 mono PCM from WebRTC browser mic (echo-cancelled stream)."""
        if not pcm_bytes or self._stop_event.is_set() or self._training_paused:
            return
        self._external_pcm_until = time.monotonic() + 1.5
        chunk_bytes = BLOCK_SIZE * 2
        for off in range(0, len(pcm_bytes), chunk_bytes):
            sl = pcm_bytes[off : off + chunk_bytes]
            if len(sl) < 640:
                continue
            if len(sl) < chunk_bytes:
                sl = sl + b"\x00" * (chunk_bytes - len(sl))
            try:
                self._audio_queue.put_nowait(("audio", sl))
            except queue.Full:
                break

    def _is_any_task_active(self) -> bool:
        """Return True if either voice listener dispatch or an external agent/web task is running."""
        if getattr(self, "_busy", False):
            return True
        cb = getattr(self, "is_task_active", None)
        if cb is not None:
            try:
                return bool(cb())
            except Exception:
                return False
        return False

    def _reset_recognizers(self) -> None:
        self._wake_hit_streak = 0
        self._stop_hit_streak = 0
        self._stop_vosk_tail = 0
        if hasattr(self, "_busy_stop_chunks"):
            self._busy_stop_chunks.clear()
        self._busy_stop_speech = 0
        self._busy_stop_sil = 0
        self._pending_wake = None
        self._dg_wake_chunks.clear()
        self._pending_dg_wake_chunks = None
        self._dg_speech_chunks = 0
        self._dg_sil_chunks = 0
        with self._dg_lock:
            self._dg_live_armed = False
            self._dg_stream_tail = 0
            self._dg_pending_parts.clear()
            self._dg_live_latest_cmd = ""
            self._dg_wake_interim_streak = 0
            t_old = self._dg_flush_timer
            self._dg_flush_timer = None
        if t_old is not None:
            try:
                t_old.cancel()
            except Exception:
                pass
        self._dg_agc.reset()
        for st in (self._dg_live, self._google_live, self._gigaam_live):
            if st is not None:
                st.clear_utterance()
        if self._neural is not None:
            self._neural.reset()
        for rec in (self._recognizer, self._wake_recognizer):
            if rec is not None:
                try:
                    rec.Reset()
                except Exception:
                    pass

    def _dispatch_deepgram_wake(self, chunks: list[bytes]) -> None:
        _impl_dispatch_deepgram_wake(self, chunks)

    def _check_dg_arm_timeout(self) -> None:
        _impl_check_dg_arm_timeout(self)

    def _cancel_dg_flush_timer(self) -> None:
        _impl_cancel_dg_flush_timer(self)

    def _flush_pending_dg(self) -> None:
        _impl_flush_pending_dg(self)

    def _dispatch_live_command(self, cmd: str) -> None:
        _impl_dispatch_live_command(self, cmd)

    def _try_local_vosk_wake(
        self,
        chunk: bytes,
        now_mono: float,
        rms: float,
        vad_prob: float | None,
        speech_threshold: float,
        audio_mode: str,
    ) -> str:
        return _impl_try_local_vosk_wake(self, chunk, now_mono, rms, vad_prob, speech_threshold, audio_mode)

    def _arm_live_from_local_wake(self) -> None:
        _impl_arm_live_from_local_wake(self)

    def _on_dg_live_result(self, full_text: str, is_final: bool, speech_final: bool) -> None:
        _impl_on_dg_live_result(self, full_text, is_final, speech_final)

    def _on_dg_utterance_end(self, final_text: str) -> None:
        _impl_on_dg_utterance_end(self, final_text)

    def _feed_recognizer_words(self, chunk: bytes, min_conf: float = 0.78) -> tuple[list[str], list[str]]:
        return _impl_feed_recognizer_words(self, chunk, min_conf=min_conf)

    def _match_confirmed(
        self,
        target_set: set[str],
        final_words: list[str],
        partial_words: list[str],
        is_stop: bool = False,
    ) -> bool:
        return _impl_match_confirmed(self, target_set, final_words, partial_words, is_stop=is_stop)

    def _detect_wake_word(self, chunk: bytes) -> bool:
        final_w, partial_w = self._feed_recognizer_words(chunk, min_conf=0.78)
        return self._match_confirmed(self._wake_words, final_w, partial_w, is_stop=False)

    def _detect_stop_word(self, chunk: bytes) -> bool:
        final_w, partial_w = self._feed_recognizer_words(chunk, min_conf=0.76)
        return self._match_confirmed(STOP_WORDS, final_w, partial_w, is_stop=True)

    def _feed_vosk_stop(
        self,
        chunk: bytes,
        rms: int,
        vad_prob: float | None,
        speech_threshold: float,
        stop_targets: set[str],
        *,
        is_tts_speaking: bool = False,
        audio_mode: str = "speakers",
    ) -> bool:
        return _impl_feed_vosk_stop(
            self,
            chunk,
            rms,
            vad_prob,
            speech_threshold,
            stop_targets,
            is_tts_speaking=is_tts_speaking,
            audio_mode=audio_mode,
        )

    def _dispatch_busy_stop_check(self, chunks: list[bytes]) -> None:
        _impl_dispatch_busy_stop_check(self, chunks)

    def _verify_neural_wake_trigger(self, score: float, _model_name: str = "") -> bool:
        return _impl_verify_neural_wake_trigger(self, score, _model_name)

    def _start_recording(
        self,
        from_wake: bool,
        from_dialog: bool = False,
        from_dictation: bool = False,
    ) -> None:
        _impl_start_recording(self, from_wake, from_dialog=from_dialog, from_dictation=from_dictation)

    def _cancel_recording(self, reason: str) -> None:
        _impl_cancel_recording(self, reason)

    def _transcribe_local_vosk(self, chunks: list[bytes]) -> str:
        return _impl_transcribe_local_vosk(self, chunks)

    def _finalize_recording(self, forced: bool = False) -> None:
        _impl_finalize_recording(self, forced=forced)

    def _trigger_cancel(self) -> None:
        _impl_trigger_cancel(self)

    def _handle_dictation_hotkey(self) -> None:
        if self._recording and self._dictation_mode:
            self._finalize_recording(forced=True)
            return
        if self._busy or self._recording:
            return
        self._start_recording(from_wake=False, from_dictation=True)

    def _handle_hotkey(self) -> None:
        if has_pending_power_action():
            self._trigger_cancel()
            return
        if self.speaker is not None and getattr(self.speaker, "is_speaking", False):
            self._trigger_cancel()
            self._start_recording(from_wake=False)
            return
        if self._is_any_task_active():
            self._trigger_cancel()
            return
        if self._recording:
            self._finalize_recording(forced=True)
        else:
            self._start_recording(from_wake=False)

    def _stream_to_dg_live(
        self,
        chunk: bytes,
        vad_prob: float | None,
        rms: int,
        speech_threshold: float,
        always_stream: bool = False,
        sensitive: bool = False,
    ) -> None:
        _impl_stream_to_dg_live(
            self,
            chunk,
            vad_prob,
            rms,
            speech_threshold,
            always_stream=always_stream,
            sensitive=sensitive,
        )

    def _process_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                kind, payload = self._audio_queue.get(timeout=0.2)
            except queue.Empty:
                self._check_dg_arm_timeout()
                continue

            self._check_dg_arm_timeout()

            if kind == "stop":
                break
            if kind == "hotkey":
                self._handle_hotkey()
                continue
            if kind == "dictation_hotkey":
                self._handle_dictation_hotkey()
                continue
            if kind == "dg_wake":
                if not self._recording and not self._busy:
                    self._start_recording(from_wake=True)
                continue
            if kind != "audio" or self._training_paused:
                continue

            chunk: bytes = payload
            if is_aec_enabled() and self._aec.is_active:
                chunk = self._aec.process_100ms(chunk)
            rms = _calc_rms(chunk)
            vad_chunk = _boost_chunk_for_vad(chunk, self._ambient_rms)
            speech_threshold = max(24.0, min(520.0, self._ambient_rms * 2.1))
            if self.on_audio_level is not None:
                is_att = bool(
                    not self._busy
                    and (self._recording or self._dg_live_armed or self._dialog_until > time.monotonic())
                )
                lvl = (
                    min(1.0, max(0.0, (rms - self._ambient_rms * 1.15) / max(160.0, self._ambient_rms * 5.5)))
                    if (is_att and rms >= max(20.0, self._ambient_rms * 1.15))
                    else 0.0
                )
                if lvl > 0.01 or self._last_emitted_audio_lvl > 0.01:
                    self._last_emitted_audio_lvl = lvl
                    try:
                        self.on_audio_level(lvl)
                    except Exception:
                        pass
            audio_mode = get_audio_mode()
            vad_prob: float | None = (
                self._neural.predict_vad(vad_chunk)
                if (self._neural is not None and self._neural.vad_ready)
                else None
            )

            if not self._recording:
                pending_power = bool(has_pending_power_action())
                wake_engine = get_wake_engine()
                stt_prov = get_stt_provider()
                dg_ready = bool(
                    self.wake_enabled
                    and get_deepgram_api_key()
                    and wake_engine in {"auto", "deepgram"}
                    and stt_prov not in {"groq", "gemini", "google_live", "gigaam"}
                )
                gigaam_wake_ready = bool(
                    self.wake_enabled
                    and stt_prov == "gigaam"
                    and wake_engine in {"auto", "deepgram"}
                    and is_gigaam_installed()
                    and not self.is_gigaam_live_connected
                )
                dg_live_ready = bool(self.wake_enabled and self._active_live_streamer is not None)

                task_active = self._is_any_task_active()
                is_tts_speaking = bool(self.speaker and getattr(self.speaker, "is_speaking", False))
                pending_confirm = get_pending_confirmation() is not None

                if task_active:
                    if dg_live_ready:
                        self._stream_to_dg_live(chunk, vad_prob, rms, speech_threshold, always_stream=True)
                    stop_targets = _POWER_STOP_WORDS if pending_power else STOP_WORDS
                    if (not dg_live_ready or pending_power or not is_tts_speaking) and self._feed_vosk_stop(
                        chunk,
                        rms,
                        vad_prob,
                        speech_threshold,
                        stop_targets,
                        is_tts_speaking=is_tts_speaking,
                        audio_mode=audio_mode,
                    ):
                        self._trigger_cancel()
                        continue
                    if gigaam_wake_ready and not is_tts_speaking and not self._busy_stop_checking:
                        vad_hit = vad_prob is not None and vad_prob >= 0.45 and rms >= max(45.0, self._ambient_rms * 1.4)
                        is_burst = vad_hit or (rms >= max(85.0, speech_threshold * 1.05))
                        if not self._busy_stop_chunks:
                            if is_burst:
                                self._busy_stop_chunks = list(self._pre_roll)[-3:] + [chunk]
                                self._busy_stop_speech = 1
                                self._busy_stop_sil = 0
                        else:
                            self._busy_stop_chunks.append(chunk)
                            if is_burst:
                                self._busy_stop_speech += 1
                                self._busy_stop_sil = 0
                            else:
                                self._busy_stop_sil += 1
                            if self._busy_stop_sil >= 3 or len(self._busy_stop_chunks) >= 16:
                                if self._busy_stop_speech >= 2:
                                    self._dispatch_busy_stop_check(list(self._busy_stop_chunks))
                                self._busy_stop_chunks.clear()
                                self._busy_stop_speech = 0
                                self._busy_stop_sil = 0
                    continue

                sec_since_tts = (
                    float(getattr(self.speaker, "seconds_since_speech", 999.0))
                    if self.speaker is not None
                    else 999.0
                )

                echo_guard_sec = (0.45 if pending_power else 0.70) if audio_mode == "speakers" else 0.2
                if is_tts_speaking or sec_since_tts < echo_guard_sec:
                    if self._dialog_until > 0.0 and self._dialog_window_sec > 0.0:
                        self._dialog_until = time.monotonic() + self._dialog_window_sec
                    if not is_tts_speaking:
                        if (pending_power or pending_confirm) and self._feed_vosk_stop(
                            chunk,
                            rms,
                            vad_prob,
                            speech_threshold,
                            _POWER_STOP_WORDS if pending_power else STOP_WORDS,
                            is_tts_speaking=False,
                            audio_mode=audio_mode,
                        ):
                            self._trigger_cancel()
                            continue
                        self._stop_hit_streak = 0
                        self._wake_hit_streak = 0
                        continue

                    if dg_live_ready:
                        self._stream_to_dg_live(chunk, vad_prob, rms, speech_threshold, always_stream=True)

                    if audio_mode == "headphones":
                        final_w, partial_w = self._feed_recognizer_words(chunk, min_conf=0.76)
                        stop_targets = _POWER_STOP_WORDS if pending_power else STOP_WORDS
                        if self._match_confirmed(stop_targets, final_w, partial_w, is_stop=True):
                            self._trigger_cancel()
                            continue
                        if rms >= speech_threshold * 1.45:
                            self._barge_streak += 1
                            self._pre_roll.append(chunk)
                            if self._barge_streak >= 2:
                                self._start_recording(from_wake=False, from_dialog=True)
                        else:
                            self._barge_streak = 0
                    else:
                        if (not dg_live_ready or pending_power or pending_confirm) and self._feed_vosk_stop(
                            chunk,
                            rms,
                            vad_prob,
                            speech_threshold,
                            _POWER_STOP_WORDS if pending_power else STOP_WORDS,
                            is_tts_speaking=True,
                            audio_mode="speakers",
                        ):
                            self._trigger_cancel()
                            continue
                    continue

                if rms < speech_threshold:
                    clamped = max(5.0, min(600.0, float(rms)))
                    self._ambient_rms = self._ambient_rms * 0.94 + clamped * 0.06

                self._pre_roll.append(chunk)
                self._speaker_ring.append(chunk)

                if pending_power or pending_confirm:
                    stop_targets = _POWER_STOP_WORDS if pending_power else STOP_WORDS
                    if self._feed_vosk_stop(
                        chunk,
                        rms,
                        vad_prob,
                        speech_threshold,
                        stop_targets,
                        is_tts_speaking=False,
                        audio_mode=audio_mode,
                    ):
                        self._trigger_cancel()
                        continue

                now_mono = time.monotonic()
                if not self._dg_live_armed and self._dialog_until > now_mono:
                    if dg_live_ready:
                        self._stream_to_dg_live(
                            chunk,
                            vad_prob,
                            rms,
                            speech_threshold,
                            always_stream=True,
                            sensitive=True,
                        )
                        continue
                    else:
                        needed_streak = 2
                        if vad_prob is not None:
                            speech_hit = (vad_prob >= 0.32) and (rms >= max(24.0, self._ambient_rms * 1.30))
                        else:
                            speech_hit = rms >= max(65.0, speech_threshold)
                        if speech_hit:
                            self._dialog_speech_streak += 1
                            if self._dialog_speech_streak >= needed_streak:
                                log_event("DIALOG_TRIGGER", mode=audio_mode, rms=round(rms, 1))
                                self._start_recording(from_wake=False, from_dialog=True)
                                continue
                        else:
                            self._dialog_speech_streak = 0
                        continue

                if self.wake_enabled:
                    if dg_live_ready:
                        if not self._dg_live_armed and self._dialog_until <= now_mono:
                            vosk_res = self._try_local_vosk_wake(
                                chunk,
                                now_mono,
                                rms,
                                vad_prob,
                                speech_threshold,
                                audio_mode,
                            )
                            if vosk_res == "rejected":
                                continue
                            if vosk_res == "matched":
                                self._arm_live_from_local_wake()
                                self._stream_to_dg_live(
                                    chunk,
                                    vad_prob,
                                    rms,
                                    speech_threshold,
                                    always_stream=True,
                                )
                                continue
                        self._stream_to_dg_live(
                            chunk,
                            vad_prob,
                            rms,
                            speech_threshold,
                            always_stream=False,
                            sensitive=pending_power,
                        )
                    elif dg_ready or gigaam_wake_ready:
                        _impl_process_idle_rest_wake(
                            self,
                            chunk,
                            now_mono,
                            rms,
                            vad_prob,
                            speech_threshold,
                            audio_mode,
                            gigaam_wake_ready,
                        )
                    elif self._should_use_neural_wake(wake_engine):
                        if self._pending_wake is not None:
                            left, p_score, p_model = self._pending_wake
                            left -= 1
                            if left > 0:
                                self._pending_wake = (left, p_score, p_model)
                            else:
                                self._pending_wake = None
                                if self._verify_neural_wake_trigger(p_score, p_model) and self._verify_owner_voice("oww_wake"):
                                    self._start_recording(from_wake=True)
                                else:
                                    self._neural.reset()
                        else:
                            wake_in = chunk if self._neural.is_custom_joblib else vad_chunk
                            triggered, score, model_name = self._neural.predict_wake(
                                wake_in, sensitivity=get_wake_sensitivity()
                            )
                            if triggered:
                                if self._neural.is_custom_joblib and self._model is not None:
                                    self._pending_wake = (3, score, model_name)
                                elif self._verify_owner_voice("oww_wake"):
                                    self._start_recording(from_wake=True)
                                else:
                                    self._neural.reset()
                    elif rms >= max(75.0, speech_threshold * 1.1):
                        if self._detect_wake_word(chunk) and self._verify_owner_voice("vosk_offline"):
                            self._start_recording(from_wake=True)
                    else:
                        self._wake_hit_streak = 0
                continue

            self._rec_chunks.append(chunk)
            self._total_rec_chunks += 1

            if self._recognizer is not None:
                try:
                    self._recognizer.AcceptWaveform(vad_chunk)
                    if self._total_rec_chunks % 2 == 0:
                        partial = (json.loads(self._recognizer.PartialResult() or "{}").get("partial") or "").strip()
                        if partial:
                            self._last_partial_words = partial.lower().split()
                            if self._total_rec_chunks % 3 == 0:
                                prewarm_from_partial_text(partial)
                except Exception:
                    pass

            is_speech = (vad_prob >= 0.45) if (vad_prob is not None) else (rms >= speech_threshold)
            if is_speech:
                self._speech_chunks += 1
                self._silence_chunks = 0
            else:
                self._silence_chunks += 1

            timeout_chunks = 60 if self._dictation_mode else (35 if self._from_wake else 45)
            if self._speech_chunks == 0 and self._total_rec_chunks >= timeout_chunks:
                self._cancel_recording("__IDLE__" if (self._from_wake or self._dictation_mode) else "Тишина — запись отменена")
                continue

            silence_cutoff = 22 if self._dictation_mode else _compute_silence_cutoff(self._speech_chunks, self._last_partial_words)
            if self._speech_chunks >= 2 and self._silence_chunks >= silence_cutoff:
                self._finalize_recording()
                continue

            max_chunks = 450 if self._dictation_mode else 180
            if self._total_rec_chunks >= max_chunks:
                self._finalize_recording()
