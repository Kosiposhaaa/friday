"""Neural Wake-Word (openWakeWord) + Silero VAD engine for robust voice detection over audio."""

from __future__ import annotations

import gc
import importlib.util
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from friday.config import MODELS_DIR, get_wake_sensitivity

_INTERNAL_ONNX_NAMES = {
    "melspectrogram.onnx",
    "embedding_model.onnx",
    "silero_vad.onnx",
}
CUSTOM_WAKE_JOBLIB_PATH = MODELS_DIR / "tars_custom.joblib"


class SileroVadOnnx:
    """Lightweight Silero VAD runner over onnxruntime without importing openWakeWord/torch/sklearn."""

    def __init__(self, model_path: str, n_threads: int = 1) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = n_threads
        opts.intra_op_num_threads = n_threads
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        self.model = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.sample_rate = np.array(16000, dtype=np.int64)
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def reset_states(self, batch_size: int = 1) -> None:
        self._h = np.zeros((2, batch_size, 64), dtype=np.float32)
        self._c = np.zeros((2, batch_size, 64), dtype=np.float32)

    def predict(self, x: np.ndarray, frame_size: int = 480) -> float:
        arr = np.asarray(x)
        usable = (arr.shape[0] // frame_size) * frame_size
        if usable <= 0:
            return 0.0
        preds: list[float] = []
        for i in range(0, usable, frame_size):
            chunk = (arr[i : i + frame_size] / 32767.0).astype(np.float32)
            out, self._h, self._c = self.model.run(
                None,
                {"input": chunk[None, :], "h": self._h, "c": self._c, "sr": self.sample_rate},
            )
            preds.append(float(out[0][0]))
        return float(np.mean(preds)) if preds else 0.0


def create_silero_vad(n_threads: int = 1) -> Any:
    """Create Silero VAD directly from silero_vad.onnx without triggering heavy openwakeword imports."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        frozen_vad = os.path.join(str(meipass), "openwakeword", "resources", "models", "silero_vad.onnx")
        if os.path.isfile(frozen_vad):
            return SileroVadOnnx(frozen_vad, n_threads=n_threads)
    spec = importlib.util.find_spec("openwakeword")
    if spec and spec.origin:
        vad_path = os.path.join(os.path.dirname(spec.origin), "resources", "models", "silero_vad.onnx")
        if os.path.isfile(vad_path):
            return SileroVadOnnx(vad_path, n_threads=n_threads)
    from openwakeword.vad import VAD

    return VAD(n_threads=n_threads)


def find_custom_wake_onnx() -> Path | None:
    """Locate custom wake-word ONNX file in models/ (preferring tars.onnx)."""
    if not MODELS_DIR.is_dir():
        return None
    tars_file = MODELS_DIR / "tars.onnx"
    if tars_file.is_file():
        return tars_file
    for cand in sorted(MODELS_DIR.glob("*.onnx"), key=lambda p: p.name.lower()):
        if cand.name.lower() not in _INTERNAL_ONNX_NAMES and cand.is_file():
            return cand
    return None


def find_custom_wake_joblib() -> Path | None:
    """Locate locally trained personalized wake-word classifier (.joblib) in models/."""
    if CUSTOM_WAKE_JOBLIB_PATH.is_file():
        return CUSTOM_WAKE_JOBLIB_PATH
    if not MODELS_DIR.is_dir():
        return None
    for cand in sorted(MODELS_DIR.glob("*.joblib"), key=lambda p: p.name.lower()):
        if cand.is_file():
            return cand
    return None


class NeuralWakeVad:
    """Combined openWakeWord (tars.onnx / tars_custom.joblib / hey_jarvis) + Silero VAD detector."""

    def __init__(self, custom_joblib_path: Path | None = None, load_wake: bool = True) -> None:
        self._lock = threading.Lock()
        self._vad: Any = None
        self._oww: Any = None
        self._custom_clf: Any = None
        self._custom_af: Any = None
        self._custom_n_frames: int = 16
        self._custom_label: str = "пятница"
        self._custom_chunks_seen: int = 0
        self._custom_hit_streak: int = 0
        self._zero_mel_buf: Any = None
        self._zero_feat_buf: Any = None
        self._override_joblib_path: Path | None = Path(custom_joblib_path) if custom_joblib_path else None
        self._active_model_name: str = ""
        self._has_custom_tars: bool = False
        self._custom_path: str = ""
        self._last_trigger_ts: float = 0.0
        self._load_error: str = ""
        self._init_models(load_wake=load_wake)

    def _load_oww(self) -> None:
        custom_onnx = find_custom_wake_onnx() if self._override_joblib_path is None else None
        if custom_onnx is not None:
            from openwakeword.model import Model

            self._oww = Model(wakeword_models=[str(custom_onnx)], inference_framework="onnx")
            self._custom_clf = None
            self._custom_af = None
            self._custom_chunks_seen = 0
            self._custom_hit_streak = 0
            self._active_model_name = custom_onnx.name
            self._has_custom_tars = True
            self._custom_path = str(custom_onnx)
            return

        joblib_path = (
            self._override_joblib_path
            if (self._override_joblib_path is not None and self._override_joblib_path.is_file())
            else find_custom_wake_joblib()
        )
        if joblib_path is not None:
            import joblib
            from openwakeword.utils import AudioFeatures

            payload = joblib.load(joblib_path)
            pipe = payload["pipeline"] if isinstance(payload, dict) else payload
            n_frames = int(payload.get("n_frames", 16)) if isinstance(payload, dict) else 16
            label = str(payload.get("label") or "пятница") if isinstance(payload, dict) else "пятница"
            af = AudioFeatures(inference_framework="onnx")
            af(np.zeros(32000, dtype=np.int16))
            self._zero_mel_buf = af.melspectrogram_buffer.copy()
            self._zero_feat_buf = af.feature_buffer.copy()

            self._oww = None
            self._custom_clf = pipe
            self._custom_af = af
            self._custom_n_frames = n_frames
            self._custom_label = label
            self._custom_chunks_seen = 0
            self._custom_hit_streak = 0
            self._active_model_name = f"{joblib_path.name} (твой голос)"
            self._has_custom_tars = True
            self._custom_path = str(joblib_path)
            return

        from openwakeword.model import Model

        self._oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
        self._custom_clf = None
        self._custom_af = None
        self._custom_chunks_seen = 0
        self._custom_hit_streak = 0
        self._active_model_name = "hey_jarvis"
        self._has_custom_tars = False
        self._custom_path = ""

    def _init_models(self, load_wake: bool = True) -> None:
        with self._lock:
            try:
                self._vad = create_silero_vad()
            except Exception as exc:
                self._vad = None
                self._load_error = str(exc)

            if load_wake:
                try:
                    self._load_oww()
                except Exception as exc:
                    self._oww = None
                    self._custom_clf = None
                    self._custom_af = None
                    if not self._load_error:
                        self._load_error = str(exc)

    @property
    def vad_ready(self) -> bool:
        return self._vad is not None

    @property
    def wake_ready(self) -> bool:
        return self._oww is not None or (
            self._custom_clf is not None and self._custom_af is not None
        )

    @property
    def is_custom_joblib(self) -> bool:
        """True when active detector is the personalized tars_custom.joblib classifier."""
        return self._custom_clf is not None and self._custom_af is not None

    @property
    def has_custom_wake(self) -> bool:
        """True when a custom user/project wake model (ONNX or joblib) is loaded instead of fallback hey_jarvis."""
        return bool(self._has_custom_tars)

    def predict_vad(self, pcm_bytes: bytes) -> float:
        """Return Silero VAD speech probability (0.0 .. 1.0) for a 16 kHz int16 PCM chunk."""
        if not pcm_bytes or self._vad is None:
            return 0.0
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)
        usable = (arr.shape[0] // 320) * 320
        if usable <= 0:
            return 0.0
        with self._lock:
            if self._vad is None:
                return 0.0
            try:
                return float(self._vad.predict(arr[:usable], frame_size=320))
            except Exception:
                return 0.0

    def predict_wake(
        self,
        pcm_bytes: bytes,
        sensitivity: float | None = None,
    ) -> tuple[bool, float, str]:
        """Run openWakeWord inference on 16 kHz int16 PCM and return (triggered, score, model_name)."""
        if not pcm_bytes or not self.wake_ready:
            return False, 0.0, ""
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)
        if arr.shape[0] < 320:
            return False, 0.0, ""

        sens = get_wake_sensitivity() if sensitivity is None else float(sensitivity)
        threshold = max(0.15, min(0.85, 1.0 - sens))

        with self._lock:
            if self._custom_clf is not None and self._custom_af is not None:
                try:
                    self._custom_af(arr)
                    self._custom_chunks_seen += 1
                    if self._custom_chunks_seen < 8:
                        self._custom_hit_streak = 0
                        return False, 0.0, self._custom_label
                    feat = self._custom_af.get_features(
                        n_feature_frames=self._custom_n_frames
                    )
                    x = np.asarray(feat, dtype=np.float32).reshape(1, -1)
                    best_score = float(self._custom_clf.predict_proba(x)[0, 1])
                except Exception:
                    self._custom_hit_streak = 0
                    return False, 0.0, self._custom_label

                custom_threshold = max(0.35, min(0.95, 1.15 - sens * 0.80))
                if best_score >= custom_threshold:
                    self._custom_hit_streak += 1
                else:
                    self._custom_hit_streak = 0

                now = time.monotonic()
                if self._custom_hit_streak >= 2 and (now - self._last_trigger_ts) >= 1.2:
                    self._last_trigger_ts = now
                    self._reset_custom_af_unlocked()
                    return True, best_score, self._custom_label
                return False, best_score, self._custom_label

            if self._oww is None:
                return False, 0.0, ""
            try:
                scores: dict[str, Any] = self._oww.predict(arr)
            except Exception:
                return False, 0.0, ""

            if not scores:
                return False, 0.0, ""
            best_name, raw_score = max(scores.items(), key=lambda kv: float(kv[1]))
            best_score = float(raw_score)
            now = time.monotonic()
            if best_score >= threshold and (now - self._last_trigger_ts) >= 1.2:
                self._last_trigger_ts = now
                try:
                    self._oww.reset()
                except Exception:
                    pass
                return True, best_score, str(best_name)
            return False, best_score, str(best_name)

    def _reset_custom_af_unlocked(self) -> None:
        if self._custom_af is None:
            return
        try:
            if self._zero_mel_buf is not None and self._zero_feat_buf is not None:
                self._custom_af.raw_data_buffer.clear()
                self._custom_af.melspectrogram_buffer = self._zero_mel_buf.copy()
                self._custom_af.accumulated_samples = 0
                self._custom_af.raw_data_remainder = np.empty(0)
                self._custom_af.feature_buffer = self._zero_feat_buf.copy()
            else:
                self._custom_af.reset()
        except Exception:
            pass
        self._custom_chunks_seen = 0
        self._custom_hit_streak = 0

    def reset(self) -> None:
        """Reset streaming ONNX buffer & Silero LSTM states."""
        with self._lock:
            if self._oww is not None:
                try:
                    self._oww.reset()
                except Exception:
                    pass
            self._reset_custom_af_unlocked()
            if self._vad is not None:
                try:
                    self._vad.reset_states()
                except Exception:
                    pass

    def unload_wake(self) -> None:
        """Unload openWakeWord / custom joblib wake classifiers while keeping lightweight Silero VAD."""
        with self._lock:
            self._oww = None
            self._custom_clf = None
            self._custom_af = None
            self._zero_mel_buf = None
            self._zero_feat_buf = None
            self._active_model_name = ""
            self._has_custom_tars = False
            self._custom_path = ""
        gc.collect()

    def reload(self, load_wake: bool = True) -> None:
        """Re-scan models/ directory and reload tars.onnx or tars_custom.joblib if added."""
        if not load_wake:
            self.unload_wake()
            return
        with self._lock:
            try:
                self._load_oww()
                self._load_error = ""
            except Exception as exc:
                self._load_error = str(exc)

    def status(self) -> dict[str, Any]:
        """Return live neural wake/VAD status for UI & diagnostics."""
        return {
            "available": bool(self.vad_ready or self.wake_ready),
            "vad_ready": self.vad_ready,
            "wake_ready": self.wake_ready,
            "active_model": self._active_model_name or "none",
            "has_custom_tars": self._has_custom_tars,
            "custom_path": self._custom_path,
            "models_dir": str(MODELS_DIR),
            "error": self._load_error,
        }
