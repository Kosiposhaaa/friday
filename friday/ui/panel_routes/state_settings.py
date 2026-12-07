"""HTTP routes for panel state, settings, appearance, API keys, and system health."""

from __future__ import annotations

import os
import threading
import time
from typing import Any

from friday.config import (
    FALLBACK_MODELS,
    MODELS_DIR,
    OPENAI_COMPAT_PRESETS,
    PROJECT_ROOT,
    add_api_key,
    env_write_batch,
    get_assistant_gender,
    get_assistant_name,
    get_audio_mode,
    get_deepgram_api_key,
    get_dialog_window_sec,
    get_fish_audio_api_key,
    get_fish_audio_model,
    get_fish_audio_voice_id,
    get_groq_api_key,
    get_groq_model,
    get_hybrid_primary,
    get_hybrid_secondary,
    get_hybrid_secondary_role,
    get_llm_provider,
    get_masked_api_keys,
    get_max_steps,
    get_mic_device,
    get_model_name,
    get_music_priority,
    get_net_mode,
    get_ollama_num_ctx,
    get_openai_compat_api_key,
    get_openai_compat_base_url,
    get_openai_compat_model,
    get_openai_compat_preset,
    get_proxy_url,
    get_raw_voice_api_key,
    get_reply_style,
    get_smart_dns,
    get_speech_language,
    get_stt_provider,
    get_telegram_api_hash,
    get_telegram_api_id,
    get_telegram_proxy,
    get_tg_call_target,
    get_tts_engine,
    get_tts_speed,
    get_tts_voice,
    get_ui_appearance,
    get_ui_language,
    get_max_subagents,
    get_recall_retention_days,
    get_scene_load_hotkey,
    get_scene_save_hotkey,
    get_voiceprint_threshold,
    get_wake_engine,
    get_wake_sensitivity,
    get_wake_words,
    get_weather_city,
    is_aec_enabled,
    is_audio_ducking_enabled,
    is_auto_skill_learning_enabled,
    is_game_watcher_enabled,
    is_local_url,
    is_onboarding_done,
    is_openai_compat_configured,
    is_proxy_bypass_lan,
    is_recall_enabled,
    is_recall_pause_in_games,
    is_short_reply_chime,
    is_tts_ai_fx_enabled,
    is_tts_enabled,
    is_tts_streaming_enabled,
    is_ui_sounds_enabled,
    is_voiceprint_enabled,
    is_wake_word_enabled,
    normalize_proxy_url,
    normalize_smart_dns,
    remove_api_key,
    save_aec_enabled,
    save_assistant_gender,
    save_assistant_name,
    save_audio_ducking_enabled,
    save_audio_mode,
    save_auto_skill_learning_enabled,
    save_deepgram_api_key,
    save_dialog_window_sec,
    save_engineer_backend,
    save_engineer_confirm_required,
    save_engineer_effort,
    save_engineer_model,
    save_engineer_net_mode,
    save_engineer_proxy,
    save_engineer_timeout_sec,
    save_engineer_workdir,
    save_fish_audio_api_key,
    save_fish_audio_model,
    save_fish_audio_voice_id,
    save_game_watcher_enabled,
    save_groq_api_key,
    save_groq_model,
    save_hybrid_primary,
    save_hybrid_secondary,
    save_hybrid_secondary_role,
    save_llm_provider,
    save_max_steps,
    save_max_subagents,
    save_mic_device,
    save_model_name,
    save_music_priority,
    save_net_mode,
    save_ollama_num_ctx,
    save_onboarding_done,
    save_openai_compat_api_key,
    save_openai_compat_base_url,
    save_openai_compat_model,
    save_openai_compat_preset,
    save_proxy_bypass_lan,
    save_proxy_url,
    save_reply_style,
    save_scene_load_hotkey,
    save_scene_save_hotkey,
    save_short_reply_chime,
    save_smart_dns,
    save_speech_language,
    save_stt_provider,
    save_tts_ai_fx_enabled,
    save_tts_enabled,
    save_tts_engine,
    save_ui_language,
    save_tts_speed,
    save_tts_streaming_enabled,
    save_tts_voice,
    save_ui_appearance,
    save_ui_sounds_enabled,
    save_voice_api_key,
    save_voiceprint_enabled,
    save_voiceprint_threshold,
    save_wake_engine,
    save_wake_sensitivity,
    save_wake_word_enabled,
    save_wake_words,
)
from friday.core.latency_inspector import clear_latency_traces, get_latency_snapshot
from friday.core.engineer import get_engineer_status
from friday.core.memory import load_memories, load_profile_md
from friday.core.openai_compat import openai_compat_test_connection
from friday.core.plugin_manager import (
    detect_active_profile,
    list_plugin_profiles,
    list_plugins_status,
)
from friday.core.recall import get_recall_stats
from friday.core.routines import load_presets, load_routines
from friday.core.scheduler import list_cron_jobs
from friday.core.session_archive import get_session_archive_stats
from friday.core.skills import list_skills
from friday.core.subagents import list_subagents
from friday.core.user_profile import load_user_profile, save_user_profile
from friday.i18n import SPEECH_LANGUAGES, get_locale_pack, list_ui_languages
from friday.logger import read_recent_logs
from friday.network import (
    get_network_status_snapshot,
    reload_all_network_clients,
    run_network_diagnostics,
)
from friday.tools.app_watcher import get_game_watcher_status
from friday.tools.audio_control import list_audio_apps
from friday.tools.autostart import is_autostart_enabled, set_autostart_enabled
from friday.tools.ayugram_bridge import ayugram_reload, ayugram_status
from friday.tools.browser_bridge import is_bridge_connected
from friday.tools.clipboard_guard import get_clipboard_guard_status
from friday.tools.desktop_scenes import list_desktop_scenes
from friday.tools.dev_and_timers import _find_vscode_cli, _list_project_names, list_timers
from friday.tools.file_search import find_everything_es
from friday.tools.google_workspace import google_auth_status
from friday.tools.imap_mail import list_imap_accounts
from friday.tools.mcp_hub import list_installed_mcp
from friday.tools.music_hub import get_music_hub_state
from friday.tools.spicetify_bridge import is_spicetify_connected, spicetify_now_playing
from friday.tools.telegram_bot import reload_telegram_bot, telegram_bot_status
from friday.tools.tg_call import tg_call_status
from friday.voice.gigaam_stt import get_gigaam_status
from friday.voice.listener import list_input_devices
from friday.voice.voiceprint import VoiceprintEngine
from friday.voice.wake_vad import find_custom_wake_joblib, find_custom_wake_onnx


