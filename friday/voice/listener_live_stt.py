"""Live streaming STT (Deepgram Live / Google Live) and VAD-gated wake helpers."""

from __future__ import annotations

import gc
import queue
import re
import threading
import time
from typing import Any

from friday.core.confirm_gate import try_resolve_voice_confirmation
from friday.i18n import t
from friday.logger import log_event
from friday.voice.audio_utils import (
    _INSTANT_SHORT_WORDS,
    _POWER_STOP_WORDS,
    STOP_WORDS,
    _is_power_cancel_text,
    _looks_unfinished_live,
    _find_stop_word_in_text,
    is_pure_stop_command,
)
from friday.voice.deepgram_stt import (
    DeepgramLiveStreamer,
    extract_wake_command,
    has_attention_prefix,
)
from friday.voice.gigaam_streaming import GigaamLiveStreamer, is_gigaam_streaming_installed
from friday.voice.google_live_stt import GoogleLiveStreamer


def _norm_live_dedup(text: str) -> str:
    """Normalize live transcript snippet for deduplication and short-word checks."""
    return re.sub(r"[\s.,!?:;…\"'«»()]+", " ", (text or "").strip().lower()).strip()


def _append_dedup(parts: list[str], cmd: str) -> list[str]:
    """Append cmd to parts only when its normalized form does not repeat parts[-1]."""
    c = (cmd or "").strip()
    if not c:
        return list(parts)
    if parts and _norm_live_dedup(parts[-1]) == _norm_live_dedup(c):
        return list(parts)
    return [*parts, c]


def _stop_other_streamers(listener: Any, *, keep: str = "") -> None:
    mapping = {
        "deepgram": getattr(listener, "_dg_live", None),
        "google_live": getattr(listener, "_google_live", None),
        "gigaam": getattr(listener, "_gigaam_live", None),
    }
    for name, streamer in mapping.items():
        if name == keep or streamer is None:
            continue
        try:
            streamer.stop()
        except Exception:
            pass


def stop_deepgram_live(listener: Any) -> None:
    """Stop active live streaming STT connections and clear pending timers/buffers."""
    _stop_other_streamers(listener)
    with listener._dg_lock:
        listener._dg_live_armed = False
        listener._dg_stream_tail = 0
        listener._dg_pending_parts.clear()
        listener._dg_live_latest_cmd = ""
        listener._dg_wake_interim_streak = 0
        t_old = listener._dg_flush_timer
        listener._dg_flush_timer = None
    if t_old is not None:
        try:
            t_old.cancel()
        except Exception:
            pass
    listener._dg_agc.reset()


def resolve_live_stt_target() -> str:
    """Return active streaming wake/STT target ('google_live', 'deepgram', 'gigaam', or 'none')."""
    import friday.voice.listener as _vl

    stt_prov = _vl.get_stt_provider()
    wake_eng = _vl.get_wake_engine()
    has_dg = bool(_vl.get_deepgram_api_key())
    has_gvoice = bool(_vl.get_voice_api_key().strip())
    has_gigaam_stream = bool(is_gigaam_streaming_installed())

    if wake_eng == "google_live" or (stt_prov == "google_live" and wake_eng in {"auto", "google_live"}):
        if has_gvoice:
            return "google_live"
        if has_dg and wake_eng == "auto":
            return "deepgram"
        return "none"
    if wake_eng == "gigaam":
        return "gigaam" if has_gigaam_stream else "none"
    if wake_eng == "deepgram":
        return "deepgram" if has_dg else "none"
    if wake_eng == "auto":
        if stt_prov == "gigaam":
            return "gigaam" if has_gigaam_stream else "none"
        if stt_prov in {"groq", "gemini"}:
            return "none"
        if stt_prov == "deepgram":
            return "deepgram" if has_dg else ("gigaam" if has_gigaam_stream else ("google_live" if has_gvoice else "none"))
        return "deepgram" if has_dg else ("gigaam" if has_gigaam_stream else ("google_live" if has_gvoice else "none"))
    return "none"


