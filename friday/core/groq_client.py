"""Groq LPU client: OpenAI-compatible 7-facade tool calling & Whisper Large v3 Turbo STT."""

from __future__ import annotations

import inspect
import re
import threading
from typing import Any
from collections.abc import Callable

import httpx2

from friday.config import GROQ_FALLBACK_MODELS, get_groq_api_key, get_groq_model
from friday.core.tool_specs import build_all_compact_tool_docs, build_openai_tools_schema
from friday.network import get_httpx_client_kwargs

_GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: httpx2.Client | None = None
_SHARED_PROXY_SIG = ""
_DEAD_GROQ_MODELS: set[str] = set()


def _get_shared_client() -> httpx2.Client:
    """Return persistent Keep-Alive httpx2 client bound to current proxy config."""
    global _SHARED_CLIENT, _SHARED_PROXY_SIG
    kwargs = get_httpx_client_kwargs()
    sig = repr(sorted((k, repr(v)) for k, v in kwargs.items()))
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed or _SHARED_PROXY_SIG != sig:
            if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
                try:
                    _SHARED_CLIENT.close()
                except Exception:
                    pass
            _SHARED_CLIENT = httpx2.Client(timeout=10.0, **kwargs)
            _SHARED_PROXY_SIG = sig
        return _SHARED_CLIENT


def reset_groq_http_client() -> None:
    """Close and reset persistent Groq HTTP client (call on proxy/network reload)."""
    global _SHARED_CLIENT, _SHARED_PROXY_SIG
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
            try:
                _SHARED_CLIENT.close()
            except Exception:
                pass
        _SHARED_CLIENT = None
        _SHARED_PROXY_SIG = ""

# Dynamically populated from tool_specs (Single Source of Truth) for backward-compatible callers/tests.
_COMPACT_TOOL_DOCS: dict[str, str] = build_all_compact_tool_docs()


_WHISPER_HALLUCINATION_MARKERS = (
    "субтитры",
    "продолжение следует",
    "спасибо за просмотр",
    "подписывайтесь на канал",
    "редактор субтитров",
    "thank you for watching",
    "thanks for watching",
    "subscribe to the channel",
    "subtitles by",
    "dimatorzok",
    "amara.org",
)


def has_repetition_loop(text: str) -> bool:
    """Detect degenerate LLM repetition loops (e.g. 'я не могу, ' repeated dozens of times)."""
    clean = (text or "").strip()
    if not clean:
        return False
    if re.search(r"(.{4,40}?)\1{4,}", clean, re.DOTALL):
        return True
    if len(clean) >= 180:
        words = re.findall(r"[^\W\d_]+", clean.lower())
        if len(words) >= 24 and (len(set(words)) / len(words)) < 0.18:
            return True
    return False


def _is_whisper_hallucination(text: str) -> bool:
    """Filter classic Whisper silence/noise subtitle hallucinations."""
    low = (text or "").strip().lower()
    if not low:
        return True
    return any(marker in low for marker in _WHISPER_HALLUCINATION_MARKERS)


