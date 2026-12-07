"""Real-time streaming local GigaAM-v4 (Sber) ONNX speech-to-text (NumPy + onnxruntime)."""

from __future__ import annotations

from collections.abc import Callable
import gc
import io
import os
from pathlib import Path
import queue
import tarfile
import threading
import time
from typing import Any
import wave

import numpy as np

from friday.config import MODELS_DIR
from friday.logger import log_event

GIGAAM_STREAM_DIR: Path = MODELS_DIR / "gigaam-v4-rnnt-stream"
_STREAM_TAR_URL = (
    "https://huggingface.co/Tdhdcd/gigaam-v4-rnnt-stream-int8-onnx/resolve/main/gigaam-v4-rnnt-stream-int8.tar"
)
_REQUIRED_STREAM_FILES = (
    "frontend.onnx",
    "step.onnx",
    "decoder.onnx",
    "joint.onnx",
    "pieces.txt",
)
_TAR_TOTAL_BYTES = 250_695_680
_LOG_MEL_FLOOR = float(np.log(1e-9))

_ENGINE_LOCK = threading.Lock()
_ENGINE: _GigaamOnnxEngine | None = None
_DL_LOCK = threading.Lock()
_DL_STATE: dict[str, Any] = {
    "downloading": False,
    "progress_pct": 0,
    "downloaded_mb": 0.0,
    "total_mb": round(_TAR_TOTAL_BYTES / (1024 * 1024), 1),
    "error": "",
}


def get_gigaam_context_ms() -> int:
    """Return configured lookahead context in ms (160, 320, or 640; default 320)."""
    raw = os.getenv("FRIDAY_GIGAAM_CONTEXT_MS", "320").strip()
    try:
        val = int(raw)
    except ValueError:
        val = 320
    return val if val in {160, 320, 640} else 320


def get_gigaam_idle_unload_sec() -> int:
    """Return idle timeout (seconds) after which streaming GigaAM unloads to free ~280 MB RAM (0=disable)."""
    raw = os.getenv("FRIDAY_GIGAAM_IDLE_UNLOAD_SEC", "0").strip()
    try:
        val = int(raw)
    except ValueError:
        val = 0
    return 0 if val <= 0 else max(15, val)


def is_gigaam_streaming_installed() -> bool:
    """Return True if all 5 GigaAM-v4 streaming ONNX files exist on disk."""
    return all((GIGAAM_STREAM_DIR / fname).is_file() for fname in _REQUIRED_STREAM_FILES)


def get_gigaam_streaming_status() -> dict[str, Any]:
    """Return installation and download progress status for GigaAM-v4 streaming ONNX."""
    with _DL_LOCK:
        st = dict(_DL_STATE)
    st["installed"] = is_gigaam_streaming_installed()
    st["model_dir"] = str(GIGAAM_STREAM_DIR)
    st["context_ms"] = get_gigaam_context_ms()
    return st


