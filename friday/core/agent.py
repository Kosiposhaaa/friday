"""Gemini-powered tool-calling agent for Friday."""

from __future__ import annotations

import concurrent.futures
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any
from collections.abc import Callable
from urllib.parse import urlparse

from google import genai
from google.genai import types
import win32gui

from friday.config import (
    FALLBACK_MODELS,
    PROJECT_ROOT,
    SMART_MODELS,
    get_api_keys,
    get_assistant_gender,
    get_assistant_name,
    get_deepgram_api_key,
    get_groq_api_key,
    get_groq_model,
    get_llm_provider,
    get_max_steps,
    get_model_name,
    get_openai_compat_base_url,
    get_openai_compat_model,
    get_raw_voice_api_key,
    get_reply_style,
    get_speech_language,
    get_stt_provider,
    get_ui_language,
    get_voice_api_key,
    is_cloud_openai_compat_configured,
    is_local_url,
    is_openai_compat_configured,
)
from friday.core.fast_router import normalize_stt_terms, try_fast_route
from friday.core.lazy_imports import build_lazy_map, list_lazy_dir, resolve_lazy_attr
from friday.core.latency_inspector import (
    begin_latency_turn_if_needed,
    finish_latency_turn,
    record_latency_stage,
    record_latency_tool,
    set_latency_route,
)
from friday.core.openai_compat import (
    reset_openai_compat_http_client,
    run_openai_compat_tool_loop,
    try_openai_compat_direct_answer,
)
from friday.core.groq_client import (
    groq_chat_completion,
    groq_transcribe_wav,
    has_repetition_loop,
    reset_groq_http_client,
)
from friday.core.groq_runner import (
    build_groq_system_prompt as _impl_build_groq_system_prompt,
    run_groq_tool_loop as _impl_run_groq_tool_loop,
    should_use_groq as _impl_should_use_groq,
    try_groq_text_fallback as _impl_try_groq_text_fallback,
)
from friday.core.text_utils import (
    _TurnTruthTracker,
    _enforce_female_first_person,
    _format_ru_datetime_now,
    _is_false_success_reply,
    _match_case_word,
)
from friday.core.memory import (
    format_memories_for_prompt,
    get_user_name,
    load_memories,
    load_profile_md,
    save_memory_fact,
)
from friday.core.persona import build_persona_header, enforce_assistant_gender
from friday.core.recall import has_active_recall_cursor
from friday.core.routines import format_routines_for_prompt
from friday.core.session_archive import archive_turn, compress_history_window
from friday.core.skill_learner import maybe_learn_skill_async
from friday.core.tools_facade import FACADE_TOOLS, _read_selected_text, get_active_facade_tools, google_mail
from friday.core.web_booking_prompt import WEB_AGENT_PROTOCOL, WEB_AGENT_PROTOCOL_EN
from friday.logger import log_event
from friday.network import apply_global_proxy, build_genai_http_options

_LAZY_MAP = build_lazy_map({
    "friday.tools.ayugram_bridge": ("ayugram_status", "get_last_incoming_ayugram"),
    "friday.tools.browser_bridge": ("browser_list_tabs", "is_bridge_connected"),
    "friday.tools.explorer_fs": ("get_explorer_context",),
    "friday.tools.mcp_hub": ("list_installed_mcp",),
    "friday.tools.pc_controls": ("read_clipboard_text",),
    "friday.tools.spicetify_bridge": ("is_spicetify_connected", "spicetify_now_playing"),
    "friday.tools.ui_inspector": ("capture_active_window_screenshot",),
    "friday.tools.web_search": ("silent_web_search",),
    "friday.tools.windows_manager": ("list_open_windows",),
    "friday.voice.deepgram_stt": ("deepgram_transcribe_wav",),
    "friday.voice.gigaam_stt": ("gigaam_transcribe_wav", "is_gigaam_installed"),
})

StepCallback = Callable[[str, dict[str, Any], dict[str, Any], float], None]


