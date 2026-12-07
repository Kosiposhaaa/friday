"""Windows Core Audio master volume control & automatic speech ducking via comtypes."""

from __future__ import annotations

import ctypes
import threading
from contextlib import contextmanager
from typing import Any
from collections.abc import Iterator

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown

from friday.config import is_audio_ducking_enabled, save_audio_mode

_CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_E_RENDER = 0
_E_MULTIMEDIA = 1


class _IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], ctypes.POINTER(ctypes.c_uint), "pnChannelCount")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], ctypes.c_float, "fLevelDB"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], ctypes.c_float, "fLevel"), (["in"], ctypes.c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], ctypes.POINTER(ctypes.c_float), "pfLevelDB")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], ctypes.POINTER(ctypes.c_float), "pfLevel")),
    ]


class _IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "Activate",
            (["in"], ctypes.POINTER(GUID), "iid"),
            (["in"], ctypes.c_uint32, "dwClsCtx"),
            (["in"], ctypes.c_void_p, "pActivationParams"),
            (["out"], ctypes.POINTER(ctypes.POINTER(IUnknown)), "ppInterface"),
        ),
    ]


class _IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "EnumAudioEndpoints",
            (["in"], ctypes.c_int, "dataFlow"),
            (["in"], ctypes.c_uint32, "dwStateMask"),
            (["out"], ctypes.POINTER(ctypes.c_void_p), "ppDevices"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDefaultAudioEndpoint",
            (["in"], ctypes.c_int, "dataFlow"),
            (["in"], ctypes.c_int, "role"),
            (["out"], ctypes.POINTER(ctypes.POINTER(_IMMDevice)), "ppEndpoint"),
        ),
    ]


_DUCK_LOCK = threading.Lock()
_SAVED_VOLUME: float | None = None