def _fallback_wake_status() -> dict[str, Any]:
    """Return active wake-word model info when voice listener is not attached."""
    custom_onnx = find_custom_wake_onnx()
    if custom_onnx is not None:
        return {
            "active_model": custom_onnx.name,
            "has_custom_tars": True,
            "models_dir": str(MODELS_DIR),
        }
    custom_joblib = find_custom_wake_joblib()
    return {
        "active_model": f"{custom_joblib.name} (твой голос)" if custom_joblib else "hey_jarvis",
        "has_custom_tars": custom_joblib is not None,
        "models_dir": str(MODELS_DIR),
    }


def _build_state_payload(panel: Any) -> dict[str, Any]:
    mics = list_input_devices()
    cur_model = get_model_name()
    models = list(FALLBACK_MODELS)
    if cur_model not in models:
        models.insert(0, cur_model)
    mcp_info = list_installed_mcp()
    return {
        "bridge_connected": is_bridge_connected(),
        "tts_enabled": is_tts_enabled(),
        "wake_enabled": is_wake_word_enabled(),
        "wake_engine": get_wake_engine(),
        "wake_sensitivity": get_wake_sensitivity(),
        "voiceprint_enabled": is_voiceprint_enabled(),
        "voiceprint_threshold": get_voiceprint_threshold(),
        "voiceprint_status": (
            panel.voice.get_voiceprint_status()
            if panel.voice is not None
            else VoiceprintEngine().status()
        ),
        "wake_status": (
            panel.voice.get_wake_status()
            if panel.voice is not None
            else _fallback_wake_status()
        ),
        "ui_sounds": is_ui_sounds_enabled(),
        "short_reply_chime": is_short_reply_chime(),
        "tts_streaming": is_tts_streaming_enabled(),
        "audio_ducking": is_audio_ducking_enabled(),
        "aec_enabled": is_aec_enabled(),
        "aec_status": (
            panel.voice.get_aec_status()
            if panel.voice is not None
            else {"available": False, "active": False}
        ),
        "audio_mode": get_audio_mode(),
        "dialog_window": get_dialog_window_sec(),
        "tts_engine": get_tts_engine(),
        "has_fish_key": bool(get_fish_audio_api_key()),
        "fish_voice_id": get_fish_audio_voice_id(),
        "fish_model": get_fish_audio_model(),
        "tts_ai_fx": is_tts_ai_fx_enabled(),
        "tts_voice": get_tts_voice(),
        "tts_speed": get_tts_speed(),
        "reply_style": get_reply_style(),
        "has_voice_key": bool(get_raw_voice_api_key()),
        "has_groq_key": bool(get_groq_api_key()),
        "has_deepgram_key": bool(get_deepgram_api_key()),
        "deepgram_live": bool(panel.voice and panel.voice.is_deepgram_live_connected),
        "google_live": bool(panel.voice and panel.voice.is_google_live_connected),
        "mic_device": get_mic_device(),
        "mics": mics,
        "model": cur_model,
        "models": models,
        "llm_provider": get_llm_provider(),
        "hybrid_primary": get_hybrid_primary(),
        "hybrid_secondary": get_hybrid_secondary(),
        "hybrid_role": get_hybrid_secondary_role(),
        "groq_model": get_groq_model(),
        "openai_compat_preset": get_openai_compat_preset(),
        "openai_compat_base_url": get_openai_compat_base_url(),
        "openai_compat_model": get_openai_compat_model(),
        "has_openai_compat_key": bool(get_openai_compat_api_key()),
        "openai_compat_configured": is_openai_compat_configured(),
        "openai_compat_presets": OPENAI_COMPAT_PRESETS,
        "ollama_num_ctx": get_ollama_num_ctx(),
        "stt_provider": get_stt_provider(),
        "speech_language": get_speech_language(),
        "ui_language": get_ui_language(),
        "ui_languages": list_ui_languages(),
        "speech_languages": list(SPEECH_LANGUAGES),
        "i18n": get_locale_pack(get_ui_language()).get("ui", {}),
        "gigaam_status": get_gigaam_status(),
        "assistant_name": get_assistant_name(),
        "assistant_gender": get_assistant_gender(),
        "wake_words": ", ".join(get_wake_words()),
        "api_keys": get_masked_api_keys(),
        "active_key_index": panel.agent.active_key_index if panel.agent is not None else 0,
        "net_mode": get_net_mode(),
        "proxy_bypass_lan": is_proxy_bypass_lan(),
        "proxy": get_proxy_url(),
        "smart_dns": get_smart_dns(),
        "network_status": get_network_status_snapshot(),
        "max_steps": get_max_steps(),
        "max_subagents": get_max_subagents(),
        "auto_skill_learning": is_auto_skill_learning_enabled(),
        "routines": load_routines(),
        "presets": load_presets(),
        "desktop_scenes": list_desktop_scenes(),
        "scene_save_hotkey": get_scene_save_hotkey(),
        "scene_load_hotkey": get_scene_load_hotkey(),
        "memories": load_memories(),
        "profile_md": load_profile_md(),
        "user_profile": load_user_profile(),
        "skills": list_skills(),
        "cron_jobs": list_cron_jobs(),
        "subagents": list_subagents(),
        "engineer_status": get_engineer_status(),
        "session_archive": get_session_archive_stats(),
        "recall_enabled": is_recall_enabled(),
        "recall_days": get_recall_retention_days(),
        "recall_pause_games": is_recall_pause_in_games(),
        "recall_stats": get_recall_stats(),
        "google_status": google_auth_status(allow_network=False),
        "imap_accounts": list_imap_accounts(),
        "spicetify_connected": is_spicetify_connected(),
        "spicetify_now_playing": spicetify_now_playing() if is_spicetify_connected() else {},
        "music_hub": get_music_hub_state(allow_blocking=False),
        "ayugram_status": ayugram_status(),
        "telegram_bot_status": telegram_bot_status(),
        "tg_call_status": tg_call_status(),
        "tg_call_target": get_tg_call_target(),
        "weather_city": get_weather_city(),
        "autostart_enabled": is_autostart_enabled(),
        "native_gui_available": bool(panel._find_native_gui_exe() or panel._has_pywebview()),
        "telegram_api_id_set": bool(get_telegram_api_id()),
        "telegram_api_hash_set": bool(get_telegram_api_hash()),
        "telegram_proxy": get_telegram_proxy(),
        "ui_appearance": get_ui_appearance(),
        "onboarding_done": is_onboarding_done(),
        "extension_dir": str(PROJECT_ROOT / "browser_extension"),
        "mcp_installed": {
            "count": mcp_info.get("count", 0),
            "connected_count": mcp_info.get("connected_count", 0),
        },
        "plugins": list_plugins_status(),
        "plugin_profiles": list_plugin_profiles(),
        "active_plugin_profile": detect_active_profile(),
        "dev_status": {
            "vscode_ready": bool(_find_vscode_cli()),
            "everything_ready": bool(find_everything_es()),
            "projects": _list_project_names()[:12],
            "audio_apps": (list_audio_apps().get("apps") or [])[:8],
            "timers_count": int(list_timers().get("count", 0)),
            "game_watcher_enabled": is_game_watcher_enabled(),
            "game_watcher": get_game_watcher_status(),
        },
    }