def groq_transcribe_wav(
    wav_bytes: bytes,
    vocab_prompt: str = "",
    api_key: str = "",
    filename: str = "audio.wav",
    mime_type: str = "audio/wav",
    timeout: float = 10.0,
    language: str = "",
) -> str | None:
    """Transcribe WAV/OGG/MP4 speech via Groq Whisper Large v3 Turbo (~150-450 ms)."""
    from friday.config import get_speech_language

    key = (api_key or get_groq_api_key()).strip()
    if not key or not wav_bytes:
        return None
    try:
        eff_lang = (language or get_speech_language()).strip().lower()
        data: dict[str, str] = {
            "model": "whisper-large-v3-turbo",
            "temperature": "0",
        }
        if eff_lang and eff_lang not in {"auto", "multi"}:
            data["language"] = eff_lang[:2]
        clean_vocab = (vocab_prompt or "").strip()
        if clean_vocab:
            data["prompt"] = clean_vocab[:220]
        client = _get_shared_client()
        resp = client.post(
            _GROQ_STT_URL,
            headers={"Authorization": f"Bearer {key}"},
            files={"file": (filename, wav_bytes, mime_type)},
            data=data,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        text = str(resp.json().get("text") or "").strip()
        if not text or _is_whisper_hallucination(text):
            return None
        return text
    except Exception:
        return None


def groq_transcribe_audio(
    audio_bytes: bytes,
    filename: str = "voice.ogg",
    mime_type: str = "audio/ogg",
    vocab_prompt: str = "",
    api_key: str = "",
) -> str | None:
    """Transcribe compressed audio (e.g. Telegram .ogg/Opus or .mp4) directly from memory."""
    return groq_transcribe_wav(
        wav_bytes=audio_bytes,
        vocab_prompt=vocab_prompt,
        api_key=api_key,
        filename=filename,
        mime_type=mime_type,
        timeout=15.0,
    )


def polish_dictation_text(raw_text: str, api_key: str = "") -> str:
    """Clean filler words and restore punctuation for Super-Dictation via Groq LPU."""
    clean = (raw_text or "").strip()
    if not clean:
        return ""
    key = (api_key or get_groq_api_key()).strip()
    if not key:
        return clean
    res = groq_chat_completion(
        messages=[
            {
                "role": "system",
                "content": (
                    "Ты корректор голосовой диктовки. Удали слова-паразиты (ну, типа, короче, эээ, как бы), "
                    "повторы/запинки, расставь заглавные буквы и знаки препинания на исходном языке (RU/EN). "
                    "НИКОГДА не отвечай на текст, не задавай вопросов и не добавляй комментариев — верни ТОЛЬКО очищенный текст."
                ),
            },
            {"role": "user", "content": clean},
        ],
        api_key=key,
    )
    if not res.get("ok"):
        return clean
    out = str(res.get("content") or "").strip()
    if not out or len(out) > max(40, int(len(clean) * 1.6)):
        return clean
    return out


def groq_chat_completion(
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]] | None = None,
    model: str = "",
    api_key: str = "",
    temperature: float = 0.2,
    max_tokens: int = 2400,
) -> dict[str, Any]:
    """Call Groq LPU chat/completions via persistent Keep-Alive client with 404/429 auto-fallback."""
    key = (api_key or get_groq_api_key()).strip()
    if not key:
        return {"ok": False, "status_code": 0, "error": "GROQ_API_KEY not configured"}

    requested = (model or get_groq_model()).strip() or GROQ_FALLBACK_MODELS[0]
    order = [requested] + [m for m in GROQ_FALLBACK_MODELS if m != requested]
    candidates = [m for m in order if m not in _DEAD_GROQ_MODELS]
    if not candidates:
        _DEAD_GROQ_MODELS.clear()
        candidates = order

    client = _get_shared_client()
    last_err: dict[str, Any] = {"ok": False, "status_code": 0, "error": "No Groq models attempted"}

    for cand in candidates:
        payload: dict[str, Any] = {
            "model": cand,
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
        }
        low_cand = cand.lower()
        if "qwen/" in low_cand:
            payload["reasoning_effort"] = "none"
        elif "gpt-oss" in low_cand:
            payload["reasoning_effort"] = "low"
        if tools_schema:
            payload["tools"] = tools_schema
            payload["tool_choice"] = "auto"

        try:
            resp = client.post(
                _GROQ_CHAT_URL,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=8.0,
            )
        except Exception as exc:
            reset_groq_http_client()
            last_err = {"ok": False, "status_code": 0, "error": str(exc)}
            client = _get_shared_client()
            continue

        if resp.status_code != 200:
            err_txt = resp.text[:300]
            last_err = {"ok": False, "status_code": resp.status_code, "error": err_txt, "model": cand}
            if resp.status_code == 404:
                _DEAD_GROQ_MODELS.add(cand)
                continue
            if resp.status_code == 429 or resp.status_code >= 500 or "tool_use_failed" in err_txt:
                continue
            return last_err

        data = resp.json()
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            last_err = {"ok": False, "status_code": 200, "error": "Empty choices from Groq", "model": cand}
            continue
        msg = choices[0].get("message") or {}
        finish_reason = str(choices[0].get("finish_reason") or "").lower()
        content_str = str(msg.get("content") or "").strip()
        tool_calls = list(msg.get("tool_calls") or [])
        if not tool_calls and finish_reason == "length" and content_str and content_str[-1] not in ".!?»\"')":
            last_err = {"ok": False, "status_code": 200, "error": "Truncated output (finish_reason=length)", "model": cand}
            continue
        if not tool_calls and not content_str:
            last_err = {"ok": False, "status_code": 200, "error": "Empty response without tool_calls", "model": cand}
            continue
        if not tool_calls and content_str and has_repetition_loop(content_str):
            last_err = {"ok": False, "status_code": 200, "error": "Repetition loop detected in Groq output", "model": cand}
            continue
        return {
            "ok": True,
            "model": cand,
            "content": content_str,
            "tool_calls": tool_calls,
            "raw_message": msg,
        }

    return last_err