from friday.core.agent_prompts import (
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_EN,
    _build_live_context_snippet,
    _build_stt_vocabulary,
    _build_turn_language_lock,
    _detect_turn_language,
    filter_system_prompt_for_plugins,
)

AGENT_TOOLS = FACADE_TOOLS

_READ_ONLY_ACTIONS = {
    "web_search", "capabilities",
    "list_tabs",
    "scan_page",
    "screenshot",
    "inspect_forms",
    "read_text",
    "find_saved",
    "list_windows",
    "list_audio_apps",
    "now_playing",
    "unread",
    "read",
    "find",
    "search",
    "profile_get",
    "episode_search",
    "skill_list",
    "skill_load",
    "session_search",
    "recall_search",
    "recall_next",
    "recall_recent",
    "cron_list",
    "subagent_list",
    "status",
    "pc_status",
    "fs_list",
    "fs_read",
    "git_status",
    "git_checkpoints",
    "undo_list",
    "port_check",
    "timers_list",
    "mcp_list",
}
_UI_TOOL_NAMES = {"browser", "desktop_ui", "media"}


CHAT_HISTORY_PATH: Path = PROJECT_ROOT / "cache" / "chat_history.json"
CHAT_SUMMARY_PATH: Path = PROJECT_ROOT / "cache" / "chat_summary.txt"
MAX_HISTORY_TURNS: int = 60
_AWAY_SIGNATURE: str = "\n\n— Пятница, ИИ-ассистент"


