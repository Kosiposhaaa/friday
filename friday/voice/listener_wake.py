"""Wake-word verification, offline Vosk grammar matching, owner voiceprint, and stop-word detection."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from friday.i18n import t
from friday.logger import log_event
from friday.voice.audio_utils import (
    BLOCK_SIZE,
    SAMPLE_RATE,
    STOP_WORDS,
    _COMMON_RU_STOP_WORDS,
    _TARS_VOSK_PHONETIC_ALIASES,
    _edit_distance_le1,
    _filter_for_wake,
    _find_stop_word_in_text,
    _normalize_pcm_for_stt,
    is_pure_stop_command,
)
from friday.voice.deepgram_stt import _OBLIQUE_FRIDAY


def build_wake_grammar(listener: Any) -> str:
    """Build restricted JSON vocabulary for Vosk wake-word and stop-word recognition."""
    distractors = (
        "да", "нет", "ну", "вот", "как", "что", "это", "так",
        "просто", "короче", "ладно", "привет", "спасибо", "хорошо",
        "чтобы", "тоже", "пятницу", "пятнице", "пятницы", "пятки",
        "пьяница", "пятнадцать", "пятьдесят", "понятно", "принципе",
        "практически", "пожалуйста", "потом", "потому", "сегодня",
        "сейчас", "смотри", "слушай", "давай", "значит", "работа",
        "проблема", "программа", "память", "прямо",
        "разница", "задница", "пятно", "пять", "[unk]",
    )
    clean_wakes = {
        w
        for w in listener._wake_words
        if w not in _OBLIQUE_FRIDAY and any("а" <= ch <= "я" or ch == "ё" for ch in w)
    }
    raw_words = {*clean_wakes, *STOP_WORDS, "отмени", "отбой", "стой", *distractors}
    words = sorted(
        w
        for w in raw_words
        if w == "[unk]" or any("а" <= ch <= "я" or ch == "ё" for ch in w)
    )
    return json.dumps(words, ensure_ascii=False)


def verify_owner_voice(
    listener: Any,
    source: str,
    pcm_override: bytes | None = None,
    *,
    threshold_offset: float = 0.0,
    allow_short: bool = False,
) -> bool:
    """Gate wake triggers against stored owner voiceprint; fail-open when unenrolled."""
    import friday.voice.listener as _vl

    if not _vl.is_voiceprint_enabled() or not listener._voiceprint.is_enrolled:
        return True
    if pcm_override is None and not listener._speaker_ring:
        return True
    pcm = pcm_override if pcm_override is not None else b"".join(listener._speaker_ring)
    thr = max(0.30, min(0.85, _vl.get_voiceprint_threshold() + threshold_offset))
    matched, score, reason = listener._voiceprint.verify_pcm(pcm, threshold=thr)
    if not matched and reason == "too_short" and pcm_override is not None and listener._speaker_ring:
        ring_pcm = b"".join(listener._speaker_ring)
        matched, score, reason = listener._voiceprint.verify_pcm(ring_pcm, threshold=thr)
    if reason == "too_short" and allow_short:
        return True
    if matched:
        log_event("WAKE_VP_OK", source, score=round(score, 3), thr=round(thr, 3), reason=reason)
        return True
    log_event("WAKE_VP_REJECT", source, score=round(score, 3), thr=round(thr, 3), reason=reason)
    if listener._wake_recognizer is not None:
        try:
            listener._wake_recognizer.Reset()
        except Exception:
            pass
    listener._wake_hit_streak = 0
    if reason == "too_short":
        listener._emit_log("[dim]🛡 Слишком короткий фрагмент для проверки голоса[/dim]")
    else:
        listener._emit_log(
            f"[dim]🛡 Голос не совпал ({score * 100:.0f}% < {thr * 100:.0f}%) — проигнорировано[/dim]"
        )
    return False


def decode_pre_roll_local_vosk(listener: Any, chunks: list[bytes]) -> str:
    """Decode recent raw PCM window using full-vocabulary Russian Vosk model."""
    import friday.voice.listener as _vl

    if listener._model is None or not chunks:
        return ""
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
    return " ".join(parts).strip().lower()


def verify_local_vosk_wake(listener: Any) -> bool:
    """Cross-check constrained-grammar Vosk hit against full-vocab Vosk to reject music/English."""
    if listener._model is None:
        return False
    chunks = list(listener._pre_roll)[-12:]
    if not chunks:
        return False
    try:
        txt = listener._decode_pre_roll_local_vosk(chunks)
    except Exception:
        return False

    words = [w.strip(".,!?:;\"'«»") for w in txt.split() if w.strip(".,!?:;\"'«»")]
    targets = {
        w
        for w in listener._wake_words
        if w not in _OBLIQUE_FRIDAY and any("а" <= ch <= "я" or ch == "ё" for ch in w)
    } | {"пятница", "пятничка", "пятнеца", "петница"}
    long_targets = [tgt for tgt in targets if len(tgt) >= 6]

    for w in words[-4:]:
        if w in targets:
            return True
        if (
            len(w) >= 6
            and w not in _OBLIQUE_FRIDAY
            and w not in _COMMON_RU_STOP_WORDS
            and any(_edit_distance_le1(w, tgt) for tgt in long_targets)
        ):
            return True

    log_event("WAKE_VOSK_REJECT", "vosk_live", heard=txt[:60])
    if listener._wake_recognizer is not None:
        try:
            listener._wake_recognizer.Reset()
        except Exception:
            pass
    listener._wake_hit_streak = 0
    return False


def feed_recognizer_words(
    listener: Any,
    chunk: bytes,
    min_conf: float = 0.78,
) -> tuple[list[str], list[str]]:
    """Feed audio to wake grammar recognizer and return (confident_final_words, partial_words)."""
    rec = listener._wake_recognizer or listener._recognizer
    if rec is None:
        return [], []
    try:
        proc_chunk = _filter_for_wake(chunk) if listener._wake_recognizer is not None else chunk
        if rec.AcceptWaveform(proc_chunk):
            payload = json.loads(rec.Result() or "{}")
            res_items = payload.get("result")
            if isinstance(res_items, list) and res_items:
                finals = [
                    str(it.get("word") or "").lower()
                    for it in res_items
                    if isinstance(it, dict)
                    and float(it.get("conf", 0.0)) >= min_conf
                    and str(it.get("word") or "") != "[unk]"
                ]
            else:
                raw_txt = str(payload.get("text") or "").lower()
                finals = [w for w in raw_txt.split() if w and w != "[unk]"] if raw_txt else []
            return finals, []
        payload = json.loads(rec.PartialResult() or "{}")
        raw_part = str(payload.get("partial") or "").lower()
        partials = [w for w in raw_part.split() if w and w != "[unk]"] if raw_part else []
        return [], partials
    except Exception:
        return [], []


def match_confirmed(
    listener: Any,
    target_set: set[str],
    final_words: list[str],
    partial_words: list[str],
    is_stop: bool = False,
) -> bool:
    """Require either a high-confidence final word or 2 consecutive matching partial chunks."""
    if any(w in target_set for w in final_words):
        if is_stop:
            listener._stop_hit_streak = 0
        else:
            listener._wake_hit_streak = 0
        return True
    if any(w in target_set for w in partial_words):
        if is_stop:
            listener._stop_hit_streak += 1
            if listener._stop_hit_streak >= 2:
                listener._stop_hit_streak = 0
                return True
        else:
            listener._wake_hit_streak += 1
            if listener._wake_hit_streak >= 2:
                listener._wake_hit_streak = 0
                return True
        return False
    if is_stop:
        listener._stop_hit_streak = 0
    else:
        listener._wake_hit_streak = 0
    return False


def try_local_vosk_wake(
    listener: Any,
    chunk: bytes,
    now_mono: float,
    rms: float,
    vad_prob: float | None,
    speech_threshold: float,
    audio_mode: str,
) -> str:
    """Check triple-filtered local vosk_live wake-word trigger ('matched', 'rejected', or 'none')."""
    min_wake_rms = (
        max(90.0, speech_threshold * 1.30)
        if audio_mode == "speakers"
        else max(50.0, speech_threshold * 1.15)
    )
    if not (
        listener._wake_recognizer is not None
        and (now_mono - listener._last_idle_speech_ts) >= 0.75
        and rms >= min_wake_rms
        and (vad_prob is None or vad_prob >= 0.45)
    ):
        return "none"
    final_w, partial_w = listener._feed_recognizer_words(chunk, min_conf=0.84)
    vocative_targets = {w for w in listener._wake_words if w not in _OBLIQUE_FRIDAY}
    if not listener._match_confirmed(vocative_targets, final_w, partial_w, is_stop=False):
        return "none"
    if not listener._verify_local_vosk_wake():
        return "rejected"
    if not listener._verify_owner_voice("vosk_live"):
        return "rejected"
    return "matched"


def arm_live_from_local_wake(listener: Any) -> None:
    """Instantly arm Deepgram Live session on local Vosk wake trigger (~0.1-0.2s latency)."""
    import friday.voice.listener as _vl

    with listener._dg_lock:
        if listener._dg_live_armed or listener._busy or listener._recording:
            return
        listener._dg_live_armed = True
        listener._dg_armed_until = time.monotonic() + 8.0
        listener._dg_wake_interim_streak = 0
        listener._dialog_until = 0.0
        listener._dg_pending_parts.clear()
        listener._dg_live_latest_cmd = ""
        listener._dg_last_text = ""
    if listener.speaker is not None and getattr(listener.speaker, "is_speaking", False):
        listener.speaker.stop()
    log_event("WAKE_OK", "vosk_live")
    _vl.duck_audio()
    _vl._play_chime_async("wake")
    listener._emit_status(f"🎙 {t('island.listening')}...")
    if listener._wake_recognizer is not None:
        try:
            listener._wake_recognizer.Reset()
        except Exception:
            pass


def _try_vosk_confirm(final_words: list[str]) -> bool:
    import friday.voice.listener as _vl

    if not final_words or _vl.get_pending_confirmation() is None:
        return False
    from friday.core.confirm_gate import try_resolve_voice_confirmation

    phrase = " ".join(str(w or "").strip() for w in final_words if str(w or "").strip())
    if not phrase:
        return False
    vc = try_resolve_voice_confirmation(phrase)
    if vc is not None:
        log_event("CONFIRM_VOICE", text=phrase[:60], approved=bool(vc.get("approved")))
        return True
    return False


def feed_vosk_stop(
    listener: Any,
    chunk: bytes,
    rms: int,
    vad_prob: float | None,
    speech_threshold: float,
    stop_targets: set[str],
    *,
    is_tts_speaking: bool = False,
    audio_mode: str = "speakers",
) -> bool:
    """Feed Vosk stop-word detector with a trailing silence tail so short words like 'стоп' finalize."""
    amb = float(getattr(listener, "_ambient_rms", 18.0))
    if is_tts_speaking and audio_mode == "speakers":
        active_speech = rms >= max(150.0, amb * 2.4)
        min_conf = 0.76
    else:
        vad_hit = vad_prob is not None and vad_prob >= 0.42 and rms >= max(45.0, amb * 1.4)
        active_speech = vad_hit or (rms >= max(85.0, speech_threshold * 1.05))
        min_conf = 0.68

    if active_speech:
        listener._stop_vosk_tail = 6
    elif int(getattr(listener, "_stop_vosk_tail", 0)) <= 0:
        return False
    else:
        listener._stop_vosk_tail = int(getattr(listener, "_stop_vosk_tail", 0)) - 1

    final_w, partial_w = listener._feed_recognizer_words(chunk, min_conf=min_conf)
    if not is_tts_speaking and final_w and _try_vosk_confirm(final_w):
        listener._stop_vosk_tail = 0
        return False
    if not listener._match_confirmed(stop_targets, final_w, partial_w, is_stop=True):
        return False

    if is_tts_speaking and audio_mode == "speakers":
        matched_stop = [w for w in (*final_w, *partial_w) if w in stop_targets]
        spk = getattr(listener, "speaker", None)
        spoken_low = str(getattr(spk, "recent_spoken_text", "") or "").lower()
        if matched_stop and all(w in spoken_low for w in matched_stop):
            return False

    listener._stop_vosk_tail = 0
    return True


def dispatch_busy_stop_check(listener: Any, chunks: list[bytes]) -> None:
    """Verify short busy-time speech burst via local GigaAM and cancel if user said stop."""
    import friday.voice.listener as _vl

    if not chunks or getattr(listener, "_busy_stop_checking", False):
        return
    listener._busy_stop_checking = True
    wav_bytes = _vl._pcm_to_wav(chunks)

    def _worker() -> None:
        try:
            txt = _vl.gigaam_transcribe_wav(wav_bytes)
            if not txt:
                return
            words = [w.strip(".,!?:;\"'«»").lower() for w in txt.split() if w.strip(".,!?:;\"'«»")]
            if 1 <= len(words) <= 3 and (
                _find_stop_word_in_text(txt, STOP_WORDS)
                or is_pure_stop_command(txt, getattr(listener, "_wake_words", set()))
            ):
                if (
                    listener._is_any_task_active()
                    or _vl.has_pending_power_action()
                    or _vl.get_pending_confirmation() is not None
                ):
                    listener._trigger_cancel()
            elif _vl.get_pending_confirmation() is not None:
                from friday.core.confirm_gate import try_resolve_voice_confirmation

                vc = try_resolve_voice_confirmation(txt)
                if vc is not None:
                    log_event("CONFIRM_VOICE", text=txt[:60], approved=bool(vc.get("approved")))
        finally:
            listener._busy_stop_checking = False

    threading.Thread(target=_worker, name="friday-busy-stop", daemon=True).start()


def verify_neural_wake_trigger(listener: Any, score: float, _model_name: str = "") -> bool:
    """Stage 2 phonetic verifier: confirm custom .joblib trigger wasn't casual speech."""
    import friday.voice.listener as _vl

    if listener._neural is None or not listener._neural.is_custom_joblib or listener._model is None:
        return True
    chunks = list(listener._pre_roll)[-14:]
    if not chunks:
        return score >= 0.96

    def _decode_raw(raw_chunks: list[bytes]) -> str:
        rec = _vl._get_vosk().KaldiRecognizer(listener._model, SAMPLE_RATE)
        parts: list[str] = []
        for c in raw_chunks:
            if rec.AcceptWaveform(c):
                t_txt = (json.loads(rec.Result() or "{}").get("text") or "").strip()
                if t_txt:
                    parts.append(t_txt)
        tail = (json.loads(rec.FinalResult() or "{}").get("text") or "").strip()
        if tail:
            parts.append(tail)
        return " ".join(parts).strip().lower()

    try:
        txt = _decode_raw(chunks)
        if not txt:
            norm_pcm = _normalize_pcm_for_stt(chunks)
            txt = _decode_raw([_filter_for_wake(norm_pcm)])
    except Exception:
        return True

    words = [w.strip(".,!?") for w in txt.split() if w.strip(".,!?")]
    if not words or (len(words) == 1 and len(words[0]) <= 2):
        if score >= 0.985:
            return True
        lbl = words[0] if words else "нечёткий шум для Vosk"
        listener._emit_log(f"[dim]🛡 Отсеяно («{lbl}», score={score:.2f})[/dim]")
        return False

    targets = set(listener._wake_words)
    if {"тарс", "tars"} & listener._wake_words:
        targets |= _TARS_VOSK_PHONETIC_ALIASES
    long_targets = [tgt for tgt in targets if len(tgt) >= 4]

    for w in words[-3:]:
        if w in targets:
            return True
        if (
            len(w) >= 4
            and w not in _COMMON_RU_STOP_WORDS
            and any(_edit_distance_le1(w, tgt) for tgt in long_targets)
        ):
            return True

    tail_phrase = " ".join(words[-3:])
    listener._emit_log(
        f"[dim]🛡 Отсеяно ложное срабатывание («{tail_phrase}», score={score:.2f})[/dim]"
    )
    return False


