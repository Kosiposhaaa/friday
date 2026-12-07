"""Audio PCM/WAV DSP utilities and special command classifiers for Telegram VoIP calls."""

from __future__ import annotations

import io
import re
from typing import Any
import wave

import numpy as np

OUT_SAMPLE_RATE = 48000
OUT_FRAME_BYTES = 960  # 10 ms mono int16 PCM @ 48 kHz
IN_SAMPLE_RATE = 16000
_SILENCE_FRAME = b"\x00" * OUT_FRAME_BYTES

_SLEEP_AND_HANGUP_RE = re.compile(
    r"\b(?:усып\w*|в\s+сон|спящ\w*\s+режим\w*)\b",
    re.IGNORECASE,
)
_HANGUP_RE = re.compile(
    r"^(?:(?:о|а|ну|вс[её]|ладно|хорошо|окей|ок|давай|спасибо|я\s+говорю)[,\s]+){0,6}"
    r"(?:пока|пока[-\s]+пока|до\s+связи|отбой)[.!?\s]*$|"
    r"\b(?:положи\s+трубку|брось\s+трубку|сбрось(?:\s+звонок)?|"
    r"повесь\s+трубку|выключай\s+звонок|вешай\s+трубку)\b",
    re.IGNORECASE,
)
_SCREENSHOT_RE = re.compile(
    r"\b(?:скин\w*|пришл\w*|отправ\w*|сдела\w*|покаж\w*)\s+(?:мне\s+)?(?:скрин\w*|экран)\b",
    re.IGNORECASE,
)

_scipy_resample_poly: Any = False  # False = unloaded, None = unavailable


def _get_scipy_resample_poly() -> Any:
    global _scipy_resample_poly
    if _scipy_resample_poly is False:
        try:
            from scipy.signal import resample_poly

            _scipy_resample_poly = resample_poly
        except Exception:  # pragma: no cover - optional optimization fallback
            _scipy_resample_poly = None
    return _scipy_resample_poly


def _resolve_call_target_id(configured_target: str, bot_owner_id: int) -> int | str | None:
    """Resolve target peer from FRIDAY_TG_CALL_TARGET or fallback to TELEGRAM_BOT_OWNER_ID."""
    raw = (configured_target or "").strip()
    if raw:
        if raw.lstrip("-").isdigit():
            return int(raw)
        clean = raw.lstrip("@").strip()
        return clean or None
    if bot_owner_id and int(bot_owner_id) > 0:
        return int(bot_owner_id)
    return None


def _classify_call_special_command(text: str) -> str:
    """Classify in-call special commands ('sleep_and_hangup', 'hangup', 'screenshot', or '')."""
    low = (text or "").strip().lower().strip(" .,!?")
    if not low:
        return ""
    if _SLEEP_AND_HANGUP_RE.search(low):
        return "sleep_and_hangup"
    if _SCREENSHOT_RE.search(low):
        return "screenshot"
    if _HANGUP_RE.search(low):
        return "hangup"
    return ""


def _pcm16_to_wav_bytes(pcm_bytes: bytes, sr: int = IN_SAMPLE_RATE) -> bytes:
    """Wrap raw mono int16 PCM bytes in a standard RIFF/WAVE header."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _calc_pcm_rms(pcm_bytes: bytes) -> float:
    """Return RMS amplitude for 16-bit signed mono PCM bytes."""
    usable = (len(pcm_bytes) // 2) * 2
    if usable <= 0:
        return 0.0
    arr = np.frombuffer(pcm_bytes[:usable], dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(arr * arr)))


def _normalize_call_pcm_16k(raw_pcm: bytes) -> bytes:
    """Remove DC offset and boost quiet 16 kHz VoIP PCM for clearer STT without clipping noise."""
    usable = (len(raw_pcm) // 2) * 2
    if usable <= 0:
        return b""
    arr = np.frombuffer(raw_pcm[:usable], dtype=np.int16).astype(np.float32)
    if arr.size == 0:
        return b""
    arr -= float(np.mean(arr))
    peak = float(np.max(np.abs(arr)))
    if 120.0 <= peak < 18000.0:
        gain = min(8.0, 18000.0 / peak)
        arr *= gain
    return np.clip(np.round(arr), -32768, 32767).astype(np.int16).tobytes()


def _upsample_24k_to_48k_stream(pcm_24k: bytes, prev_sample: int | None = None) -> tuple[bytes, int | None]:
    """Click-free 2x linear upsampling across consecutive 24 kHz PCM chunks."""
    usable = (len(pcm_24k) // 2) * 2
    if usable <= 0:
        return b"", prev_sample
    arr = np.frombuffer(pcm_24k[:usable], dtype=np.int16).astype(np.float32)
    if arr.size == 0:
        return b"", prev_sample
    out = np.empty(arr.size * 2, dtype=np.float32)
    out[1::2] = arr
    if prev_sample is None:
        out[0] = arr[0]
    else:
        out[0] = 0.5 * (float(prev_sample) + arr[0])
    if arr.size > 1:
        out[2::2] = 0.5 * (arr[:-1] + arr[1:])
    pcm_out = np.clip(np.round(out), -32768, 32767).astype(np.int16).tobytes()
    return pcm_out, int(arr[-1])


def _upsample_24k_to_48k_pcm(pcm_24k: bytes) -> bytes:
    """Resample 24 kHz mono int16 PCM to clean 48 kHz mono int16 PCM for WebRTC/Telegram VoIP."""
    usable = (len(pcm_24k) // 2) * 2
    if usable <= 0:
        return b""
    arr = np.frombuffer(pcm_24k[:usable], dtype=np.int16).astype(np.float32)
    if arr.size == 0:
        return b""
    resample_poly = _get_scipy_resample_poly()
    if resample_poly is not None:
        up = resample_poly(arr, 2, 1)
    else:
        x_old = np.arange(arr.size, dtype=np.float32)
        x_new = np.arange(arr.size * 2, dtype=np.float32) * 0.5
        up = np.interp(x_new, x_old, arr)
    return np.clip(np.round(up), -32768, 32767).astype(np.int16).tobytes()
