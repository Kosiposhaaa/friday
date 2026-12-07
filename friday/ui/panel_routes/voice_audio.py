"""HTTP routes for TTS test, voiceprint wizard, and GigaAM STT."""

from __future__ import annotations

import threading
from typing import Any

from friday.config import get_assistant_name
from friday.i18n import t
from friday.voice.audio_devices import probe_mic_level_rms
from friday.voice.gigaam_stt import download_gigaam_model, get_gigaam_status
from friday.voice.voiceprint import VoiceprintEngine


def handle_get(panel: Any, path: str, qs: dict[str, list[str]]) -> dict[str, Any] | None:
    """Dispatch GET requests for GigaAM status, mic probe, and voiceprint status."""
    if path == "/api/gigaam/status":
        return get_gigaam_status()
    if path == "/api/mic/level":
        raw_dev = str((qs.get("device") or [""])[0]).strip()
        dev_idx = int(raw_dev) if raw_dev.lstrip("-").isdigit() else None
        return probe_mic_level_rms(device_index=dev_idx)
    if path == "/api/voiceprint/status":
        eng_st = (
            panel.voice.get_voiceprint_status()
            if panel.voice is not None
            else VoiceprintEngine().status()
        )
        return {**panel._vp_session.status(), "engine": eng_st}
    return None


def handle_post(panel: Any, path: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch POST requests for TTS, voiceprint, and GigaAM."""
    if path in {"/api/test_voice", "/api/test_tts"}:
        if panel.speaker is not None:
            prev = panel.speaker.enabled
            panel.speaker.enabled = True
            panel.speaker.speak(t("voice.test_phrase", name=get_assistant_name()))
            if not prev:
                threading.Timer(8.0, lambda: panel.speaker.set_enabled(False)).start()
        return {"ok": True}

    if path == "/api/voiceprint/enroll":
        return panel._vp_session.start_enroll(
            panel.voice,
            append=bool(data.get("append", False)),
        )
    if path == "/api/voiceprint/wizard_start":
        return panel._vp_session.start_wizard(panel.voice)
    if path == "/api/voiceprint/wizard_step":
        return panel._vp_session.trigger_step()
    if path == "/api/voiceprint/wizard_finish":
        return panel._vp_session.finish_wizard()
    if path == "/api/voiceprint/test":
        return panel._vp_session.start_test(panel.voice)
    if path == "/api/voiceprint/cancel":
        return panel._vp_session.cancel()
    if path == "/api/voiceprint/clear":
        eng = (
            panel.voice._voiceprint
            if (panel.voice is not None and getattr(panel.voice, "_voiceprint", None) is not None)
            else VoiceprintEngine()
        )
        res = eng.clear()
        if panel.voice is not None and hasattr(panel.voice, "reload_voiceprint"):
            panel.voice.reload_voiceprint()
        return res

    if path == "/api/gigaam/download":
        st = get_gigaam_status()
        if not st.get("downloading") and not st.get("installed"):
            threading.Thread(
                target=download_gigaam_model,
                name="friday-gigaam-download",
                daemon=True,
            ).start()
        return {"status": "started", **get_gigaam_status()}
    if path == "/api/gigaam/status":
        return get_gigaam_status()

    return None
