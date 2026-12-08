"""Audio DSP, wake-word filtering, chime synthesis, and mic helpers for VoiceListener."""

from __future__ import annotations

import array
import collections
import io
import math
import re
import threading
import time
from typing import Any
import wave
import winsound

import numpy as np
import sounddevice as sd

from friday.config import (
    get_mic_device,
    is_ui_sounds_enabled,
)
from friday.tools.win32_utils import to_windows_short_path as to_windows_short_path

SAMPLE_RATE = 16000
BLOCK_SIZE = 1600  # 100 ms per chunk
WAKE_WORDS = {
    "пятница",
    "пятничка",
    "friday",
    "тарс",
    "tars",
}
_TARS_VOSK_PHONETIC_ALIASES = {
    "тарс",
    "тарса",
    "тарсу",
    "тарсик",
    "старс",
    "таз",
    "торс",
    "дарс",
    "фарс",
    "тардис",
    "тарас",
    "таш",
    "tars",
}
_COMMON_RU_STOP_WORDS = {
    "так",
    "там",
    "раз",
    "час",
    "как",
    "да",
    "нет",
    "вот",
    "это",
    "что",
    "того",
    "тебе",
    "тебя",
    "такая",
    "такое",
    "такой",
    "даже",
    "теперь",
    "просто",
    "вообще",
    "ладно",
    "хорошо",
    "почему",
}