def ensure_live_stt_started(listener: Any) -> None:
    """Start the appropriate live STT streamer or fall back to local Vosk."""
    if not listener.wake_enabled or listener._training_paused or listener._stop_event.is_set():
        stop_deepgram_live(listener)
        return

    target = resolve_live_stt_target()

    if target != "none":
        if getattr(listener, "_model", None) is not None:
            lock = getattr(listener, "_model_lock", None)
            if lock is not None:
                with lock:
                    listener._model = None
                    listener._recognizer = None
                    listener._wake_recognizer = None
            else:
                listener._model = None
                listener._recognizer = None
                listener._wake_recognizer = None
            gc.collect()
    elif hasattr(listener, "_ensure_vosk_loaded"):
        threading.Thread(
            target=listener._ensure_vosk_loaded,
            name="friday-vosk-loader",
            daemon=True,
        ).start()

    if target == "google_live":
        _stop_other_streamers(listener, keep="google_live")
        if listener._google_live is None:
            listener._google_live = GoogleLiveStreamer(
                on_live_result=listener._on_dg_live_result,
                on_utterance_end=listener._on_dg_utterance_end,
                on_log=listener.on_log,
            )
        listener._google_live.start(keywords=list(listener._wake_words))
    elif target == "deepgram":
        _stop_other_streamers(listener, keep="deepgram")
        if listener._dg_live is None:
            listener._dg_live = DeepgramLiveStreamer(
                on_live_result=listener._on_dg_live_result,
                on_utterance_end=listener._on_dg_utterance_end,
                on_log=listener.on_log,
            )
        listener._dg_live.start(keywords=list(listener._wake_words))
    elif target == "gigaam":
        _stop_other_streamers(listener, keep="gigaam")
        if getattr(listener, "_gigaam_live", None) is None:
            listener._gigaam_live = GigaamLiveStreamer(
                on_live_result=listener._on_dg_live_result,
                on_utterance_end=listener._on_dg_utterance_end,
                on_log=listener.on_log,
            )
        listener._gigaam_live.start(keywords=list(listener._wake_words))
    else:
        stop_deepgram_live(listener)


def dispatch_deepgram_wake(listener: Any, chunks: list[bytes]) -> None:
    """Verify VAD-gated idle speech via GigaAM (if active) or Deepgram REST and run 1-breath commands."""
    import friday.voice.listener as _vl

    if not chunks:
        return
    listener._dg_checking = True
    wav_bytes = _vl._pcm_to_wav(chunks)
    use_gigaam = _vl.get_stt_provider() == "gigaam" and _vl.is_gigaam_installed()

    def _worker() -> None:
        try:
            txt = (
                _vl.gigaam_transcribe_wav(wav_bytes)
                if use_gigaam
                else _vl.deepgram_transcribe_wav(wav_bytes, keywords=list(listener._wake_words))
            )
            if not txt:
                return
            if _vl.has_pending_power_action() and _is_power_cancel_text(txt):
                listener._trigger_cancel()
                return
            spk = getattr(listener, "speaker", None)
            is_tts_speaking = bool(spk and getattr(spk, "is_speaking", False))
            wake_w = getattr(listener, "_wake_words", set())
            if (
                listener._is_any_task_active()
                or is_tts_speaking
                or _vl.get_pending_confirmation() is not None
            ) and is_pure_stop_command(txt, wake_w):
                listener._trigger_cancel()
                return
            matched, cmd = extract_wake_command(txt, wake_w)
            if not matched:
                return
            if (
                cmd
                and is_pure_stop_command(cmd, wake_w)
                and (
                    listener._is_any_task_active()
                    or is_tts_speaking
                    or _vl.has_pending_power_action()
                    or _vl.get_pending_confirmation() is not None
                )
            ):
                listener._trigger_cancel()
                return
            vp_source = "gigaam_wake" if use_gigaam else "dg_rest"
            if not listener._verify_owner_voice(vp_source, pcm_override=b"".join(chunks)):
                return
            log_event("WAKE_OK", vp_source, text=txt[:80])
            if matched and cmd and len(cmd) >= 4 and not _looks_unfinished_live(cmd) and listener.on_direct_text is not None:
                if listener._recording or listener._busy:
                    return
                listener._busy = True
                my_gen = int(getattr(listener, "_turn_gen", 0))
                _vl._play_chime_async("done")
                listener._emit_status("⚡ Думаю...")
                try:
                    listener.on_direct_text(cmd)
                finally:
                    if int(getattr(listener, "_turn_gen", 0)) == my_gen:
                        listener._busy = False
                        listener.open_dialog_window()
            else:
                try:
                    listener._audio_queue.put_nowait(("dg_wake", None))
                except queue.Full:
                    pass
        finally:
            listener._dg_checking = False

    threading.Thread(
        target=_worker,
        name="friday-gigaam-wake" if use_gigaam else "friday-dg-wake",
        daemon=True,
    ).start()


