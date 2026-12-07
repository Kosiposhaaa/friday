"""Pure audio DSP, Pedalboard FX, WSOLA time-stretch, silence trimming, and WAV cache helpers."""

from __future__ import annotations

import array
import io
import math
import os
import re
import threading
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from friday.config import is_tts_ai_fx_enabled
from friday.core.storage_utils import atomic_write_bytes

TTS_SAMPLE_RATE = 24000
TTS_CACHE_MAX_BYTES: int = 35 * 1024 * 1024
TTS_CACHE_MAX_FILES: int = 300
_TTS_CACHE_PRUNE_INTERVAL_SEC: float = 60.0
_TTS_CACHE_PRUNE_EVERY_SAVES: int = 8
_TTS_CACHE_PRUNE_LOCK = threading.Lock()
_TTS_CACHE_SAVES_SINCE_PRUNE = 0
_TTS_CACHE_LAST_PRUNE_TS = 0.0

_AI_BOARD: Any = None
_AI_BOARD_LOCK = threading.Lock()


def _get_ai_pedalboard() -> Any:
    global _AI_BOARD
    with _AI_BOARD_LOCK:
        if _AI_BOARD is not None:
            return _AI_BOARD
        try:
            from pedalboard import Compressor, HighpassFilter, Limiter, PeakFilter, Pedalboard, Reverb

            _AI_BOARD = Pedalboard(
                [
                    HighpassFilter(cutoff_frequency_hz=95.0),
                    PeakFilter(cutoff_frequency_hz=3800.0, gain_db=2.5, q=1.1),
                    Compressor(threshold_db=-18.0, ratio=2.4, attack_ms=6.0, release_ms=80.0),
                    Reverb(room_size=0.14, damping=0.65, wet_level=0.06, dry_level=0.94),
                    Limiter(threshold_db=-1.0),
                ]
            )
        except Exception:
            _AI_BOARD = False
        return _AI_BOARD


def _apply_ai_voice_fx(
    pcm: bytes,
    sample_rate: int = TTS_SAMPLE_RATE,
    reset: bool = True,
) -> bytes:
    """Apply subtle onboard-AI Pedalboard DSP chain to 16-bit mono PCM (~2-4 ms)."""
    if not pcm or not is_tts_ai_fx_enabled():
        return pcm
    board = _get_ai_pedalboard()
    if not board:
        return pcm
    try:
        arr = np.frombuffer(pcm, dtype=np.int16)
        if arr.size == 0:
            return pcm
        audio = arr.astype(np.float32) / 32768.0
        with _AI_BOARD_LOCK:
            processed = board(audio, sample_rate, reset=reset)
        return np.clip(np.round(processed * 32767.0), -32768, 32767).astype(np.int16).tobytes()
    except Exception:
        return pcm


def _trim_silence_pcm(
    pcm_bytes: bytes,
    sample_rate: int = TTS_SAMPLE_RATE,
    threshold: int = 240,
    pad_start_ms: float = 12.0,
    pad_end_ms: float = 18.0,
) -> bytes:
    """Trim leading/trailing digital silence from 16-bit mono PCM via numpy."""
    if not pcm_bytes or len(pcm_bytes) < 4:
        return pcm_bytes
    arr = np.frombuffer(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)], dtype=np.int16)
    if arr.size < 16:
        return pcm_bytes
    active = np.flatnonzero(np.abs(arr.astype(np.int32)) > threshold)
    if active.size == 0:
        return pcm_bytes
    pad_s = max(0, int(round(sample_rate * pad_start_ms / 1000.0)))
    pad_e = max(0, int(round(sample_rate * pad_end_ms / 1000.0)))
    i0 = max(0, int(active[0]) - pad_s)
    i1 = min(arr.size, int(active[-1]) + 1 + pad_e)
    return arr[i0:i1].tobytes()


