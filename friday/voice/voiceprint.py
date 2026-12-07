"""Local CPU speaker verification (voiceprint) using sherpa-onnx ONNX embeddings."""

from __future__ import annotations

import importlib.util
import math
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from friday.config import (
    MODELS_DIR,
    PROJECT_ROOT,
    get_voiceprint_threshold,
    is_voiceprint_enabled,
)
from friday.logger import log_event
from friday.network import get_httpx_client_kwargs

SAMPLE_RATE = 16000
VOICEPRINT_MODEL_NAME = "wespeaker_en_voxceleb_resnet34_LM.onnx"
VOICEPRINT_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
)
VOICEPRINT_MODEL_PATH = MODELS_DIR / "voiceprint" / VOICEPRINT_MODEL_NAME
VOICEPRINT_DATA_PATH = PROJECT_ROOT / "data" / "voiceprint.npz"
DEFAULT_VOICEPRINT_THRESHOLD = 0.58
VOICEPRINT_PROFILE_VERSION = 2

_HP_SOS_CACHE: dict[int, Any] = {}
_KALDI_FBANK_CACHE: dict[int, tuple[np.ndarray, np.ndarray]] = {}


def _get_kaldi_fbank_tables(sr: int = SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray]:
    cached = _KALDI_FBANK_CACHE.get(sr)
    if cached is not None:
        return cached
    frame_len, n_fft, n_mels = 400, 512, 80
    n = np.arange(frame_len, dtype=np.float64)
    win = ((0.5 - 0.5 * np.cos(2.0 * np.pi * n / frame_len)) ** 0.85).astype(np.float32)

    def _hz2mel(f: Any) -> Any:
        return 1127.0 * np.log(1.0 + np.asarray(f, dtype=np.float64) / 700.0)

    m_pts = np.linspace(float(_hz2mel(20.0)), float(_hz2mel(min(7600.0, sr / 2.0))), n_mels + 2)
    freqs = np.arange(n_fft // 2 + 1, dtype=np.float64) * (float(sr) / n_fft)
    f_mel = _hz2mel(freqs)
    fb = np.zeros((n_fft // 2 + 1, n_mels), dtype=np.float32)
    for m in range(n_mels):
        l_m, c_m, r_m = m_pts[m], m_pts[m + 1], m_pts[m + 2]
        up = (f_mel - l_m) / max(c_m - l_m, 1e-12)
        dn = (r_m - f_mel) / max(r_m - c_m, 1e-12)
        fb[:, m] = np.maximum(0.0, np.minimum(up, dn)).astype(np.float32)
    _KALDI_FBANK_CACHE[sr] = (win, fb)
    return win, fb


def _compute_kaldi_fbank_80(samples_f32: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    x = np.asarray(samples_f32, dtype=np.float32).reshape(-1) * 32768.0
    frame_len, frame_shift, n_fft = 400, 160, 512
    if x.size < frame_len:
        return np.empty((0, 80), dtype=np.float32)
    n_frames = 1 + (x.size - frame_len) // frame_shift
    idx = np.arange(frame_len)[None, :] + np.arange(n_frames)[:, None] * frame_shift
    frames = x[idx].astype(np.float32)
    frames = frames - np.mean(frames, axis=1, keepdims=True)
    pre = np.empty_like(frames)
    pre[:, 0] = frames[:, 0] * 0.03
    pre[:, 1:] = frames[:, 1:] - 0.97 * frames[:, :-1]
    win, fb_t = _get_kaldi_fbank_tables(sr)
    pre *= win[None, :]
    spec = np.fft.rfft(pre, n=n_fft, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
    return np.log(np.maximum(power @ fb_t, np.float32(1.1920929e-7))).astype(np.float32)


class _OnnxSpeakerStream:
    """Lightweight stream matching sherpa_onnx SpeakerEmbeddingExtractor stream API."""

    def __init__(self) -> None:
        self._parts: list[np.ndarray] = []
        self._sr: int = SAMPLE_RATE

    def accept_waveform(self, sample_rate: int = SAMPLE_RATE, waveform: Any = None, **kwargs: Any) -> None:
        wf = kwargs.get("waveform", waveform)
        sr = int(kwargs.get("sample_rate", sample_rate))
        self._sr = sr
        arr = np.asarray(wf, dtype=np.float32).reshape(-1)
        if arr.size > 0:
            self._parts.append(arr)

    def input_finished(self) -> None:
        pass

    def waveform(self) -> np.ndarray:
        if not self._parts:
            return np.empty(0, dtype=np.float32)
        return self._parts[0] if len(self._parts) == 1 else np.concatenate(self._parts)


class _OnnxSpeakerExtractor:
    """Direct onnxruntime runner for wespeaker ONNX (avoids loading second sherpa_onnx DLL)."""

    def __init__(self, model_path: str, num_threads: int = 2) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = num_threads
        opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        self._sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self._in_name = self._sess.get_inputs()[0].name

    def create_stream(self) -> _OnnxSpeakerStream:
        return _OnnxSpeakerStream()

    def is_ready(self, stream: _OnnxSpeakerStream) -> bool:
        return stream.waveform().size >= 400

    def compute(self, stream: _OnnxSpeakerStream) -> np.ndarray:
        feats = _compute_kaldi_fbank_80(stream.waveform(), sr=stream._sr)
        out = self._sess.run(None, {self._in_name: feats[None, :, :]})[0]
        return np.asarray(out[0], dtype=np.float32).reshape(-1)


def _pcm_to_float32(pcm_bytes: bytes) -> np.ndarray:
    """Convert 16 kHz mono int16 PCM bytes into contiguous float32 waveform in [-1.0, 1.0]."""
    if not pcm_bytes:
        return np.empty(0, dtype=np.float32)
    usable = (len(pcm_bytes) // 2) * 2
    if usable <= 0:
        return np.empty(0, dtype=np.float32)
    arr = np.frombuffer(pcm_bytes[:usable], dtype=np.int16).astype(np.float32)
    return np.ascontiguousarray(arr / 32768.0, dtype=np.float32)


def _apply_speech_highpass(samples: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Remove DC offset and sub-80 Hz rumble via pure-math 2nd-order Butterworth biquad (no scipy)."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return arr
    arr = arr - float(np.mean(arr))
    if sr < 4000 or arr.size < 64:
        return np.ascontiguousarray(arr, dtype=np.float32)
    coeffs = _HP_SOS_CACHE.get(sr)
    if coeffs is None:
        k = math.tan(math.pi * 80.0 / float(sr))
        k2 = k * k
        norm = 1.0 / (1.0 + math.sqrt(2.0) * k + k2)
        coeffs = (
            norm,
            -2.0 * norm,
            norm,
            2.0 * (k2 - 1.0) * norm,
            (1.0 - math.sqrt(2.0) * k + k2) * norm,
        )
        _HP_SOS_CACHE[sr] = coeffs
    b0, b1, b2, a1, a2 = coeffs
    z1 = 0.0
    z2 = 0.0
    xs = arr.tolist()
    out = [0.0] * len(xs)
    for i, x in enumerate(xs):
        y = b0 * x + z1
        z1 = b1 * x - a1 * y + z2
        z2 = b2 * x - a2 * y
        out[i] = y
    return np.ascontiguousarray(
        np.nan_to_num(np.asarray(out, dtype=np.float32), nan=0.0, posinf=0.98, neginf=-0.98),
        dtype=np.float32,
    )


def _create_speech_vad() -> Any:
    """Lazily load lightweight Silero ONNX VAD without importing full openWakeWord."""
    try:
        from friday.voice.wake_vad import create_silero_vad

        return create_silero_vad()
    except Exception:
        return None


def _extract_voiced_audio(
    samples: np.ndarray,
    sr: int = SAMPLE_RATE,
    vad: Any = None,
) -> np.ndarray:
    """Extract genuine human speech via Silero VAD (or RMS fallback) and normalize gently."""
    arr = _apply_speech_highpass(samples, sr=sr)
    if arr.size == 0:
        return arr

    if vad is not None and sr == SAMPLE_RATE:
        step = 480  # 30 ms @ 16 kHz (required Silero VAD window)
        n_frames = arr.size // step
        if n_frames <= 0:
            return np.empty(0, dtype=np.float32)
        frames = arr[: n_frames * step].reshape(n_frames, step)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        frames_i16 = np.clip(np.round(frames * 32767.0), -32768, 32767).astype(np.int16)
        probs = np.empty(n_frames, dtype=np.float32)
        try:
            vad.reset_states()
            for idx in range(n_frames):
                probs[idx] = float(vad.predict(frames_i16[idx], frame_size=step))
        except Exception:
            probs = None  # type: ignore[assignment]

        if probs is not None:
            quiet_rms = rms[probs < 0.25]
            noise_floor = float(np.median(quiet_rms)) if quiet_rms.size > 0 else float(np.percentile(rms, 20))
            rms_thr = max(0.004, noise_floor * 1.25)
            core = np.where((probs >= 0.40) & (rms >= rms_thr))[0]
            if core.size == 0:
                return np.empty(0, dtype=np.float32)
            # Keep soft onset/offset syllables once genuine speech is confirmed
            soft_thr = max(0.003, noise_floor * 1.10)
            active = np.where((probs >= 0.25) & (rms >= soft_thr))[0]
            if active.size == 0:
                active = core
            mask = np.zeros(n_frames, dtype=bool)
            for idx in active:
                lo = max(0, int(idx) - 2)
                hi = min(n_frames, int(idx) + 3)
                mask[lo:hi] = True
            voiced = frames[mask].reshape(-1).astype(np.float32, copy=True)
        else:
            vad = None

    if vad is None or sr != SAMPLE_RATE:
        frame = max(160, int(round(sr * 0.02)))  # 20 ms -> 320 samples @ 16 kHz
        n_frames = arr.size // frame
        if n_frames <= 0:
            return np.empty(0, dtype=np.float32)

        frames = arr[: n_frames * frame].reshape(n_frames, frame)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        peak_rms = float(np.max(rms)) if rms.size else 0.0
        if peak_rms < 0.0025:
            return np.empty(0, dtype=np.float32)

        thr = max(0.004, peak_rms * 0.14)
        active = np.where(rms >= thr)[0]
        if active.size == 0:
            return np.empty(0, dtype=np.float32)

        # Pad +/- 2 frames around detected voiced frames without duplicating overlaps
        mask = np.zeros(n_frames, dtype=bool)
        for idx in active:
            lo = max(0, int(idx) - 2)
            hi = min(n_frames, int(idx) + 3)
            mask[lo:hi] = True
        voiced = frames[mask].reshape(-1).astype(np.float32, copy=True)

    if voiced.size == 0:
        return voiced

    voiced -= float(np.mean(voiced))
    v_rms = float(np.sqrt(np.mean(voiced * voiced)))
    v_peak = float(np.max(np.abs(voiced)))
    if v_rms > 1e-5 and v_peak > 1e-5:
        gain = min(0.08 / v_rms, 0.92 / v_peak, 6.0)
        if gain > 1.02 or gain < 0.95:
            voiced *= gain
    return np.ascontiguousarray(np.clip(voiced, -0.98, 0.98), dtype=np.float32)


def _slice_enrollment_windows(voiced: np.ndarray, sr: int = SAMPLE_RATE) -> list[np.ndarray]:
    """Split voiced speech into overlapping 1.6 s windows (up to 16) for stable voiceprint centroid."""
    arr = np.asarray(voiced, dtype=np.float32).reshape(-1)
    if arr.size < int(round(sr * 0.5)):
        return []
    win = int(round(sr * 1.6))
    hop = int(round(sr * 0.8))
    if arr.size <= win:
        return [arr]

    windows: list[np.ndarray] = []
    for start in range(0, arr.size - win + 1, hop):
        windows.append(np.ascontiguousarray(arr[start : start + win], dtype=np.float32))
        if len(windows) >= 14:
            break
    if (arr.size - win) % hop != 0 and len(windows) < 15:
        windows.append(np.ascontiguousarray(arr[-win:], dtype=np.float32))
    if arr.size <= int(round(sr * 10.0)) and len(windows) < 16:
        windows.append(np.ascontiguousarray(arr, dtype=np.float32))
    return windows[:16]


def _l2_normalize(vec: np.ndarray) -> np.ndarray | None:
    """Return float32 L2-normalized embedding vector, or None for near-zero norms."""
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm < 1e-6:
        return None
    return np.ascontiguousarray(arr / norm, dtype=np.float32)


def _cosine_score(
    emb: np.ndarray,
    centroid: np.ndarray,
    bank: np.ndarray | None,
) -> float:
    """Blend centroid similarity (0.75) with mean of top-3 matching bank vectors (0.25)."""
    c_score = float(np.dot(emb, centroid))
    if bank is not None and bank.ndim == 2 and bank.shape[0] > 0 and bank.shape[1] == emb.shape[0]:
        sims = bank @ emb
        k = min(3, int(bank.shape[0]))
        b_score = float(np.mean(np.sort(sims)[-k:]))
        return 0.75 * c_score + 0.25 * b_score
    return c_score


class VoiceprintEngine:
    """Local CPU speaker verification engine backed by sherpa-onnx SpeakerEmbeddingExtractor."""

    def __init__(
        self,
        model_path: Path = VOICEPRINT_MODEL_PATH,
        data_path: Path = VOICEPRINT_DATA_PATH,
        extractor: Any = None,
        use_vad: bool | None = None,
        vad: Any = None,
    ) -> None:
        self.model_path = Path(model_path)
        self.data_path = Path(data_path)
        self._lock = threading.Lock()
        self._extractor: Any = extractor
        self._use_vad: bool = (extractor is None) if use_vad is None else bool(use_vad)
        self._vad: Any = vad
        self._centroid: np.ndarray | None = None
        self._bank: np.ndarray | None = None
        self._updated_at: float = 0.0
        self._profile_version: int = 0
        self._last_voiced_sec: float = 0.0
        self._last_score: float | None = None
        self._last_verified: bool | None = None
        self._last_check_ts: float = 0.0
        self._load_error: str = ""
        self._load_profile_unlocked()

    def _ensure_vad_unlocked(self) -> Any:
        if not self._use_vad:
            return None
        if self._vad is None:
            self._vad = _create_speech_vad()
        return self._vad

    def _load_profile_unlocked(self) -> None:
        self._centroid = None
        self._bank = None
        self._updated_at = 0.0
        self._profile_version = 0
        if not self.data_path.is_file():
            return
        try:
            with np.load(self.data_path, allow_pickle=False) as data:
                cent = _l2_normalize(data["centroid"]) if "centroid" in data else None
                bank_raw = np.asarray(data["bank"], dtype=np.float32) if "bank" in data else None
                if bank_raw is not None and bank_raw.ndim == 2 and bank_raw.shape[0] > 0:
                    norms = np.linalg.norm(bank_raw, axis=1, keepdims=True)
                    valid = norms[:, 0] > 1e-6
                    bank_clean = np.ascontiguousarray(bank_raw[valid] / norms[valid], dtype=np.float32)
                else:
                    bank_clean = None
                if cent is None and bank_clean is not None and bank_clean.shape[0] > 0:
                    cent = _l2_normalize(np.mean(bank_clean, axis=0))
                if cent is not None:
                    self._centroid = cent
                    self._bank = bank_clean
                    if "updated_at" in data:
                        self._updated_at = float(np.asarray(data["updated_at"]).reshape(-1)[0])
                    if "profile_version" in data:
                        self._profile_version = int(np.asarray(data["profile_version"]).reshape(-1)[0])
                    else:
                        self._profile_version = 1
        except Exception as exc:
            self._load_error = f"profile_load: {exc}"

    @property
    def is_enrolled(self) -> bool:
        """True when a valid owner voiceprint profile is loaded."""
        return self._centroid is not None

    def ensure_model(self, download: bool = True) -> tuple[bool, str]:
        """Ensure ONNX speaker encoder exists on disk (downloading once over configured proxy)."""
        if self.model_path.is_file() and self.model_path.stat().st_size > 1_000_000:
            return True, "ok"
        if not download:
            return False, "model_missing"

        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = self.model_path.with_suffix(".onnx.part")
        try:
            import httpx2

            with httpx2.Client(**get_httpx_client_kwargs(), follow_redirects=True, timeout=120.0) as client:
                with client.stream("GET", VOICEPRINT_MODEL_URL) as resp:
                    resp.raise_for_status()
                    with part_path.open("wb") as f:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if chunk:
                                f.write(chunk)
            if not part_path.is_file() or part_path.stat().st_size < 1_000_000:
                part_path.unlink(missing_ok=True)
                self._load_error = "downloaded model file is incomplete"
                return False, self._load_error
            part_path.replace(self.model_path)
            self._load_error = ""
            return True, "downloaded"
        except Exception as exc:
            part_path.unlink(missing_ok=True)
            self._load_error = f"download_failed: {exc}"
            return False, self._load_error

    def _ensure_extractor(self, allow_download: bool = False) -> Any:
        with self._lock:
            if self._extractor is not None:
                return self._extractor
            ok, msg = self.ensure_model(download=allow_download)
            if not ok:
                return None
            try:
                try:
                    self._extractor = _OnnxSpeakerExtractor(str(self.model_path), num_threads=2)
                    self._load_error = ""
                    return self._extractor
                except Exception:
                    import sherpa_onnx

                    cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                        model=str(self.model_path),
                        num_threads=2,
                        debug=False,
                        provider="cpu",
                    )
                    if not cfg.validate():
                        self._load_error = "invalid SpeakerEmbeddingExtractorConfig"
                        return None
                    self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
                    self._load_error = ""
                    return self._extractor
            except Exception as exc:
                self._load_error = f"extractor_init: {exc}"
                return None

    def preload(self) -> bool:
        """Load saved profile and initialize ONNX speaker extractor ahead of wake events."""
        self.reload_profile()
        return self._ensure_extractor(allow_download=False) is not None

    def reload_profile(self) -> None:
        """Reload voiceprint centroid and sample bank from disk."""
        with self._lock:
            self._load_profile_unlocked()

    def _compute_window_embedding(
        self,
        samples: np.ndarray,
        sr: int,
        extractor: Any,
    ) -> np.ndarray | None:
        arr = np.ascontiguousarray(samples, dtype=np.float32).reshape(-1)
        if arr.size < int(round(sr * 0.25)):
            return None
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate=sr, waveform=arr)
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        raw_emb = extractor.compute(stream)
        return _l2_normalize(np.asarray(raw_emb, dtype=np.float32))

    def extract_embedding(
        self,
        pcm_bytes: bytes,
        sr: int = SAMPLE_RATE,
        *,
        allow_download: bool = False,
    ) -> tuple[np.ndarray | None, str]:
        """Extract L2-normalized speaker embedding from 16 kHz mono int16 PCM."""
        samples = _pcm_to_float32(pcm_bytes)
        if samples.size == 0:
            self._last_voiced_sec = 0.0
            return None, "too_short"
        extractor = self._ensure_extractor(allow_download=allow_download)
        if extractor is None:
            return None, "engine_unavailable"
        try:
            with self._lock:
                vad = self._ensure_vad_unlocked()
                voiced = _extract_voiced_audio(samples, sr=sr, vad=vad)
                self._last_voiced_sec = round(float(voiced.size) / float(sr), 2)
                if voiced.size < int(round(sr * 0.26)):
                    return None, "too_short"
                emb = self._compute_window_embedding(voiced, sr, extractor)
            if emb is None:
                return None, "too_short"
            return emb, "ok"
        except Exception as exc:
            self._load_error = str(exc)
            return None, "engine_unavailable"

    def enroll_from_pcm(self, pcm_bytes: bytes, *, append: bool = False) -> dict[str, Any]:
        """Enroll or append owner voiceprint from recorded 16 kHz mono int16 PCM."""
        ok, msg = self.ensure_model(download=True)
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить модель: {msg}"}
        extractor = self._ensure_extractor(allow_download=False)
        if extractor is None:
            return {"ok": False, "error": f"Движок отпечатка не запущен: {self._load_error or 'unknown'}"}

        samples = _pcm_to_float32(pcm_bytes)
        with self._lock:
            vad = self._ensure_vad_unlocked()
            voiced = _extract_voiced_audio(samples, sr=SAMPLE_RATE, vad=vad)
            voiced_sec = round(float(voiced.size) / float(SAMPLE_RATE), 2)
            if voiced.size < int(round(SAMPLE_RATE * 1.2)):
                return {
                    "ok": False,
                    "error": f"Слишком тихо или мало речи ({voiced_sec} с). Говори чётче 3–8 секунд.",
                }

            windows = _slice_enrollment_windows(voiced, sr=SAMPLE_RATE)
            embs: list[np.ndarray] = []
            for win in windows:
                try:
                    emb = self._compute_window_embedding(win, SAMPLE_RATE, extractor)
                except Exception:
                    emb = None
                if emb is not None:
                    embs.append(emb)

        if not embs:
            return {"ok": False, "error": "Не удалось извлечь голосовой отпечаток. Попробуй чуть громче."}

        return self._finalize_bank_save(embs, append=append, voiced_sec=voiced_sec, clips_used=1)

    def enroll_from_clips(self, clips: list[bytes], *, append: bool = False) -> dict[str, Any]:
        """Enroll or append owner voiceprint from multiple guided spoken phrase clips."""
        ok, msg = self.ensure_model(download=True)
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить модель: {msg}"}
        extractor = self._ensure_extractor(allow_download=False)
        if extractor is None:
            return {"ok": False, "error": f"Движок отпечатка не запущен: {self._load_error or 'unknown'}"}

        embs: list[np.ndarray] = []
        total_voiced_samples = 0
        clips_used = 0
        win_limit = int(round(SAMPLE_RATE * 1.6))

        with self._lock:
            vad = self._ensure_vad_unlocked()
            for raw_pcm in clips or []:
                samples = _pcm_to_float32(raw_pcm)
                voiced = _extract_voiced_audio(samples, sr=SAMPLE_RATE, vad=vad)
                if voiced.size < int(round(SAMPLE_RATE * 0.40)):
                    continue
                clip_added = False
                try:
                    full_emb = self._compute_window_embedding(voiced, SAMPLE_RATE, extractor)
                except Exception:
                    full_emb = None
                if full_emb is not None:
                    embs.append(full_emb)
                    clip_added = True
                if voiced.size > win_limit:
                    sub_count = 0
                    for sub_win in _slice_enrollment_windows(voiced, sr=SAMPLE_RATE):
                        if sub_win.size >= voiced.size:
                            continue
                        try:
                            sub_emb = self._compute_window_embedding(sub_win, SAMPLE_RATE, extractor)
                        except Exception:
                            sub_emb = None
                        if sub_emb is not None:
                            embs.append(sub_emb)
                            clip_added = True
                            sub_count += 1
                            if sub_count >= 2:
                                break
                if clip_added:
                    clips_used += 1
                    total_voiced_samples += int(voiced.size)

        voiced_sec = round(float(total_voiced_samples) / float(SAMPLE_RATE), 2)
        if not embs:
            return {"ok": False, "error": "Не удалось извлечь отпечаток из записанных фраз. Попробуй чуть чётче."}
        return self._finalize_bank_save(embs, append=append, voiced_sec=voiced_sec, clips_used=clips_used)

    def _finalize_bank_save(
        self,
        embs: list[np.ndarray],
        *,
        append: bool,
        voiced_sec: float,
        clips_used: int,
    ) -> dict[str, Any]:
        """Prune outlier embeddings, merge sample bank, recompute centroid, and save .npz."""
        clean_embs = list(embs)
        if len(clean_embs) >= 3:
            prelim = _l2_normalize(np.mean(np.stack(clean_embs, axis=0), axis=0))
            if prelim is not None:
                filtered = [e for e in clean_embs if float(np.dot(e, prelim)) >= 0.45]
                if len(filtered) >= 2:
                    clean_embs = filtered
        new_bank = np.stack(clean_embs, axis=0).astype(np.float32)
        with self._lock:
            if append and self._bank is not None and self._bank.shape[1] == new_bank.shape[1]:
                merged = np.vstack([self._bank, new_bank])[-80:]
            else:
                merged = new_bank[-80:]
            centroid = _l2_normalize(np.mean(merged, axis=0))
            if centroid is None:
                return {"ok": False, "error": "Нулевой вектор отпечатка, попробуй ещё раз."}

            now = time.time()
            self.data_path.parent.mkdir(parents=True, exist_ok=True)
            np.savez(
                self.data_path,
                centroid=centroid.astype(np.float32),
                bank=merged.astype(np.float32),
                updated_at=np.array([now], dtype=np.float64),
                profile_version=np.array([VOICEPRINT_PROFILE_VERSION], dtype=np.int32),
            )
            self._centroid = centroid
            self._bank = merged
            self._updated_at = now
            self._profile_version = VOICEPRINT_PROFILE_VERSION
            self._load_error = ""

        log_event(
            "VOICEPRINT_ENROLLED",
            "saved",
            clips_used=clips_used,
            windows_added=len(clean_embs),
            total_windows=int(merged.shape[0]),
            voiced_sec=voiced_sec,
            append=append,
            profile_version=VOICEPRINT_PROFILE_VERSION,
        )
        return {
            "ok": True,
            "clips_used": clips_used,
            "windows_added": len(clean_embs),
            "total_windows": int(merged.shape[0]),
            "voiced_sec": voiced_sec,
            "profile_version": VOICEPRINT_PROFILE_VERSION,
        }

    def verify_pcm(
        self,
        pcm_bytes: bytes,
        threshold: float | None = None,
    ) -> tuple[bool, float, str]:
        """Compare speaker in PCM against enrolled owner; fail-open if unconfigured."""
        if not self.is_enrolled:
            return True, 1.0, "not_enrolled"

        emb, reason = self.extract_embedding(pcm_bytes, sr=SAMPLE_RATE, allow_download=False)
        if emb is None:
            if reason == "too_short":
                return False, 0.0, "too_short"
            return True, 1.0, "engine_unavailable"

        thr = get_voiceprint_threshold() if threshold is None else float(threshold)
        with self._lock:
            centroid = self._centroid
            bank = self._bank
            if centroid is None:
                return True, 1.0, "not_enrolled"
            score = _cosine_score(emb, centroid, bank)
            matched = bool(score >= thr)
            self._last_score = float(score)
            self._last_verified = matched
            self._last_check_ts = time.time()
        return matched, float(score), "ok"

    def clear(self) -> dict[str, Any]:
        """Remove saved voiceprint data from disk and memory."""
        with self._lock:
            removed = False
            if self.data_path.is_file():
                try:
                    self.data_path.unlink(missing_ok=True)
                    removed = True
                except Exception:
                    pass
            self._centroid = None
            self._bank = None
            self._updated_at = 0.0
            self._profile_version = 0
            self._last_voiced_sec = 0.0
            self._last_score = None
            self._last_verified = None
            self._last_check_ts = 0.0
        return {"ok": True, "removed": removed}

    def status(self) -> dict[str, Any]:
        """Return diagnostic snapshot of local speaker verification state."""
        model_ready = bool(self.model_path.is_file() and self.model_path.stat().st_size > 1_000_000)
        try:
            pkg_ok = bool(importlib.util.find_spec("onnxruntime")) or bool(importlib.util.find_spec("sherpa_onnx"))
        except Exception:
            pkg_ok = False
        enrolled = self.is_enrolled
        return {
            "available": pkg_ok,
            "model_ready": model_ready,
            "enrolled": enrolled,
            "enabled": is_voiceprint_enabled(),
            "threshold": get_voiceprint_threshold(),
            "sample_count": int(self._bank.shape[0]) if self._bank is not None else 0,
            "profile_version": self._profile_version,
            "needs_reenroll": bool(enrolled and self._profile_version < VOICEPRINT_PROFILE_VERSION),
            "vad_active": bool(self._use_vad),
            "updated_at": self._updated_at or None,
            "last_score": round(self._last_score, 3) if self._last_score is not None else None,
            "last_verified": self._last_verified,
            "error": self._load_error,
        }

from friday.voice.voiceprint_session import (  # noqa: E402
    WIZARD_STEPS,
    WebVoiceprintSession,
    _capture_mic_pcm,
    _capture_single_phrase_pcm,
    _open_capture_stream,
)