def check_dg_arm_timeout(listener: Any) -> None:
    """Disarm live STT streaming window when idle timeout expires."""
    import friday.voice.listener as _vl

    expired = False
    t_old: threading.Timer | None = None
    with listener._dg_lock:
        if listener._dg_live_armed and time.monotonic() >= listener._dg_armed_until and not listener._dg_pending_parts:
            listener._dg_live_armed = False
            listener._dg_stream_tail = 0
            t_old = listener._dg_flush_timer
            listener._dg_flush_timer = None
            expired = True
    if t_old is not None:
        try:
            t_old.cancel()
        except Exception:
            pass
    if expired:
        if listener._dg_live is not None:
            listener._dg_live.clear_utterance()
        if listener._google_live is not None:
            listener._google_live.clear_utterance()
        _vl.restore_audio()
        listener._emit_status("__IDLE__")


def cancel_dg_flush_timer(listener: Any) -> None:
    """Cancel any scheduled live-transcript flush timer."""
    with listener._dg_lock:
        t_old = listener._dg_flush_timer
        listener._dg_flush_timer = None
    if t_old is not None:
        try:
            t_old.cancel()
        except Exception:
            pass


def flush_pending_dg(listener: Any) -> None:
    """Flush buffered live transcript fragments once user finishes speaking."""
    cmd = ""
    with listener._dg_lock:
        listener._dg_flush_timer = None
        if listener._dg_pending_parts:
            cmd = " ".join(listener._dg_pending_parts).strip()
            listener._dg_pending_parts.clear()
            listener._dg_live_latest_cmd = ""
        elif listener._dg_live_latest_cmd:
            cmd = listener._dg_live_latest_cmd
            listener._dg_live_latest_cmd = ""
    if len(cmd) >= 2:
        dispatch_live_command(listener, cmd)
    else:
        with listener._dg_lock:
            listener._dg_live_armed = False
        listener._emit_status("__IDLE__")


def dispatch_live_command(listener: Any, cmd: str) -> None:
    """Dispatch completed live transcript command onto worker thread."""
    import friday.voice.listener as _vl

    cancel_dg_flush_timer(listener)
    clean_cmd = (cmd or "").strip()
    if len(clean_cmd) < 2 or listener.on_direct_text is None:
        return
    with listener._dg_lock:
        if listener._busy or listener._recording:
            return
        listener._dg_live_armed = False
        listener._dg_stream_tail = 0
        listener._dg_pending_parts.clear()
        listener._dg_live_latest_cmd = ""
        listener._dg_last_speech_ts = 0.0
        listener._dg_last_text = ""
        listener._dg_wake_interim_streak = 0
        listener._busy = True
        my_gen = int(getattr(listener, "_turn_gen", 0))
    for st in (
        getattr(listener, "_dg_live", None),
        getattr(listener, "_google_live", None),
        getattr(listener, "_gigaam_live", None),
    ):
        if st is not None:
            st.clear_utterance()
    _vl.restore_audio()
    _vl._play_chime_async("done")
    listener._emit_status("⚡ Думаю...")

    def _run() -> None:
        try:
            listener.on_direct_text(clean_cmd)
        finally:
            if int(getattr(listener, "_turn_gen", 0)) == my_gen:
                listener._busy = False

    threading.Thread(target=_run, name="friday-dg-dispatch", daemon=True).start()