def _trim_leading_silence_pcm(
    pcm_bytes: bytes,
    sample_rate: int = TTS_SAMPLE_RATE,
    threshold: int = 240,
    pad_ms: float = 12.0,
) -> bytes:
    """Trim only leading digital silence for the first streamed chunk without cutting trailing breath."""
    if not pcm_bytes or len(pcm_bytes) < 4:
        return pcm_bytes
    arr = np.frombuffer(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)], dtype=np.int16)
    if arr.size < 16:
        return pcm_bytes
    active = np.flatnonzero(np.abs(arr.astype(np.int32)) > threshold)
    if active.size == 0:
        return pcm_bytes
    pad_s = max(0, int(round(sample_rate * pad_ms / 1000.0)))
    i0 = max(0, int(active[0]) - pad_s)
    return arr[i0:].tobytes()


def _crossfade_boundary_pcm(
    prev_tail: bytes,
    next_pcm: bytes,
    crossfade_ms: float = 24.0,
    gap_ms: float = 95.0,
    sample_rate: int = TTS_SAMPLE_RATE,
) -> bytes:
    """Blend sentence/clause boundary smoothly with optional brief natural pause."""
    if not prev_tail:
        return next_pcm
    if not next_pcm:
        return prev_tail
    tail_arr = np.frombuffer(prev_tail[: len(prev_tail) - (len(prev_tail) % 2)], dtype=np.int16).astype(np.float32)
    next_arr = np.frombuffer(next_pcm[: len(next_pcm) - (len(next_pcm) % 2)], dtype=np.int16).astype(np.float32)
    if tail_arr.size == 0:
        return next_pcm
    if next_arr.size == 0:
        return prev_tail

    cf_n = max(8, int(round(sample_rate * crossfade_ms / 1000.0)))
    if gap_ms <= 0.0:
        ov = min(cf_n, tail_arr.size, next_arr.size)
        t = np.linspace(0.0, np.pi, ov, dtype=np.float32)
        fade_in = 0.5 * (1.0 - np.cos(t))
        fade_out = 1.0 - fade_in
        mixed = tail_arr[-ov:] * fade_out + next_arr[:ov] * fade_in
        parts: list[np.ndarray] = []
        if tail_arr.size > ov:
            parts.append(tail_arr[:-ov])
        parts.append(mixed)
        if next_arr.size > ov:
            parts.append(next_arr[ov:])
        joined = np.concatenate(parts)
        return np.clip(np.round(joined), -32768, 32767).astype(np.int16).tobytes()

    out_n = min(cf_n, tail_arr.size)
    in_n = min(max(8, cf_n // 2), next_arr.size)
    tail_mod = tail_arr.copy()
    next_mod = next_arr.copy()
    t_out = np.linspace(0.0, np.pi, out_n, dtype=np.float32)
    tail_mod[-out_n:] *= 0.5 * (1.0 + np.cos(t_out))
    t_in = np.linspace(0.0, np.pi, in_n, dtype=np.float32)
    next_mod[:in_n] *= 0.5 * (1.0 - np.cos(t_in))
    gap_n = max(0, int(round(sample_rate * gap_ms / 1000.0)))
    gap = np.zeros(gap_n, dtype=np.float32)
    joined = np.concatenate([tail_mod, gap, next_mod])
    return np.clip(np.round(joined), -32768, 32767).astype(np.int16).tobytes()


def _resample_int16_mono(pcm_bytes: bytes, src_rate: int, dst_rate: int = TTS_SAMPLE_RATE) -> bytes:
    """Lightweight linear resampler for 16-bit mono PCM when WAV rate differs from 24 kHz."""
    if not pcm_bytes or src_rate == dst_rate or src_rate <= 0:
        return pcm_bytes
    src = memoryview(pcm_bytes).cast("h")
    n_src = len(src)
    if n_src < 2:
        return pcm_bytes
    n_dst = max(1, int(round(n_src * dst_rate / float(src_rate))))
    out = bytearray(n_dst * 2)
    dst_view = memoryview(out).cast("h")
    ratio = (n_src - 1) / float(max(1, n_dst - 1))
    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = src[idx]
        s1 = src[idx + 1] if idx + 1 < n_src else s0
        dst_view[i] = int(round(s0 + (s1 - s0) * frac))
    return bytes(out)


_WSOLA_WIN_24K = 720
_WSOLA_HANN_24K: tuple[float, ...] = tuple(
    0.5 * (1.0 - math.cos(2.0 * math.pi * i / _WSOLA_WIN_24K))
    for i in range(_WSOLA_WIN_24K)
)


def _time_stretch_pcm(
    pcm_bytes: bytes,
    speed: float,
    sample_rate: int = TTS_SAMPLE_RATE,
) -> bytes:
    """Pitch-preserving WSOLA time-stretch for 16-bit mono PCM (0.70 .. 1.40)."""
    if not pcm_bytes:
        return pcm_bytes
    spd = max(0.70, min(1.40, float(speed)))
    if abs(spd - 1.0) < 0.02:
        return pcm_bytes

    src = array.array("h")
    src.frombytes(pcm_bytes)
    n_in = len(src)

    win = _WSOLA_WIN_24K if sample_rate == TTS_SAMPLE_RATE else max(256, int(round(sample_rate * 0.030)) // 2 * 2)
    syn_hop = win // 2
    if n_in < win + 16:
        return pcm_bytes

    hann = _WSOLA_HANN_24K if win == _WSOLA_WIN_24K else tuple(
        0.5 * (1.0 - math.cos(2.0 * math.pi * i / win)) for i in range(win)
    )
    radius = max(48, win // 7)
    corr_step = 6
    lag_step = 6

    n_out_est = max(win, int(round(n_in / spd)))
    out_buf = [0.0] * (n_out_est + win + 4)

    for i in range(win):
        out_buf[i] = float(src[i]) * hann[i]

    prev_pos = 0
    out_pos = syn_hop
    max_start = n_in - win

    while True:
        nom_pos = int(round(out_pos * spd))
        if nom_pos >= max_start:
            break
        natural_pos = min(max_start, prev_pos + syn_hop)
        lo = max(0, nom_pos - radius)
        hi = min(max_start, nom_pos + radius)

        best_pos = nom_pos
        best_err = float("inf")
        for cand in range(lo, hi + 1, lag_step):
            err = 0
            for j in range(0, syn_hop, corr_step):
                d = src[cand + j] - src[natural_pos + j]
                err += d if d >= 0 else -d
            score = err + abs(cand - nom_pos) * 4
            if score < best_err:
                best_err = score
                best_pos = cand

        r_lo = max(lo, best_pos - lag_step)
        r_hi = min(hi, best_pos + lag_step)
        for cand in range(r_lo, r_hi + 1, 2):
            err = 0
            for j in range(0, syn_hop, corr_step):
                d = src[cand + j] - src[natural_pos + j]
                err += d if d >= 0 else -d
            score = err + abs(cand - nom_pos) * 4
            if score < best_err:
                best_err = score
                best_pos = cand

        if out_pos + win > len(out_buf):
            out_buf.extend([0.0] * (out_pos + win - len(out_buf)))

        for i in range(win):
            out_buf[out_pos + i] += src[best_pos + i] * hann[i]

        prev_pos = best_pos
        out_pos += syn_hop

    valid_len = min(len(out_buf), out_pos + syn_hop)
    out_arr = array.array("h")
    out_arr.extend(
        max(-32768, min(32767, int(round(out_buf[i]))))
        for i in range(valid_len)
    )
    return out_arr.tobytes()


def _apply_edge_fade(
    pcm_bytes: bytes,
    fade_ms: float = 10.0,
    sample_rate: int = TTS_SAMPLE_RATE,
    head: bool = True,
    tail: bool = True,
) -> bytes:
    """Apply smooth raised-cosine fade-in/out to prevent clicks on short utterances."""
    if not pcm_bytes or (not head and not tail):
        return pcm_bytes
    arr = array.array("h")
    arr.frombytes(pcm_bytes)
    n = len(arr)
    fade_n = min(n // 4, max(8, int(round(sample_rate * fade_ms / 1000.0))))
    if fade_n < 4:
        return pcm_bytes
    for i in range(fade_n):
        gain = 0.5 * (1.0 - math.cos(math.pi * i / fade_n))
        if head:
            arr[i] = int(round(arr[i] * gain))
        if tail:
            arr[n - 1 - i] = int(round(arr[n - 1 - i] * gain))
    return arr.tobytes()


def _decode_gemini_audio(blob: bytes, mime_type: str = "") -> bytes:
    """Normalize Gemini audio/wav or audio/pcm payload to 24 kHz 16-bit mono PCM."""
    if not blob:
        return b""
    mt = (mime_type or "").lower()
    if "wav" in mt or blob[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(blob), "rb") as wf:
                channels = wf.getnchannels()
                width = wf.getsampwidth()
                rate = wf.getframerate()
                frames = wf.readframes(wf.getnframes())
            if width == 2:
                if channels == 2:
                    stereo = memoryview(frames).cast("h")
                    mono = bytearray((len(stereo) // 2) * 2)
                    mview = memoryview(mono).cast("h")
                    for i in range(len(mview)):
                        mview[i] = (stereo[i * 2] + stereo[i * 2 + 1]) // 2
                    frames = bytes(mono)
                return _resample_int16_mono(frames, rate, TTS_SAMPLE_RATE)
        except Exception:
            pass

    rate_match = re.search(r"rate=(\d+)", mt)
    src_rate = int(rate_match.group(1)) if rate_match else TTS_SAMPLE_RATE
    return _resample_int16_mono(blob, src_rate, TTS_SAMPLE_RATE)


def prune_tts_cache(
    cache_dir: Path,
    *,
    max_bytes: int = TTS_CACHE_MAX_BYTES,
    max_files: int = TTS_CACHE_MAX_FILES,
) -> dict[str, int]:
    """Enforce bounded LRU size and file count limits on the WAV cache directory."""
    if not cache_dir.is_dir():
        return {"removed": 0, "remaining": 0, "bytes": 0}

    now = time.time()
    entries: list[tuple[float, int, Path]] = []
    for item in cache_dir.iterdir():
        try:
            if not item.is_file():
                continue
            st = item.stat()
            if item.suffix == ".tmp" and (now - st.st_mtime) > 300.0:
                item.unlink(missing_ok=True)
                continue
            if item.suffix.lower() != ".wav":
                continue
            entries.append((st.st_mtime, st.st_size, item))
        except OSError:
            continue

    total_bytes = sum(size for _, size, _ in entries)
    remaining = len(entries)
    if total_bytes <= max_bytes and remaining <= max_files:
        return {"removed": 0, "remaining": remaining, "bytes": total_bytes}

    entries.sort(key=lambda row: row[0])
    removed = 0
    for _mtime, size, wav_path in entries:
        if total_bytes <= max_bytes and remaining <= max_files:
            break
        try:
            wav_path.unlink(missing_ok=True)
            total_bytes -= size
            remaining -= 1
            removed += 1
        except OSError:
            continue

    return {"removed": removed, "remaining": remaining, "bytes": max(0, total_bytes)}


def _maybe_prune_tts_cache(cache_dir: Path) -> None:
    """Run LRU cache pruning periodically rather than scanning on every single save."""
    global _TTS_CACHE_SAVES_SINCE_PRUNE, _TTS_CACHE_LAST_PRUNE_TS
    now = time.monotonic()
    with _TTS_CACHE_PRUNE_LOCK:
        _TTS_CACHE_SAVES_SINCE_PRUNE += 1
        should_prune = (
            _TTS_CACHE_SAVES_SINCE_PRUNE >= _TTS_CACHE_PRUNE_EVERY_SAVES
            or (now - _TTS_CACHE_LAST_PRUNE_TS) >= _TTS_CACHE_PRUNE_INTERVAL_SEC
        )
        if not should_prune:
            return
        _TTS_CACHE_SAVES_SINCE_PRUNE = 0
        _TTS_CACHE_LAST_PRUNE_TS = now
    prune_tts_cache(cache_dir)


def _save_wav(path: Path, pcm: bytes) -> None:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(TTS_SAMPLE_RATE)
        wf.writeframes(pcm)
    atomic_write_bytes(path, buf.getvalue())
    if path.parent.name == "tts":
        try:
            _maybe_prune_tts_cache(path.parent)
        except Exception:
            pass


def _load_wav(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    try:
        st = path.stat()
        with wave.open(str(path), "rb") as wf:
            data = wf.readframes(wf.getnframes())
        if (time.time() - st.st_mtime) > 3600.0:
            try:
                os.utime(path, None)
            except OSError:
                pass
        return data
    except Exception:
        return None
