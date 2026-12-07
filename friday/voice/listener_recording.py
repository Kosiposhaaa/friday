"""Recording lifecycle, local Vosk transcription, and cancel handling for VoiceListener."""

from __future__ import annotations

import json
import threading
from typing import Any

from friday.voice.audio_utils import (
    BLOCK_SIZE,
    SAMPLE_RATE,
    _is_power_cancel_text,
    _normalize_pcm_for_stt,
    is_pure_stop_command,
)


def start_recording(
    listener: Any,
    from_wake: bool,
    from_dialog: bool = False,
    from_dictation: bool = False,
) -> None:
    """Begin audio capture for wake command, follow-up dialog, hotkey, or dictation."""
    import friday.voice.listener as _vl

    if listener.speaker is not None and getattr(listener.speaker, "is_speaking", False):
        listener.speaker.stop()

    _vl.duck_audio()
    listener._recording = True
    listener._from_wake = from_wake or from_dialog
    listener._from_dialog = bool(from_dialog)
    listener._dictation_mode = bool(from_dictation)
    listener._speech_chunks = 0
    listener._silence_chunks = 0
    listener._total_rec_chunks = 0
    listener._last_partial_words = []
    listener._dialog_speech_streak = 0
    listener._barge_streak = 0

    if from_wake or from_dialog:
        listener._rec_chunks = list(listener._pre_roll)
        if from_wake:
            _vl._play_chime_async("wake")
        listener._emit_status("🎙 Слушаю...")
    elif from_dictation:
        listener._rec_chunks = []
        _vl._play_chime_async("wake")
        listener._emit_status("✍ Диктовка... (повторно — вставить)")
    else:
        listener._rec_chunks = []
        _vl._play_chime_async("wake")
        listener._emit_status("🎙 Слушаю... (Alt+V — отправить)")

    listener._pre_roll.clear()
    listener._reset_recognizers()


def cancel_recording(listener: Any, reason: str) -> None:
    """Abort an in-progress utterance recording without dispatching."""
    import friday.voice.listener as _vl

    listener._recording = False
    listener._from_dialog = False
    listener._dictation_mode = False
    listener._rec_chunks.clear()
    listener._pre_roll.clear()
    listener._last_partial_words = []
    _vl.restore_audio()
    listener._reset_recognizers()
    listener._emit_status(reason)


def transcribe_local_vosk(listener: Any, chunks: list[bytes]) -> str:
    """Decode audio chunks locally with Vosk in ~20 ms and strip leading wake words."""
    import friday.voice.listener as _vl

    if listener._model is None or not chunks:
        return ""
    try:
        rec = _vl._get_vosk().KaldiRecognizer(listener._model, SAMPLE_RATE)
        norm_pcm = _normalize_pcm_for_stt(chunks)
        parts: list[str] = []
        step = BLOCK_SIZE * 2 * 4
        for off in range(0, len(norm_pcm), step):
            if rec.AcceptWaveform(norm_pcm[off : off + step]):
                t_txt = (json.loads(rec.Result() or "{}").get("text") or "").strip()
                if t_txt:
                    parts.append(t_txt)
        tail = (json.loads(rec.FinalResult() or "{}").get("text") or "").strip()
        if tail:
            parts.append(tail)
        words = " ".join(parts).strip().split()
        while words and words[0].lower() in listener._wake_words:
            words.pop(0)
        return " ".join(words).strip()
    except Exception:
        return ""