def on_dg_live_result(listener: Any, full_text: str, is_final: bool, speech_final: bool) -> None:
    """Handle interim/final transcript callbacks from live streaming STT."""
    import friday.voice.listener as _vl

    if listener._recording or listener._training_paused:
        return
    pending_power = bool(_vl.has_pending_power_action())
    audio_mode = _vl.get_audio_mode()
    is_tts_speaking = bool(listener.speaker and getattr(listener.speaker, "is_speaking", False))
    sec_since_tts = (
        float(getattr(listener.speaker, "seconds_since_speech", 999.0))
        if listener.speaker is not None
        else 999.0
    )
    spoken_low = str(getattr(listener.speaker, "recent_spoken_text", "") or "").lower()

    if pending_power and _is_power_cancel_text(full_text):
        hit_pwr = _find_stop_word_in_text(full_text, _POWER_STOP_WORDS | {"подожди", "cancel"})
        is_echo = bool(
            audio_mode == "speakers"
            and (is_tts_speaking or sec_since_tts < 0.45)
            and hit_pwr
            and hit_pwr in spoken_low
        )
        if not is_echo:
            listener._trigger_cancel()
            return

    if listener._is_any_task_active() or is_tts_speaking or _vl.get_pending_confirmation() is not None:
        if is_final or speech_final:
            words_in = [w.strip(".,!?:;\"'«»").lower() for w in (full_text or "").split() if w.strip(".,!?:;\"'«»")]
            if 1 <= len(words_in) <= 3:
                hit_stop = _find_stop_word_in_text(full_text, STOP_WORDS)
                if not hit_stop and is_pure_stop_command(full_text, getattr(listener, "_wake_words", set())):
                    hit_stop = words_in[-1]
                if hit_stop:
                    is_echo = bool(
                        audio_mode == "speakers"
                        and (is_tts_speaking or sec_since_tts < 0.70)
                        and hit_stop in spoken_low
                    )
                    if not is_echo:
                        listener._trigger_cancel()
                        return
        if _vl.get_pending_confirmation() is not None and (is_final or speech_final):
            too_close_tts = audio_mode == "speakers" and (is_tts_speaking or sec_since_tts < 0.45)
            if not too_close_tts:
                vc = try_resolve_voice_confirmation(full_text)
                if vc is not None:
                    log_event("CONFIRM_VOICE", text=full_text[:60], approved=bool(vc.get("approved")))
                    with listener._dg_lock:
                        listener._dg_live_armed = False
                        listener._dg_pending_parts.clear()
                        listener._dg_live_latest_cmd = ""
                    return

    if listener._busy:
        return
    echo_guard = 0.45 if pending_power else (0.55 if listener._dialog_until > time.monotonic() else 0.70)
    if audio_mode == "speakers" and (is_tts_speaking or sec_since_tts < echo_guard):
        return

    now = time.monotonic()
    expired_armed = False
    with listener._dg_lock:
        if (
            listener._dg_live_armed
            and now >= listener._dg_armed_until
            and not listener._dg_pending_parts
            and not listener._dg_live_latest_cmd
        ):
            listener._dg_live_armed = False
            listener._dg_wake_interim_streak = 0
            expired_armed = True
        was_armed = listener._dg_live_armed
    if expired_armed:
        _vl.restore_audio()
        listener._emit_status("__IDLE__")

    if not was_armed:
        if listener._dialog_until > now:
            clean_t = (full_text or "").strip()
            if len(re.sub(r"[^а-яёa-z0-9]", "", clean_t.lower())) < 2:
                return
            if audio_mode == "speakers" and (
                sec_since_tts < 0.55 or (spoken_low and clean_t.lower() in spoken_low)
            ):
                return
            if audio_mode == "speakers" and not listener._verify_owner_voice(
                "dg_dialog", threshold_offset=-0.06, allow_short=True
            ):
                return
            with listener._dg_lock:
                listener._dialog_until = 0.0
                listener._dg_live_armed = True
                listener._dg_armed_until = time.monotonic() + 8.0
                listener._dg_wake_interim_streak = 0
            _vl.duck_audio()
            matched_dw, cmd_dw = extract_wake_command(clean_t, listener._wake_words)
            cmd = cmd_dw if matched_dw else clean_t
            listener._emit_status(f"🎙 {cmd}..." if cmd else f"🎙 {t('island.listening')}...")
        else:
            matched, cmd_from_wake = extract_wake_command(
                full_text,
                listener._wake_words,
                require_start=True,
            )
            if not matched and (is_final or speech_final) and len((full_text or "").split()) <= 4:
                matched, cmd_from_wake = extract_wake_command(
                    full_text,
                    listener._wake_words,
                    require_start=False,
                )
            if not matched:
                if (is_final or speech_final) and len((full_text or "").split()) >= 2:
                    listener._last_idle_speech_ts = now
                listener._dg_wake_interim_streak = 0
                return
            if (now - listener._last_idle_speech_ts) < 0.35 and not has_attention_prefix(full_text):
                listener._last_idle_speech_ts = now
                listener._dg_wake_interim_streak = 0
                return
            if not (is_final or speech_final):
                listener._dg_wake_interim_streak += 1
                if listener._dg_wake_interim_streak < 2:
                    return
            listener._dg_wake_interim_streak = 0
            if not listener._verify_owner_voice("dg_live", allow_short=True):
                return
            log_event("WAKE_OK", "dg_live", text=(full_text or "")[:60])
            if listener.speaker is not None and getattr(listener.speaker, "is_speaking", False):
                listener.speaker.stop()
            _vl.duck_audio()
            _vl._play_chime_async("wake")
            with listener._dg_lock:
                listener._dg_live_armed = True
                listener._dg_armed_until = time.monotonic() + 8.0
            listener._emit_status(f"🎙 {t('island.listening')}...")
            cmd = cmd_from_wake
    else:
        matched, cmd_from_wake = extract_wake_command(full_text, listener._wake_words)
        cmd = cmd_from_wake if matched else (full_text or "").strip()

    with listener._dg_lock:
        listener._dg_armed_until = time.monotonic() + 8.0
        combined = " ".join(_append_dedup(listener._dg_pending_parts, cmd)).strip()
        text_grew = bool(combined) and combined != listener._dg_last_text
        has_pending_cmd = bool(listener._dg_live_latest_cmd or listener._dg_pending_parts)
        if is_final or speech_final or text_grew:
            listener._dg_last_speech_ts = time.monotonic()
            listener._dg_last_text = combined

    if is_final or speech_final or text_grew:
        cancel_dg_flush_timer(listener)

    if (not is_final and not speech_final) and text_grew and has_pending_cmd:
        with listener._dg_lock:
            listener._dg_live_latest_cmd = combined or listener._dg_live_latest_cmd
            timer = threading.Timer(2.0, listener._flush_pending_dg)
            timer.daemon = True
            listener._dg_flush_timer = timer
            timer.start()
        listener._emit_status(f"🎙 {combined}...")
        return

    norm_combined = _norm_live_dedup(combined)
    if speech_final:
        with listener._dg_lock:
            listener._dg_live_latest_cmd = ""
        if not combined:
            with listener._dg_lock:
                listener._dg_armed_until = time.monotonic() + 7.5
            listener._emit_status("🎙 Слушаю...")
            return
        if norm_combined in _INSTANT_SHORT_WORDS:
            with listener._dg_lock:
                listener._dg_pending_parts.clear()
            dispatch_live_command(listener, combined)
            return
        if _looks_unfinished_live(combined):
            with listener._dg_lock:
                listener._dg_pending_parts = _append_dedup(listener._dg_pending_parts, cmd)
                listener._dg_armed_until = time.monotonic() + 8.0
                timer = threading.Timer(1.8, listener._flush_pending_dg)
                timer.daemon = True
                listener._dg_flush_timer = timer
                timer.start()
            listener._emit_status(f"🎙 {combined}...")
            return
        if len(combined) >= 2:
            word_cnt = len(combined.split())
            if word_cnt <= 3:
                wait_sec = 0.35
            elif word_cnt <= 8:
                wait_sec = 0.55
            else:
                wait_sec = 0.85
            with listener._dg_lock:
                listener._dg_pending_parts = _append_dedup(listener._dg_pending_parts, cmd)
                listener._dg_live_latest_cmd = " ".join(listener._dg_pending_parts).strip() or combined
                listener._dg_armed_until = time.monotonic() + 8.0
                timer = threading.Timer(wait_sec, listener._flush_pending_dg)
                timer.daemon = True
                listener._dg_flush_timer = timer
                timer.start()
            listener._emit_status(f"🎙 {combined}...")
        else:
            with listener._dg_lock:
                listener._dg_armed_until = time.monotonic() + 6.5
            listener._emit_status("🎙 Слушаю...")
    elif is_final and len(combined) >= 2:
        if not _looks_unfinished_live(combined) and norm_combined in _INSTANT_SHORT_WORDS:
            dispatch_live_command(listener, combined)
            return
        wait_sec = 2.0 if _looks_unfinished_live(combined) else 1.4
        with listener._dg_lock:
            listener._dg_live_latest_cmd = combined
            listener._dg_armed_until = time.monotonic() + 8.0
            timer = threading.Timer(wait_sec, listener._flush_pending_dg)
            timer.daemon = True
            listener._dg_flush_timer = timer
            timer.start()
        listener._emit_status(f"🎙 {combined}...")
    else:
        listener._emit_status(f"🎙 {combined}" if combined else "🎙 Слушаю...")