def _edit_distance_le1(a: str, b: str) -> bool:
    """Return True if two strings differ by at most 1 insertion, deletion, or substitution."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = sum(1 for x, y in zip(a, b, strict=True) if x != y)
        return diffs <= 1
    if la < lb:
        a, b = b, a
    # len(a) == len(b) + 1
    i = j = mismatches = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            mismatches += 1
            if mismatches > 1:
                return False
            i += 1
    return True
STOP_WORDS = {
    "стоп",
    "стой",
    "стопэ",
    "хватит",
    "тихо",
    "замолчи",
    "отмена",
    "отмени",
    "отменить",
    "отменяй",
    "отбой",
    "прекрати",
    "остановись",
    "останови",
    "stop",
    "cancel",
}

_POWER_STOP_WORDS = STOP_WORDS | {
    "подожди",
}

_TWO_WORD_STOP_PHRASES = {
    "не надо",
    "отмена действия",
    "отмени все",
    "отмени всё",
    "останови это",
    "стоп команда",
    "хватит уже",
}


def is_pure_stop_command(text: str, wake_words: set[str] | None = None) -> bool:
    """Return True if text (with optional leading wake word) is a pure stop/cancel command."""
    low = " ".join((text or "").strip().lower().split())
    if not low:
        return False
    tokens = [w.strip(".,!?:;\"'«»`()-") for w in low.split()]
    tokens = [tok for tok in tokens if tok]
    if not tokens:
        return False

    leading_ignore = {"пятница", "пятничка", "friday", "эй", "слушай"}
    if wake_words:
        leading_ignore |= {str(w).strip().lower() for w in wake_words if str(w).strip()}
    while tokens and tokens[0] in leading_ignore:
        tokens.pop(0)

    if not tokens or len(tokens) > 2:
        return False
    if len(tokens) == 1:
        return tokens[0] in STOP_WORDS
    joined = f"{tokens[0]} {tokens[1]}"
    return joined in _TWO_WORD_STOP_PHRASES or all(tok in STOP_WORDS for tok in tokens)

_DIALOG_MEDIA_BLOCK_RE = re.compile(
    r"\b(?:сериал\w*|фильм\w*|сери[юяией]|сезон\w*|ютуб\w*|youtube|твич\w*|twitch|"
    r"трек\w*|песн\w*|музык\w*|плей|продолж\w*|споти\w*|spotify|видео|перемота\w*|отмота\w*|"
    r"следующ\w*|предыдущ\w*|скип\w*|полн\w*\s+экран|весь\s+экран|фул+скрин\w*)"
)
_DIALOG_DISMISS_RE = re.compile(
    r"^(?:спасибо|вс[её]|хватит|отбой|пока|ладно\s+вс[её]|окей\s+вс[её]|ок\s+вс[её])\b|"
    r"\b(?:отош[её]л|отойду|уш[её]л|заблокируй|усыпи|спящий)\b|"
    r"\bвыключи\s+(?:пк|комп|компьютер|ноут)\b"
)


def should_open_dialog_window(last_command: str, last_reply: str = "") -> bool:
    """Return False when launching media/series/music or dismissing the assistant; True if reply asks a question."""
    rep_low = (last_reply or "").strip().lower()
    if rep_low.startswith("⏹") or any(tok in rep_low for tok in ("остановлено", "отменено", "ошибка")):
        return False
    if (last_reply or "").strip().endswith("?"):
        return True
    cmd = (last_command or "").strip().lower()
    if not cmd:
        return True
    if _DIALOG_MEDIA_BLOCK_RE.search(cmd) or _DIALOG_DISMISS_RE.search(cmd):
        return False
    return True

_POWER_CANCEL_PHRASES = (
    "не выключай",
    "не перезагружай",
    "не надо",
    "отмени выключ",
    "отмени перезагруз",
    "отмена выключ",
    "отмена перезагруз",
)


def _is_power_cancel_text(text: str) -> bool:
    """Return True if transcript contains a cancel/stop word or phrase for pending shutdown/restart."""
    low = (text or "").strip().lower()
    if not low:
        return False
    if any(phrase in low for phrase in _POWER_CANCEL_PHRASES):
        return True
    tokens = [w.strip(".,!?:;\"'«»`()-") for w in low.split()]
    cancel_tokens = _POWER_STOP_WORDS | {"подожди", "cancel"}
    return any(tok in cancel_tokens for tok in tokens if tok)


def _find_stop_word_in_text(text: str, stop_set: set[str] = STOP_WORDS) -> str:
    """Return the first matching stop token found in transcript text, else empty string."""
    low = (text or "").strip().lower()
    if not low:
        return ""
    for raw_tok in low.split():
        tok = raw_tok.strip(".,!?:;\"'«»`()-")
        if tok and tok in stop_set:
            return tok
    return ""

_INSTANT_SHORT_WORDS = {
    "пауза",
    "плей",
    "продолжи",
    "дальше",
    "назад",
    "скип",
    "стоп",
    "фуллскрин",
    "фулскрин",
    "погромче",
    "потише",
    "громче",
    "тише",
    "мут",
}

_UNFINISHED_WORDS = {
    "открой",
    "включи",
    "найди",
    "напиши",
    "перемотай",
    "поставь",
    "создай",
    "покажи",
    "переключи",
    "сериал",
    "фильм",
    "сезон",
    "серию",
    "и",
    "на",
    "в",
    "к",
    "у",
    "про",
    "для",
}


def _filter_for_wake(pcm_bytes: bytes) -> bytes:
    """Apply high-pass (<150 Hz) filter + gentle AGC to sharpen wake voice over music/movies."""
    if not pcm_bytes:
        return pcm_bytes
    src = array.array("h")
    src.frombytes(pcm_bytes)
    n = len(src)
    if n < 8:
        return pcm_bytes

    alpha = 0.94  # ~160 Hz cutoff at 16 kHz sample rate
    hp = array.array("h", [0]) * n
    prev_x = float(src[0])
    prev_y = 0.0
    peak = 0.0
    for i in range(n):
        x = float(src[i])
        y = alpha * (prev_y + x - prev_x)
        prev_x = x
        prev_y = y
        abs_y = y if y >= 0.0 else -y
        if abs_y > peak:
            peak = abs_y
        val = int(round(y))
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        hp[i] = val

    # Gentle AGC boost for real speech over room floor (never boost faint speaker bleed 12x)
    if 220.0 < peak < 6000.0:
        gain = min(4.5, 6000.0 / peak)
        for i in range(n):
            val = int(round(hp[i] * gain))
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            hp[i] = val

    return hp.tobytes()


def _normalize_pcm_for_stt(chunks: list[bytes]) -> bytes:
    """Normalize speech PCM to ~-16 dBFS for Groq Whisper / Gemini STT without amplifying silence."""
    if not chunks:
        return b""
    raw = b"".join(chunks)
    if len(raw) < 4:
        return raw
    arr = np.frombuffer(raw, dtype=np.int16)
    if arr.size == 0:
        return raw
    f = arr.astype(np.float32)
    f -= float(np.mean(f))
    rms = float(np.sqrt(np.mean(f * f)))
    peak = float(np.max(np.abs(f)))
    if peak < 45.0 or rms < 10.0:
        return raw
    gain = min(3400.0 / rms, 26000.0 / peak, 22.0)
    if gain <= 1.05:
        return raw
    norm = np.clip(np.round(f * gain), -32768, 32767).astype(np.int16)
    return norm.tobytes()


class _StreamingAGC:
    """Stateful smooth Automatic Gain Control for quiet microphones (zero abrupt gain drops)."""

    def __init__(self, target_rms: float = 2400.0, max_gain: float = 10.0) -> None:
        self.target_rms = float(target_rms)
        self.max_gain = float(max_gain)
        self._gain = 1.0

    def reset(self) -> None:
        self._gain = 1.0

    def prime_from_chunk(self, chunk: bytes, ambient_rms: float) -> None:
        """Immediately raise gain to match incoming speech onset before streaming pre-roll."""
        if not chunk or len(chunk) < 4:
            return
        arr = np.frombuffer(chunk, dtype=np.int16)
        if arr.size == 0:
            return
        f = arr.astype(np.float32)
        rms = float(np.sqrt(np.mean(f * f)))
        peak = float(np.max(np.abs(f)))
        floor = max(8.0, float(ambient_rms) * 1.15)
        if rms > floor and peak > 1.0:
            desired = min(self.target_rms / rms, 25000.0 / peak, self.max_gain)
            self._gain = max(self._gain, min(self.max_gain, max(1.0, desired)))

    def process(self, chunk: bytes, ambient_rms: float) -> bytes:
        if not chunk or len(chunk) < 4:
            return chunk
        arr = np.frombuffer(chunk, dtype=np.int16)
        if arr.size == 0:
            return chunk
        f = arr.astype(np.float32)
        rms = float(np.sqrt(np.mean(f * f)))
        peak = float(np.max(np.abs(f)))

        floor = max(8.0, float(ambient_rms) * 1.15)
        if rms > floor and peak > 1.0:
            desired = min(self.target_rms / rms, 25000.0 / peak, self.max_gain)
            desired = max(1.0, desired)
            alpha = 0.25 if desired > self._gain else 0.06
            self._gain = self._gain + alpha * (desired - self._gain)
        else:
            # Very slow decay preserves gain across micro-pauses & soft consonants
            self._gain = max(1.0, self._gain * 0.96 + 0.04)

        if self._gain <= 1.05:
            return chunk
        effective = min(self._gain, 25000.0 / peak) if peak > 1.0 else self._gain
        effective = max(1.0, effective)
        return np.clip(np.round(f * effective), -32768, 32767).astype(np.int16).tobytes()


_LIVE_UNFINISHED_TAIL = set(_UNFINISHED_WORDS) | {
    "о",
    "об",
    "с",
    "со",
    "или",
    "а",
    "но",
    "и",
    "расскажи",
    "сравни",
    "поясни",
    "объясни",
    "про",
}


def _looks_unfinished_live(cmd: str) -> bool:
    """Return True if a Deepgram speech_final fragment looks cut off mid-thought."""
    s = (cmd or "").strip()
    if not s:
        return False
    if s.endswith(","):
        return True
    words = [w.strip(".,!?:;\"'«»").lower() for w in s.split() if w.strip(".,!?:;\"'«»")]
    if not words:
        return False
    if words[-1] in _LIVE_UNFINISHED_TAIL:
        return True
    if len(words) <= 2 and words[0] in {"расскажи", "сравни", "объясни", "поясни"}:
        return True
    return False


def _boost_chunk_for_vad(chunk: bytes, ambient_rms: float) -> bytes:
    """Noise-gated streaming pre-amp for Silero VAD and built-in wake/partial decoders."""
    if not chunk or len(chunk) < 4:
        return chunk
    arr = np.frombuffer(chunk, dtype=np.int16)
    if arr.size == 0:
        return chunk
    f = arr.astype(np.float32)
    rms = float(np.sqrt(np.mean(f * f)))
    if rms <= max(12.0, float(ambient_rms) * 1.35):
        return chunk
    if rms >= 2400.0:
        return chunk
    peak = float(np.max(np.abs(f)))
    gain = min(10.0, 2400.0 / max(rms, 1.0), 22000.0 / max(peak, 1.0))
    if gain <= 1.1:
        return chunk
    return np.clip(np.round(f * gain), -32768, 32767).astype(np.int16).tobytes()


def _compute_silence_cutoff(speech_chunks: int, partial_words: list[str]) -> int:
    """Adaptive End-of-Turn silence threshold (in 100ms chunks) to avoid cutting off long commands."""
    if partial_words:
        last_w = partial_words[-1].strip(".,!?").lower()
        if last_w in _UNFINISHED_WORDS:
            return 20  # Semantic Hold: 2.0s wait for continuation
        if (
            len(partial_words) <= 2
            and speech_chunks <= 10
            and any(w.strip(".,!?").lower() in _INSTANT_SHORT_WORDS for w in partial_words)
        ):
            return 7  # Crisp 0.7s cutoff for complete 1-word commands
    return 12  # Default 1.2s natural pause tolerance


_CHIME_SAMPLE_RATE = 48000
_CHIME_CACHE: dict[str, bytes] = {}
_CHIME_PCM_CACHE: dict[str, np.ndarray] = {}
_CHIME_LOCK = threading.Lock()
_CHIME_QUEUE: collections.deque[str] = collections.deque(maxlen=4)
_CHIME_COND = threading.Condition()
_CHIME_WORKER_STARTED = False
_CHIME_LAST_ENQUEUED: dict[str, float] = {}
_CHIME_PLAYING_KIND: str = ""


def _soft_note(t_rel: float, freq: float, decay_tau: float, attack: float = 0.032) -> float:
    """Render one velvety low-harmonic harmonic pad note with slow swell attack."""
    if t_rel < 0.0:
        return 0.0
    att = 0.5 * (1.0 - math.cos(math.pi * t_rel / attack)) if t_rel < attack else 1.0
    env = att * math.exp(-t_rel / decay_tau)
    wave_val = (
        math.sin(2.0 * math.pi * freq * t_rel)
        + 0.14 * math.sin(math.pi * freq * t_rel)
        + 0.04 * math.exp(-t_rel / 0.025) * math.sin(4.0 * math.pi * freq * t_rel)
    )
    return env * wave_val


def _soft_note_vec(
    t: np.ndarray,
    onset: float,
    freq: float,
    decay_tau: float,
    attack: float = 0.032,
) -> np.ndarray:
    """Render one velvety low-harmonic note across time array t with raised-cosine swell."""
    t_rel = t - float(onset)
    active = t_rel >= 0.0
    tr = np.where(active, t_rel, 0.0)
    att_sec = max(float(attack), 1e-6)
    att = np.where(tr < att_sec, 0.5 * (1.0 - np.cos(np.pi * tr / att_sec)), 1.0)
    env = np.where(active, att * np.exp(-tr / decay_tau), 0.0)
    wave_val = (
        np.sin(2.0 * np.pi * freq * tr)
        + 0.14 * np.sin(np.pi * freq * tr)
        + 0.04 * np.exp(-tr / 0.025) * np.sin(4.0 * np.pi * freq * tr)
    )
    return env * wave_val


def _synthesize_chime_stereo(kind: str, sr: int = _CHIME_SAMPLE_RATE) -> np.ndarray:
    """Synthesize a smooth 48 kHz float32 stereo cue ('wake', 'done', 'confirm', 'alert', 'timer')."""
    rate = max(8000, int(sr))
    if kind == "alert":
        dur = 0.24
        n = int(round(rate * dur))
        t = np.arange(n, dtype=np.float64) / float(rate)
        s1 = _soft_note_vec(t, 0.0, 587.33, 0.068, attack=0.016)
        s2 = _soft_note_vec(t, 0.065, 880.00, 0.095, attack=0.016)
        body = (s1 + s2) * 0.15
    elif kind == "confirm":
        dur = 0.19
        n = int(round(rate * dur))
        t = np.arange(n, dtype=np.float64) / float(rate)
        s1 = _soft_note_vec(t, 0.0, 523.25, 0.058, attack=0.014)
        s2 = _soft_note_vec(t, 0.048, 659.25, 0.080, attack=0.014)
        body = (s1 + s2) * 0.15
    elif kind == "done":
        dur = 0.17
        n = int(round(rate * dur))
        t = np.arange(n, dtype=np.float64) / float(rate)
        freq_arr = 329.63 + (261.63 - 329.63) * (t / dur)
        phase = np.cumsum(2.0 * np.pi * freq_arr / float(rate))
        att = np.where(t < 0.024, 0.5 * (1.0 - np.cos(np.pi * t / 0.024)), 1.0)
        env = att * np.exp(-t / 0.065)
        body = (np.sin(phase) + 0.10 * np.sin(0.5 * phase)) * env * 0.12
    elif kind == "timer":
        dur = 0.72
        n = int(round(rate * dur))
        t = np.arange(n, dtype=np.float64) / float(rate)
        b1 = _soft_note_vec(t, 0.0, 659.25, 0.20, attack=0.016)
        b2 = _soft_note_vec(t, 0.16, 880.00, 0.22, attack=0.016)
        b3 = _soft_note_vec(t, 0.34, 1046.50, 0.26, attack=0.016)
        body = (b1 + b2 + b3) * 0.20
    else:
        dur = 0.38
        n = int(round(rate * dur))
        t = np.arange(n, dtype=np.float64) / float(rate)
        s1 = _soft_note_vec(t, 0.0, 293.66, 0.11, attack=0.032)
        s2 = _soft_note_vec(t, 0.085, 440.00, 0.14, attack=0.032)
        body = (s1 + s2) * 0.16

    fade_n = min(int(round(rate * 0.035)), len(body))
    if fade_n > 1:
        x = np.linspace(0.0, 1.0, fade_n, dtype=np.float64)
        body[-fade_n:] *= 0.5 * (1.0 + np.cos(np.pi * x))

    pad_head = np.zeros(int(round(rate * 0.008)), dtype=np.float64)
    pad_tail = np.zeros(int(round(rate * 0.016)), dtype=np.float64)
    mono = np.concatenate((pad_head, body, pad_tail))
    mono = np.clip(mono, -0.95, 0.95)
    return np.column_stack((mono, mono)).astype(np.float32)


def _synthesize_chime_wav(kind: str) -> bytes:
    """Synthesize a smooth 48 kHz 16-bit stereo WAV cue ('wake', 'done', 'confirm', 'alert', 'timer')."""
    stereo = _synthesize_chime_stereo(kind, sr=_CHIME_SAMPLE_RATE)
    pcm16 = np.clip(np.round(stereo * 32767.0), -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(_CHIME_SAMPLE_RATE)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _get_mono_chime_wav(kind: str) -> bytes:
    with _CHIME_LOCK:
        wav = _CHIME_CACHE.get(kind)
        if wav is None:
            wav = _synthesize_chime_wav(kind)
            _CHIME_CACHE[kind] = wav
        return wav


def _get_stereo_chime(kind: str) -> np.ndarray:
    with _CHIME_LOCK:
        pcm = _CHIME_PCM_CACHE.get(kind)
        if pcm is None:
            pcm = _synthesize_chime_stereo(kind, sr=_CHIME_SAMPLE_RATE)
            _CHIME_PCM_CACHE[kind] = pcm
        return pcm


def _resample_stereo_float32(audio: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    if src_sr == dst_sr or src_sr <= 0 or dst_sr <= 0 or audio.shape[0] < 2:
        return audio
    n_src = audio.shape[0]
    n_dst = max(2, int(round(n_src * float(dst_sr) / float(src_sr))))
    x_src = np.linspace(0.0, 1.0, n_src, dtype=np.float64)
    x_dst = np.linspace(0.0, 1.0, n_dst, dtype=np.float64)
    ch0 = np.interp(x_dst, x_src, audio[:, 0])
    ch1 = np.interp(x_dst, x_src, audio[:, 1])
    return np.column_stack((ch0, ch1)).astype(np.float32)


def _play_chime_sounddevice(kind: str) -> bool:
    from friday.voice.audio_devices import refresh_portaudio_if_output_changed

    refresh_portaudio_if_output_changed()
    stereo = _get_stereo_chime(kind)
    dev_sr = _CHIME_SAMPLE_RATE
    try:
        info = sd.query_devices(kind="output")
        if isinstance(info, dict) and info.get("default_samplerate"):
            dev_sr = max(8000, int(round(float(info["default_samplerate"]))))
    except Exception:
        dev_sr = _CHIME_SAMPLE_RATE

    candidates: list[tuple[int, int]] = []
    for cand in ((dev_sr, 2), (48000, 2), (44100, 2), (dev_sr, 1), (48000, 1)):
        if cand not in candidates:
            candidates.append(cand)

    for sr, ch in candidates:
        try:
            rendered = _resample_stereo_float32(stereo, _CHIME_SAMPLE_RATE, sr)
            if ch == 1:
                play_arr = rendered.mean(axis=1, keepdims=False).astype(np.float32)
            else:
                play_arr = np.ascontiguousarray(rendered, dtype=np.float32)
            with sd.OutputStream(samplerate=sr, channels=ch, dtype="float32") as stream:
                stream.write(play_arr)
            return True
        except Exception:
            continue
    return False


def _play_chime_blocking(kind: str) -> None:
    if _play_chime_sounddevice(kind):
        return
    try:
        winsound.PlaySound(_get_mono_chime_wav(kind), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
    except Exception:
        pass


def _chime_worker_loop() -> None:
    global _CHIME_PLAYING_KIND
    while True:
        with _CHIME_COND:
            while not _CHIME_QUEUE:
                _CHIME_COND.wait()
            kind = _CHIME_QUEUE.popleft()
            _CHIME_PLAYING_KIND = kind
        try:
            _play_chime_blocking(kind)
        except Exception:
            pass
        finally:
            with _CHIME_COND:
                _CHIME_PLAYING_KIND = ""
                has_more = bool(_CHIME_QUEUE)
            if has_more:
                time.sleep(0.030)


def _play_chime_async(kind: str = "wake") -> None:
    """Queue a pre-rendered soft acoustic chime on the serialized worker thread."""
    global _CHIME_WORKER_STARTED
    if not is_ui_sounds_enabled():
        return
    now = time.monotonic()
    with _CHIME_COND:
        if kind != "timer" and (now - _CHIME_LAST_ENQUEUED.get(kind, 0.0)) < 0.12:
            return
        if kind == "confirm" and "done" in _CHIME_QUEUE:
            kept = [k for k in _CHIME_QUEUE if k != "done"]
            _CHIME_QUEUE.clear()
            _CHIME_QUEUE.extend(kept)
        _CHIME_LAST_ENQUEUED[kind] = now
        _CHIME_QUEUE.append(kind)
        if not _CHIME_WORKER_STARTED:
            threading.Thread(
                target=_chime_worker_loop,
                name="friday-chime-worker",
                daemon=True,
            ).start()
            _CHIME_WORKER_STARTED = True
        _CHIME_COND.notify()


def play_confirm_chime() -> None:
    """Play a subtle, crisp acoustic confirmation chime for quick PC action commands."""
    _play_chime_async("confirm")


def play_timer_chime() -> None:
    """Play an unmistakable ascending bell chime before timer/reminder TTS alerts."""
    _play_chime_async("timer")


def _calc_rms(pcm_bytes: bytes) -> int:
    if not pcm_bytes:
        return 0
    samples = memoryview(pcm_bytes).cast("h")
    n = len(samples)
    if n == 0:
        return 0
    total = sum(s * s for s in samples)
    return int(math.sqrt(total / n))


def _pcm_to_wav(chunks: list[bytes], sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(_normalize_pcm_for_stt(chunks))
    return buf.getvalue()


def list_input_devices() -> list[dict[str, Any]]:
    """Return available audio input devices (microphones)."""
    devices = sd.query_devices()
    try:
        default_in = sd.default.device[0]
    except Exception:
        default_in = -1

    result: list[dict[str, Any]] = []
    for idx, dev in enumerate(devices):
        if dev.get("max_input_channels", 0) > 0:
            result.append(
                {
                    "index": idx,
                    "name": str(dev.get("name", f"Device {idx}")),
                    "channels": int(dev.get("max_input_channels", 1)),
                    "samplerate": int(dev.get("default_samplerate", SAMPLE_RATE)),
                    "is_default": idx == default_in,
                }
            )
    return result


def get_active_mic_label(device_index: int | None = None) -> str:
    """Return a short human-readable label for the selected or default mic."""
    try:
        devices = list_input_devices()
        target_idx = get_mic_device() if device_index is None else device_index
        if target_idx is not None:
            for dev in devices:
                if dev["index"] == target_idx:
                    return f"[{dev['index']}] {dev['name']}"
        for dev in devices:
            if dev["is_default"]:
                return f"[{dev['index']}] {dev['name']} (по умолчанию)"
        if devices:
            return f"[{devices[0]['index']}] {devices[0]['name']}"
    except Exception:
        pass
    return "не обнаружен"


def _resolve_wasapi_default_input() -> tuple[int, int] | None:
    """Find Windows WASAPI default microphone index and native sample rate (e.g. 48 kHz)."""
    try:
        for host in sd.query_hostapis():
            if "wasapi" in str(host.get("name", "")).lower():
                idx = int(host.get("default_input_device", -1))
                if idx >= 0:
                    dev = sd.query_devices(idx)
                    if int(dev.get("max_input_channels", 0)) > 0:
                        sr = int(round(float(dev.get("default_samplerate", SAMPLE_RATE))))
                        return idx, (sr if sr > 0 else SAMPLE_RATE)
    except Exception:
        pass
    return None


def _downsample_to_16k(pcm_bytes: bytes, src_rate: int) -> bytes:
    """Convert native capture PCM (e.g. WASAPI 48 kHz) cleanly to 16 kHz mono int16."""
    if not pcm_bytes or src_rate == SAMPLE_RATE or src_rate <= 0:
        return pcm_bytes
    arr = np.frombuffer(pcm_bytes, dtype=np.int16)
    if arr.size == 0:
        return pcm_bytes
    if src_rate == 48000:
        usable = (arr.size // 3) * 3
        if usable <= 0:
            return pcm_bytes
        dec = np.round(arr[:usable].astype(np.float32).reshape(-1, 3).mean(axis=1)).astype(np.int16)
        return dec.tobytes()
    n_out = max(1, int(round(arr.size * SAMPLE_RATE / float(src_rate))))
    xp = np.linspace(0.0, 1.0, arr.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
    res = np.clip(np.round(np.interp(x_new, xp, arr.astype(np.float32))), -32768, 32767).astype(
        np.int16
    )
    return res.tobytes()

