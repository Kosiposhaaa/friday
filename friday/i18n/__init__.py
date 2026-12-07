"""Internationalization (i18n) registry, locale pack loader, and speech/language metadata."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from friday.config import get_ui_language

_I18N_DIR: Path = Path(__file__).resolve().parent
_PACK_LOCK = threading.Lock()
_PACK_CACHE: dict[str, dict[str, Any]] = {}
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
_LATIN_RE = re.compile(r"[a-zA-Z]")

SPEECH_LANGUAGES: tuple[dict[str, str], ...] = (
    {
        "code": "auto",
        "label": "Auto (Multilingual)",
        "deepgram": "multi",
        "whisper": "",
        "edge_female": "en-US-AriaNeural",
        "edge_male": "en-US-GuyNeural",
    },
    {
        "code": "ru",
        "label": "Русский (RU)",
        "deepgram": "ru",
        "whisper": "ru",
        "edge_female": "ru-RU-SvetlanaNeural",
        "edge_male": "ru-RU-DmitryNeural",
    },
    {
        "code": "en",
        "label": "English (EN)",
        "deepgram": "en",
        "whisper": "en",
        "edge_female": "en-US-AriaNeural",
        "edge_male": "en-US-GuyNeural",
    },
    {
        "code": "es",
        "label": "Español (ES)",
        "deepgram": "es",
        "whisper": "es",
        "edge_female": "es-ES-ElviraNeural",
        "edge_male": "es-ES-AlvaroNeural",
    },
    {
        "code": "de",
        "label": "Deutsch (DE)",
        "deepgram": "de",
        "whisper": "de",
        "edge_female": "de-DE-KatjaNeural",
        "edge_male": "de-DE-ConradNeural",
    },
    {
        "code": "fr",
        "label": "Français (FR)",
        "deepgram": "fr",
        "whisper": "fr",
        "edge_female": "fr-FR-DeniseNeural",
        "edge_male": "fr-FR-HenriNeural",
    },
    {
        "code": "uk",
        "label": "Українська (UK)",
        "deepgram": "uk",
        "whisper": "uk",
        "edge_female": "uk-UA-PolinaNeural",
        "edge_male": "uk-UA-OstapNeural",
    },
    {
        "code": "kk",
        "label": "Қазақша (KK)",
        "deepgram": "multi",
        "whisper": "kk",
        "edge_female": "kk-KZ-AigulNeural",
        "edge_male": "kk-KZ-DauletNeural",
    },
    {
        "code": "pl",
        "label": "Polski (PL)",
        "deepgram": "pl",
        "whisper": "pl",
        "edge_female": "pl-PL-ZofiaNeural",
        "edge_male": "pl-PL-MarekNeural",
    },
    {
        "code": "pt",
        "label": "Português (PT)",
        "deepgram": "pt",
        "whisper": "pt",
        "edge_female": "pt-BR-FranciscaNeural",
        "edge_male": "pt-BR-AntonioNeural",
    },
    {
        "code": "it",
        "label": "Italiano (IT)",
        "deepgram": "it",
        "whisper": "it",
        "edge_female": "it-IT-ElsaNeural",
        "edge_male": "it-IT-DiegoNeural",
    },
    {
        "code": "tr",
        "label": "Türkçe (TR)",
        "deepgram": "tr",
        "whisper": "tr",
        "edge_female": "tr-TR-EmelNeural",
        "edge_male": "tr-TR-AhmetNeural",
    },
    {
        "code": "zh",
        "label": "中文 (ZH)",
        "deepgram": "zh",
        "whisper": "zh",
        "edge_female": "zh-CN-XiaoxiaoNeural",
        "edge_male": "zh-CN-YunxiNeural",
    },
    {
        "code": "ja",
        "label": "日本語 (JA)",
        "deepgram": "ja",
        "whisper": "ja",
        "edge_female": "ja-JP-NanamiNeural",
        "edge_male": "ja-JP-KeitaNeural",
    },
    {
        "code": "ko",
        "label": "한국어 (KO)",
        "deepgram": "ko",
        "whisper": "ko",
        "edge_female": "ko-KR-SunHiNeural",
        "edge_male": "ko-KR-InJoonNeural",
    },
)
_SPEECH_MAP: dict[str, dict[str, str]] = {item["code"]: item for item in SPEECH_LANGUAGES}


def _normalize_lang(code: str | None) -> str:
    raw = (code or "").strip().lower().replace("_", "-")
    if not raw:
        return ""
    if raw == "auto" or raw == "multi":
        return "auto"
    return raw.split("-", 1)[0][:5]


def get_locale_pack(lang: str | None = None) -> dict[str, Any]:
    """Load and cache JSON locale pack for `lang`, falling back to `en` then `ru`."""
    code = _normalize_lang(lang) or _normalize_lang(get_ui_language()) or "ru"
    if code == "auto":
        code = "en"

    with _PACK_LOCK:
        cached = _PACK_CACHE.get(code)
        if cached is not None:
            return cached

    for cand in (code, "en", "ru"):
        path = _I18N_DIR / f"{cand}.json"
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    with _PACK_LOCK:
                        _PACK_CACHE[code] = data
                        _PACK_CACHE.setdefault(cand, data)
                    return data
            except Exception:
                continue
    return {}


def list_ui_languages() -> list[dict[str, str]]:
    """Auto-discover installed UI locale packs (`friday/i18n/*.json`)."""
    items: list[dict[str, str]] = []
    for f in sorted(_I18N_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        meta = data.get("meta") if isinstance(data, dict) else None
        code = str((meta or {}).get("code") or f.stem).strip().lower()
        items.append(
            {
                "code": code,
                "native_name": str((meta or {}).get("native_name") or code.upper()),
                "english_name": str((meta or {}).get("english_name") or code.upper()),
            }
        )
    priority = {"ru": 0, "en": 1}
    items.sort(key=lambda x: (priority.get(x["code"], 99), x["code"]))
    return items


def t(key: str, lang: str | None = None, **kwargs: Any) -> str:
    """Resolve dot-separated i18n key (`island.listening`, `fast.replies.done`) with safe format."""
    pack = get_locale_pack(lang)
    parts = [p for p in str(key or "").split(".") if p]
    cur: Any = pack
    for part in parts:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            cur = None
            break

    if cur is None:
        fallback = get_locale_pack("ru")
        cur = fallback
        for part in parts:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break

    if not isinstance(cur, str):
        return key
    if kwargs:
        try:
            return cur.format(**kwargs)
        except Exception:
            return cur
    return cur


def get_speech_language_meta(code: str | None = None) -> dict[str, str]:
    """Return STT/TTS metadata dict for a speech language code (supports 'auto', 'ru', 'en', etc.)."""
    norm = _normalize_lang(code) or _normalize_lang(get_ui_language()) or "ru"
    if norm in _SPEECH_MAP:
        return dict(_SPEECH_MAP[norm])
    return dict(_SPEECH_MAP["auto"])


def get_fast_phrases(lang: str | None = None) -> dict[str, list[str]]:
    """Return intent -> phrase list dict from the selected locale's `fast.phrases` section."""
    pack = get_locale_pack(lang)
    fast = pack.get("fast") if isinstance(pack, dict) else None
    phrases = fast.get("phrases") if isinstance(fast, dict) else None
    if not isinstance(phrases, dict):
        return {}
    out: dict[str, list[str]] = {}
    for intent, lst in phrases.items():
        if isinstance(lst, list):
            out[str(intent)] = [str(x).strip().lower() for x in lst if str(x).strip()]
    return out


def get_all_fast_phrases() -> dict[str, list[str]]:
    """Merge `fast.phrases` across all installed locale packs so commands work in any language."""
    merged: dict[str, list[str]] = {}
    for meta in list_ui_languages():
        per_lang = get_fast_phrases(meta["code"])
        for intent, lst in per_lang.items():
            bucket = merged.setdefault(intent, [])
            for phrase in lst:
                if phrase not in bucket:
                    bucket.append(phrase)
    return merged


def detect_text_language(text: str, default_lang: str | None = None) -> str:
    """Detect whether text is primarily Russian ('ru') or English/Latin ('en'), with safe fallback."""
    clean = str(text or "").strip()
    if _CYRILLIC_RE.search(clean):
        return "ru"
    if _LATIN_RE.search(clean):
        return "en"
    return _normalize_lang(default_lang) or _normalize_lang(get_ui_language()) or "ru"
