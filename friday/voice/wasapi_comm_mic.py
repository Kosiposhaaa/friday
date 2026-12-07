"""Native Windows WASAPI Communications microphone stream (activates Windows 11 Voice Clarity)."""

from __future__ import annotations

import ctypes
import threading
from typing import Any
from collections.abc import Callable

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown
import numpy as np
from pycaw.api.audioclient import IAudioClient, WAVEFORMATEX
from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
from pycaw.constants import CLSID_MMDeviceEnumerator, EDataFlow, ERole

_AUDIOCATEGORY_COMMUNICATIONS = 3
_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2
_WAVE_FORMAT_PCM = 1
_WAVE_FORMAT_IEEE_FLOAT = 3
_WAVE_FORMAT_EXTENSIBLE = 0xFFFE
_KSDATAFORMAT_SUBTYPE_IEEE_FLOAT = GUID("{00000003-0000-0010-8000-00AA00389B71}")
_KSDATAFORMAT_SUBTYPE_PCM = GUID("{00000001-0000-0010-8000-00AA00389B71}")


class _WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _fields_ = [
        ("Format", WAVEFORMATEX),
        ("wValidBitsPerSample", ctypes.c_uint16),
        ("dwChannelMask", ctypes.c_uint32),
        ("SubFormat", GUID),
    ]


_OLE32_DLL: Any = None


def _co_task_mem_free(ptr: Any) -> None:
    global _OLE32_DLL
    if ptr is None:
        return
    try:
        if _OLE32_DLL is None:
            _OLE32_DLL = ctypes.WinDLL("ole32")
            _OLE32_DLL.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            _OLE32_DLL.CoTaskMemFree.restype = None
        _OLE32_DLL.CoTaskMemFree(ptr)
    except Exception:
        pass


class _AudioClientProperties(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("bIsOffload", ctypes.c_int32),
        ("eCategory", ctypes.c_int32),
        ("Options", ctypes.c_int32),
    ]


class _IAudioClient2(IAudioClient):
    _iid_ = GUID("{726778CD-F60A-4eda-82DE-E47610CD78AA}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "IsOffloadCapable",
            (["in"], ctypes.c_int32, "Category"),
            (["out"], ctypes.POINTER(ctypes.c_int32), "pbOffloadCapable"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetClientProperties",
            (["in"], ctypes.POINTER(_AudioClientProperties), "pProperties"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetBufferSizeLimits",
            (["in"], ctypes.POINTER(WAVEFORMATEX), "pFormat"),
            (["in"], ctypes.c_int32, "bEventDriven"),
            (["out"], ctypes.POINTER(ctypes.c_int64), "phnsMinBufferDuration"),
            (["out"], ctypes.POINTER(ctypes.c_int64), "phnsMaxBufferDuration"),
        ),
    ]


class _IAudioCaptureClient(IUnknown):
    _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "GetBuffer",
            (["out"], ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)), "ppData"),
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pNumFramesToRead"),
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pdwFlags"),
            (["out"], ctypes.POINTER(ctypes.c_uint64), "pu64DevicePosition"),
            (["out"], ctypes.POINTER(ctypes.c_uint64), "pu64QPCPosition"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "ReleaseBuffer",
            (["in"], ctypes.c_uint32, "NumFramesRead"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetNextPacketSize",
            (["out"], ctypes.POINTER(ctypes.c_uint32), "pNumFramesInNextPacket"),
        ),
    ]


def _packet_to_mono_int16(
    data_ptr: Any,
    n_frames: int,
    flags: int,
    channels: int,
    bits: int,
    format_tag: int,
    is_float: bool | None = None,
) -> np.ndarray:
    """Convert one WASAPI capture packet into mono int16 samples."""
    if n_frames <= 0:
        return np.empty(0, dtype=np.int16)
    if flags & _AUDCLNT_BUFFERFLAGS_SILENT:
        return np.zeros(n_frames, dtype=np.int16)

    ch = max(1, int(channels))
    total_samples = n_frames * ch
    if is_float is None:
        use_float = (format_tag == _WAVE_FORMAT_IEEE_FLOAT) or (
            format_tag == _WAVE_FORMAT_EXTENSIBLE and bits == 32
        )
    else:
        use_float = bool(is_float)

    if bits == 32 and use_float:
        raw_bytes = ctypes.string_at(data_ptr, total_samples * 4)
        arr = np.frombuffer(raw_bytes, dtype=np.float32)
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        clipped = np.clip(arr, -1.0, 1.0)
        return np.round(clipped * 32767.0).astype(np.int16)

    if bits == 32:
        raw_bytes = ctypes.string_at(data_ptr, total_samples * 4)
        arr32 = np.frombuffer(raw_bytes, dtype=np.int32).astype(np.float32) / 2147483648.0
        if ch > 1:
            arr32 = arr32.reshape(-1, ch).mean(axis=1)
        clipped = np.clip(arr32, -1.0, 1.0)
        return np.round(clipped * 32767.0).astype(np.int16)

    if bits == 24:
        raw_bytes = ctypes.string_at(data_ptr, total_samples * 3)
        b = np.frombuffer(raw_bytes, dtype=np.uint8).reshape(-1, 3)
        vals = (
            b[:, 0].astype(np.int32)
            | (b[:, 1].astype(np.int32) << 8)
            | (b[:, 2].astype(np.int32) << 16)
        )
        vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
        arr24 = vals.astype(np.float32) / 8388608.0
        if ch > 1:
            arr24 = arr24.reshape(-1, ch).mean(axis=1)
        clipped = np.clip(arr24, -1.0, 1.0)
        return np.round(clipped * 32767.0).astype(np.int16)

    raw_bytes = ctypes.string_at(data_ptr, total_samples * 2)
    arr16 = np.frombuffer(raw_bytes, dtype=np.int16)
    if ch > 1:
        mixed = arr16.reshape(-1, ch).astype(np.float32).mean(axis=1)
        return np.clip(np.round(mixed), -32768, 32767).astype(np.int16)
    return arr16


