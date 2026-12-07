"""Deepgram Nova-3 Live WebSocket + REST STT client and wake-word/command extractor."""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any
from collections.abc import Callable
from urllib.parse import urlencode

import httpx2
from websockets.sync.client import connect as ws_connect

from friday.config import get_deepgram_api_key, get_speech_language, get_ui_language
from friday.i18n import get_speech_language_meta
from friday.network import build_ws_connect_kwargs, get_httpx_client_kwargs

_DEEPGRAM_LISTEN_URL = "https://api.deepgram.com/v1/listen"
_DEEPGRAM_LIVE_WS_URL = "wss://api.deepgram.com/v1/listen"
_FRIDAY_VARIANTS = {
    "пятница",
    "пятничка",
    "пятнеца",
    "петница",
    "friday",
    "pyatnitsa",
    "petnitsa",
    "фрайдей",
    "фрайдэй",
}
_OBLIQUE_FRIDAY = {
    "пятницу",
    "пятнице",
    "пятницы",
    "пятницей",
    "пятницею",
    "пятниц",
    "пятницам",
    "пятницами",
    "пятницах",
    "пятничку",
    "pyatnitsu",
    "pyatnitse",
    "pyatnitsy",
}
_PUNCT_STRIP = ".,!?:;\"'«»`()[]-"
_DEFAULT_TECH_KEYTERMS: tuple[str, ...] = (
    "Antigravity",
    "DeepSeek",
    "Claude",
    "Claude Code",
    "Harness",
    "Gemini",
    "ChatGPT",
    "Groq",
    "Cursor",
    "Codex",
    "OpenAI",
    "Perplexity",
    "Spotify",
    "Spicetify",
    "AyuGram",
    "Brave",
    "VS Code",
    "GitHub",
    "Python",
    "Fish Audio",
)
_MIXED_LATIN_TO_RU = str.maketrans("paeocnit", "паеоцнит")