def _build_health_payload(qs: dict[str, list[str]]) -> dict[str, Any]:
    only_err = str((qs.get("only_errors") or ["0"])[0]).strip() in {"1", "true", "yes"}
    try:
        lim = int((qs.get("limit") or ["80"])[0])
    except ValueError:
        lim = 80
    lim = max(10, min(250, lim))
    ag = ayugram_status()
    bot = telegram_bot_status()
    keys = get_masked_api_keys()
    has_groq = bool(get_groq_api_key())
    has_compat = is_openai_compat_configured()
    net_snap = get_network_status_snapshot()
    services = [
        {
            "id": "llm",
            "name": "Мозг (ИИ-модели)",
            "ok": bool(keys or has_groq or has_compat),
            "detail": (
                (
                    f"Провайдер: OpenAI-compat ({get_openai_compat_model()})"
                    if get_llm_provider() == "openai_compat" and has_compat
                    else f"Модель: {get_model_name()} · ключей Gemini: {len(keys)}"
                )
                + (" + Groq" if has_groq else "")
                + (" + Compat" if has_compat and get_llm_provider() != "openai_compat" else "")
                if (keys or has_groq or has_compat)
                else "Нет API-ключей (Gemini / Groq / OpenRouter / Ollama)"
            ),
            "can_reconnect": False,
        },
        {
            "id": "browser",
            "name": "Браузер (Brave / Chrome)",
            "ok": is_bridge_connected(),
            "detail": "Расширение подключено" if is_bridge_connected() else "Расширение не на связи",
            "can_reconnect": False,
        },
        {
            "id": "spotify",
            "name": "Spotify (Spicetify)",
            "ok": is_spicetify_connected(),
            "detail": "Подключён в фоне" if is_spicetify_connected() else "Не подключён (или Spotify закрыт)",
            "can_reconnect": False,
        },
        {
            "id": "ayugram",
            "name": "AyuGram (Telegram)",
            "ok": int(ag.get("connected_count", 0)) > 0,
            "detail": (
                f"Аккаунтов онлайн: {ag.get('connected_count', 0)}"
                if int(ag.get("connected_count", 0)) > 0
                else "Нет активных аккаунтов"
            ),
            "can_reconnect": True,
        },
        {
            "id": "tg_bot",
            "name": "Telegram-бот (телефон)",
            "ok": bool(bot.get("running")),
            "detail": (
                f"Онлайн (@{bot['username']})"
                if bot.get("running") and bot.get("username")
                else (
                    "Онлайн"
                    if bot.get("running")
                    else (str(bot.get("last_error") or "") or "Не настроен / остановлен")
                )
            ),
            "can_reconnect": True,
        },
        {
            "id": "network",
            "name": "Сеть и прокси",
            "ok": net_snap.get("source") != "windows_unreachable_fallback",
            "detail": str(net_snap.get("summary") or "Авто"),
            "can_reconnect": True,
        },
    ]
    cg_st = get_clipboard_guard_status()
    services.append({
        "id": "clipper_guard",
        "name": "Защита от клиппера",
        "ok": bool(cg_st.get("enabled")),
        "detail": (
            f"Включена · перехвачено: {int(cg_st.get('blocked_count') or 0)}"
            if cg_st.get("enabled")
            else "Выключена"
        ),
        "can_reconnect": False,
    })
    recent_all = read_recent_logs(limit=120, only_errors=False)
    recent_errs = read_recent_logs(limit=120, only_errors=True)
    return {
        "ok": True,
        "services": services,
        "error_count": len(recent_errs),
        "logs": recent_errs[-lim:] if only_err else recent_all[-lim:],
    }


