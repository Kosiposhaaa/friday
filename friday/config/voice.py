"""Voice, wake-word, STT/TTS, i18n language and persona settings for Friday."""

from __future__ import annotations

import os
import re

from friday.config.base import (
    DEFAULT_SPEECH_LANGUAGE,
    DEFAULT_UI_LANGUAGE,
    _load_cfg,
    _upsert_env,
)


def is_wake_word_enabled() -> bool:
    """Return True if offline 'Пятница' wake-word listening is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_WAKE_WORD", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_wake_word_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_WAKE_WORD=on|off to .env."""
    _upsert_env("FRIDAY_WAKE_WORD", "on" if enabled else "off")
    return enabled


def is_ui_sounds_enabled() -> bool:
    """Return True if subtle Dynamic Island chime cues are enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_UI_SOUNDS", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_ui_sounds_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_UI_SOUNDS=true|false to .env."""
    _upsert_env("FRIDAY_UI_SOUNDS", "true" if enabled else "false")
    return enabled


def is_aec_enabled() -> bool:
    """Return True if WASAPI Loopback + WebRTC AEC speaker cancellation is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_AEC", "off").strip().lower()
    return val in {"on", "true", "1", "yes"}


def save_aec_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_AEC=on|off to .env."""
    _upsert_env("FRIDAY_AEC", "on" if enabled else "off")
    return bool(enabled)