def _edit_distance_le1(a: str, b: str) -> bool:
    """Return True if two strings differ by at most 1 edit."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(1 for x, y in zip(a, b, strict=True) if x != y) <= 1
    if la < lb:
        a, b = b, a
    i = j = diff = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diff += 1
            if diff > 1:
                return False
            i += 1
    return True


def _build_listen_params(
    model: str,
    keywords: list[str] | None,
    language: str | None = None,
) -> list[tuple[str, str]]:
    eff_lang = (language or get_speech_language() or get_ui_language() or "ru").strip().lower()
    meta = get_speech_language_meta(eff_lang)
    dg_lang = meta.get("deepgram") or eff_lang or "ru"
    if dg_lang == "multi" and model != "nova-3":
        dg_lang = get_ui_language() or "en"

    params: list[tuple[str, str]] = [
        ("model", model),
        ("language", dg_lang),
        ("smart_format", "true"),
        ("punctuate", "true"),
    ]
    seen_kw: set[str] = set()
    cap = 10 if model == "nova-3" else 8
    if dg_lang == "ru":
        defaults = ["Пятница", "пятницу", "пятнице", "стоп", "отмена", "пауза"]
    elif dg_lang in {"en", "multi"}:
        defaults = ["Friday", "stop", "cancel", "pause", "confirm"]
    else:
        defaults = ["Friday", "stop", "cancel", "pause"]
    merged = defaults + list(keywords or [])
    for raw_kw in merged:
        kw = str(raw_kw or "").strip()
        if kw and kw.lower() not in seen_kw:
            seen_kw.add(kw.lower())
            if model == "nova-3":
                params.append(("keyterm", kw))
            else:
                params.append(("keywords", f"{kw}:3"))
            if len(seen_kw) >= cap:
                break
    return params


def _build_live_ws_url(keywords: list[str] | None) -> str:
    params = _build_listen_params("nova-3", keywords) + [
        ("interim_results", "true"),
        ("endpointing", "1100"),
        ("utterance_end_ms", "1800"),
        ("encoding", "linear16"),
        ("sample_rate", "16000"),
        ("channels", "1"),
    ]
    return f"{_DEEPGRAM_LIVE_WS_URL}?{urlencode(params)}"


def deepgram_transcribe_wav(
    wav_bytes: bytes,
    keywords: list[str] | None = None,
    api_key: str = "",
    content_type: str = "audio/wav",
) -> str | None:
    """Transcribe WAV/OGG/MP4 audio using Deepgram Nova-3 + keyterm prompting (fallback Nova-2)."""
    key = (api_key or get_deepgram_api_key()).strip()
    if not key or not wav_bytes:
        return None

    headers = {
        "Authorization": f"Token {key}",
        "Content-Type": content_type or "audio/wav",
    }
    try:
        with httpx2.Client(**get_httpx_client_kwargs(), timeout=12.0) as client:
            for model in ("nova-3", "nova-2"):
                resp = client.post(
                    _DEEPGRAM_LISTEN_URL,
                    params=_build_listen_params(model, keywords),
                    headers=headers,
                    content=wav_bytes,
                )
                if resp.status_code >= 400:
                    continue
                payload = resp.json()
                channels = (payload.get("results") or {}).get("channels") or []
                if not channels:
                    return None
                alts = channels[0].get("alternatives") or []
                if not alts:
                    return None
                transcript = str(alts[0].get("transcript") or "").strip()
                return transcript or None
    except Exception:
        return None
    return None


_DAY_OF_WEEK_PREPS = {
    "в", "во", "на", "до", "по", "с", "со", "к", "от", "за",
    "эту", "этой", "прошлую", "прошлой", "следующую", "следующей",
    "каждую", "ближайшую",
}
_DAY_OF_WEEK_FOLLOWS = {
    "сегодня", "завтра", "вчера", "вечер", "вечером", "утром",
    "днём", "днем", "ночью", "тринадцатое", "13", "13-е", "13е",
    "выходной", "ура", "наконец", "пришла", "наступила", "развратница",
}
_ATTN_PREFIXES = {
    "эй", "слушай", "слушай-ка", "алло", "привет", "окей", "ок",
    "хей", "hey", "ok", "yo",
}


def has_attention_prefix(transcript: str) -> bool:
    """Return True if transcript begins with an explicit attention prefix ('эй', 'слушай', ...)."""
    words = [w.strip(_PUNCT_STRIP).lower() for w in (transcript or "").split() if w.strip(_PUNCT_STRIP)]
    return bool(words and words[0] in _ATTN_PREFIXES)


def extract_wake_command(
    transcript: str,
    wake_words: set[str],
    *,
    require_start: bool = False,
) -> tuple[bool, str]:
    """Scan transcript right-to-left for a wake word (optionally requiring phrase-start) and return (matched, command)."""
    raw = (transcript or "").strip()
    if not raw:
        return False, ""

    orig_words = raw.split()
    norm_targets = {w.strip(_PUNCT_STRIP).lower() for w in wake_words if w and w.strip(_PUNCT_STRIP)}
    if require_start:
        norm_targets -= _OBLIQUE_FRIDAY
    norm_targets |= _FRIDAY_VARIANTS
    long_targets = [t for t in norm_targets if len(t) >= 7]

    for idx in range(len(orig_words) - 1, -1, -1):
        clean_w = orig_words[idx].strip(_PUNCT_STRIP).lower()
        if not clean_w:
            continue
        if require_start and clean_w in _OBLIQUE_FRIDAY:
            continue
        if idx > 0:
            prev_w = orig_words[idx - 1].strip(_PUNCT_STRIP).lower()
            if prev_w in _DAY_OF_WEEK_PREPS:
                continue
        if idx + 1 < len(orig_words):
            next_w = orig_words[idx + 1].strip(_PUNCT_STRIP).lower()
            if next_w in _DAY_OF_WEEK_FOLLOWS:
                continue
        if require_start:
            if idx > 2:
                continue
            if idx >= 1 and not all(
                orig_words[j].strip(_PUNCT_STRIP).lower() in _ATTN_PREFIXES
                for j in range(idx)
            ):
                continue
        has_cyr = any("а" <= ch <= "я" or ch == "ё" for ch in clean_w)
        has_lat = any("a" <= ch <= "z" for ch in clean_w)
        cands = [clean_w]
        if has_cyr and has_lat:
            cands.append(clean_w.translate(_MIXED_LATIN_TO_RU))
        is_hit = any(
            c in norm_targets
            or (
                c not in _OBLIQUE_FRIDAY
                and len(c) >= 6
                and any(_edit_distance_le1(c, t) for t in long_targets)
            )
            for c in cands
        )
        if is_hit:
            rest = " ".join(orig_words[idx + 1 :]).strip(" ,.!?:;\"'«»")
            return True, rest
    return False, ""


class DeepgramLiveStreamer:
    """Persistent WebSocket client for Deepgram Nova-3 real-time speech streaming."""

    def __init__(
        self,
        on_live_result: Callable[[str, bool, bool], None],
        on_utterance_end: Callable[[str], None],
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.on_live_result = on_live_result
        self.on_utterance_end = on_utterance_end
        self.on_log = on_log

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._send_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=120)
        self._keywords: list[str] = []
        self._final_parts: list[str] = []
        self._last_part_ts: float = 0.0
        self._ws: Any = None
        self._connected = False
        self._manager_thread: threading.Thread | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected and not self._stop_event.is_set()

    def clear_utterance(self) -> None:
        """Reset buffered partial/final segments after command dispatch or timeout."""
        with self._lock:
            self._final_parts.clear()

    def send_audio(self, pcm_16k: bytes) -> None:
        """Queue 16 kHz mono int16 PCM bytes for live streaming (drops oldest if full)."""
        if not pcm_16k or not self.is_connected:
            return
        try:
            self._send_queue.put_nowait(pcm_16k)
        except queue.Full:
            try:
                self._send_queue.get_nowait()
                self._send_queue.put_nowait(pcm_16k)
            except Exception:
                pass

    def start(self, keywords: list[str] | None = None) -> bool:
        """Start background live WebSocket connection if DEEPGRAM_API_KEY is configured."""
        if not get_deepgram_api_key():
            return False
        self._keywords = list(keywords or [])
        with self._lock:
            if self._manager_thread is not None and self._manager_thread.is_alive():
                return True
            self._stop_event.clear()
            self._manager_thread = threading.Thread(
                target=self._run_loop, name="friday-dg-live", daemon=True
            )
            self._manager_thread.start()
        return True

    def stop(self) -> None:
        """Close WebSocket connection cleanly and stop background threads."""
        self._stop_event.set()
        self._connected = False
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        try:
            self._send_queue.put_nowait(None)
        except queue.Full:
            pass
        t = self._manager_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        with self._lock:
            self._final_parts.clear()

    def reload(self, keywords: list[str] | None = None) -> None:
        """Reconnect WebSocket session with refreshed wake-word keyterms."""
        self.stop()
        self.start(keywords=keywords)

    def _drain_send_queue(self) -> None:
        while not self._send_queue.empty():
            try:
                self._send_queue.get_nowait()
            except queue.Empty:
                break

    def _sender_loop(self, ws: Any, conn_stop: threading.Event) -> None:
        while not self._stop_event.is_set() and not conn_stop.is_set():
            try:
                item = self._send_queue.get(timeout=5.5)
            except queue.Empty:
                try:
                    ws.send(json.dumps({"type": "KeepAlive"}))
                except Exception:
                    break
                continue
            if item is None or self._stop_event.is_set() or conn_stop.is_set():
                break
            try:
                ws.send(item)
            except Exception:
                break

    def _handle_ws_message(self, raw_msg: str | bytes) -> None:
        try:
            msg = json.loads(raw_msg)
        except Exception:
            return
        if not isinstance(msg, dict):
            return

        msg_type = str(msg.get("type") or "")
        if msg_type == "Results":
            ch = msg.get("channel")
            if not isinstance(ch, dict):
                chs = (msg.get("results") or {}).get("channels") or []
                ch = chs[0] if chs else {}
            alts = ch.get("alternatives") or []
            transcript = str(alts[0].get("transcript") or "").strip() if alts else ""
            is_final = bool(msg.get("is_final", False))
            speech_final = bool(msg.get("speech_final", False))

            now_m = time.monotonic()
            with self._lock:
                if self._final_parts and self._last_part_ts and (now_m - self._last_part_ts) > 6.0:
                    self._final_parts.clear()
                if transcript:
                    self._last_part_ts = now_m
                if is_final and transcript:
                    self._final_parts.append(transcript)
                    if len(self._final_parts) > 8:
                        self._final_parts = self._final_parts[-8:]
                parts = list(self._final_parts)
                if not is_final and transcript:
                    parts.append(transcript)
                full_text = " ".join(parts).strip()
                if speech_final:
                    self._final_parts.clear()

            if full_text or speech_final:
                try:
                    self.on_live_result(full_text, is_final, speech_final)
                except Exception:
                    pass
        elif msg_type == "UtteranceEnd":
            with self._lock:
                leftover = " ".join(self._final_parts).strip()
                self._final_parts.clear()
            if leftover:
                try:
                    self.on_utterance_end(leftover)
                except Exception:
                    pass

    def _run_loop(self) -> None:
        backoff = 1.0
        while not self._stop_event.is_set():
            key = get_deepgram_api_key()
            if not key:
                break
            url = _build_live_ws_url(self._keywords)
            ws_proxy_kw = build_ws_connect_kwargs(url)
            conn_stop = threading.Event()
            sender_thread: threading.Thread | None = None
            try:
                with ws_connect(
                    url,
                    additional_headers={"Authorization": f"Token {key}"},
                    **ws_proxy_kw,
                    open_timeout=10,
                    close_timeout=2,
                ) as ws:
                    self._ws = ws
                    self._connected = True
                    backoff = 1.0
                    self._drain_send_queue()
                    sender_thread = threading.Thread(
                        target=self._sender_loop,
                        args=(ws, conn_stop),
                        name="friday-dg-sender",
                        daemon=True,
                    )
                    sender_thread.start()

                    for raw_msg in ws:
                        if self._stop_event.is_set():
                            break
                        self._handle_ws_message(raw_msg)
            except Exception:
                pass
            finally:
                self._connected = False
                self._ws = None
                conn_stop.set()
                try:
                    self._send_queue.put_nowait(None)
                except queue.Full:
                    pass
                if sender_thread is not None and sender_thread.is_alive():
                    sender_thread.join(timeout=1.0)
                with self._lock:
                    self._final_parts.clear()

            if self._stop_event.is_set():
                break
            self._stop_event.wait(backoff)
            backoff = min(8.0, backoff * 2.0)
