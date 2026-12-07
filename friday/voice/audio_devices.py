"""Windows WASAPI default endpoint tracking, PortAudio refresh, mic RMS probe, and hot-plug watcher."""

from __future__ import annotations

import json
import math
from pathlib import Path
import threading
import time
from typing import Any
from collections.abc import Callable

import numpy as np
import sounddevice as sd

from friday.config import DATA_DIR, get_mic_device
from friday.core.storage_utils import atomic_write_json
from friday.logger import log_event

UI_HINTS_PATH: Path = DATA_DIR / "ui_hints.json"

_PA_LOCK = threading.Lock()
_RENDER_CHECK_LOCK = threading.Lock()
_LAST_RENDER_ENDPOINT_ID: str | None = None
_LAST_RENDER_CHECK_MONO: float = 0.0
_RENDER_CHECK_TTL_SEC = 1.2


def _calc_pcm_rms(pcm_bytes: bytes) -> int:
    if not pcm_bytes:
        return 0
    arr = np.frombuffer(pcm_bytes, dtype=np.int16)
    if arr.size == 0:
        return 0
    mean_sq = float(np.mean(arr.astype(np.float64) ** 2))
    return int(math.sqrt(max(0.0, mean_sq)))


def get_default_audio_endpoint(flow: str = "render") -> tuple[str, str]:
    """Return (endpoint_id, friendly_name) for the Windows default audio endpoint, or ('', '')."""
    try:
        import comtypes
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator, EDataFlow, ERole
        from pycaw.utils import AudioUtilities
    except Exception:
        return "", ""

    data_flow = EDataFlow.eCapture.value if flow == "capture" else EDataFlow.eRender.value
    com_init = False
    try:
        comtypes.CoInitialize()
        com_init = True
        enum = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator,
            IMMDeviceEnumerator,
            comtypes.CLSCTX_ALL,
        )
        try:
            dev = enum.GetDefaultAudioEndpoint(data_flow, ERole.eConsole.value)
        except Exception:
            dev = enum.GetDefaultAudioEndpoint(data_flow, ERole.eCommunications.value)
        dev_id = str(dev.GetId() or "")
        friendly_name = ""
        try:
            wrapped = AudioUtilities.CreateDevice(dev)
            friendly_name = str(getattr(wrapped, "FriendlyName", "") or "").strip()
        except Exception:
            friendly_name = ""
        return dev_id, friendly_name
    except Exception:
        return "", ""
    finally:
        if com_init:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _reinit_portaudio() -> bool:
    """Safely terminate and reinitialize sounddevice/PortAudio so new Windows devices appear."""
    with _PA_LOCK:
        try:
            sd._terminate()
            sd._initialize()
            return True
        except Exception:
            try:
                sd._initialize()
            except Exception:
                pass
            return False


def refresh_portaudio_if_output_changed(*, force: bool = False) -> bool:
    """Reinitialize PortAudio when the Windows default playback device changes."""
    global _LAST_RENDER_ENDPOINT_ID, _LAST_RENDER_CHECK_MONO
    now = time.monotonic()
    with _RENDER_CHECK_LOCK:
        if not force and (now - _LAST_RENDER_CHECK_MONO) < _RENDER_CHECK_TTL_SEC:
            return False
        _LAST_RENDER_CHECK_MONO = now
        cur_id, friendly_name = get_default_audio_endpoint("render")
        if not cur_id:
            return False
        if _LAST_RENDER_ENDPOINT_ID is None:
            _LAST_RENDER_ENDPOINT_ID = cur_id
            return False
        if cur_id == _LAST_RENDER_ENDPOINT_ID:
            return False
        _LAST_RENDER_ENDPOINT_ID = cur_id
    restarted = _reinit_portaudio()
    log_event("AUDIO", "default_output_changed", name=friendly_name or cur_id, restarted=restarted)
    return restarted