def process_idle_rest_wake(
    listener: Any,
    chunk: bytes,
    now_mono: float,
    rms: float,
    vad_prob: float | None,
    speech_threshold: float,
    audio_mode: str,
    gigaam_wake_ready: bool,
) -> None:
    """Process one idle 100ms chunk for local Vosk / Deepgram REST / GigaAM wake detection."""
    if not gigaam_wake_ready and listener._dialog_until <= now_mono:
        vosk_res = listener._try_local_vosk_wake(
            chunk,
            now_mono,
            rms,
            vad_prob,
            speech_threshold,
            audio_mode,
        )
        if vosk_res == "matched":
            listener._dg_wake_chunks.clear()
            listener._pending_dg_wake_chunks = None
            listener._dg_speech_chunks = 0
            listener._dg_sil_chunks = 0
            if listener._wake_recognizer is not None:
                try:
                    listener._wake_recognizer.Reset()
                except Exception:
                    pass
            log_event("WAKE_OK", "vosk_live")
            listener._start_recording(from_wake=True)
            return

    queued_wake = getattr(listener, "_pending_dg_wake_chunks", None)
    if queued_wake and not listener._dg_checking:
        listener._pending_dg_wake_chunks = None
        listener._dispatch_deepgram_wake(list(queued_wake))

    is_idle_speech = (
        (vad_prob >= 0.48)
        or (vad_prob >= 0.30 and rms >= max(24.0, listener._ambient_rms * 1.30))
        if (vad_prob is not None)
        else (rms >= speech_threshold)
    )
    if not listener._dg_wake_chunks:
        if is_idle_speech:
            listener._dg_wake_chunks = list(listener._pre_roll)[-5:]
            listener._dg_speech_chunks = 1
            listener._dg_sil_chunks = 0
        return

    listener._dg_wake_chunks.append(chunk)
    if is_idle_speech:
        listener._dg_speech_chunks += 1
        listener._dg_sil_chunks = 0
    else:
        listener._dg_sil_chunks += 1
    sil_need = 3 if len(listener._dg_wake_chunks) <= 14 else 5
    min_speech = 2 if gigaam_wake_ready else 3
    if listener._dg_sil_chunks >= sil_need or len(listener._dg_wake_chunks) >= 35:
        if listener._dg_speech_chunks >= min_speech:
            if not listener._dg_checking:
                listener._dispatch_deepgram_wake(list(listener._dg_wake_chunks))
            else:
                listener._pending_dg_wake_chunks = list(listener._dg_wake_chunks)
        listener._dg_wake_chunks.clear()
        listener._dg_speech_chunks = 0
        listener._dg_sil_chunks = 0


def _wants_jarvis_wake(listener: Any) -> bool:
    return any("jarvis" in w or "джарвис" in w for w in getattr(listener, "_wake_words", set()))


def should_load_oww_wake(listener: Any) -> bool:
    """Return True when openWakeWord wake model should be loaded (never hijack Vosk with hey_jarvis)."""
    import friday.voice.listener as _vl

    if _vl._impl_resolve_live_stt_target() != "none":
        return False
    eng = _vl.get_wake_engine()
    if eng == "openwakeword":
        return True
    if eng != "auto":
        return False
    return (
        _vl.find_custom_wake_onnx() is not None
        or _vl.find_custom_wake_joblib() is not None
        or _wants_jarvis_wake(listener)
    )


def should_use_neural_wake(listener: Any, wake_engine: str) -> bool:
    """Return True when idle loop should dispatch audio to neural wake predictor instead of Vosk."""
    neural = getattr(listener, "_neural", None)
    if neural is None or not neural.wake_ready:
        return False
    if wake_engine == "openwakeword":
        return True
    if wake_engine == "auto":
        return bool(getattr(neural, "has_custom_wake", False)) or _wants_jarvis_wake(listener)
    return False