_SETTINGS_RELOAD_LOCK = threading.Lock()


def _save_panel_settings(panel: Any, data: dict[str, Any]) -> dict[str, Any]:
    prev_net = (get_net_mode(), is_proxy_bypass_lan(), get_proxy_url(), get_smart_dns())
    prev_mic = get_mic_device()
    prev_wake_engine = get_wake_engine()
    prev_wake_sens = get_wake_sensitivity()
    prev_stt = get_stt_provider()
    prev_wake_words = get_wake_words()
    prev_vp_on = is_voiceprint_enabled()
    prev_vp_thr = get_voiceprint_threshold()
    prev_tts_engine = get_tts_engine()
    prev_llm_prov = get_llm_provider()
    prev_compat_url = get_openai_compat_base_url()

    with env_write_batch():
        tts_on = save_tts_enabled(bool(data["tts_enabled"])) if "tts_enabled" in data else is_tts_enabled()
        wake_on = save_wake_word_enabled(bool(data["wake_enabled"])) if "wake_enabled" in data else is_wake_word_enabled()
        if "wake_engine" in data:
            save_wake_engine(str(data["wake_engine"]))
        if "wake_sensitivity" in data:
            save_wake_sensitivity(float(data["wake_sensitivity"]))
        if "voiceprint_enabled" in data:
            save_voiceprint_enabled(bool(data["voiceprint_enabled"]))
        if "voiceprint_threshold" in data:
            save_voiceprint_threshold(float(data["voiceprint_threshold"]))
        if "ui_sounds" in data:
            save_ui_sounds_enabled(bool(data["ui_sounds"]))
        if "short_reply_chime" in data:
            save_short_reply_chime(bool(data["short_reply_chime"]))
        if "tts_streaming" in data:
            save_tts_streaming_enabled(bool(data["tts_streaming"]))
        if "audio_ducking" in data:
            save_audio_ducking_enabled(bool(data["audio_ducking"]))
        if "aec_enabled" in data:
            aec_on = save_aec_enabled(bool(data["aec_enabled"]))
            if panel.voice is not None:
                panel.voice.set_aec_enabled(aec_on)
        if "audio_mode" in data:
            save_audio_mode(str(data["audio_mode"]))
        if "dialog_window" in data:
            raw_dw = data["dialog_window"]
            save_dialog_window_sec(0 if raw_dw in (None, "") else int(raw_dw))
        had_explicit_tts_voice = bool(os.getenv("FRIDAY_TTS_VOICE", "").strip())
        prev_effective_tts_voice = get_tts_voice()
        if "tts_engine" in data:
            save_tts_engine(str(data["tts_engine"]))
        fish_key_val = str(data.get("fish_audio_api_key", "")).strip()
        if fish_key_val:
            save_fish_audio_api_key(fish_key_val)
        if "fish_audio_voice_id" in data:
            save_fish_audio_voice_id(str(data["fish_audio_voice_id"]).strip())
        if "fish_audio_model" in data:
            save_fish_audio_model(str(data["fish_audio_model"]).strip())
        if "tts_ai_fx" in data:
            save_tts_ai_fx_enabled(bool(data["tts_ai_fx"]))
        if "scene_save_hotkey" in data:
            save_scene_save_hotkey(str(data["scene_save_hotkey"]))
        if "scene_load_hotkey" in data:
            save_scene_load_hotkey(str(data["scene_load_hotkey"]))
        if "tts_voice" in data:
            new_tv = str(data["tts_voice"]).strip()
            keep_auto_voice = (
                not had_explicit_tts_voice
                and new_tv == prev_effective_tts_voice
                and ("ui_language" in data or "assistant_gender" in data or "tts_engine" in data)
            )
            if not keep_auto_voice:
                save_tts_voice(new_tv)
        if "tts_speed" in data:
            save_tts_speed(float(data["tts_speed"]))
        if "reply_style" in data:
            save_reply_style(str(data["reply_style"]))
        voice_key_val = str(data.get("voice_api_key", "")).strip()
        if voice_key_val:
            save_voice_api_key(voice_key_val)
        groq_key_val = str(data.get("groq_api_key", "")).strip()
        if groq_key_val:
            save_groq_api_key(groq_key_val)
        dg_key_val = str(data.get("deepgram_api_key", "")).strip()
        if dg_key_val:
            save_deepgram_api_key(dg_key_val)
        new_model = save_model_name(str(data["model"])) if "model" in data else get_model_name()
        if "llm_provider" in data:
            save_llm_provider(str(data["llm_provider"]))
        if "hybrid_primary" in data:
            save_hybrid_primary(str(data["hybrid_primary"]))
        if "hybrid_secondary" in data:
            save_hybrid_secondary(str(data["hybrid_secondary"]))
        if "hybrid_role" in data:
            save_hybrid_secondary_role(str(data["hybrid_role"]))
        if "groq_model" in data:
            save_groq_model(str(data["groq_model"]))
        if "openai_compat_preset" in data:
            save_openai_compat_preset(str(data["openai_compat_preset"]))
        if "openai_compat_base_url" in data:
            save_openai_compat_base_url(str(data["openai_compat_base_url"]))
        if "openai_compat_model" in data:
            save_openai_compat_model(str(data["openai_compat_model"]))
        if "ollama_num_ctx" in data:
            try:
                save_ollama_num_ctx(int(data["ollama_num_ctx"]))
            except (TypeError, ValueError):
                pass
        compat_key_val = str(data.get("openai_compat_api_key", "")).strip()
        if compat_key_val:
            save_openai_compat_api_key(compat_key_val)
        if "stt_provider" in data:
            save_stt_provider(str(data["stt_provider"]))
        if "ui_language" in data:
            save_ui_language(str(data["ui_language"]))
        speech_changed = False
        if "speech_language" in data:
            prev_sp = get_speech_language()
            new_sp = save_speech_language(str(data["speech_language"]))
            speech_changed = new_sp != prev_sp
        if "net_mode" in data:
            save_net_mode(str(data["net_mode"]))
        if "proxy_bypass_lan" in data:
            save_proxy_bypass_lan(bool(data["proxy_bypass_lan"]))
        if "proxy" in data:
            save_proxy_url(str(data["proxy"]))
        if "smart_dns" in data:
            save_smart_dns(str(data["smart_dns"]))
        if "onboarding_done" in data:
            save_onboarding_done(bool(data["onboarding_done"]))
        if "max_steps" in data:
            save_max_steps(int(data["max_steps"]))
        if "max_subagents" in data:
            save_max_subagents(int(data["max_subagents"]))
        if "auto_skill_learning" in data:
            save_auto_skill_learning_enabled(bool(data["auto_skill_learning"]))
        if "engineer_backend" in data:
            save_engineer_backend(str(data["engineer_backend"]))
        if "engineer_workdir" in data:
            save_engineer_workdir(str(data["engineer_workdir"]))
        if "engineer_timeout_sec" in data:
            save_engineer_timeout_sec(int(data["engineer_timeout_sec"]))
        if "engineer_confirm" in data:
            save_engineer_confirm_required(bool(data["engineer_confirm"]))
        if "engineer_model" in data:
            save_engineer_model(str(data["engineer_model"]))
        if "engineer_effort" in data:
            save_engineer_effort(str(data["engineer_effort"]))
        if "engineer_net_mode" in data:
            save_engineer_net_mode(str(data["engineer_net_mode"]))
        if "engineer_proxy" in data:
            save_engineer_proxy(str(data["engineer_proxy"]))

        if "mic_device" in data:
            mic_raw = str(data["mic_device"]).strip()
            mic_idx: int | None = int(mic_raw) if mic_raw.isdigit() else None
            save_mic_device(mic_idx)
        else:
            mic_idx = prev_mic

        if "assistant_name" in data and str(data.get("assistant_name", "")).strip():
            save_assistant_name(str(data["assistant_name"]).strip())
        if "assistant_gender" in data:
            save_assistant_gender(str(data.get("assistant_gender", "female")))
        if "wake_words" in data:
            save_wake_words(str(data.get("wake_words", "")))

    net_changed = (
        any(k in data for k in ("net_mode", "proxy_bypass_lan", "proxy", "smart_dns"))
        and (get_net_mode(), is_proxy_bypass_lan(), get_proxy_url(), get_smart_dns()) != prev_net
    )
    mic_changed = ("mic_device" in data) and (mic_idx != prev_mic)
    wake_engine_changed = (
        (("wake_engine" in data) and get_wake_engine() != prev_wake_engine)
        or (("wake_sensitivity" in data) and abs(get_wake_sensitivity() - prev_wake_sens) > 1e-6)
        or (("stt_provider" in data) and get_stt_provider() != prev_stt)
        or bool(dg_key_val)
        or speech_changed
    )
    wake_words_changed = ("wake_words" in data) and (get_wake_words() != prev_wake_words)
    vp_changed = (
        (("voiceprint_enabled" in data) and is_voiceprint_enabled() != prev_vp_on)
        or (("voiceprint_threshold" in data) and abs(get_voiceprint_threshold() - prev_vp_thr) > 1e-6)
    )
    tts_client_changed = (
        (("tts_engine" in data) and get_tts_engine() != prev_tts_engine)
        or bool(fish_key_val)
        or bool(voice_key_val)
    )
    agent_net_changed = (
        not net_changed
        and (
            (("llm_provider" in data) and get_llm_provider() != prev_llm_prov)
            or (("openai_compat_base_url" in data) and get_openai_compat_base_url() != prev_compat_url)
            or bool(compat_key_val)
            or bool(groq_key_val)
        )
    )

    if panel.agent is not None:
        if "model" in data:
            panel.agent.set_model(new_model)
        if voice_key_val:
            panel.agent.set_voice_api_key(voice_key_val)
    if panel.speaker is not None and "tts_enabled" in data:
        panel.speaker.set_enabled(tts_on)
        if tts_on:
            panel.speaker.warm_fillers_async()
    if panel.voice is not None and "wake_enabled" in data:
        panel.voice.set_wake_enabled(wake_on)

    if any((net_changed, agent_net_changed, tts_client_changed, mic_changed, wake_words_changed, wake_engine_changed, vp_changed)):
        def _apply_heavy_reloads() -> None:
            with _SETTINGS_RELOAD_LOCK:
                if net_changed:
                    try:
                        reload_all_network_clients(panel)
                    except Exception:
                        pass
                else:
                    if agent_net_changed and panel.agent is not None:
                        try:
                            panel.agent.reload_network()
                        except Exception:
                            pass
                    if tts_client_changed and panel.speaker is not None:
                        try:
                            panel.speaker.reload_client()
                        except Exception:
                            pass
                if panel.voice is not None:
                    if mic_changed:
                        try:
                            panel.voice.restart_stream(mic_idx)
                        except Exception:
                            pass
                    if wake_words_changed:
                        try:
                            panel.voice.reload_wake_words()
                        except Exception:
                            pass
                    if wake_engine_changed:
                        try:
                            panel.voice.reload_wake_engine()
                        except Exception:
                            pass
                    if vp_changed:
                        try:
                            panel.voice.reload_voiceprint()
                        except Exception:
                            pass

        threading.Thread(
            target=_apply_heavy_reloads,
            name="friday-settings-reload",
            daemon=True,
        ).start()

    return {"ok": True}