def on_dg_utterance_end(listener: Any, final_text: str) -> None:
    """Finalize and dispatch queued live command on streamer UtteranceEnd signal."""
    if listener._busy or listener._recording or listener._training_paused:
        return
    with listener._dg_lock:
        is_armed = listener._dg_live_armed and time.monotonic() < listener._dg_armed_until
        pending = list(listener._dg_pending_parts)
    if not is_armed and not pending:
        return
    matched, cmd_from_wake = extract_wake_command(final_text, listener._wake_words)
    cmd = cmd_from_wake if matched else (final_text or "").strip()
    combined = " ".join(_append_dedup(pending, cmd)).strip()
    if len(combined) >= 2:
        word_cnt = len(combined.split())
        if word_cnt <= 3 and not _looks_unfinished_live(combined):
            dispatch_live_command(listener, combined)
        else:
            cancel_dg_flush_timer(listener)
            with listener._dg_lock:
                listener._dg_live_latest_cmd = combined
                listener._dg_armed_until = time.monotonic() + 8.0
                timer = threading.Timer(0.65, listener._flush_pending_dg)
                timer.daemon = True
                listener._dg_flush_timer = timer
                timer.start()
            listener._emit_status(f"🎙 {combined}...")
    else:
        with listener._dg_lock:
            listener._dg_armed_until = time.monotonic() + 5.5
        listener._emit_status("🎙 Слушаю...")