@contextmanager
def _endpoint_volume() -> Iterator[_IAudioEndpointVolume]:
    """Yield COM IAudioEndpointVolume for default playback device with safe thread cleanup."""
    comtypes.CoInitialize()
    try:
        enum = comtypes.CoCreateInstance(
            _CLSID_MMDeviceEnumerator,
            interface=_IMMDeviceEnumerator,
        )
        device = enum.GetDefaultAudioEndpoint(_E_RENDER, _E_MULTIMEDIA)
        iface = device.Activate(ctypes.byref(_IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
        yield iface.QueryInterface(_IAudioEndpointVolume)
    finally:
        comtypes.CoUninitialize()


def get_master_volume() -> float | None:
    """Return Windows master volume scalar (0.0 .. 1.0), or None if endpoint unavailable."""
    try:
        with _endpoint_volume() as vol:
            return round(float(vol.GetMasterVolumeLevelScalar()), 4)
    except Exception:
        return None


def set_master_volume(level: float) -> bool:
    """Set Windows master volume scalar (clamped 0.0 .. 1.0)."""
    clamped = max(0.0, min(1.0, float(level)))
    try:
        with _endpoint_volume() as vol:
            vol.SetMasterVolumeLevelScalar(ctypes.c_float(clamped), None)
        return True
    except Exception:
        return False


def duck_audio(factor: float = 0.45) -> bool:
    """Lower Windows master volume smoothly while TARS is listening, storing original level."""
    global _SAVED_VOLUME
    if not is_audio_ducking_enabled():
        return False
    with _DUCK_LOCK:
        if _SAVED_VOLUME is not None:
            return True
        cur = get_master_volume()
        if cur is None or cur <= 0.03:
            return False
        target = max(0.02, min(cur, cur * max(0.1, min(0.95, float(factor)))))
        if set_master_volume(target):
            _SAVED_VOLUME = cur
            return True
        return False


def restore_audio() -> bool:
    """Restore previous Windows master volume after ducking."""
    global _SAVED_VOLUME
    with _DUCK_LOCK:
        prev = _SAVED_VOLUME
        _SAVED_VOLUME = None
    if prev is None:
        return False
    return set_master_volume(prev)


_APP_AUDIO_ALIASES: dict[str, tuple[str, ...]] = {
    "brave": ("brave.exe",),
    "брейв": ("brave.exe",),
    "брэйв": ("brave.exe",),
    "браузер": ("brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "browser.exe"),
    "ютуб": ("brave.exe", "chrome.exe", "msedge.exe"),
    "youtube": ("brave.exe", "chrome.exe", "msedge.exe"),
    "сериал": ("brave.exe", "chrome.exe", "msedge.exe", "vlc.exe"),
    "spotify": ("spotify.exe",),
    "спотифай": ("spotify.exe",),
    "спотифа": ("spotify.exe",),
    "спотик": ("spotify.exe",),
    "discord": ("discord.exe",),
    "дискорд": ("discord.exe",),
    "ayugram": ("ayugram.exe",),
    "аюграм": ("ayugram.exe",),
    "телега": ("ayugram.exe", "telegram.exe"),
    "телег": ("ayugram.exe", "telegram.exe"),
    "телеграм": ("ayugram.exe", "telegram.exe"),
    "telegram": ("ayugram.exe", "telegram.exe"),
    "vscode": ("code.exe",),
    "вскод": ("code.exe",),
    "код": ("code.exe",),
    "chrome": ("chrome.exe",),
    "хром": ("chrome.exe",),
    "steam": ("steam.exe",),
    "стим": ("steam.exe",),
    "vlc": ("vlc.exe",),
}


def _match_audio_sessions(app_name: str) -> list[tuple[str, int, Any]]:
    """Return matching (proc_name, pid, ISimpleAudioVolume) tuples (caller owns CoInitialize)."""
    from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume

    q = (app_name or "").strip().lower()
    if not q:
        return []
    targets: set[str] = set(_APP_AUDIO_ALIASES.get(q, ()))
    if not targets:
        for alias, procs in _APP_AUDIO_ALIASES.items():
            if alias in q or q in alias:
                targets.update(procs)

    matched: list[tuple[str, int, Any]] = []
    for sess in AudioUtilities.GetAllSessions():
        proc = getattr(sess, "Process", None)
        if not proc:
            continue
        try:
            pname = (proc.name() or "").lower()
            pid = int(proc.pid)
        except Exception:
            continue
        if not pname:
            continue
        stem = pname.removesuffix(".exe")
        is_hit = (pname in targets) or (q == stem) or (len(q) >= 3 and q in stem)
        if not is_hit:
            continue
        try:
            vol = sess._ctl.QueryInterface(ISimpleAudioVolume)
            matched.append((pname, pid, vol))
        except Exception:
            continue
    return matched


def list_audio_apps() -> dict[str, Any]:
    """List Windows applications that currently have an active audio mixer session."""
    comtypes.CoInitialize()
    try:
        from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume

        by_app: dict[str, dict[str, Any]] = {}
        for sess in AudioUtilities.GetAllSessions():
            proc = getattr(sess, "Process", None)
            if not proc:
                continue
            try:
                pname = proc.name() or ""
                vol = sess._ctl.QueryInterface(ISimpleAudioVolume)
                lvl = round(float(vol.GetMasterVolume()) * 100)
                muted = bool(vol.GetMute())
                if pname not in by_app:
                    by_app[pname] = {"process": pname, "volume_percent": lvl, "muted": muted, "sessions": 1}
                else:
                    by_app[pname]["sessions"] += 1
            except Exception:
                continue
        apps = sorted(by_app.values(), key=lambda x: x["process"].lower())
        return {"status": "ok", "count": len(apps), "apps": apps}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
    finally:
        comtypes.CoUninitialize()


def set_app_volume(app_name: str, percent: int) -> dict[str, Any]:
    """Set per-application volume (0..100%) in Windows Core Audio without opening mixer."""
    pct = max(0, min(100, int(percent)))
    scalar = pct / 100.0
    comtypes.CoInitialize()
    try:
        matches = _match_audio_sessions(app_name)
        if not matches:
            return {
                "status": "not_found",
                "app": app_name,
                "error": f"Активная аудиосессия для '{app_name}' не найдена (приложение ещё не воспроизводило звук).",
            }
        proc_names: list[str] = []
        for pname, _pid, vol in matches:
            vol.SetMasterVolume(ctypes.c_float(scalar), None)
            if pct > 0:
                vol.SetMute(0, None)
            if pname not in proc_names:
                proc_names.append(pname)
        return {
            "status": "ok",
            "app": app_name,
            "processes": proc_names,
            "matched_sessions": len(matches),
            "volume_percent": pct,
        }
    except Exception as exc:
        return {"status": "error", "app": app_name, "error": str(exc)}
    finally:
        comtypes.CoUninitialize()


def adjust_app_volume(app_name: str, delta_percent: int) -> dict[str, Any]:
    """Adjust per-application Core Audio volume by a signed percentage delta (-100..+100)."""
    delta = int(delta_percent)
    comtypes.CoInitialize()
    try:
        matches = _match_audio_sessions(app_name)
        if not matches:
            return {
                "status": "not_found",
                "app": app_name,
                "error": f"Активная аудиосессия для '{app_name}' не найдена (приложение ещё не воспроизводило звук).",
            }
        levels: list[float] = []
        proc_names: list[str] = []
        for pname, _pid, vol in matches:
            try:
                levels.append(float(vol.GetMasterVolume()))
            except Exception:
                levels.append(0.5)
            if pname not in proc_names:
                proc_names.append(pname)
        cur_pct = max(0, min(100, round((sum(levels) / len(levels)) * 100)))
        new_pct = max(0, min(100, cur_pct + delta))
        scalar = new_pct / 100.0
        for _pname, _pid, vol in matches:
            vol.SetMasterVolume(ctypes.c_float(scalar), None)
            if new_pct > 0:
                vol.SetMute(0, None)
        return {
            "status": "ok",
            "app": app_name,
            "processes": proc_names,
            "matched_sessions": len(matches),
            "prev_volume_percent": cur_pct,
            "volume_percent": new_pct,
            "delta_percent": delta,
        }
    except Exception as exc:
        return {"status": "error", "app": app_name, "error": str(exc)}
    finally:
        comtypes.CoUninitialize()


def mute_app(app_name: str, mute: bool | None = None) -> dict[str, Any]:
    """Mute, unmute, or toggle mute for a specific application in Windows audio mixer."""
    comtypes.CoInitialize()
    try:
        matches = _match_audio_sessions(app_name)
        if not matches:
            return {
                "status": "not_found",
                "app": app_name,
                "error": f"Активная аудиосессия для '{app_name}' не найдена.",
            }
        target_mute = bool(mute) if mute is not None else (not bool(matches[0][2].GetMute()))
        proc_names: list[str] = []
        for pname, _pid, vol in matches:
            vol.SetMute(1 if target_mute else 0, None)
            if pname not in proc_names:
                proc_names.append(pname)
        return {
            "status": "ok",
            "app": app_name,
            "processes": proc_names,
            "matched_sessions": len(matches),
            "muted": target_mute,
        }
    except Exception as exc:
        return {"status": "error", "app": app_name, "error": str(exc)}
    finally:
        comtypes.CoUninitialize()


_CLSID_POLICY_CONFIG = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")


class _IPolicyConfig(IUnknown):
    _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetMixFormat"),
        COMMETHOD([], HRESULT, "GetDeviceFormat"),
        COMMETHOD([], HRESULT, "ResetDeviceFormat"),
        COMMETHOD([], HRESULT, "SetDeviceFormat"),
        COMMETHOD([], HRESULT, "GetProcessingPeriod"),
        COMMETHOD([], HRESULT, "SetProcessingPeriod"),
        COMMETHOD([], HRESULT, "GetShareMode"),
        COMMETHOD([], HRESULT, "SetShareMode"),
        COMMETHOD([], HRESULT, "GetPropertyValue"),
        COMMETHOD([], HRESULT, "SetPropertyValue"),
        COMMETHOD(
            [],
            HRESULT,
            "SetDefaultEndpoint",
            (["in"], ctypes.c_wchar_p, "wszDeviceId"),
            (["in"], ctypes.c_int, "role"),
        ),
        COMMETHOD([], HRESULT, "SetEndpointVisibility"),
    ]


_HEADPHONE_HINTS = (
    "headphone", "headset", "наушник", "гарнитур", "airpods", "buds",
    "bluetooth", "hands-free", "earphone", "tws", "hyperx", "razer",
    "logitech", "steelseries", "sony", "jbl", "marshall", "sennheiser",
    "bose", "usb audio",
)
_SPEAKER_HINTS = (
    "speaker", "динамик", "колонк", "realtek", "monitor", "hdmi",
    "nvidia", "displayport", "монитор",
)


def list_playback_devices() -> list[dict[str, Any]]:
    """List active Windows playback endpoints with FriendlyName, ID, and default flag."""
    from pycaw.constants import DEVICE_STATE, EDataFlow
    from pycaw.pycaw import AudioUtilities

    devices: list[dict[str, Any]] = []
    comtypes.CoInitialize()
    try:
        enum = AudioUtilities.GetDeviceEnumerator()
        col = enum.EnumAudioEndpoints(EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value)
        default_dev = AudioUtilities.GetSpeakers()
        default_id = str(getattr(default_dev, "id", "") or "")
        for idx in range(col.GetCount()):
            wrapped = AudioUtilities.CreateDevice(col.Item(idx))
            did = str(getattr(wrapped, "id", "") or "")
            name = str(getattr(wrapped, "FriendlyName", "") or f"Device {idx}")
            devices.append({"id": did, "name": name, "is_default": bool(did and did == default_id)})
    except Exception:
        pass
    finally:
        comtypes.CoUninitialize()
    return devices


def _match_playback_device(devices: list[dict[str, Any]], target: str) -> dict[str, Any] | None:
    """Match an active playback endpoint for 'headphones' or 'speakers'."""
    mode = "headphones" if "head" in target.lower() or "науш" in target.lower() else "speakers"
    hints = _HEADPHONE_HINTS if mode == "headphones" else _SPEAKER_HINTS
    other_hints = _SPEAKER_HINTS if mode == "headphones" else _HEADPHONE_HINTS
    for dev in devices:
        low = str(dev.get("name") or "").lower()
        if any(h in low for h in hints):
            return dev
    for dev in devices:
        low = str(dev.get("name") or "").lower()
        if not any(h in low for h in other_hints):
            return dev
    return None


def switch_playback_device(target: str) -> dict[str, Any]:
    """Switch Windows default playback device (headphones <-> speakers) and sync Friday audio mode."""
    low = (target or "").strip().lower()
    mode = "headphones" if any(k in low for k in ("науш", "гарнит", "head", "ear")) else "speakers"
    save_audio_mode(mode)

    devices = list_playback_devices()
    matched = _match_playback_device(devices, mode)
    if matched is None or not matched.get("id"):
        return {
            "status": "not_found",
            "mode": mode,
            "available": [d["name"] for d in devices],
            "error": (
                f"Активные {'наушники' if mode == 'headphones' else 'колонки'} сейчас не обнаружены в Windows "
                f"(режим Пятницы переключён на {'наушники' if mode == 'headphones' else 'колонки'})."
            ),
        }

    if matched.get("is_default"):
        return {"status": "ok", "mode": mode, "device": matched["name"], "already_default": True}

    comtypes.CoInitialize()
    try:
        policy = comtypes.CoCreateInstance(_CLSID_POLICY_CONFIG, interface=_IPolicyConfig)
        for role in (0, 1, 2):  # eConsole, eMultimedia, eCommunications
            policy.SetDefaultEndpoint(str(matched["id"]), role)
        return {"status": "ok", "mode": mode, "device": matched["name"]}
    except Exception as exc:
        return {"status": "error", "mode": mode, "device": matched["name"], "error": str(exc)}
    finally:
        comtypes.CoUninitialize()