def is_short_reply_chime() -> bool:
    """Return True if short 1-3 word action confirmations play a soft chime instead of TTS."""
    _load_cfg()
    val = os.getenv("FRIDAY_SHORT_REPLY_CHIME", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_short_reply_chime(enabled: bool) -> bool:
    """Persist FRIDAY_SHORT_REPLY_CHIME=on|off to .env."""
    _upsert_env("FRIDAY_SHORT_REPLY_CHIME", "on" if enabled else "off")
    return bool(enabled)


def is_tts_streaming_enabled() -> bool:
    """Return True if LLM responses should stream sentence-by-sentence into TTS while generating."""
    _load_cfg()
    val = os.getenv("FRIDAY_TTS_STREAMING", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_tts_streaming_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_TTS_STREAMING=on|off to .env."""
    _upsert_env("FRIDAY_TTS_STREAMING", "on" if enabled else "off")
    return bool(enabled)


def get_mic_device() -> int | None:
    """Return configured sounddevice input index, or None for system default."""
    _load_cfg()
    raw = os.getenv("FRIDAY_MIC_DEVICE", "").strip()
    if not raw or raw.lower() in {"default", "auto", "none"}:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def save_mic_device(device_index: int | None) -> None:
    """Persist FRIDAY_MIC_DEVICE to .env."""
    _upsert_env("FRIDAY_MIC_DEVICE", "" if device_index is None else str(int(device_index)))


def is_tts_enabled() -> bool:
    """Return True if TARS voice replies (TTS) are enabled (on by default)."""
    _load_cfg()
    val = os.getenv("FRIDAY_TTS", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_tts_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_TTS=on|off to .env."""
    _upsert_env("FRIDAY_TTS", "on" if enabled else "off")
    return enabled


def get_tts_engine() -> str:
    """Return active TTS synthesis backend ('edge' default, 'gemini', or 'fish')."""
    _load_cfg()
    val = os.getenv("FRIDAY_TTS_ENGINE", "edge").strip().lower()
    if val in {"edge", "gemini", "fish"}:
        return val
    return "edge"


def save_tts_engine(engine: str) -> str:
    """Persist FRIDAY_TTS_ENGINE ('edge' | 'gemini' | 'fish') to .env."""
    val = (engine or "").strip().lower()
    clean = val if val in {"edge", "gemini", "fish"} else "edge"
    _upsert_env("FRIDAY_TTS_ENGINE", clean)
    return clean


def is_tts_ai_fx_enabled() -> bool:
    """Return True if subtle onboard-AI Pedalboard DSP chain is enabled for speech output."""
    _load_cfg()
    val = os.getenv("FRIDAY_TTS_AI_FX", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_tts_ai_fx_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_TTS_AI_FX=on|off to .env."""
    _upsert_env("FRIDAY_TTS_AI_FX", "on" if enabled else "off")
    return bool(enabled)


def _default_tts_voice(engine: str | None = None) -> str:
    """Resolve default TTS voice dynamically from active UI language, gender, and engine."""
    eng = (engine or get_tts_engine()).strip().lower()
    gender = get_assistant_gender()
    if eng == "edge":
        try:
            from friday.i18n import get_speech_language_meta

            meta = get_speech_language_meta(get_ui_language())
            return str(meta["edge_male"] if gender == "male" else meta["edge_female"])
        except Exception:
            return "ru-RU-DmitryNeural" if gender == "male" else "ru-RU-SvetlanaNeural"
    return "Charon" if gender == "male" else "Kore"


def get_tts_voice() -> str:
    """Return configured TTS voice name (Edge or Gemini), auto-resolved if unset."""
    _load_cfg()
    voice = os.getenv("FRIDAY_TTS_VOICE", "").strip()
    return voice or _default_tts_voice()


def save_tts_voice(voice: str) -> str:
    clean = (voice or "").strip()
    _upsert_env("FRIDAY_TTS_VOICE", clean)
    return clean or _default_tts_voice()


def get_tts_speed() -> float:
    """Return configured TTS playback speed multiplier (0.70 .. 1.40, default 1.0)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_TTS_SPEED", "1.0").strip()
    try:
        val = float(raw)
    except ValueError:
        val = 1.0
    return max(0.70, min(1.40, val))


def save_tts_speed(speed: float) -> float:
    """Clamp and persist FRIDAY_TTS_SPEED (0.70 .. 1.40) to .env."""
    try:
        val = float(speed)
    except (TypeError, ValueError):
        val = 1.0
    clamped = round(max(0.70, min(1.40, val)), 2)
    _upsert_env("FRIDAY_TTS_SPEED", f"{clamped:.2f}")
    return clamped


def get_audio_mode() -> str:
    """Return 'speakers' (default, echo-safe) or 'headphones' (aggressive barge-in)."""
    _load_cfg()
    val = os.getenv("FRIDAY_AUDIO_MODE", "speakers").strip().lower()
    return "headphones" if val == "headphones" else "speakers"


def save_audio_mode(mode: str) -> str:
    clean = "headphones" if (mode or "").strip().lower() == "headphones" else "speakers"
    _upsert_env("FRIDAY_AUDIO_MODE", clean)
    return clean


def get_dialog_window_sec() -> int:
    """Seconds after assistant responds during which user can speak without repeating wake word."""
    _load_cfg()
    raw = os.getenv("FRIDAY_DIALOG_WINDOW", "0").strip()
    try:
        val = int(raw)
    except ValueError:
        val = 0
    return max(0, min(60, val))


def save_dialog_window_sec(seconds: int) -> int:
    clamped = max(0, min(60, int(seconds)))
    _upsert_env("FRIDAY_DIALOG_WINDOW", str(clamped))
    return clamped


def get_assistant_name() -> str:
    """Return configured assistant display name (default: 'Пятница')."""
    _load_cfg()
    name = os.getenv("FRIDAY_NAME", "Пятница").strip()
    return name or "Пятница"


def save_assistant_name(name: str) -> str:
    """Persist custom assistant name (e.g. 'Пятница', 'TARS', 'Джарвис') to .env."""
    clean = (name or "Пятница").strip()[:24] or "Пятница"
    _upsert_env("FRIDAY_NAME", clean)
    return clean


def get_assistant_gender() -> str:
    """Return configured assistant grammatical gender ('female' or 'male')."""
    _load_cfg()
    val = os.getenv("FRIDAY_GENDER", "female").strip().lower()
    return "male" if val == "male" else "female"


def save_assistant_gender(gender: str) -> str:
    """Persist assistant grammatical gender ('female' or 'male') to .env."""
    clean = "male" if (gender or "").strip().lower() == "male" else "female"
    _upsert_env("FRIDAY_GENDER", clean)
    return clean


def get_ui_language() -> str:
    """Return configured panel/prompt UI language code (e.g. 'ru', 'en', default 'ru')."""
    _load_cfg()
    raw = os.getenv("FRIDAY_UI_LANGUAGE", DEFAULT_UI_LANGUAGE).strip().lower().replace("_", "-")
    if not raw or not re.fullmatch(r"[a-z]{2,5}(?:-[a-z0-9]{2,4})?", raw):
        return DEFAULT_UI_LANGUAGE
    return raw.split("-", 1)[0]


def save_ui_language(lang: str) -> str:
    """Normalize and persist FRIDAY_UI_LANGUAGE to .env."""
    raw = (lang or DEFAULT_UI_LANGUAGE).strip().lower().replace("_", "-")
    clean = raw.split("-", 1)[0] if re.fullmatch(r"[a-z]{2,5}(?:-[a-z0-9]{2,4})?", raw) else DEFAULT_UI_LANGUAGE
    _upsert_env("FRIDAY_UI_LANGUAGE", clean)
    return clean


def get_speech_language() -> str:
    """Return configured STT speech language ('auto', 'ru', 'en', etc.), defaulting to UI language."""
    _load_cfg()
    raw = os.getenv("FRIDAY_SPEECH_LANGUAGE", DEFAULT_SPEECH_LANGUAGE).strip().lower().replace("_", "-")
    if not raw:
        return get_ui_language()
    if raw in {"auto", "multi"}:
        return "auto"
    if re.fullmatch(r"[a-z]{2,5}(?:-[a-z0-9]{2,4})?", raw):
        return raw.split("-", 1)[0]
    return get_ui_language()


def save_speech_language(lang: str) -> str:
    """Normalize and persist FRIDAY_SPEECH_LANGUAGE ('auto' or ISO language code) to .env."""
    raw = (lang or "").strip().lower().replace("_", "-")
    if not raw:
        clean = ""
    elif raw in {"auto", "multi"}:
        clean = "auto"
    elif re.fullmatch(r"[a-z]{2,5}(?:-[a-z0-9]{2,4})?", raw):
        clean = raw.split("-", 1)[0]
    else:
        clean = get_ui_language()
    _upsert_env("FRIDAY_SPEECH_LANGUAGE", clean)
    return clean or get_ui_language()


DEFAULT_WAKE_WORDS = ["пятница", "пятничка", "friday"]


def get_wake_words() -> list[str]:
    """Return active offline wake-words list from FRIDAY_WAKE_WORDS (or default TARS variants)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_WAKE_WORDS", "").strip()
    if not raw:
        return list(DEFAULT_WAKE_WORDS)
    words = [w.strip().lower() for w in raw.split(",") if w.strip()]
    return words or list(DEFAULT_WAKE_WORDS)


def save_wake_words(raw_csv: str) -> list[str]:
    """Persist comma-separated wake words to FRIDAY_WAKE_WORDS."""
    words = [w.strip().lower() for w in (raw_csv or "").split(",") if w.strip()]
    if not words:
        words = list(DEFAULT_WAKE_WORDS)
    _upsert_env("FRIDAY_WAKE_WORDS", ",".join(words))
    return words


def get_reply_style() -> str:
    """Return configured reply verbosity: 'concise' (default) or 'normal'."""
    _load_cfg()
    val = os.getenv("FRIDAY_REPLY_STYLE", "concise").strip().lower()
    return "normal" if val == "normal" else "concise"


def save_reply_style(style: str) -> str:
    """Persist FRIDAY_REPLY_STYLE ('concise' or 'normal') to .env."""
    clean = "normal" if (style or "").strip().lower() == "normal" else "concise"
    _upsert_env("FRIDAY_REPLY_STYLE", clean)
    return clean


def is_audio_ducking_enabled() -> bool:
    """Return True if automatic Windows audio ducking during voice turns is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_AUDIO_DUCKING", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_audio_ducking_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_AUDIO_DUCKING=true|false to .env."""
    _upsert_env("FRIDAY_AUDIO_DUCKING", "true" if enabled else "false")
    return enabled


def get_stt_provider() -> str:
    """Return speech-to-text backend preference: 'auto', 'google_live', 'deepgram', 'groq', 'gemini', or 'gigaam'."""
    _load_cfg()
    val = os.getenv("FRIDAY_STT_PROVIDER", "auto").strip().lower()
    if val in {"auto", "google_live", "deepgram", "groq", "gemini", "gigaam"}:
        return val
    return "auto"


def save_stt_provider(provider: str) -> str:
    """Persist FRIDAY_STT_PROVIDER ('auto' | 'google_live' | 'deepgram' | 'groq' | 'gemini' | 'gigaam') to .env."""
    clean = (provider or "").strip().lower()
    if clean not in {"auto", "google_live", "deepgram", "groq", "gemini", "gigaam"}:
        clean = "auto"
    _upsert_env("FRIDAY_STT_PROVIDER", clean)
    return clean


def get_wake_engine() -> str:
    """Return wake-word detector backend: 'auto', 'google_live', 'deepgram', 'gigaam', 'openwakeword', or 'vosk'."""
    _load_cfg()
    val = os.getenv("FRIDAY_WAKE_ENGINE", "auto").strip().lower()
    if val in {"auto", "google_live", "deepgram", "gigaam", "openwakeword", "vosk"}:
        return val
    return "auto"


def save_wake_engine(engine: str) -> str:
    """Persist FRIDAY_WAKE_ENGINE ('auto'|'google_live'|'deepgram'|'gigaam'|'openwakeword'|'vosk') to .env."""
    clean = (engine or "").strip().lower()
    if clean not in {"auto", "google_live", "deepgram", "gigaam", "openwakeword", "vosk"}:
        clean = "auto"
    _upsert_env("FRIDAY_WAKE_ENGINE", clean)
    return clean


def get_wake_sensitivity() -> float:
    """Return neural wake-word sensitivity (0.20 .. 0.85, default 0.50)."""
    _load_cfg()
    raw = os.getenv("FRIDAY_WAKE_SENSITIVITY", "0.50").strip()
    try:
        val = float(raw)
    except ValueError:
        val = 0.50
    return max(0.20, min(0.85, val))


def save_wake_sensitivity(sensitivity: float) -> float:
    """Clamp and persist FRIDAY_WAKE_SENSITIVITY (0.20 .. 0.85) to .env."""
    try:
        val = float(sensitivity)
    except (TypeError, ValueError):
        val = 0.50
    clamped = round(max(0.20, min(0.85, val)), 2)
    _upsert_env("FRIDAY_WAKE_SENSITIVITY", f"{clamped:.2f}")
    return clamped


def is_voiceprint_enabled() -> bool:
    """Return True if local speaker voiceprint verification gating is enabled."""
    _load_cfg()
    val = os.getenv("FRIDAY_VOICEPRINT", "on").strip().lower()
    return val not in {"off", "false", "0", "no"}


def save_voiceprint_enabled(enabled: bool) -> bool:
    """Persist FRIDAY_VOICEPRINT=on|off to .env."""
    _upsert_env("FRIDAY_VOICEPRINT", "on" if enabled else "off")
    return bool(enabled)


def get_voiceprint_threshold() -> float:
    """Return cosine similarity threshold (0.30 .. 0.85, default 0.58) for owner verification."""
    _load_cfg()
    raw = os.getenv("FRIDAY_VOICEPRINT_THRESHOLD", "0.58").strip()
    try:
        val = float(raw)
    except ValueError:
        val = 0.58
    return max(0.30, min(0.85, val))


def save_voiceprint_threshold(val: float) -> float:
    """Clamp and persist FRIDAY_VOICEPRINT_THRESHOLD (0.30 .. 0.85) to .env."""
    try:
        num = float(val)
    except (TypeError, ValueError):
        num = 0.58
    clamped = round(max(0.30, min(0.85, num)), 2)
    _upsert_env("FRIDAY_VOICEPRINT_THRESHOLD", f"{clamped:.2f}")
    return clamped


def get_fish_audio_api_key() -> str:
    """Return configured Fish Audio API key (empty if unset)."""
    _load_cfg()
    return os.getenv("FISH_AUDIO_API_KEY", "").strip()


def save_fish_audio_api_key(api_key: str) -> str:
    """Persist FISH_AUDIO_API_KEY to .env."""
    clean = (api_key or "").strip()
    _upsert_env("FISH_AUDIO_API_KEY", clean)
    return clean


def get_fish_audio_voice_id() -> str:
    """Return optional Fish Audio reference_id voice model."""
    _load_cfg()
    return os.getenv("FISH_AUDIO_VOICE_ID", "").strip()


def save_fish_audio_voice_id(voice_id: str) -> str:
    """Persist FISH_AUDIO_VOICE_ID to .env."""
    clean = (voice_id or "").strip()
    _upsert_env("FISH_AUDIO_VOICE_ID", clean)
    return clean


def get_fish_audio_model() -> str:
    """Return Fish Audio TTS header model (default s2.1-pro-free)."""
    _load_cfg()
    return os.getenv("FISH_AUDIO_MODEL", "s2.1-pro-free").strip() or "s2.1-pro-free"


def save_fish_audio_model(model: str) -> str:
    """Persist FISH_AUDIO_MODEL to .env."""
    clean = (model or "").strip() or "s2.1-pro-free"
    _upsert_env("FISH_AUDIO_MODEL", clean)
    return clean