def stream_to_dg_live(
    listener: Any,
    chunk: bytes,
    vad_prob: float | None,
    rms: int,
    speech_threshold: float,
    always_stream: bool = False,
    sensitive: bool = False,
) -> None:
    """Stream AGC-boosted 16 kHz PCM chunks to active live streamer (Google Live or Deepgram Live)."""
    streamer = listener._active_live_streamer
    if streamer is None:
        return
    if always_stream:
        if listener._dg_stream_tail <= 0:
            listener._dg_agc.prime_from_chunk(chunk, listener._ambient_rms)
            for pre_c in list(listener._pre_roll)[-4:]:
                streamer.send_audio(listener._dg_agc.process(pre_c, listener._ambient_rms))
            listener._dg_stream_tail = 12
        streamer.send_audio(listener._dg_agc.process(chunk, listener._ambient_rms))
        return

    vad_thr = 0.18 if sensitive else 0.22
    rms_thr = max(16.0, speech_threshold * 0.70) if sensitive else max(22.0, speech_threshold * 0.85)
    is_idle_speech = (vad_prob >= vad_thr) if (vad_prob is not None) else (rms >= rms_thr)
    if is_idle_speech:
        if listener._dg_stream_tail <= 0:
            listener._dg_agc.prime_from_chunk(chunk, listener._ambient_rms)
            for pre_c in list(listener._pre_roll)[-9:-1]:
                streamer.send_audio(listener._dg_agc.process(pre_c, listener._ambient_rms))
        streamer.send_audio(listener._dg_agc.process(chunk, listener._ambient_rms))
        listener._dg_stream_tail = 26
    elif listener._dg_stream_tail > 0 or listener._dg_live_armed or listener._dg_pending_parts:
        streamer.send_audio(listener._dg_agc.process(chunk, listener._ambient_rms))
        if listener._dg_stream_tail > 0:
            listener._dg_stream_tail -= 1
