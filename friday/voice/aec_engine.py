"""Real-time Windows WASAPI Loopback + WebRTC Acoustic Echo Cancellation (AEC)."""

from __future__ import annotations

from collections import deque
import threading
from typing import Any

import numpy as np

try:
    import pyaudiowpatch as _pya
    from aec_audio_processing import AudioProcessor as _WebRtcAudioProcessor

    _AEC_AVAILABLE = True
except Exception as _imp_exc:
    _pya = None  # type: ignore[assignment]
    _WebRtcAudioProcessor = None  # type: ignore[assignment]
    _AEC_AVAILABLE = False
    _AEC_IMPORT_ERR = str(_imp_exc)
else:
    _AEC_IMPORT_ERR = ""

_TARGET_SR = 16000
_FRAME_BYTES = 320  # 10 ms mono int16 at 16 kHz (160 samples * 2 bytes)
_SILENCE_FRAME = b"\x00" * _FRAME_BYTES


def _to_16k_mono(pcm_bytes: bytes, src_rate: int, channels: int) -> bytes:
    """Convert multi-channel native WASAPI loopback PCM to 16 kHz mono int16."""
    if not pcm_bytes:
        return b""
    arr = np.frombuffer(pcm_bytes, dtype=np.int16)
    if arr.size == 0:
        return b""
    ch = max(1, int(channels))
    if ch > 1:
        usable = (arr.size // ch) * ch
        if usable <= 0:
            return b""
        mono = arr[:usable].reshape(-1, ch).astype(np.float32).mean(axis=1)
    else:
        mono = arr.astype(np.float32)

    sr = max(8000, int(src_rate))
    if sr == _TARGET_SR:
        return np.clip(np.round(mono), -32768, 32767).astype(np.int16).tobytes()
    if sr == 48000:
        usable3 = (mono.size // 3) * 3
        if usable3 <= 0:
            return b""
        return np.clip(np.round(mono[:usable3].reshape(-1, 3).mean(axis=1)), -32768, 32767).astype(np.int16).tobytes()

    n_out = max(1, int(round(mono.size * _TARGET_SR / float(sr))))
    xp = np.linspace(0.0, 1.0, mono.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
    res = np.clip(np.round(np.interp(x_new, xp, mono)), -32768, 32767).astype(np.int16)
    return res.tobytes()


class WasapiAecProcessor:
    """Subtracts live speaker playback (WASAPI Loopback) from 16 kHz mic chunks via WebRTC AEC."""

    def __init__(self, stream_delay_ms: int = 50) -> None:
        self._delay_ms = max(0, min(500, int(stream_delay_ms)))
        self._lock = threading.Lock()
        self._far_frames: deque[bytes] = deque(maxlen=25)
        self._far_accum = bytearray()
        self._pa: Any = None
        self._stream: Any = None
        self._ap: Any = None
        self._loopback_rate: int = 48000
        self._loopback_channels: int = 2
        self._loopback_name: str = ""
        self._active: bool = False
        self._last_error: str = _AEC_IMPORT_ERR

    @property
    def is_available(self) -> bool:
        return _AEC_AVAILABLE

    @property
    def is_active(self) -> bool:
        return self._active and self._ap is not None

    def _init_apm(self) -> Any:
        if not _AEC_AVAILABLE or _WebRtcAudioProcessor is None:
            return None
        ap = _WebRtcAudioProcessor(enable_aec=True, enable_ns=True, enable_agc=True)
        ap.set_stream_format(_TARGET_SR, 1)
        ap.set_reverse_stream_format(_TARGET_SR, 1)
        ap.set_stream_delay(self._delay_ms)
        return ap

    def start(self) -> bool:
        """Start WASAPI Loopback capture and WebRTC AudioProcessor."""
        with self._lock:
            if self._active:
                return True
            if not _AEC_AVAILABLE or _pya is None:
                self._last_error = _AEC_IMPORT_ERR or "PyAudioWPatch / aec-audio-processing не установлены."
                return False

            try:
                pa = _pya.PyAudio()
                dev = pa.get_default_wasapi_loopback()
                sr = int(round(float(dev.get("defaultSampleRate", 48000))))
                ch = max(1, int(dev.get("maxInputChannels", 2)))
                fpb = max(160, int(round(sr * 0.02)))  # 20 ms native loopback blocks

                self._loopback_rate = sr
                self._loopback_channels = ch
                self._loopback_name = str(dev.get("name") or "WASAPI Loopback")
                self._far_frames.clear()
                self._far_accum.clear()
                self._ap = self._init_apm()

                def _cb(in_data: bytes, _frame_count: int, _time_info: Any, _status_flags: int) -> tuple[None, int]:
                    if in_data:
                        pcm_16k = _to_16k_mono(in_data, self._loopback_rate, self._loopback_channels)
                        if pcm_16k:
                            with self._lock:
                                self._far_accum.extend(pcm_16k)
                                while len(self._far_accum) >= _FRAME_BYTES:
                                    self._far_frames.append(bytes(self._far_accum[:_FRAME_BYTES]))
                                    del self._far_accum[:_FRAME_BYTES]
                    return (None, _pya.paContinue)

                stream = pa.open(
                    format=_pya.paInt16,
                    channels=ch,
                    rate=sr,
                    input=True,
                    input_device_index=int(dev["index"]),
                    frames_per_buffer=fpb,
                    stream_callback=_cb,
                )
                stream.start_stream()
                self._pa = pa
                self._stream = stream
                self._active = True
                self._last_error = ""
                return True
            except Exception as exc:
                self._last_error = str(exc)
                self._cleanup_unlocked()
                return False

    def _cleanup_unlocked(self) -> None:
        self._active = False
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None
        self._ap = None
        self._far_frames.clear()
        self._far_accum.clear()

    def stop(self) -> None:
        """Stop WASAPI Loopback stream and release WebRTC resources."""
        with self._lock:
            self._cleanup_unlocked()

    def set_enabled(self, enabled: bool) -> bool:
        """Enable or disable real-time AEC."""
        if enabled:
            return self.start()
        self.stop()
        return True

    def process_100ms(self, mic_pcm_16k: bytes, far_override_16k: bytes | None = None) -> bytes:
        """Process a 16 kHz mono int16 mic chunk in 10 ms (320-byte) slices through WebRTC AEC."""
        if not mic_pcm_16k or len(mic_pcm_16k) < _FRAME_BYTES:
            return mic_pcm_16k

        with self._lock:
            ap = self._ap
            if ap is None:
                return mic_pcm_16k

            far_list: list[bytes] = []
            if far_override_16k is not None:
                n_need = len(mic_pcm_16k) // _FRAME_BYTES
                for i in range(n_need):
                    sl = far_override_16k[i * _FRAME_BYTES : (i + 1) * _FRAME_BYTES]
                    far_list.append(sl if len(sl) == _FRAME_BYTES else _SILENCE_FRAME)
            else:
                # Trim backlog > 120 ms to prevent clock-drift misalignment
                while len(self._far_frames) > 12:
                    self._far_frames.popleft()
                n_need = len(mic_pcm_16k) // _FRAME_BYTES
                for _ in range(n_need):
                    far_list.append(self._far_frames.popleft() if self._far_frames else _SILENCE_FRAME)

            out = bytearray()
            total_aligned = (len(mic_pcm_16k) // _FRAME_BYTES) * _FRAME_BYTES
            try:
                for idx in range(len(far_list)):
                    off = idx * _FRAME_BYTES
                    near_frame = mic_pcm_16k[off : off + _FRAME_BYTES]
                    ap.process_reverse_stream(far_list[idx])
                    cleaned = ap.process_stream(near_frame)
                    out.extend(cleaned if isinstance(cleaned, (bytes, bytearray)) and len(cleaned) == _FRAME_BYTES else near_frame)
                if total_aligned < len(mic_pcm_16k):
                    out.extend(mic_pcm_16k[total_aligned:])
                return bytes(out)
            except Exception:
                return mic_pcm_16k

    def status(self) -> dict[str, Any]:
        return {
            "available": _AEC_AVAILABLE,
            "active": self.is_active,
            "loopback_device": self._loopback_name,
            "error": self._last_error,
        }