def finalize_recording(listener: Any, forced: bool = False) -> None:
    """Stop active capture, check instant cancel words, and dispatch WAV to dictation or utterance handler."""
    import friday.voice.listener as _vl

    chunks = list(listener._rec_chunks)
    speech = listener._speech_chunks
    was_dictation = listener._dictation_mode
    was_from_dialog = bool(getattr(listener, "_from_dialog", False))

    listener._recording = False
    listener._from_dialog = False
    listener._dictation_mode = False
    listener._rec_chunks.clear()
    listener._pre_roll.clear()
    listener._last_partial_words = []
    _vl.restore_audio()
    listener._reset_recognizers()

    if not chunks or (not forced and speech < 2 and len(chunks) < 5):
        listener._emit_status("__IDLE__")
        return

    if was_dictation:
        listener._emit_log(f"[dim]✍ Диктовка ({len(chunks) * 0.1:.1f}с, реч.чанков={speech})[/dim]")
        _vl._play_chime_async("done")
        wav_bytes = _vl._pcm_to_wav(chunks)
        listener._busy = True
        listener._emit_status("✍ Вставляю текст...")

        def _dispatch_dictation() -> None:
            try:
                if listener.on_dictation is not None:
                    listener.on_dictation(wav_bytes)
            finally:
                listener._busy = False
                if listener._recognizer is not None:
                    try:
                        listener._recognizer.Reset()
                    except Exception:
                        pass

        threading.Thread(target=_dispatch_dictation, name="friday-dictation-dispatch", daemon=True).start()
        return

    listener.last_local_transcript = listener._transcribe_local_vosk(chunks)
    spk = getattr(listener, "speaker", None)
    is_tts_speaking = bool(spk and getattr(spk, "is_speaking", False))
    if _vl.has_pending_power_action() and _is_power_cancel_text(listener.last_local_transcript):
        listener._trigger_cancel()
        return
    local_words = [w.lower() for w in listener.last_local_transcript.split()]
    if is_pure_stop_command(listener.last_local_transcript, getattr(listener, "_wake_words", set())) and (
        is_tts_speaking
        or listener._is_any_task_active()
        or _vl.has_pending_power_action()
        or _vl.get_pending_confirmation() is not None
        or any(w in {"отмена", "отмени", "отменить", "отменяй", "отбой", "cancel"} for w in local_words)
        or "не надо" in listener.last_local_transcript.lower()
    ):
        listener._trigger_cancel()
        return

    if was_from_dialog:
        if not listener._verify_owner_voice(
            "dialog_rec",
            pcm_override=b"".join(chunks),
            threshold_offset=-0.04,
        ):
            listener._emit_status("__IDLE__")
            return

    listener._emit_log(f"[dim]🎙 Запись ({len(chunks) * 0.1:.1f}с, реч.чанков={speech})[/dim]")

    _vl._play_chime_async("done")
    wav_bytes = _vl._pcm_to_wav(chunks)
    listener._busy = True
    my_gen = int(getattr(listener, "_turn_gen", 0))
    listener._emit_status("⚡ Думаю...")

    def _dispatch() -> None:
        try:
            listener.on_utterance(wav_bytes)
        finally:
            if int(getattr(listener, "_turn_gen", 0)) == my_gen:
                listener._busy = False
                listener.open_dialog_window()
            if listener._recognizer is not None:
                try:
                    listener._recognizer.Reset()
                except Exception:
                    pass

    threading.Thread(target=_dispatch, name="friday-voice-dispatch", daemon=True).start()


def trigger_cancel(listener: Any) -> None:
    """Immediately halt TTS speech, active recording, and any running agent turn."""
    import friday.voice.listener as _vl

    listener._turn_gen = int(getattr(listener, "_turn_gen", 0)) + 1
    listener._busy = False
    listener._from_dialog = False
    if hasattr(listener, "suppress_dialog_window"):
        listener.suppress_dialog_window(3.0)
    else:
        listener.close_dialog_window()
    listener._cancel_dg_flush_timer()
    if getattr(listener, "_recording", False):
        listener._recording = False
        listener._dictation_mode = False
        if hasattr(listener, "_rec_chunks"):
            listener._rec_chunks.clear()
        if hasattr(listener, "_pre_roll"):
            listener._pre_roll.clear()
        listener._last_partial_words = []
        _vl.restore_audio()
    spk = getattr(listener, "speaker", None)
    if spk is not None:
        try:
            spk.stop()
        except Exception:
            pass
    cancel_cb = getattr(listener, "on_cancel", None)
    if cancel_cb is not None:
        try:
            cancel_cb()
        except Exception:
            pass
    if hasattr(listener, "suppress_dialog_window"):
        listener.suppress_dialog_window(3.0)
    else:
        listener.close_dialog_window()
    listener._emit_status("__IDLE__")
    listener._reset_recognizers()