def _test_onboarding_key(
    provider: str,
    api_key: str,
    *,
    base_url: str = "",
    model: str = "",
    proxy: str | None = None,
    net_mode: str = "",
    smart_dns: str = "",
) -> dict[str, Any]:
    """Quickly verify a Gemini, Groq, or OpenAI-compatible API key during onboarding."""
    import httpx2
    from friday.smart_dns import smart_dns_override as smart_dns_ctx

    prov = (provider or "gemini").strip().lower()
    key = (api_key or "").strip()
    nm = (net_mode or "").strip().lower()
    sdns = normalize_smart_dns(smart_dns) if nm == "smartdns" else ""
    if nm == "smartdns":
        px = ""
    elif proxy is not None:
        px = normalize_proxy_url(proxy.strip())
    else:
        px = normalize_proxy_url(get_proxy_url())
    t0 = time.perf_counter()

    try:
        with smart_dns_ctx(sdns):
            if prov == "gemini":
                if not key:
                    return {"ok": False, "error": "Введи API-ключ Gemini."}
                client_kw: dict[str, Any] = {"timeout": 10.0, "trust_env": False}
                if px:
                    client_kw["proxy"] = px
                with httpx2.Client(**client_kw) as client:
                    resp = client.get(
                        "https://generativelanguage.googleapis.com/v1beta/models",
                        params={"key": key},
                    )
                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    if resp.status_code == 200:
                        body = resp.json() if resp.content else {}
                        raw_models = body.get("models") or []
                        cnt = len(raw_models)
                        req_mdl = (model or "").strip()
                        if req_mdl.lower().startswith("models/"):
                            req_mdl = req_mdl.split("/", 1)[1].strip()
                        if req_mdl and not req_mdl.lower().startswith("gemini-"):
                            req_mdl = ""
                        model_verified = False
                        if req_mdl and hasattr(client, "post"):
                            m_resp = client.post(
                                f"https://generativelanguage.googleapis.com/v1beta/models/{req_mdl}:generateContent",
                                params={"key": key},
                                json={
                                    "contents": [{"parts": [{"text": "ping"}]}],
                                    "generationConfig": {"maxOutputTokens": 1},
                                },
                                timeout=12.0,
                            )
                            latency_ms = int((time.perf_counter() - t0) * 1000)
                            if m_resp.status_code != 200:
                                return {
                                    "ok": False,
                                    "provider": "gemini",
                                    "key_valid": True,
                                    "model_verified": False,
                                    "status_code": m_resp.status_code,
                                    "error": f"Модель {req_mdl} недоступна (HTTP {m_resp.status_code}): {(m_resp.text or '')[:150]}",
                                }
                            model_verified = True
                        return {
                            "ok": True,
                            "provider": "gemini",
                            "latency_ms": latency_ms,
                            "models_count": cnt,
                            "key_valid": True,
                            "model_verified": model_verified,
                        }
                low_body = (resp.text or "").lower()
                if any(w in low_body for w in ("location", "region", "not supported")):
                    return {
                        "ok": False,
                        "key_valid": False,
                        "model_verified": False,
                        "error": "Регион заблокирован Google — выбери SmartDNS (без VPN) или укажи SOCKS5/HTTP прокси.",
                    }
                if resp.status_code in (400, 401, 403):
                    return {"ok": False, "key_valid": False, "model_verified": False, "error": "Ключ отклонён Google (проверь, что скопировал целиком)."}
                return {"ok": False, "key_valid": False, "model_verified": False, "error": f"HTTP {resp.status_code}"}

            if prov == "groq":
                if not key:
                    return {"ok": False, "key_valid": False, "model_verified": False, "error": "Введи API-ключ Groq."}
                client_kw = {"timeout": 10.0, "trust_env": False}
                if px:
                    client_kw["proxy"] = px
                with httpx2.Client(**client_kw) as client:
                    resp = client.get(
                        "https://api.groq.com/openai/v1/models",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                if resp.status_code == 200:
                    body = resp.json() if resp.content else {}
                    data_items = body.get("data") or []
                    cnt = len(data_items)
                    req_mdl = (model or "").strip()
                    if req_mdl.lower().startswith(("glm-", "gemini-", "deepseek-")):
                        req_mdl = ""
                    avail_ids = {
                        str(item.get("id") or "").strip()
                        for item in data_items
                        if isinstance(item, dict) and item.get("id")
                    }
                    if req_mdl and avail_ids and req_mdl not in avail_ids:
                        return {
                            "ok": False,
                            "provider": "groq",
                            "key_valid": True,
                            "model_verified": False,
                            "error": f"Модель {req_mdl} не найдена в списке моделей Groq.",
                        }
                    return {
                        "ok": True,
                        "provider": "groq",
                        "latency_ms": latency_ms,
                        "models_count": cnt,
                        "key_valid": True,
                        "model_verified": bool(req_mdl and (req_mdl in avail_ids or not avail_ids)),
                    }
                if resp.status_code == 403:
                    return {
                        "ok": False,
                        "key_valid": False,
                        "model_verified": False,
                        "status_code": 403,
                        "error": "Доступ к Groq заблокирован по IP (403 — в РФ нужен VPN или SOCKS5/HTTP прокси; SmartDNS для Groq не подходит).",
                    }
                if resp.status_code == 401:
                    return {"ok": False, "key_valid": False, "model_verified": False, "error": "Неверный ключ Groq"}
                return {"ok": False, "key_valid": False, "model_verified": False, "error": f"HTTP {resp.status_code}"}

            if prov == "deepgram":
                if not key:
                    return {"ok": False, "key_valid": False, "error": "Введи API-ключ Deepgram."}
                client_kw = {"timeout": 10.0, "trust_env": False}
                if px:
                    client_kw["proxy"] = px
                with httpx2.Client(**client_kw) as client:
                    resp = client.get(
                        "https://api.deepgram.com/v1/projects",
                        headers={"Authorization": f"Token {key}"},
                    )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                if resp.status_code == 200:
                    return {"ok": True, "provider": "deepgram", "latency_ms": latency_ms, "key_valid": True}
                if resp.status_code in (401, 403):
                    return {"ok": False, "key_valid": False, "error": f"Ключ Deepgram отклонён (HTTP {resp.status_code})."}
                return {"ok": False, "key_valid": False, "error": f"HTTP {resp.status_code}"}

            if prov == "openai_compat":
                url_base = (base_url or "https://openrouter.ai/api/v1").strip().rstrip("/")
                local = is_local_url(url_base)
                if not key and not local:
                    return {"ok": False, "key_valid": False, "model_verified": False, "error": "Введи API-ключ или укажи локальный адрес (Ollama / LM Studio)."}
                if not local and proxy is not None:
                    client_kw = {"timeout": 10.0, "trust_env": False}
                    if px:
                        client_kw["proxy"] = px
                    with httpx2.Client(**client_kw) as client:
                        resp = client.get(
                            f"{url_base}/models",
                            headers={"Authorization": f"Bearer {key or 'local-key'}"},
                        )
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        if resp.status_code != 200:
                            return {"ok": False, "key_valid": False, "model_verified": False, "error": f"HTTP {resp.status_code}"}
                        body = resp.json() if resp.content else {}
                        raw_items = body.get("data") if isinstance(body, dict) else []
                        if not raw_items and isinstance(body, dict) and isinstance(body.get("models"), list):
                            raw_items = body["models"]
                        cnt = len(raw_items or [])
                        req_mdl = (model or "").strip()
                        if req_mdl.lower().startswith("models/"):
                            req_mdl = req_mdl.split("/", 1)[1].strip()
                        if req_mdl and not req_mdl.lower().startswith("gemini-"):
                            req_mdl = ""
                        model_verified = False
                        if req_mdl and hasattr(client, "post"):
                            p_resp = client.post(
                                f"{url_base}/chat/completions",
                                headers={
                                    "Authorization": f"Bearer {key or 'local-key'}",
                                    "Content-Type": "application/json",
                                },
                                json={"model": req_mdl, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1},
                                timeout=12.0,
                            )
                            latency_ms = int((time.perf_counter() - t0) * 1000)
                            if p_resp.status_code != 200:
                                return {
                                    "ok": False,
                                    "provider": "openai_compat",
                                    "key_valid": p_resp.status_code not in {401, 403},
                                    "model_verified": False,
                                    "error": f"Модель {req_mdl} недоступна (HTTP {p_resp.status_code}): {(p_resp.text or '')[:150]}",
                                }
                            model_verified = True
                        return {
                            "ok": True,
                            "provider": "openai_compat",
                            "latency_ms": latency_ms,
                            "models_count": cnt,
                            "key_valid": True,
                            "model_verified": model_verified,
                        }
                return openai_compat_test_connection(base_url=url_base, api_key=key, model=model)

            return {"ok": False, "error": f"Неизвестный провайдер: {prov}"}
    except Exception as exc:
        return {"ok": False, "error": f"Нет связи ({type(exc).__name__}): проверь интернет или прокси."}


def handle_get(panel: Any, path: str, qs: dict[str, list[str]]) -> dict[str, Any] | None:
    """Dispatch GET requests for settings, state, and health diagnostics."""
    if path == "/api/state":
        return _build_state_payload(panel)
    if path == "/api/health":
        return _build_health_payload(qs)
    if path == "/api/diagnostics/latency":
        try:
            lim = int((qs.get("limit") or ["25"])[0])
        except ValueError:
            lim = 25
        lim = max(1, min(40, lim))
        return get_latency_snapshot(limit=lim)
    if path == "/api/capabilities":
        from friday.core.capabilities import get_capabilities_snapshot

        lang = str((qs.get("lang") or [""])[0]).strip()
        cat = str((qs.get("category") or [""])[0]).strip()
        inc_dis = str((qs.get("include_disabled") or [""])[0]).strip().lower() in {"1", "true", "yes"}
        return {"ok": True, **get_capabilities_snapshot(lang=lang, category=cat, include_disabled=inc_dis)}
    if path == "/api/diagnostics/report":
        from friday.core.diagnostics import build_sanitized_diagnostics_report

        return {"ok": True, "report": build_sanitized_diagnostics_report(panel)}
    if path == "/api/onboarding/probe":
        from friday.core.diagnostics import probe_local_onboarding_env

        return probe_local_onboarding_env()
    return None


def handle_post(panel: Any, path: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch POST requests for settings, appearance, keys, autostart, and health."""
    if path == "/api/settings":
        return _save_panel_settings(panel, data)
    if path == "/api/language":
        ui_lang = save_ui_language(str(data.get("ui_language", get_ui_language())))
        if "speech_language" in data:
            save_speech_language(str(data.get("speech_language") or ""))
        if panel.voice is not None:
            try:
                panel.voice.reload_wake_engine()
            except Exception:
                pass
        ui_pack = get_locale_pack(ui_lang).get("ui", {})
        return {
            "ok": True,
            "ui_language": ui_lang,
            "speech_language": get_speech_language(),
            "i18n": {"lang_code": ui_lang, **(ui_pack if isinstance(ui_pack, dict) else {})},
        }
    if path == "/api/llm/test_compat":
        return openai_compat_test_connection(
            base_url=str(data.get("base_url") or ""),
            api_key=str(data.get("api_key") or ""),
            model=str(data.get("model") or ""),
        )
    if path == "/api/llm/test_provider":
        prov = str(data.get("provider") or "").strip().lower()
        key = str(data.get("api_key") or "").strip()
        model = str(data.get("model") or "").strip()
        base_url = str(data.get("base_url") or "").strip()
        if not key:
            if prov == "gemini":
                from friday.config import get_api_key

                key = get_api_key()
            elif prov == "groq":
                key = get_groq_api_key()
            elif prov == "openai_compat":
                key = get_openai_compat_api_key()
            elif prov == "deepgram":
                key = get_deepgram_api_key()
        if prov == "openai_compat":
            return openai_compat_test_connection(
                base_url=base_url or get_openai_compat_base_url(),
                api_key=key,
                model=model or get_openai_compat_model(),
            )
        return _test_onboarding_key(
            prov,
            key,
            base_url=base_url,
            model=model,
            net_mode=str(data.get("net_mode") or get_net_mode()),
            proxy=str(data.get("proxy")) if "proxy" in data else None,
            smart_dns=str(data.get("smart_dns") or get_smart_dns()),
        )
    if path == "/api/appearance":
        updated = save_ui_appearance(data if isinstance(data, dict) else {})
        return {"ok": True, "ui_appearance": updated}
    if path == "/api/autostart":
        return set_autostart_enabled(bool(data.get("enabled", False)))
    if path == "/api/game_watcher":
        enabled = bool(data.get("enabled", True))
        save_game_watcher_enabled(enabled)
        return {"ok": True, "enabled": enabled}
    if path == "/api/keys/add":
        raw_key = str(data.get("key", "")).strip()
        if not raw_key:
            return {"ok": False, "error": "Пустой ключ"}
        add_api_key(raw_key)
        if panel.agent is not None:
            panel.agent.reload_api_keys()
        if panel.speaker is not None:
            panel.speaker.reload_client()
        return {
            "ok": True,
            "api_keys": get_masked_api_keys(),
            "active_key_index": panel.agent.active_key_index if panel.agent is not None else 0,
        }
    if path == "/api/keys/delete":
        idx_val = str(data.get("index", "")).strip()
        remove_api_key(idx_val)
        if panel.agent is not None:
            panel.agent.reload_api_keys()
        if panel.speaker is not None:
            panel.speaker.reload_client()
        return {
            "ok": True,
            "api_keys": get_masked_api_keys(),
            "active_key_index": panel.agent.active_key_index if panel.agent is not None else 0,
        }
    if path == "/api/health/reconnect":
        svc = str(data.get("service", "")).strip().lower()
        if svc == "ayugram":
            ayugram_reload()
            return {"ok": True, "message": "AyuGram переподключён"}
        if svc == "tg_bot":
            reload_telegram_bot()
            return {"ok": True, "message": "Telegram-бот перезапущен"}
        if svc == "network":
            reload_all_network_clients(panel)
            return {"ok": True, "message": "Сетевые клиенты обновлены"}
        return {"ok": False, "error": f"Неизвестный сервис: {svc}"}
    if path == "/api/network/test":
        nm = str(data.get("net_mode") or "").strip().lower() or None
        px_ovr = str(data.get("proxy") or "") if "proxy" in data else None
        sd_ovr = str(data.get("smart_dns") or "") if "smart_dns" in data else None
        return run_network_diagnostics(net_mode_override=nm, proxy_override=px_ovr, smart_dns_override=sd_ovr)
    if path == "/api/diagnostics/latency/clear":
        clear_latency_traces()
        return {"ok": True}
    if path == "/api/onboarding/complete":
        done = save_onboarding_done(bool(data.get("done", True)))
        user_name = str(data.get("user_name") or "").strip()
        if user_name:
            cur_prof = load_user_profile()
            save_user_profile({**cur_prof, "full_name": user_name})
        music_primary = str(data.get("music_primary") or "").strip().lower()
        if music_primary:
            cur_prio = [p for p in get_music_priority() if p != music_primary]
            save_music_priority([music_primary, *cur_prio])
        return {"ok": True, "onboarding_done": done}
    if path == "/api/onboarding/test_key":
        return _test_onboarding_key(
            provider=str(data.get("provider") or "gemini"),
            api_key=str(data.get("api_key") or ""),
            base_url=str(data.get("base_url") or ""),
            model=str(data.get("model") or ""),
            proxy=(str(data.get("proxy") or "") if "proxy" in data else None),
            net_mode=str(data.get("net_mode") or ""),
            smart_dns=str(data.get("smart_dns") or ""),
        )
    if path == "/api/onboarding/open_extension_folder":
        ext_dir = PROJECT_ROOT / "browser_extension"
        if not ext_dir.exists():
            return {"ok": False, "error": "Папка browser_extension не найдена"}
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(ext_dir))  # type: ignore[attr-defined]
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось открыть папку: {exc}"}
        return {"ok": True, "path": str(ext_dir)}
    return None