class WasapiCommunicationsInputStream:
    """Capture default Windows microphone using AudioCategory_Communications (Voice Clarity)."""

    def __init__(self, callback: Callable[[bytes, int, Any, Any], None]) -> None:
        self._callback = callback
        self.sample_rate: int = 48000
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._init_error: Exception | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._init_error = None
        ready = threading.Event()

        def _capture_loop() -> None:
            ac2: Any = None
            mix_ptr: Any = None
            started = False
            comtypes.CoInitialize()
            try:
                enum = comtypes.CoCreateInstance(
                    CLSID_MMDeviceEnumerator,
                    IMMDeviceEnumerator,
                    comtypes.CLSCTX_ALL,
                )
                try:
                    dev = enum.GetDefaultAudioEndpoint(
                        EDataFlow.eCapture.value,
                        ERole.eConsole.value,
                    )
                except Exception:
                    dev = enum.GetDefaultAudioEndpoint(
                        EDataFlow.eCapture.value,
                        ERole.eCommunications.value,
                    )
                iface = dev.Activate(_IAudioClient2._iid_, comtypes.CLSCTX_ALL, None)
                ac2 = iface.QueryInterface(_IAudioClient2)
                props = _AudioClientProperties(
                    ctypes.sizeof(_AudioClientProperties),
                    0,
                    _AUDIOCATEGORY_COMMUNICATIONS,
                    0,
                )
                ac2.SetClientProperties(ctypes.byref(props))
                mix_ptr = ac2.GetMixFormat()
                mix = mix_ptr.contents
                sr = int(mix.nSamplesPerSec)
                ch = int(mix.nChannels)
                bits = int(mix.wBitsPerSample)
                fmt_tag = int(mix.wFormatTag)
                is_float = fmt_tag == _WAVE_FORMAT_IEEE_FLOAT
                if fmt_tag == _WAVE_FORMAT_EXTENSIBLE and int(mix.cbSize) >= 22:
                    ext = ctypes.cast(mix_ptr, ctypes.POINTER(_WAVEFORMATEXTENSIBLE)).contents
                    is_float = ext.SubFormat == _KSDATAFORMAT_SUBTYPE_IEEE_FLOAT
                self.sample_rate = sr

                # 100 ms shared-mode WASAPI buffer (hns = 100-ns units)
                ac2.Initialize(_AUDCLNT_SHAREMODE_SHARED, 0, 1_000_000, 0, mix_ptr, None)
                _co_task_mem_free(mix_ptr)
                mix_ptr = None
                cap_iface = ac2.GetService(_IAudioCaptureClient._iid_)
                cap = cap_iface.QueryInterface(_IAudioCaptureClient)
                ac2.Start()
                started = True
                ready.set()

                target_frames = max(160, int(round(sr * 0.1)))
                buf = bytearray()
                target_bytes = target_frames * 2

                while not self._stop_event.is_set():
                    pkt_frames = cap.GetNextPacketSize()
                    if pkt_frames == 0:
                        self._stop_event.wait(0.010)
                        continue
                    while pkt_frames > 0 and not self._stop_event.is_set():
                        data_ptr, n_frames, flags, _dev_pos, _qpc_pos = cap.GetBuffer()
                        try:
                            mono = _packet_to_mono_int16(
                                data_ptr=data_ptr,
                                n_frames=int(n_frames),
                                flags=int(flags),
                                channels=ch,
                                bits=bits,
                                format_tag=fmt_tag,
                                is_float=is_float,
                            )
                        finally:
                            cap.ReleaseBuffer(n_frames)
                        if mono.size > 0:
                            buf.extend(mono.tobytes())
                            while len(buf) >= target_bytes:
                                chunk = bytes(buf[:target_bytes])
                                del buf[:target_bytes]
                                self._callback(chunk, target_frames, None, None)
                        pkt_frames = cap.GetNextPacketSize()
            except Exception as exc:
                self._init_error = exc
                ready.set()
            finally:
                _co_task_mem_free(mix_ptr)
                if ac2 is not None and started:
                    try:
                        ac2.Stop()
                    except Exception:
                        pass
                comtypes.CoUninitialize()

        self._thread = threading.Thread(
            target=_capture_loop,
            name="friday-wasapi-comm-mic",
            daemon=True,
        )
        self._thread.start()
        if not ready.wait(timeout=2.0):
            self.stop()
            raise TimeoutError("WASAPI Communications mic timed out during initialization")
        if self._init_error is not None:
            self.stop()
            raise self._init_error

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def close(self) -> None:
        self.stop()