def download_gigaam_streaming_model(force: bool = False) -> dict[str, Any]:
    """Download and unpack GigaAM-v4 INT8 streaming ONNX archive into models/gigaam-v4-rnnt-stream/."""
    global _ENGINE
    with _DL_LOCK:
        if _DL_STATE["downloading"]:
            return {"status": "downloading", **get_gigaam_streaming_status()}
        if is_gigaam_streaming_installed() and not force:
            return {"status": "already_installed", **get_gigaam_streaming_status()}
        _DL_STATE.update(
            {
                "downloading": True,
                "progress_pct": 0,
                "downloaded_mb": 0.0,
                "total_mb": round(_TAR_TOTAL_BYTES / (1024 * 1024), 1),
                "error": "",
            }
        )

    GIGAAM_STREAM_DIR.mkdir(parents=True, exist_ok=True)
    tar_part = GIGAAM_STREAM_DIR / "gigaam-v4-rnnt-stream-int8.tar.part"
    try:
        from friday.network import get_httpx_client_kwargs, httpx2

        downloaded = 0
        with httpx2.Client(**get_httpx_client_kwargs(), timeout=120.0, follow_redirects=True) as client:
            with client.stream("GET", _STREAM_TAR_URL) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code} при скачивании GigaAM streaming")
                total_hdr = int(resp.headers.get("content-length") or _TAR_TOTAL_BYTES)
                total_mb = round(max(_TAR_TOTAL_BYTES, total_hdr) / (1024 * 1024), 1)
                with _DL_LOCK:
                    _DL_STATE["total_mb"] = total_mb
                with open(tar_part, "wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 512):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        downloaded += len(chunk)
                        pct = min(95, int((downloaded / max(1, total_hdr)) * 95))
                        with _DL_LOCK:
                            _DL_STATE["downloaded_mb"] = round(downloaded / (1024 * 1024), 1)
                            _DL_STATE["progress_pct"] = pct

        extracted: set[str] = set()
        required_set = set(_REQUIRED_STREAM_FILES)
        with tarfile.open(tar_part, "r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                name = Path(member.name).name
                if name not in required_set:
                    continue
                src = tf.extractfile(member)
                if src is None:
                    continue
                tmp_out = GIGAAM_STREAM_DIR / f"{name}.part"
                with open(tmp_out, "wb") as out_fh:
                    out_fh.write(src.read())
                tmp_out.replace(GIGAAM_STREAM_DIR / name)
                extracted.add(name)
        tar_part.unlink(missing_ok=True)
        missing = sorted(required_set - extracted)
        if missing:
            raise RuntimeError(f"В архиве отсутствуют файлы: {', '.join(missing)}")

        with _ENGINE_LOCK:
            _ENGINE = None
        with _DL_LOCK:
            _DL_STATE.update({"downloading": False, "progress_pct": 100, "error": ""})
        return {"status": "ok", **get_gigaam_streaming_status()}
    except Exception as exc:
        try:
            tar_part.unlink(missing_ok=True)
        except Exception:
            pass
        with _DL_LOCK:
            _DL_STATE.update({"downloading": False, "error": str(exc)})
        return {"status": "error", "error": str(exc), **get_gigaam_streaming_status()}


def _build_htk_mel_filterbank(
    *,
    sample_rate: int = 16000,
    n_fft: int = 320,
    n_mels: int = 64,
    f_min: float = 0.0,
    f_max: float = 8000.0,
) -> np.ndarray:
    """Build exact torchaudio-compatible HTK triangular mel filterbank (n_mels, n_fft//2 + 1)."""
    n_freqs = n_fft // 2 + 1
    all_freqs = np.linspace(0.0, sample_rate / 2.0, n_freqs, dtype=np.float64)
    m_min = 2595.0 * np.log10(1.0 + f_min / 700.0)
    m_max = 2595.0 * np.log10(1.0 + f_max / 700.0)
    m_pts = np.linspace(m_min, m_max, n_mels + 2, dtype=np.float64)
    f_pts = 700.0 * (10.0 ** (m_pts / 2595.0) - 1.0)
    f_diff = np.maximum(f_pts[1:] - f_pts[:-1], 1e-12)
    slopes = f_pts[np.newaxis, :] - all_freqs[:, np.newaxis]
    down = (-slopes[:, :-2]) / f_diff[:-1]
    up = slopes[:, 2:] / f_diff[1:]
    fb = np.maximum(0.0, np.minimum(down, up))
    return fb.T.astype(np.float32)


class _StreamingLogMel:
    """Incremental 64-bin HTK Log-Mel extractor matching ai-sage/GigaAM-v4 (center=False)."""

    _WINDOW = np.hanning(321)[:-1].astype(np.float32)
    _FBANK = _build_htk_mel_filterbank()

    def __init__(self) -> None:
        self._buf = np.empty(0, dtype=np.float32)

    def reset(self) -> None:
        """Clear unconsumed audio samples."""
        self._buf = np.empty(0, dtype=np.float32)

    def push(self, samples: np.ndarray) -> np.ndarray:
        """Append float32 16 kHz mono samples and return any complete (64, T) log-mel frames."""
        if samples.size == 0:
            return np.empty((64, 0), dtype=np.float32)
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        self._buf = np.concatenate((self._buf, arr)) if self._buf.size else arr
        if self._buf.size < 320:
            return np.empty((64, 0), dtype=np.float32)
        n_frames = (self._buf.size - 320) // 160 + 1
        mel = self._compute_frames(self._buf, n_frames)
        consumed = n_frames * 160
        self._buf = self._buf[consumed:].copy() if consumed < self._buf.size else np.empty(0, dtype=np.float32)
        return mel

    def flush_tail(self) -> np.ndarray:
        """Pad any leftover tail samples up to 320, emit remaining mel frames, and clear buffer."""
        if self._buf.size == 0:
            return np.empty((64, 0), dtype=np.float32)
        buf = self._buf
        self._buf = np.empty(0, dtype=np.float32)
        if buf.size < 320:
            buf = np.pad(buf, (0, 320 - buf.size))
            n_frames = 1
        else:
            rem = buf.size - 320
            pad = (160 - (rem % 160)) % 160
            if pad:
                buf = np.pad(buf, (0, pad))
            n_frames = (buf.size - 320) // 160 + 1
        return self._compute_frames(buf, n_frames)

    @classmethod
    def _compute_frames(cls, wave_arr: np.ndarray, n_frames: int) -> np.ndarray:
        stride = wave_arr.strides[0]
        frames = np.lib.stride_tricks.as_strided(
            wave_arr,
            shape=(n_frames, 320),
            strides=(160 * stride, stride),
        )
        spec = np.fft.rfft(frames * cls._WINDOW, n=320, axis=-1)
        power = spec.real * spec.real + spec.imag * spec.imag
        mel = cls._FBANK @ power.T
        return np.log(np.clip(mel, 1e-9, 1e9)).astype(np.float32)


def _zero_state_specs(session: Any, prefix: str) -> list[tuple[str, tuple[int, ...]]]:
    specs: list[tuple[str, tuple[int, ...]]] = []
    for inp in session.get_inputs():
        if not inp.name.startswith(prefix):
            continue
        suffix = inp.name[len(prefix) :]
        if not suffix.isdigit() or "float" not in str(inp.type).lower():
            continue
        shape = tuple(int(dim) if isinstance(dim, int) and dim > 0 else 1 for dim in inp.shape)
        specs.append((inp.name, shape))
    return specs


def _load_pieces(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _decode_pieces(tokens: list[int], pieces: list[str]) -> str:
    n_pieces = len(pieces)
    text = "".join(pieces[idx] for idx in tokens if 0 <= idx < n_pieces)
    return text.replace("\u2581", " ").strip()


class _GigaamOnnxEngine:
    """Thread-safe shared ORT InferenceSessions for GigaAM-v4 streaming INT8 ONNX."""

    def __init__(self, model_dir: Path | None = None) -> None:
        import onnxruntime as ort

        self.model_dir = model_dir or GIGAAM_STREAM_DIR
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")

        providers = ["CPUExecutionProvider"]
        self.frontend = ort.InferenceSession(str(self.model_dir / "frontend.onnx"), opts, providers=providers)
        self.step = ort.InferenceSession(str(self.model_dir / "step.onnx"), opts, providers=providers)
        self.decoder = ort.InferenceSession(str(self.model_dir / "decoder.onnx"), opts, providers=providers)
        self.joint = ort.InferenceSession(str(self.model_dir / "joint.onnx"), opts, providers=providers)

        self.pieces = _load_pieces(self.model_dir / "pieces.txt")
        self.blank_id = len(self.pieces)
        self.front_specs = _zero_state_specs(self.frontend, "front_")
        self.step_specs = _zero_state_specs(self.step, "cache_")

        blank_x = np.array([[self.blank_id]], dtype=np.int64)
        h0 = np.zeros((1, 1, 320), dtype=np.float32)
        c0 = np.zeros((1, 1, 320), dtype=np.float32)
        dec0, h_init, c_init = self.decoder.run(None, {"x": blank_x, "hi": h0, "ci": c0})
        self.init_dec = np.ascontiguousarray(dec0.transpose(0, 2, 1), dtype=np.float32)
        self.init_h = np.ascontiguousarray(h_init, dtype=np.float32)
        self.init_c = np.ascontiguousarray(c_init, dtype=np.float32)
        gc.collect()


def _get_engine() -> _GigaamOnnxEngine | None:
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is not None:
            return _ENGINE
        if not is_gigaam_streaming_installed():
            return None
        _ENGINE = _GigaamOnnxEngine(GIGAAM_STREAM_DIR)
        return _ENGINE


def unload_gigaam_streaming_engine() -> bool:
    """Release cached GigaAM-v4 ONNX sessions from memory and return True if unloaded."""
    global _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            return False
        _ENGINE = None
    gc.collect()
    return True


class GigaamOnnxStream:
    """Stateful single-utterance streaming decoder built on shared GigaAM-v4 ONNX sessions."""

    _MAX_SYMBOLS_PER_STEP = 10

    def __init__(self, future_context_ms: int | None = None, *, engine: Any | None = None) -> None:
        self._engine = engine if engine is not None else _get_engine()
        if self._engine is None:
            raise RuntimeError("GigaAM-v4 streaming model is not installed")
        ctx_ms = future_context_ms if future_context_ms in {160, 320, 640} else get_gigaam_context_ms()
        self.future_context_ms = ctx_ms
        self._chunk_frames = ctx_ms // 40
        self._mel_step = 4 * self._chunk_frames
        self._mel = _StreamingLogMel()
        self.reset()

    def reset(self) -> None:
        """Reset streaming encoder caches, RNN-T decoder states, and accumulated tokens."""
        eng = self._engine
        self._mel.reset()
        self._mel_buf = np.empty((64, 0), dtype=np.float32)
        self._front_states: dict[str, np.ndarray] = {
            name: np.zeros(shape, dtype=np.float32) for name, shape in eng.front_specs
        }
        self._step_states: dict[str, np.ndarray] = {
            name: np.zeros(shape, dtype=np.float32) for name, shape in eng.step_specs
        }
        self._position = 0
        self._cache_valid = 0
        self._dec_vec = eng.init_dec.copy()
        self._dec_h = eng.init_h.copy()
        self._dec_c = eng.init_c.copy()
        self._tokens: list[int] = []
        self._text = ""

    @property
    def text(self) -> str:
        """Current accumulated transcript for this utterance."""
        return self._text

    def accept_pcm16(self, pcm_bytes: bytes) -> str:
        """Feed raw 16 kHz mono int16 PCM audio and return incremental transcript."""
        if not pcm_bytes:
            return self._text
        n_bytes = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if n_bytes <= 0:
            return self._text
        samples = np.frombuffer(pcm_bytes[:n_bytes], dtype=np.int16).astype(np.float32) / 32768.0
        return self.accept_samples(samples)

    def accept_samples(self, samples: np.ndarray) -> str:
        """Feed float32 16 kHz mono samples in [-1, 1] and return incremental transcript."""
        new_mel = self._mel.push(samples)
        if new_mel.shape[1] > 0:
            self._mel_buf = np.concatenate((self._mel_buf, new_mel), axis=1) if self._mel_buf.shape[1] else new_mel
        step = self._mel_step
        while self._mel_buf.shape[1] >= step:
            chunk_mel = self._mel_buf[:, :step]
            self._mel_buf = (
                self._mel_buf[:, step:] if self._mel_buf.shape[1] > step else np.empty((64, 0), dtype=np.float32)
            )
            self._run_mel_chunk(chunk_mel, valid_mel_len=step)
        return self._text

    def flush(self) -> str:
        """Finalize any buffered tail audio and return complete utterance transcript."""
        tail_mel = self._mel.flush_tail()
        if tail_mel.shape[1] > 0:
            self._mel_buf = np.concatenate((self._mel_buf, tail_mel), axis=1) if self._mel_buf.shape[1] else tail_mel
        if self._mel_buf.shape[1] > 0:
            valid_len = int(self._mel_buf.shape[1])
            step = self._mel_step
            padded_len = ((valid_len + step - 1) // step) * step
            if padded_len > valid_len:
                pad = np.full((64, padded_len - valid_len), _LOG_MEL_FLOOR, dtype=np.float32)
                chunk_mel = np.concatenate((self._mel_buf, pad), axis=1)
            else:
                chunk_mel = self._mel_buf
            self._mel_buf = np.empty((64, 0), dtype=np.float32)
            self._run_mel_chunk(chunk_mel, valid_mel_len=valid_len)
        return self._text

    def _run_mel_chunk(self, chunk_mel: np.ndarray, *, valid_mel_len: int) -> None:
        eng = self._engine
        front_inputs: dict[str, Any] = {
            "features": np.ascontiguousarray(chunk_mel[np.newaxis, :, :], dtype=np.float32),
            "feature_lengths": np.array([valid_mel_len], dtype=np.int64),
            **self._front_states,
        }
        front_out = eng.frontend.run(None, front_inputs)
        pre_encoded = np.ascontiguousarray(front_out[0], dtype=np.float32)
        enc_lens = np.asarray(front_out[1], dtype=np.int64)
        for idx, (name, _) in enumerate(eng.front_specs):
            self._front_states[name] = np.ascontiguousarray(front_out[2 + idx], dtype=np.float32)

        valid_frames = int(enc_lens[0])
        if valid_frames <= 0:
            return

        step_inputs: dict[str, Any] = {
            "features": pre_encoded,
            "feature_lengths": enc_lens,
            "context_frames": np.array([self._chunk_frames], dtype=np.int64),
            "position": np.array([self._position], dtype=np.int64),
            "cache_valid": np.array([self._cache_valid], dtype=np.int64),
            **self._step_states,
        }
        step_out = eng.step.run(None, step_inputs)
        encoded = np.asarray(step_out[0], dtype=np.float32)
        out_lens = np.asarray(step_out[1], dtype=np.int64)
        self._position = int(np.asarray(step_out[2]).reshape(-1)[0])
        self._cache_valid = int(np.asarray(step_out[3]).reshape(-1)[0])
        for idx, (name, _) in enumerate(eng.step_specs):
            self._step_states[name] = np.ascontiguousarray(step_out[4 + idx], dtype=np.float32)

        n_out = min(int(out_lens[0]), int(encoded.shape[2]))
        if n_out <= 0:
            return

        emitted = False
        blank_id = eng.blank_id
        for t_idx in range(n_out):
            enc_t = np.ascontiguousarray(encoded[:, :, t_idx : t_idx + 1], dtype=np.float32)
            for _ in range(self._MAX_SYMBOLS_PER_STEP):
                logits = eng.joint.run(None, {"enc": enc_t, "dec": self._dec_vec})[0]
                sym = int(np.argmax(logits[0, 0, 0]))
                if sym == blank_id:
                    break
                self._tokens.append(sym)
                emitted = True
                dec_out, h_out, c_out = eng.decoder.run(
                    None,
                    {
                        "x": np.array([[sym]], dtype=np.int64),
                        "hi": self._dec_h,
                        "ci": self._dec_c,
                    },
                )
                self._dec_vec = np.ascontiguousarray(dec_out.transpose(0, 2, 1), dtype=np.float32)
                self._dec_h = np.ascontiguousarray(h_out, dtype=np.float32)
                self._dec_c = np.ascontiguousarray(c_out, dtype=np.float32)
        if emitted:
            self._text = _decode_pieces(self._tokens, eng.pieces)


def _decode_wav_to_16k_float32(wav_bytes: bytes) -> np.ndarray | None:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
    except Exception:
        return None
    if not frames or sampwidth != 2:
        return None
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if n_channels > 1:
        samples = samples.reshape(-1, n_channels).mean(axis=1)
    if framerate != 16000 and len(samples) > 1:
        target_len = max(1, int(round(len(samples) * 16000.0 / framerate)))
        xp = np.linspace(0.0, 1.0, len(samples), endpoint=False)
        x = np.linspace(0.0, 1.0, target_len, endpoint=False)
        samples = np.interp(x, xp, samples).astype(np.float32)
    return samples


def gigaam_stream_transcribe_wav(wav_bytes: bytes) -> str | None:
    """Transcribe a complete WAV buffer locally using GigaAM-v4 streaming ONNX sessions."""
    if not wav_bytes or not is_gigaam_streaming_installed():
        return None
    samples = _decode_wav_to_16k_float32(wav_bytes)
    if samples is None or len(samples) < 800:
        return None
    try:
        stream = GigaamOnnxStream()
        stream.accept_samples(samples)
        text = stream.flush().strip()
        return text or None
    except Exception:
        return None


class GigaamLiveStreamer:
    """Drop-in local real-time streaming STT client matching DeepgramLiveStreamer contract."""

    _SPEECH_RMS_THRESHOLD = 0.008
    _SILENCE_ENDPOINT_SEC = 0.58
    _TEXT_STABLE_SEC = 0.42
    _MAX_UTTERANCE_SEC = 18.0
    _IDLE_RESET_SEC = 1.25

    def __init__(
        self,
        on_live_result: Callable[[str, bool, bool], None],
        on_utterance_end: Callable[[str], None],
        on_log: Callable[[str], None] | None = None,
        *,
        stream_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.on_live_result = on_live_result
        self.on_utterance_end = on_utterance_end
        self.on_log = on_log
        self._stream_factory = stream_factory
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=120)
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._connected = False
        self._epoch = 0
        self._reset_needed = False

    def _log(self, msg: str) -> None:
        if self.on_log is not None:
            try:
                self.on_log(msg)
            except Exception:
                pass

    @property
    def is_connected(self) -> bool:
        """True while background GigaAM-v4 streaming worker thread is active."""
        return self._connected and not self._stop_evt.is_set()

    def start(self, keywords: list[str] | None = None) -> bool:
        """Launch streaming worker thread (initializing GigaAM eagerly or on first speech chunk)."""
        del keywords
        if self.is_connected:
            return True
        if self._stream_factory is None and not is_gigaam_streaming_installed():
            return False

        self._stop_evt.clear()
        with self._lock:
            self._connected = True
        self._thread = threading.Thread(
            target=self._run_worker,
            name="friday-gigaam-stream",
            daemon=True,
        )
        self._thread.start()
        self._log("🎙 GigaAM-v4 Streaming ONNX запущен")
        return True

    def stop(self) -> None:
        """Stop streaming worker thread, drain audio, and unload idle GigaAM engine."""
        self._stop_evt.set()
        with self._lock:
            self._connected = False
            self._epoch += 1
        self._drain_queue()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._stream_factory is None and get_gigaam_idle_unload_sec() > 0:
            unload_gigaam_streaming_engine()

    def reload(self, keywords: list[str] | None = None) -> None:
        """Clear partial utterance state without dropping local ONNX sessions."""
        del keywords
        self.clear_utterance()

    def clear_utterance(self) -> None:
        """Reset current utterance caches and drop queued chunks immediately."""
        with self._lock:
            self._epoch += 1
            self._reset_needed = True
        self._drain_queue()

    def send_audio(self, pcm_16k: bytes) -> None:
        """Enqueue a 16 kHz mono int16 PCM frame without blocking the audio loop."""
        if not self.is_connected or not pcm_16k:
            return
        try:
            self._queue.put_nowait(pcm_16k)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(pcm_16k)
            except queue.Full:
                pass

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _run_worker(self) -> None:
        stream: Any = None
        if self._stream_factory is not None or get_gigaam_idle_unload_sec() <= 0:
            try:
                stream = self._stream_factory() if self._stream_factory is not None else GigaamOnnxStream()
            except Exception as exc:
                self._log(f"⚠️ GigaAM-v4 Streaming ошибка инициализации: {exc}")
                with self._lock:
                    self._connected = False
                return

        with self._lock:
            cur_epoch = self._epoch
        last_emitted = ""
        last_speech_ts = 0.0
        last_audio_ts = 0.0
        last_text_change_ts = 0.0
        utt_start_ts = 0.0
        has_unflushed_audio = False
        last_activity_ts = time.monotonic()

        try:
            while not self._stop_evt.is_set():
                with self._lock:
                    if self._reset_needed or cur_epoch != self._epoch:
                        cur_epoch = self._epoch
                        self._reset_needed = False
                        if stream is not None:
                            stream.reset()
                        last_emitted = ""
                        last_speech_ts = 0.0
                        last_audio_ts = 0.0
                        last_text_change_ts = 0.0
                        utt_start_ts = 0.0
                        has_unflushed_audio = False

                try:
                    chunk = self._queue.get(timeout=0.08)
                except queue.Empty:
                    chunk = b""

                now = time.monotonic()
                if chunk:
                    with self._lock:
                        if self._reset_needed or cur_epoch != self._epoch:
                            continue
                    n_bytes = len(chunk) - (len(chunk) % 2)
                    if n_bytes <= 0:
                        continue
                    last_activity_ts = now
                    if stream is None:
                        try:
                            stream = GigaamOnnxStream()
                            log_event("GIGAAM_WAKE", "loaded streaming engine on speech")
                        except Exception as exc:
                            self._log(f"⚠️ GigaAM-v4 Streaming ошибка инициализации: {exc}")
                            with self._lock:
                                self._connected = False
                            return
                    samples = np.frombuffer(chunk[:n_bytes], dtype=np.int16).astype(np.float32) / 32768.0
                    rms = float(np.sqrt(np.mean(samples * samples)))
                    last_audio_ts = now
                    has_unflushed_audio = True
                    if rms >= self._SPEECH_RMS_THRESHOLD:
                        last_speech_ts = now
                        if utt_start_ts <= 0.0:
                            utt_start_ts = now

                    text = stream.accept_pcm16(chunk[:n_bytes]).strip()
                    with self._lock:
                        if self._reset_needed or cur_epoch != self._epoch:
                            continue
                    if text and text != last_emitted:
                        last_emitted = text
                        last_text_change_ts = now
                        if utt_start_ts <= 0.0:
                            utt_start_ts = now
                        if last_speech_ts <= 0.0:
                            last_speech_ts = now
                        self.on_live_result(text, False, False)

                if last_emitted and stream is not None:
                    silence_for = now - max(last_speech_ts, 0.0)
                    stable_for = now - last_text_change_ts
                    utt_len = now - utt_start_ts if utt_start_ts > 0.0 else 0.0
                    if (silence_for >= self._SILENCE_ENDPOINT_SEC and stable_for >= self._TEXT_STABLE_SEC) or (
                        utt_len >= self._MAX_UTTERANCE_SEC
                    ):
                        final_text = stream.flush().strip() or last_emitted
                        with self._lock:
                            stale = self._reset_needed or cur_epoch != self._epoch
                        stream.reset()
                        last_emitted = ""
                        last_speech_ts = 0.0
                        last_audio_ts = 0.0
                        last_text_change_ts = 0.0
                        utt_start_ts = 0.0
                        has_unflushed_audio = False
                        if not stale and final_text:
                            self.on_live_result(final_text, True, True)
                            self.on_utterance_end("")
                elif has_unflushed_audio and last_audio_ts > 0.0 and (now - last_audio_ts) >= self._IDLE_RESET_SEC:
                    if stream is not None:
                        stream.reset()
                    last_audio_ts = 0.0
                    last_speech_ts = 0.0
                    utt_start_ts = 0.0
                    has_unflushed_audio = False
                elif stream is not None and self._stream_factory is None and not chunk:
                    cur_idle = get_gigaam_idle_unload_sec()
                    if cur_idle > 0 and (now - last_activity_ts) >= cur_idle:
                        stream = None
                        if unload_gigaam_streaming_engine():
                            log_event("GIGAAM_IDLE", f"unloaded after {int(now - last_activity_ts)}s idle")
        finally:
            with self._lock:
                self._connected = False
