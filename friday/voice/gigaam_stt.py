"""Local offline/CPU GigaAM-v4 (Sber) speech-to-text via sherpa-onnx (INT8 RNN-T)."""

from __future__ import annotations

import io
import os
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np

from friday.config import MODELS_DIR
from friday.tools.win32_utils import to_windows_short_path
from friday.voice.gigaam_streaming import (
    GIGAAM_STREAM_DIR,
    download_gigaam_streaming_model,
    get_gigaam_streaming_status,
    gigaam_stream_transcribe_wav,
    is_gigaam_streaming_installed,
)

GIGAAM_MODEL_DIR: Path = MODELS_DIR / "gigaam-v4-rnnt"
_HF_BASE_URL = "https://huggingface.co/Altushkins/GigaAM-v4-onnx/resolve/main/gigaam-v4-rnnt"
_REQUIRED_FILES = (
    "encoder.int8.onnx",
    "decoder.onnx",
    "joiner.onnx",
    "tokens.txt",
)
_OPTIONAL_FILES = ("bpe.vocab",)

_LOCK = threading.Lock()
_RECOGNIZER: Any = None
_DL_LOCK = threading.Lock()
_DL_STATE: dict[str, Any] = {
    "downloading": False,
    "progress_pct": 0,
    "downloaded_mb": 0.0,
    "total_mb": 247.5,
    "error": "",
}


def _is_gigaam_offline_installed() -> bool:
    """Return True if legacy offline sherpa-onnx GigaAM-v4 files exist on disk."""
    return all((GIGAAM_MODEL_DIR / fname).is_file() for fname in _REQUIRED_FILES)


def is_gigaam_installed() -> bool:
    """Return True if GigaAM-v4 streaming ONNX or offline sherpa-onnx model files exist."""
    return is_gigaam_streaming_installed() or _is_gigaam_offline_installed()


def get_gigaam_status() -> dict[str, Any]:
    """Return installation and download progress status for GigaAM-v4 (streaming first)."""
    stream_st = get_gigaam_streaming_status()
    offline_ok = _is_gigaam_offline_installed()
    with _DL_LOCK:
        off_dl = dict(_DL_STATE)
    active = stream_st if (stream_st.get("downloading") or stream_st.get("installed") or not offline_ok) else off_dl
    return {
        "downloading": bool(active.get("downloading", False)),
        "progress_pct": int(active.get("progress_pct", 100 if (stream_st.get("installed") or offline_ok) else 0)),
        "downloaded_mb": float(active.get("downloaded_mb", 0.0)),
        "total_mb": float(active.get("total_mb", stream_st.get("total_mb", 239.1))),
        "error": str(active.get("error", "")),
        "installed": is_gigaam_installed(),
        "streaming_installed": bool(stream_st.get("installed")),
        "offline_installed": offline_ok,
        "model_dir": str(GIGAAM_STREAM_DIR if stream_st.get("installed") else GIGAAM_MODEL_DIR),
        "stream_model_dir": str(GIGAAM_STREAM_DIR),
    }


def download_gigaam_model(force: bool = False) -> dict[str, Any]:
    """Download GigaAM-v4 INT8 streaming ONNX pack into models/gigaam-v4-rnnt-stream/."""
    res = download_gigaam_streaming_model(force=force)
    merged = get_gigaam_status()
    merged["status"] = res.get("status", "ok" if merged["streaming_installed"] else "error")
    if res.get("error"):
        merged["error"] = res["error"]
    return merged


def _get_recognizer() -> Any:
    global _RECOGNIZER
    with _LOCK:
        if _RECOGNIZER is not None:
            return _RECOGNIZER
        if not _is_gigaam_offline_installed():
            return None
        import sherpa_onnx

        threads = max(2, min(4, os.cpu_count() or 2))
        rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=to_windows_short_path(GIGAAM_MODEL_DIR / "encoder.int8.onnx"),
            decoder=to_windows_short_path(GIGAAM_MODEL_DIR / "decoder.onnx"),
            joiner=to_windows_short_path(GIGAAM_MODEL_DIR / "joiner.onnx"),
            tokens=to_windows_short_path(GIGAAM_MODEL_DIR / "tokens.txt"),
            num_threads=threads,
            sample_rate=16000,
            feature_dim=64,
            model_type="nemo_transducer",
            decoding_method="greedy_search",
        )
        _RECOGNIZER = rec
        return _RECOGNIZER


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


def gigaam_transcribe_wav(wav_bytes: bytes) -> str | None:
    """Transcribe WAV audio locally using GigaAM-v4 streaming ONNX (or offline sherpa-onnx fallback)."""
    if not wav_bytes:
        return None
    if is_gigaam_streaming_installed():
        return gigaam_stream_transcribe_wav(wav_bytes)
    if not _is_gigaam_offline_installed():
        return None
    samples = _decode_wav_to_16k_float32(wav_bytes)
    if samples is None or len(samples) < 800:
        return None
    try:
        rec = _get_recognizer()
        if rec is None:
            return None
        stream = rec.create_stream()
        stream.accept_waveform(16000, samples)
        rec.decode_stream(stream)
        text = str(getattr(stream.result, "text", "") or "").strip()
        return text or None
    except Exception:
        return None