class FridayAgent:
    """Conversational Windows automation agent powered by Gemini tool calling."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        history_path: Path | None = None,
        persist_history: bool = True,
        key_offset: int = 0,
    ) -> None:
        self.model = model or get_model_name()
        self.last_used_model = self.model
        if api_key is not None:
            clean_k = api_key.strip()
            self._api_keys = [clean_k] if clean_k else []
            self._api_key = clean_k
            self._voice_api_key = clean_k
        else:
            self._api_keys = get_api_keys()
            self._api_key = self._api_keys[0] if self._api_keys else ""
            self._voice_api_key = get_voice_api_key().strip()
        self._active_key_idx = (int(key_offset) % len(self._api_keys)) if self._api_keys else 0
        if self._api_keys:
            self._api_key = self._api_keys[self._active_key_idx]
        self._client: genai.Client | None = None
        self._voice_client: genai.Client | None = None
        apply_global_proxy(wait_ready=False)
        self._rebuild_clients()
        self._lock = threading.Lock()
        self.history: list[types.Content] = []
        self._history_path: Path = Path(history_path) if history_path is not None else CHAT_HISTORY_PATH
        self._summary_path: Path = (
            self._history_path.with_name("chat_summary.txt")
            if history_path is not None
            else CHAT_SUMMARY_PATH
        )
        self._persist_history: bool = bool(persist_history)
        self._rolling_summary: str = ""
        self._summarizing: bool = False
        self._tool_map = {fn.__name__: fn for fn in (*AGENT_TOOLS, google_mail)}
        self._exhausted_by_key: dict[int, set[str]] = {
            i: set() for i in range(max(1, len(self._api_keys)))
        }
        self._exhausted_models: set[str] = self._exhausted_by_key[self._active_key_idx]
        self._model_cooldowns: dict[tuple[int, str], float] = {}
        self._voice_exhausted_models: set[str] = set()
        self._dead_models: set[str] = set()
        self._slow_models: dict[str, float] = {}
        self._last_tool_domain: str = ""
        self._recent_action_notes: list[str] = []
        self._cancel_event = threading.Event()
        self._discussion_mode: bool = False
        self._last_reply_suggestions: dict[str, Any] | None = None
        self._last_turn_steps: list[dict[str, Any]] = []
        self._current_user_text: str = ""
        self._on_skill_learned: Callable[[dict[str, Any]], None] | None = None
        self._load_persisted_history()
        self._load_rolling_summary()

    def set_on_skill_learned(self, cb: Callable[[dict[str, Any]], None] | None) -> None:
        """Register callback fired when auto-skill learning saves a new SKILL.md."""
        self._on_skill_learned = cb

    @property
    def discussion_mode(self) -> bool:
        return self._discussion_mode

    def cancel(self) -> None:
        """Signal any currently running agent turn to abort cleanly as soon as possible."""
        self._cancel_event.set()
        for reset_fn in (reset_openai_compat_http_client, reset_groq_http_client):
            try:
                reset_fn()
            except Exception:
                pass

    def clear_cancel(self) -> None:
        """Reset cancellation flag before starting a new user turn."""
        self._cancel_event.clear()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _rebuild_clients(self) -> None:
        self._client = self._create_client(self._api_key) if self._api_key else None
        if self._voice_api_key == self._api_key:
            self._voice_client = self._client
        elif self._voice_api_key:
            self._voice_client = self._create_client(self._voice_api_key)
        else:
            self._voice_client = None

    @staticmethod
    def _create_client(api_key: str) -> genai.Client:
        http_opts = build_genai_http_options(wait_proxy=False)
        return genai.Client(api_key=api_key, http_options=http_opts)

    @property
    def has_api_key(self) -> bool:
        return bool(self._api_key)

    @property
    def active_key_index(self) -> int:
        return self._active_key_idx

    def reload_api_keys(self) -> None:
        """Reload GEMINI_API_KEYS pool from .env without resetting chat history."""
        with self._lock:
            self._api_keys = get_api_keys()
            if not self._api_keys:
                self._active_key_idx = 0
                self._api_key = ""
            else:
                if self._active_key_idx >= len(self._api_keys):
                    self._active_key_idx = 0
                self._api_key = self._api_keys[self._active_key_idx]
            for idx in range(max(1, len(self._api_keys))):
                self._exhausted_by_key.setdefault(idx, set())
            self._exhausted_models = self._exhausted_by_key[self._active_key_idx]
            self._voice_api_key = get_raw_voice_api_key() or self._api_key
            self._rebuild_clients()

    def _prune_expired_cooldowns(self, now_m: float | None = None) -> None:
        from friday.core.agent_llm import prune_expired_cooldowns as _impl
        _impl(self, now_m=now_m)

    def _is_model_on_cooldown(self, key_idx: int, model_name: str) -> bool:
        from friday.core.agent_llm import is_model_on_cooldown as _impl
        return _impl(self, key_idx, model_name)

    def _rotate_to_next_key(self, model_name: str, *, mark_exhausted: bool = True, cooldown_sec: float = 65.0) -> bool:
        from friday.core.agent_llm import rotate_to_next_key as _impl
        return _impl(self, model_name, mark_exhausted=mark_exhausted, cooldown_sec=cooldown_sec)

    def set_api_key(self, api_key: str) -> None:
        """Update the primary Gemini API key and reinitialize clients."""
        clean = api_key.strip()
        self._api_key = clean
        if clean:
            if clean in self._api_keys:
                self._active_key_idx = self._api_keys.index(clean)
            else:
                self._api_keys.insert(0, clean)
                self._active_key_idx = 0
        self._exhausted_by_key.setdefault(self._active_key_idx, set()).clear()
        cds = getattr(self, "_model_cooldowns", None)
        if isinstance(cds, dict):
            for k in [key for key in cds if key[0] == self._active_key_idx]:
                cds.pop(k, None)
        self._exhausted_models = self._exhausted_by_key[self._active_key_idx]
        raw_voice = get_raw_voice_api_key()
        self._voice_api_key = raw_voice or self._api_key
        self._rebuild_clients()

    def set_voice_api_key(self, api_key: str) -> None:
        """Update dedicated GEMINI_VOICE_API_KEY without touching the main key."""
        clean = api_key.strip()
        self._voice_api_key = clean or self._api_key
        self._voice_exhausted_models.clear()
        if self._voice_api_key == self._api_key:
            self._voice_client = self._client
        elif self._voice_api_key:
            self._voice_client = self._create_client(self._voice_api_key)
        else:
            self._voice_client = None

    def set_model(self, model_name: str) -> None:
        """Switch the primary Gemini model."""
        with self._lock:
            self.model = model_name.strip() or self.model
            self.last_used_model = self.model

    def reload_network(self) -> None:
        """Reapply proxy configuration and reinitialize API clients."""
        apply_global_proxy()
        reset_groq_http_client()
        reset_openai_compat_http_client()
        with self._lock:
            self._rebuild_clients()

    def _load_persisted_history(self) -> None:
        from friday.core.agent_history import load_persisted_history as _impl

        _impl(self)

    def _save_persisted_history(self) -> None:
        from friday.core.agent_history import save_persisted_history as _impl

        _impl(self)

    def _load_rolling_summary(self) -> None:
        from friday.core.agent_history import load_rolling_summary as _impl

        _impl(self)

    def _save_rolling_summary(self, text: str) -> None:
        from friday.core.agent_history import save_rolling_summary as _impl

        _impl(self, text)

    def _summarize_dropped_history_async(self, dropped_items: list[types.Content]) -> None:
        from friday.core.agent_history import summarize_dropped_history_async as _impl

        _impl(self, dropped_items)

    def reset(self) -> None:
        """Clear conversation history in memory and on disk."""
        with self._lock:
            self.history.clear()
            self._rolling_summary = ""
            self._last_tool_domain = ""
            self._last_turn_steps.clear()
            self._recent_action_notes.clear()
            self._discussion_mode = False
            if self._persist_history:
                try:
                    self._history_path.unlink(missing_ok=True)
                    self._summary_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def _record_action_note(self, fn_name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        """Keep a compact trail of recent tool calls & domain across both Groq and Gemini loops."""
        if fn_name:
            self._last_tool_domain = fn_name
        if not isinstance(result, dict):
            return
        act = str(args.get("action") or "").strip()
        target = str(
            args.get("contact")
            or args.get("query")
            or args.get("url")
            or args.get("path")
            or args.get("app_name")
            or args.get("name")
            or ""
        ).strip()[:40]
        st = str(result.get("status") or ("err" if "error" in result else "ok")).strip()
        extra = str(result.get("matched") or result.get("title") or result.get("error") or "").strip()[:50]
        head = f"{fn_name}({act}" + (f", {target}" if target else "") + ")"
        note = f"{head} -> {st}" + (f": {extra}" if extra and extra != st else "")
        self._recent_action_notes.append(note[:140])
        if len(self._recent_action_notes) > 6:
            self._recent_action_notes = self._recent_action_notes[-6:]

    def build_config(self) -> types.GenerateContentConfig:
        """Build GenerateContentConfig with dynamic name, gender, language, brevity mode, live context, memory & presets."""
        ui_lang = get_ui_language()
        speech_lang = get_speech_language()
        now_local = (
            datetime.now().strftime("%Y-%m-%d %H:%M (%A)")
            if ui_lang != "ru"
            else _format_ru_datetime_now()
        )
        asst = get_assistant_name()
        gender = get_assistant_gender()
        cur_text = getattr(self, "_current_user_text", "")
        turn_lang = _detect_turn_language(cur_text)
        eff_lang = turn_lang or ui_lang
        is_en = eff_lang != "ru"
        src_prompt = SYSTEM_PROMPT_EN if is_en else SYSTEM_PROMPT
        src_web_proto = WEB_AGENT_PROTOCOL_EN if is_en else WEB_AGENT_PROTOCOL
        tail_rules = src_prompt.split("\n\n", 1)[1] if "\n\n" in src_prompt else src_prompt
        base_prompt = (
            build_persona_header(name=asst, gender=gender, style="main", lang="en" if is_en else ui_lang)
            + "\n\n"
            + tail_rules
        )
        base_prompt = filter_system_prompt_for_plugins(base_prompt, is_en=is_en, strip_unconfigured=True)
        concise_block = ""
        if is_en:
            if self._discussion_mode:
                concise_block = (
                    "\n\nBRAINSTORM MODE: Think aloud with the user warmly and thoughtfully "
                    "(2-5 clear, friendly sentences without giant walls of text), using active window, open tabs, and memory."
                )
            elif get_reply_style() == "concise":
                concise_block = (
                    "\n\nCONCISE MODE: For simple 1-step PC actions (open, play, pause, close, switch, volume), "
                    'reply in strictly 1-3 words ("Done.", "Opened.", "Playing.", "Closed.") without narrating steps. '
                    "For questions, advice, or casual conversation, reply warmly and naturally in 2-4 crisp sentences."
                )
            concise_block += (
                "\n\nLANGUAGE RULE: Reply naturally in English by default. "
                "If the user writes or speaks in another language, reply in their language."
            )
            dt_label = "Current local date and time"
            summary_label = "Recent conversation summary"
        else:
            if self._discussion_mode:
                concise_block = (
                    "\n\nРЕЖИМ ЖИВОГО ОБСУЖДЕНИЯ («МАСТЕРСКАЯ»): сейчас пользователь хочет рассуждать и думать вместе с тобой вслух. "
                    "Отвечай содержательно, живо и по-дружески (2–5 коротких ясных предложений без списков на пол-экрана), "
                    "опирайся на активное окно, открытые вкладки и факты памяти, предлагай конкретные идеи и следующие шаги."
                )
            elif get_reply_style() == "concise":
                concise_examples = (
                    "«Готово.», «Открыл.», «Включил.», «Развернул.», «Закрыл.», «Сделал.»"
                    if gender == "male"
                    else "«Готово.», «Открыла.», «Включила.», «Развернула.», «Закрыла.», «Сделала.»"
                )
                concise_block = (
                    "\n\nРЕЖИМ ЛАКОНИЧНОСТИ: На команды-действия с ПК (открой, включи, перемотай, "
                    "закрой, разверни, переключи, отправь, сделай) отвечай строго 1–3 словами "
                    f"({concise_examples}) — "
                    "БЕЗ пересказа шагов и без «приятного просмотра». "
                    "НО на вопросы, просьбы посоветовать, шутки или обычный живой разговор отвечай тепло, "
                    "с лёгкой иронией и по-человечески (2–4 живых предложения без лишних вызовов инструментов)."
                )
            if speech_lang == "auto":
                concise_block += (
                    "\n\nЯЗЫК: По умолчанию отвечай на русском, но если пользователь обратился "
                    "на английском или другом языке — отвечай на языке пользователя."
                )
            dt_label = "Текущие локальные дата и время"
            summary_label = "Краткая память прошлых бесед"

        prompt = (
            base_prompt
            + "\n"
            + src_web_proto
            + concise_block
            + format_memories_for_prompt()
            + format_routines_for_prompt()
            + (f"\n\n{summary_label}:\n{self._rolling_summary}" if self._rolling_summary else "")
            + f"\n\n{dt_label}: {now_local}."
            + _build_live_context_snippet(lang="en" if is_en else "ru")
            + _build_turn_language_lock(cur_text)
        )
        return types.GenerateContentConfig(
            system_instruction=prompt,
            tools=get_active_facade_tools(),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.2,
        )

    def _trim_history(self, max_turns: int = MAX_HISTORY_TURNS) -> None:
        from friday.core.agent_history import trim_history as _impl

        _impl(self, max_turns)

    def _archive_completed_turn(
        self,
        user_text: str,
        reply: str,
        *,
        source: str = "chat",
        tools_used: list[str] | None = None,
    ) -> None:
        from friday.core.agent_history import archive_completed_turn as _impl

        _impl(self, user_text, reply, source=source, tools_used=tools_used)

    def _compact_history(self, keep_recent: int = 2) -> None:
        from friday.core.agent_history import compact_history as _impl

        _impl(self, keep_recent)

    @staticmethod
    def _config_for_model(
        config: types.GenerateContentConfig,
        candidate_model: str,
    ) -> types.GenerateContentConfig:
        """Apply minimal thinking budget for gemini-4-* models without mutating shared config."""
        from friday.core.agent_llm import config_for_model as _impl

        return _impl(config, candidate_model)

    @staticmethod
    def _is_not_found_model_error(exc: Exception) -> bool:
        from friday.core.agent_llm import is_not_found_model_error as _impl

        return _impl(exc)

    @staticmethod
    def _is_timeout_error(exc: Exception) -> bool:
        from friday.core.agent_llm import is_timeout_error as _impl

        return _impl(exc)

    def _rotate_key_on_timeout(
        self,
        candidate_model: str,
        rotations: int,
        max_key_rotations: int,
        on_step: StepCallback | None,
    ) -> bool:
        """Rotate to the next API key on timeout before marking candidate_model slow."""
        from friday.core.agent_llm import rotate_key_on_timeout as _impl

        return _impl(self, candidate_model, rotations, max_key_rotations, on_step)

    @staticmethod
    def _is_retryable_model_error(exc: Exception) -> bool:
        from friday.core.agent_llm import is_retryable_model_error as _impl

        return _impl(exc)

    @staticmethod
    def _is_daily_quota_error(exc: Exception) -> bool:
        from friday.core.agent_llm import is_daily_quota_error as _impl

        return _impl(exc)

    def _generate_with_fallback(
        self,
        config: types.GenerateContentConfig,
        on_step: StepCallback | None = None,
        prefer_smart: bool = False,
        contents: list[types.Content] | None = None,
    ) -> types.GenerateContentResponse:
        from friday.core.agent_llm import generate_with_fallback as _impl

        return _impl(self, config, on_step=on_step, prefer_smart=prefer_smart, contents=contents)

    @staticmethod
    def _select_route_tier(user_text: str) -> str:
        """Route action chains to fast Flash-Lite and analytical/code/advice queries to smart models."""
        from friday.core.agent_llm import select_route_tier as _impl

        return _impl(user_text)

    def _maybe_polish_ayugram_text(
        self,
        fn_name: str,
        args: dict[str, Any],
        user_text: str,
    ) -> dict[str, Any]:
        """Use SMART_MODELS to compose natural Telegram messages without slowing other tools."""
        from friday.core.agent_turn import maybe_polish_ayugram_text as _impl

        return _impl(self, fn_name, args, user_text)

    def _run_turn_loop(
        self,
        on_step: StepCallback | None,
        steps_limit: int,
        prefer_smart: bool = False,
        user_text: str = "",
    ) -> str:
        from friday.core.agent_turn import run_turn_loop as _impl

        return _impl(self, on_step, steps_limit, prefer_smart=prefer_smart, user_text=user_text)

    def _try_groq_text_fallback(
        self,
        user_text: str,
        system_prompt: str,
        on_step: StepCallback | None = None,
    ) -> str | None:
        return _impl_try_groq_text_fallback(self, user_text, system_prompt, on_step=on_step)

    @staticmethod
    def _prefer_gigaam_stt() -> bool:
        """Return True if local GigaAM-v4 ONNX should transcribe audio first."""
        if not sys.modules[__name__].is_gigaam_installed():
            return False
        prov = get_stt_provider()
        if prov == "gigaam":
            return True
        if prov == "auto":
            return not bool(get_deepgram_api_key())
        return False

    @staticmethod
    def _prefer_deepgram_stt() -> bool:
        """Return True if Deepgram Nova-2 should transcribe audio first."""
        if not get_deepgram_api_key():
            return False
        return get_stt_provider() in {"auto", "deepgram"}

    @staticmethod
    def _prefer_groq_stt() -> bool:
        """Return True if Whisper Large v3 Turbo on Groq should transcribe first."""
        if not get_groq_api_key():
            return False
        stt_prov = get_stt_provider()
        if stt_prov == "groq":
            return True
        if stt_prov in {"gemini", "gigaam"}:
            return False
        return get_llm_provider() in {"hybrid", "groq"}

    def _should_use_groq(self, user_text: str) -> bool:
        return _impl_should_use_groq(self, user_text)

    def _build_groq_system_prompt(self) -> str:
        return _impl_build_groq_system_prompt(self)

    def _run_groq_tool_loop(
        self,
        user_text: str,
        system_prompt: str,
        on_step: StepCallback | None,
        steps_limit: int,
    ) -> str | None:
        return _impl_run_groq_tool_loop(self, user_text, system_prompt, on_step, steps_limit)

    def _try_instant_screen_or_selection(
        self,
        user_text: str,
        on_step: StepCallback | None = None,
    ) -> str | None:
        from friday.core.agent_vision import try_instant_screen_or_selection as _impl

        return _impl(self, user_text, on_step=on_step)

    @staticmethod
    def _is_pure_knowledge_or_chat_query(user_text: str) -> bool:
        """Return True for general world/music/creative questions and chat needing 0 PC tools."""
        from friday.core.agent_llm import is_pure_knowledge_or_chat_query as _impl

        return _impl(user_text)

    def _generate_stream_with_fallback(
        self,
        config: types.GenerateContentConfig,
        on_step: StepCallback | None = None,
        prefer_smart: bool = False,
        contents: list[types.Content] | None = None,
        on_sentence: Callable[[str], None] | None = None,
    ) -> str:
        """Stream Gemini response chunks and emit complete sentences via on_sentence for low-latency TTS."""
        from friday.core.agent_llm import generate_stream_with_fallback as _impl

        return _impl(
            self,
            config,
            on_step=on_step,
            prefer_smart=prefer_smart,
            contents=contents,
            on_sentence=on_sentence,
        )

    def _build_direct_system_prompt(self, want_smart: bool = False) -> str:
        """Build lightweight localized system prompt for direct chat and multimodal Vision turns."""
        from friday.core.agent_llm import build_direct_system_prompt as _impl

        return _impl(self, want_smart=want_smart)

    def _try_direct_knowledge_answer(
        self,
        user_text: str,
        on_step: StepCallback | None = None,
        on_sentence: Callable[[str], None] | None = None,
    ) -> str | None:
        """Answer pure general-knowledge/conversation in 1 fast call with zero tool schemas."""
        from friday.core.agent_llm import try_direct_knowledge_answer as _impl

        return _impl(self, user_text, on_step=on_step, on_sentence=on_sentence)

    def generate_away_reply(
        self,
        sender_name: str,
        incoming_text: str,
        recent_messages: list[dict[str, Any]] | None = None,
        away_reason: str = "",
    ) -> str:
        from friday.core.telegram_replies import generate_away_reply as _impl

        return _impl(
            self,
            sender_name=sender_name,
            incoming_text=incoming_text,
            recent_messages=recent_messages,
            away_reason=away_reason,
        )

    @staticmethod
    def _cameo_needs_web_search(
        trigger_text: str,
        recent_slice: list[dict[str, Any]] | None = None,
    ) -> bool:
        from friday.core.telegram_replies import cameo_needs_web_search as _impl

        return _impl(trigger_text, recent_slice)

    @staticmethod
    def _build_cameo_search_query(
        trigger_text: str,
        recent_slice: list[dict[str, Any]] | None = None,
        assistant_name: str = "Пятница",
    ) -> str:
        from friday.core.telegram_replies import build_cameo_search_query as _impl

        return _impl(trigger_text, recent_slice, assistant_name=assistant_name)

    @classmethod
    def _fetch_cameo_web_context(
        cls,
        trigger_text: str,
        recent_slice: list[dict[str, Any]] | None = None,
        assistant_name: str = "Пятница",
    ) -> str:
        from friday.core.telegram_replies import fetch_cameo_web_context as _impl

        return _impl(trigger_text, recent_slice, assistant_name=assistant_name)

    def generate_cameo_reply(
        self,
        peer_name: str,
        trigger_text: str,
        recent_messages: list[dict[str, Any]] | None = None,
        is_group: bool = False,
    ) -> str:
        from friday.core.telegram_replies import generate_cameo_reply as _impl

        return _impl(
            self,
            peer_name=peer_name,
            trigger_text=trigger_text,
            recent_messages=recent_messages,
            is_group=is_group,
        )

    def summarize_voice_message(self, sender: str, transcript: str) -> str:
        from friday.core.telegram_replies import summarize_voice_message as _impl

        return _impl(self, sender=sender, transcript=transcript)

    def suggest_reply_options(self, sender: str, message_text: str, account: str = "") -> dict[str, Any]:
        from friday.core.telegram_replies import suggest_reply_options as _impl
        return _impl(self, sender=sender, message_text=message_text, account=account)

    def _try_reply_suggestion_shortcut(self, low_clean: str) -> str | None:
        from friday.core.telegram_replies import try_reply_suggestion_shortcut as _impl
        return _impl(self, low_clean)

    @staticmethod
    def _is_call_tool_command(user_text: str) -> bool:
        from friday.core.call_chat import is_call_tool_command as _impl
        return _impl(user_text)

    def ask_call(self, user_text: str, on_step: StepCallback | None = None) -> str:
        from friday.core.call_chat import ask_call as _impl
        return _impl(self, user_text=user_text, on_step=on_step)

    def _ask_with_images(self, user_text: str, images: list[tuple[bytes, str]], on_step: StepCallback | None = None) -> str:
        from friday.core.agent_vision import ask_with_images as _impl
        return _impl(self, user_text, images, on_step=on_step)

    def ask(
        self,
        user_text: str,
        on_step: StepCallback | None = None,
        max_steps: int | None = None,
        on_sentence: Callable[[str], None] | None = None,
        images: list[tuple[bytes, str]] | None = None,
    ) -> str:
        """Run a multi-step agent turn (vision -> discussion toggle -> fast-path -> instant screen/selection -> direct chat -> Groq LPU -> Gemini)."""
        self.clear_cancel()
        self._current_user_text = user_text
        turn_id, own_turn = begin_latency_turn_if_needed(source="agent", query=user_text)
        try:
            return self._ask_impl(
                user_text=user_text,
                on_step=on_step,
                max_steps=max_steps,
                on_sentence=on_sentence,
                images=images,
                turn_id=turn_id,
            )
        finally:
            if own_turn:
                finish_latency_turn(
                    status="cancelled" if self.is_cancelled else "ok",
                    model=str(getattr(self, "last_used_model", "") or ""),
                    turn_id=turn_id,
                )

    def _ask_impl(
        self,
        user_text: str,
        on_step: StepCallback | None = None,
        max_steps: int | None = None,
        on_sentence: Callable[[str], None] | None = None,
        images: list[tuple[bytes, str]] | None = None,
        turn_id: str = "",
    ) -> str:
        from friday.core.agent_turn import ask_impl as _impl
        return _impl(self, user_text, on_step=on_step, max_steps=max_steps, on_sentence=on_sentence, images=images, turn_id=turn_id)

    def _maybe_extract_facts_async(self, user_text: str) -> None:
        from friday.core.agent_history import maybe_extract_facts_async as _impl

        _impl(self, user_text)

    def transcribe_dictation(self, wav_bytes: bytes) -> str:
        from friday.core.stt_pipeline import transcribe_dictation as _impl

        return _impl(self, wav_bytes)

    def transcribe_audio(self, wav_bytes: bytes) -> str:
        from friday.core.stt_pipeline import transcribe_audio as _impl

        return _impl(self, wav_bytes)

    def ask_audio(
        self,
        wav_bytes: bytes,
        on_step: StepCallback | None = None,
        max_steps: int | None = None,
        on_transcript: Callable[[str], None] | None = None,
        local_transcript: str = "",
        on_sentence: Callable[[str], None] | None = None,
    ) -> str:
        from friday.core.stt_pipeline import ask_audio as _impl

        return _impl(
            self,
            wav_bytes=wav_bytes,
            on_step=on_step,
            max_steps=max_steps,
            on_transcript=on_transcript,
            local_transcript=local_transcript,
            on_sentence=on_sentence,
        )


def __getattr__(name: str) -> Any:
    return resolve_lazy_attr(globals(), _LAZY_MAP, name)


def __dir__() -> list[str]:
    return list_lazy_dir(globals(), _LAZY_MAP)
