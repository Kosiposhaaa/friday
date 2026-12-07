"""Sanitized diagnostics report builder and local onboarding environment probe."""

from __future__ import annotations

import platform
import re
import sys
from typing import Any
from urllib.parse import urlsplit

import httpx2

from friday.config import (
    get_assistant_name,
    get_audio_mode,
    get_llm_provider,
    get_mic_device,
    get_model_name,
    get_net_mode,
    get_openai_compat_model,
    get_proxy_url,
    get_stt_provider,
    get_tts_engine,
    get_wake_engine,
)
from friday.logger import read_recent_logs
from friday.network import get_network_status_snapshot
from friday.tools.ayugram_bridge import ayugram_status
from friday.tools.browser_bridge import is_bridge_connected
from friday.tools.mcp_hub import list_installed_mcp
from friday.tools.spicetify_bridge import is_spicetify_connected
from friday.tools.telegram_bot import telegram_bot_status
from friday.voice.audio_devices import get_default_audio_endpoint
from friday.voice.audio_utils import get_active_mic_label

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[0-9A-Za-z_\-]{16,}"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"gsk_[0-9A-Za-z_\-]{12,}"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"sk-(?:or-|proj-)?[0-9A-Za-z_\-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.I), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"\bbot\d{6,}:[A-Za-z0-9_\-]{16,}"), "bot[REDACTED_TG_TOKEN]"),
    (re.compile(r"([a-z0-9+.\-]+://)[^/\s:@]+:[^/\s@]+@", re.I), r"\1[REDACTED_AUTH]@"),
    (
        re.compile(r"((?:API_KEY|TOKEN|SECRET|HASH|PASSWORD)\s*=\s*)[^\s\r\n]+", re.I),
        r"\1[REDACTED]",
    ),
)


def sanitize_diagnostics_text(text: str) -> str:
    """Scrub API keys, tokens, passwords, and proxy credentials from diagnostic text."""
    out = str(text or "")
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _safe_proxy_summary(proxy_url: str) -> str:
    raw = (proxy_url or "").strip()
    if not raw:
        return "не задан"
    try:
        parts = urlsplit(raw)
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme or 'proxy'}://{host}{port}"
    except Exception:
        return "настроен"


def build_sanitized_diagnostics_report(panel: Any = None) -> str:
    """Build a shareable plain-text support report guaranteed free of secrets and keys."""
    prov = get_llm_provider()
    model = get_openai_compat_model() if prov == "openai_compat" else get_model_name()
    net_snap = get_network_status_snapshot()
    _cap_id, cap_name = get_default_audio_endpoint("capture")
    _ren_id, ren_name = get_default_audio_endpoint("render")
    vp_st = (
        panel.voice.get_voiceprint_status()
        if (panel is not None and getattr(panel, "voice", None) is not None)
        else {}
    )
    ag = ayugram_status()
    bot = telegram_bot_status()
    mcp_info = list_installed_mcp()
    recent_logs = read_recent_logs(limit=25, only_errors=False)

    lines = [
        "=== Friday (Пятница) Diagnostics Report (Sanitized) ===",
        f"OS: {platform.platform()}",
        f"Python: {sys.version.split()[0]} (frozen={bool(getattr(sys, 'frozen', False))})",
        f"Assistant: {get_assistant_name()}",
        f"LLM: provider={prov}, model={model}",
        f"Network: mode={get_net_mode()}, proxy={_safe_proxy_summary(get_proxy_url())}, smart_dns={net_snap.get('configured_smart_dns') or 'off'}, status={net_snap.get('summary', 'auto')}",
        f"Voice: stt={get_stt_provider()}, tts={get_tts_engine()}, wake={get_wake_engine()}, mode={get_audio_mode()}",
        f"Mic (configured): {get_active_mic_label(get_mic_device())}",
        f"Windows default mic: {cap_name or 'unknown'} | speaker: {ren_name or 'unknown'}",
        f"Voiceprint: enrolled={bool(vp_st.get('enrolled'))}, samples={int(vp_st.get('sample_count', 0) or 0)}",
        (
            f"Bridges: browser={is_bridge_connected()}, spicetify={is_spicetify_connected()}, "
            f"ayugram={int(ag.get('connected_count', 0) or 0)}, tg_bot={bool(bot.get('running'))}, "
            f"mcp={int(mcp_info.get('connected_count', 0) or 0)}/{int(mcp_info.get('count', 0) or 0)}"
        ),
        "--- Recent Logs (last 25 lines) ---",
        *([str(line) for line in recent_logs] if recent_logs else ["(empty)"]),
    ]
    return sanitize_diagnostics_text("\n".join(lines))


def probe_local_onboarding_env() -> dict[str, Any]:
    """Quickly probe local Ollama/LM Studio runtimes and Windows default audio devices for onboarding."""
    ollama_models: list[str] = []
    ollama_running = False
    try:
        with httpx2.Client(timeout=0.35, trust_env=False) as client:
            resp = client.get("http://127.0.0.1:11434/api/tags")
            if resp.status_code == 200 and resp.content:
                ollama_running = True
                body = resp.json()
                for item in (body.get("models") or []):
                    if isinstance(item, dict) and item.get("name"):
                        ollama_models.append(str(item["name"]))
    except Exception:
        pass

    lmstudio_models: list[str] = []
    lmstudio_running = False
    try:
        with httpx2.Client(timeout=0.35, trust_env=False) as client:
            resp = client.get("http://127.0.0.1:1234/v1/models")
            if resp.status_code == 200 and resp.content:
                lmstudio_running = True
                body = resp.json()
                for item in (body.get("data") or []):
                    if isinstance(item, dict) and item.get("id"):
                        lmstudio_models.append(str(item["id"]))
    except Exception:
        pass

    _cap_id, cap_name = get_default_audio_endpoint("capture")
    _ren_id, ren_name = get_default_audio_endpoint("render")
    return {
        "ok": True,
        "ollama": {"running": ollama_running, "models": ollama_models[:12]},
        "lmstudio": {"running": lmstudio_running, "models": lmstudio_models[:12]},
        "network": get_network_status_snapshot(),
        "default_mic": cap_name,
        "default_speaker": ren_name,
    }