def _read_ui_hints() -> dict[str, Any]:
    try:
        if UI_HINTS_PATH.is_file():
            raw = json.loads(UI_HINTS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception:
        pass
    return {}


def has_ui_hint(key: str) -> bool:
    """Return True if a one-time UI hint key has already been recorded."""
    return bool(_read_ui_hints().get(key))


def mark_ui_hint(key: str) -> None:
    """Persist a one-time UI hint flag atomically into UI_HINTS_PATH."""
    data = _read_ui_hints()
    data[key] = True
    try:
        atomic_write_json(UI_HINTS_PATH, data)
    except Exception:
        pass


def probe_mic_level_rms(
    device_index: int | None = None,
    duration_sec: float = 0.25,
) -> dict[str, Any]:
    """Capture a short microphone slice and return RMS, normalized level %, and health status."""
    from friday.voice.audio_utils import get_active_mic_label

    dev_idx = get_mic_device() if device_index is None else device_index
    label = get_active_mic_label(dev_idx)
    sr = 16000
    if dev_idx is not None:
        try:
            dev_info = sd.query_devices(dev_idx)
            nat = int(round(float(dev_info.get("default_samplerate", 16000))))
            if nat > 0:
                sr = nat
        except Exception:
            sr = 16000

    dur = max(0.10, min(1.0, float(duration_sec)))
    chunks: list[bytes] = []
    lock = threading.Lock()

    def _cb(indata: bytes, _frames: int, _t: Any, _st: Any) -> None:
        with lock:
            chunks.append(bytes(indata))

    try:
        blk = max(160, int(round(sr * 0.05)))
        with sd.RawInputStream(
            samplerate=sr,
            blocksize=blk,
            dtype="int16",
            channels=1,
            device=dev_idx,
            callback=_cb,
        ):
            time.sleep(dur)
    except Exception as exc:
        return {
            "ok": False,
            "rms": 0,
            "level_pct": 0,
            "status": "error",
            "device_label": label,
            "error": str(exc),
        }

    with lock:
        pcm = b"".join(chunks)
    rms = _calc_pcm_rms(pcm)
    level_pct = min(100, max(2 if rms > 0 else 0, int(round(((rms / 2400.0) ** 0.55) * 100.0))))
    if rms <= 3:
        status = "dead"
    elif rms < 35:
        status = "quiet"
    else:
        status = "ok"
    return {
        "ok": True,
        "rms": rms,
        "level_pct": level_pct,
        "status": status,
        "device_label": label,
    }


class AudioDeviceWatcher:
    """Background watcher that follows Windows default mic changes unless user pinned a specific mic."""

    def __init__(
        self,
        *,
        voice: Any = None,
        on_mic_switched: Callable[[str, bool], None] | None = None,
        poll_interval_sec: float = 2.0,
    ) -> None:
        self._voice = voice
        self._on_mic_switched = on_mic_switched
        self._poll_sec = max(0.1, float(poll_interval_sec))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_capture_id: str | None = None

    def start(self) -> None:
        """Start daemon watcher thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="friday-audio-watcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop watcher thread cleanly."""
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def poll_once(self) -> bool:
        """Run one endpoint check; returns True if mic stream was switched."""
        # Also refresh render state opportunistically when not speaking
        refresh_portaudio_if_output_changed()

        pinned_mic = get_mic_device()
        cur_id, friendly_name = get_default_audio_endpoint("capture")
        if not cur_id:
            return False
        if self._last_capture_id is None:
            self._last_capture_id = cur_id
            return False
        if cur_id == self._last_capture_id:
            return False

        # If user explicitly pinned a specific desktop microphone, never hijack it on headset plug-in.
        if pinned_mic is not None:
            self._last_capture_id = cur_id
            log_event("AUDIO", "default_capture_changed_pinned_kept", pinned=pinned_mic, new_default=friendly_name or cur_id)
            return False

        # Defer while actively recording or calibrating voiceprint.
        if self._voice is not None and (
            getattr(self._voice, "_recording", False) or getattr(self._voice, "_training_paused", False)
        ):
            return False

        self._last_capture_id = cur_id
        _reinit_portaudio()
        if self._voice is not None and hasattr(self._voice, "restart_stream"):
            try:
                self._voice.restart_stream(None)
            except Exception as exc:
                log_event("WARN", f"mic_autoswitch_restart_failed: {exc}")
                return False

        display_name = friendly_name or "Системный микрофон"
        show_hint = not has_ui_hint("mic_autoswitch_hint_shown")
        if show_hint:
            mark_ui_hint("mic_autoswitch_hint_shown")
        log_event("AUDIO", "mic_autoswitched", name=display_name, first_hint=show_hint)
        if self._on_mic_switched is not None:
            try:
                self._on_mic_switched(display_name, show_hint)
            except Exception:
                pass
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                pass
            if self._stop.wait(self._poll_sec):
                break
