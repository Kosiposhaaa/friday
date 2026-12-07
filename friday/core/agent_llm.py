"""LLM model fallback, streaming, routing tier, pure-knowledge classifier & direct chat for FridayAgent."""

from __future__ import annotations

from datetime import datetime
import os
import re
import time
from typing import Any
from collections.abc import Callable

from google.genai import types

from friday.core.web_booking_prompt import RESEARCH_SMART_MARKERS


def config_for_model(
    config: types.GenerateContentConfig,
    candidate_model: str,
) -> types.GenerateContentConfig:
    """Apply minimal thinking budget for gemini-4-* models without mutating shared config."""
    if (
        (candidate_model or "").strip().lower().startswith("gemini-4-")
        and getattr(config, "thinking_config", None) is None
    ):
        try:
            return config.model_copy(
                update={"thinking_config": types.ThinkingConfig(thinking_budget=0)}
            )
        except Exception:
            return config
    return config


def is_not_found_model_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code == 404:
        return True
    msg = str(exc)
    return "404" in msg or "NOT_FOUND" in msg


def is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return True
    code = getattr(exc, "code", None)
    if code == 504:
        return True
    msg = str(exc)
    return any(tag in msg for tag in ("504", "DEADLINE_EXCEEDED", "timed out", "ReadTimeout", "ConnectTimeout"))


def is_overloaded_503_error(exc: Exception) -> bool:
    """Return True for transient 503 UNAVAILABLE / high-demand spikes that should switch models immediately."""
    code = getattr(exc, "code", None)
    if code == 503:
        return True
    msg = str(exc)
    low = msg.lower()
    return "503" in msg or "unavailable" in low or "high demand" in low


def is_retryable_model_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code in {404, 429, 500, 503, 504}:
        return True
    msg = str(exc)
    return any(tag in msg for tag in ("404", "429", "500", "503", "504", "UNAVAILABLE", "DEADLINE_EXCEEDED"))


def is_daily_quota_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    msg = str(exc)
    low = msg.lower()
    if code == 429 or "429" in msg:
        return (
            "per day" in low
            or "resource_exhausted" in low
            or "quota" in low
            or "rate" in low
        )
    return "resource_exhausted" in low


def is_key_auth_error(exc: Exception) -> bool:
    """Return True if an API key is invalid, revoked, leaked, or unauthorized (401/403)."""
    code = getattr(exc, "code", None)
    if code in {401, 403}:
        return True
    msg = str(exc)
    low = msg.lower()
    return any(
        tag in low
        for tag in (
            "api_key_invalid",
            "api key not valid",
            "api key expired",
            "permission_denied",
            "leaked",
            "unauthorized",
        )
    )


def parse_retry_after_seconds(exc: Exception) -> float:
    """Compute smart cooldown TTL (seconds) from Gemini 429/auth exception details."""
    if is_key_auth_error(exc):
        return 3600.0
    msg = str(exc)
    low = msg.lower()
    m_retry = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*(s|sec|ms|m)?\b", low)
    if not m_retry:
        m_retry = re.search(r"retrydelay[\"'\s:=]+(\d+(?:\.\d+)?)\s*(s|ms)?", low)
    if m_retry:
        try:
            val = float(m_retry.group(1))
            unit = (m_retry.group(2) or "s").lower()
            if unit == "ms":
                val /= 1000.0
            elif unit == "m":
                val *= 60.0
            return max(15.0, min(600.0, val + 2.0))
        except (TypeError, ValueError):
            pass
    if any(tok in low for tok in ("per day", "daily", "per_day", "rpd")):
        return 1800.0
    return 65.0


def ensure_cooldown_state(agent: Any) -> dict[tuple[int, str], float]:
    cds = getattr(agent, "_model_cooldowns", None)
    if cds is None:
        cds = {}
        agent._model_cooldowns = cds
    return cds


def prune_expired_cooldowns(agent: Any, now_m: float | None = None) -> None:
    """Clear expired (key_idx, model_name) cooldown entries so keys recover automatically."""
    cds = ensure_cooldown_state(agent)
    if not cds:
        return
    cur = time.monotonic() if now_m is None else now_m
    expired = [k for k, until in cds.items() if until <= cur]
    for k in expired:
        cds.pop(k, None)
        ex_set = agent._exhausted_by_key.get(k[0])
        if ex_set is not None:
            ex_set.discard(k[1])


def mark_model_cooldown(agent: Any, key_idx: int, model_name: str, ttl_sec: float = 65.0) -> None:
    cds = ensure_cooldown_state(agent)
    until = time.monotonic() + max(5.0, float(ttl_sec))
    if until > cds.get((key_idx, model_name), 0.0):
        cds[(key_idx, model_name)] = until
    agent._exhausted_by_key.setdefault(key_idx, set()).add(model_name)


def is_model_on_cooldown(agent: Any, key_idx: int, model_name: str) -> bool:
    prune_expired_cooldowns(agent)
    if (key_idx, model_name) in ensure_cooldown_state(agent):
        return True
    return model_name in agent._exhausted_by_key.get(key_idx, set())


def rotate_to_next_key(
    agent: Any,
    model_name: str,
    *,
    mark_exhausted: bool = True,
    cooldown_sec: float = 65.0,
) -> bool:
    """Rotate to another Gemini API key in pool that is not on cooldown for model_name."""
    import friday.core.agent as _ag

    prune_expired_cooldowns(agent)
    cur_set = agent._exhausted_by_key.setdefault(agent._active_key_idx, set())
    if mark_exhausted:
        mark_model_cooldown(agent, agent._active_key_idx, model_name, ttl_sec=cooldown_sec)
        cur_set.add(model_name)
    if len(agent._api_keys) <= 1:
        return False

    for offset in range(1, len(agent._api_keys)):
        cand_idx = (agent._active_key_idx + offset) % len(agent._api_keys)
        cand_set = agent._exhausted_by_key.setdefault(cand_idx, set())
        if not is_model_on_cooldown(agent, cand_idx, model_name):
            agent._active_key_idx = cand_idx
            agent._api_key = agent._api_keys[cand_idx]
            agent._exhausted_models = cand_set
            agent._client = agent._create_client(agent._api_key)
            if not _ag.get_raw_voice_api_key():
                agent._voice_api_key = agent._api_key
                agent._voice_client = agent._client
            return True
    return False


def rotate_key_on_timeout(
    agent: Any,
    candidate_model: str,
    rotations: int,
    max_key_rotations: int,
    on_step: Any,
) -> bool:
    """Rotate to the next API key on timeout before marking candidate_model slow."""
    if rotations < max_key_rotations and agent._rotate_to_next_key(candidate_model, mark_exhausted=False):
        if on_step:
            try:
                on_step(
                    "key_rotate",
                    {
                        "model": candidate_model,
                        "key_index": agent._active_key_idx + 1,
                        "reason": "timeout",
                    },
                    {"status": "rotated"},
                    0.0,
                )
            except Exception:
                pass
        return True
    agent._slow_models[candidate_model] = time.monotonic() + 300.0
    return False


def generate_with_fallback(
    agent: Any,
    config: types.GenerateContentConfig,
    on_step: Any = None,
    prefer_smart: bool = False,
    contents: list[types.Content] | None = None,
) -> types.GenerateContentResponse:
    import friday.core.agent as _ag

    assert agent._client is not None
    if hasattr(agent, "_prune_expired_cooldowns"):
        agent._prune_expired_cooldowns()
    now_m = time.monotonic()
    primary = agent.model
    if prefer_smart:
        for smart_cand in _ag.SMART_MODELS:
            if (
                smart_cand not in agent._exhausted_models
                and smart_cand not in agent._dead_models
                and agent._slow_models.get(smart_cand, 0.0) <= now_m
            ):
                primary = smart_cand
                break

    others = [m for m in _ag.FALLBACK_MODELS if m != primary]
    models_order = [
        m for m in ([primary] + others)
        if m not in agent._dead_models and agent._slow_models.get(m, 0.0) <= now_m
    ]
    if not models_order:
        models_order = [m for m in ([primary] + others) if m not in agent._dead_models] or ([primary] + others)

    req_contents = agent.history if contents is None else contents
    last_exc: Exception | None = None
    max_key_rotations = max(1, len(agent._api_keys))
    deadline_m = time.monotonic() + 26.0
    cancel_ev = getattr(agent, "_cancel_event", None)

    for candidate_model in models_order:
        if cancel_ev is not None and cancel_ev.is_set():
            raise RuntimeError("Отменено пользователем.")
        if last_exc is not None and time.monotonic() >= deadline_m:
            break
        rotations = 0
        retried_transient = False
        while rotations < max_key_rotations:
            if cancel_ev is not None and cancel_ev.is_set():
                raise RuntimeError("Отменено пользователем.")
            if last_exc is not None and time.monotonic() >= deadline_m:
                break
            if candidate_model in agent._exhausted_models:
                if not agent._rotate_to_next_key(candidate_model):
                    break
            t0 = time.perf_counter()
            req_config = agent._config_for_model(config, candidate_model)
            try:
                resp = agent._client.models.generate_content(
                    model=candidate_model,
                    contents=req_contents,
                    config=req_config,
                )
                agent.last_used_model = candidate_model
                if candidate_model != agent.model and agent.model in agent._dead_models:
                    agent.model = candidate_model
                if candidate_model != agent.model and on_step:
                    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                    try:
                        on_step(
                            "model_fallback",
                            {"from": agent.model, "to": candidate_model},
                            {"status": "switched"},
                            elapsed_ms,
                        )
                    except Exception:
                        pass
                return resp
            except Exception as exc:
                last_exc = exc
                if hasattr(_ag, "log_event"):
                    _ag.log_event("WARN", f"gemini_model_skip model={candidate_model} err={str(exc)[:140]}")
                if agent._is_not_found_model_error(exc):
                    agent._dead_models.add(candidate_model)
                    break
                if agent._is_timeout_error(exc):
                    rotations += 1
                    if agent._rotate_key_on_timeout(candidate_model, rotations, max_key_rotations, on_step):
                        continue
                    break
                if is_key_auth_error(exc) or agent._is_daily_quota_error(exc):
                    ttl = parse_retry_after_seconds(exc)
                    rotated = agent._rotate_to_next_key(candidate_model, mark_exhausted=True, cooldown_sec=ttl)
                    rotations += 1
                    if rotated:
                        if on_step:
                            try:
                                on_step(
                                    "key_rotate",
                                    {
                                        "model": candidate_model,
                                        "key_index": agent._active_key_idx + 1,
                                        "reason": "auth" if is_key_auth_error(exc) else "quota",
                                        "cooldown_sec": round(ttl, 1),
                                    },
                                    {"status": "rotated"},
                                    0.0,
                                )
                            except Exception:
                                pass
                        continue
                    break
                if is_overloaded_503_error(exc):
                    agent._slow_models[candidate_model] = time.monotonic() + 90.0
                    break
                if agent._is_retryable_model_error(exc):
                    if len(agent._api_keys) > 1 and (rotations + 1) < max_key_rotations:
                        if agent._rotate_to_next_key(candidate_model, mark_exhausted=False):
                            rotations += 1
                            if on_step:
                                try:
                                    on_step(
                                        "key_rotate",
                                        {
                                            "model": candidate_model,
                                            "key_index": agent._active_key_idx + 1,
                                            "reason": "retry",
                                        },
                                        {"status": "rotated"},
                                        0.0,
                                    )
                                except Exception:
                                    pass
                            continue
                    if not retried_transient:
                        retried_transient = True
                        time.sleep(0.4)
                        continue
                    break
                raise

    if hasattr(agent, "_prune_expired_cooldowns"):
        agent._prune_expired_cooldowns()
    assert last_exc is not None
    raise last_exc


def select_route_tier(user_text: str) -> str:
    """Route action chains to fast Flash-Lite and analytical/code/advice queries to smart models."""
    clean = (user_text or "").strip()
    low = f" {clean.lower()} "
    smart_markers = (
        "разберись",
        "почему падает",
        "почему ошибка",
        "объясни",
        "исправь",
        "скрипт",
        "напиши код",
        "проанализируй",
        "сравни",
        "не работает",
        "посоветуй",
        "подумай",
        "спланируй",
        "обсудим",
        "давай обсудим",
        "запиш",
        "записать",
        "забронир",
        "барбер",
        "стрижк",
        "2гис",
        "2gis",
        "дубльгис",
        "заполн",
        "форм",
        "закаж",
        "оформ",
        "ближайш",
        "рядом",
        "туда же",
        "в прошлый раз",
        "html",
        "странич",
        "лендинг",
        "презентац",
        "оверлей",
        "инженер",
        "сделай сайт",
        "создай сайт",
        "сделай скрипт",
        "создай скрипт",
        "сделай игру",
        "создай игру",
        "сделай приложен",
        "создай приложен",
        *RESEARCH_SMART_MARKERS,
    )
    if any(m in low for m in smart_markers):
        return "smart"
    return "fast"


def is_pure_knowledge_or_chat_query(user_text: str) -> bool:
    """Return True for general world/music/creative questions and chat needing 0 PC tools."""
    clean = re.sub(
        r"^(?:пятница|пятничка|friday)[,\s]+",
        "",
        (user_text or "").strip().lower(),
    ).strip(" .!,")
    if not clean or len(clean) > 220:
        return False
    words = clean.rstrip("?").split()
    if len(words) <= 4 and re.match(r"^(?:а|и|ну\s+а|а\s+что|а\s+как|а\s+у|а\s+от)\b", clean):
        return False
    padded = f" {clean} "
    blacklist = (
        "открой", "закрой", "включи", "выключи", "выруби", "запусти", "переключи",
        "перемотай", "отмотай", "поставь", "сделай ", "удали", "создай", "отправ",
        "скинь", "перешли", "ответь", "скачай", "сверни", "разверни", "заблокируй",
        "перезагрузи", "усыпи", "очисти", "кликни", "нажми", "введи", "напечатай",
        "прочитай", "проверь", "найди", "поищи", "загугли", "погугли", "запомни",
        "забудь", "закинь", "в голову", "в память", "памят", "сохран", "не забудь",
        "покажи", "посмотри", "напиши ",
        "телег", "тг ", " тг", "аюграм", "ayugram", "личк", "переписк", "сообщен",
        "непрочитан", "черновик", "мне ", "нам ", "последн", "вкладк", "браузер",
        "брейв", "brave", "хром", "экран", "скрин", "буфер", "файл", "папк",
        "проводник", "проект", "гит", "git", "порт", "таймер", "напомин",
        "спотифай", "спотик", "spotify", "яндекс музык", "ютуб музык", "youtube music", "soundcloud", "саундклауд", "вк музык", "включи трек", "поставь трек", "поставь песню", "дискорд", "discord", "стим", "steam",
        "почт", "письм", "календар", "телефон", "комп", "ноут", "пк", "батаре",
        "яркость", "громкость", "вайфай", "блютуз", "корзин", "выделен", "сайт",
        "ссылк", "url", "http", "ютуб", "youtube", "твич", "twitch", "сериал",
        "сезон", "сери", "видео", "плеер", "в чате", "чат ", "mcp",
        "сейчас играет", "что играет", "погод", "курс ",
        "сейчас", "новые", "новейш", "вышли", "вышел", "в 2025", "в 2026",
        "актуальн", "свеж", "новост", "в инете", "в интернете", "в сети",
        "цена", "сколько стоит", "передов", "последние модели",
        "модель", "нейросет", "релиз", "обзор", "отзыв",
        "запиш", "записать", "забронир", "брон", "закаж", "оформ",
        "заполн", "подтвержд", "барбер", "стрижк", "2гис", "дубльгис",
        "2gis", "карт", "ближайш", "рядом", "ватсап", "вотсап",
        "whatsapp", "форм", "анкет", "профил", "карточк", "выбери",
        "клиник", "врач", "столик", "доставк", "купи", "купить",
        "каждое утро", "каждый день", "каждую пятницу", "по будням",
        "по расписанию", "крон", "cron", "навык", "скилл", "skill",
        "в прошлый раз", "на прошлой неделе", "мы обсуждали", "помнишь мы",
        "в фоне", "параллельно", "фоновые задачи", "субагент",
        "вчера", "позавчера", "помнишь", "смотрел", "открывал", "читал",
        "озон", "ozon", "wildberries", "вайлдберриз", "вайлдбер", "авито", "avito",
        "подбер", "выбер",
        "не то", "не та", "не тот", "другую", "другой", "следующ",
        "remember", "yesterday", "recall", "not that", "another one", "next one",
        "что ты умеешь", "что ты можешь", "твои команд", "твои функц",
        "твои возможн", "твои фич", "свои команд", "свои функц",
        "свои возможн", "свои фич", "о своих возможн", "о своих функц",
        "what can you do", "your capabilities", "your features", "your commands", "capabilities",
    )
    if any(bad in padded for bad in blacklist):
        return False
    whitelist = (
        "кто такой", "кто такая", "кто такие", "кто написал", "что написал",
        "что такое", "что значит", "что означает", "какие песни", "какие треки",
        "какие фильмы", "какие книги", "расскажи", "объясни", "почему", "зачем",
        "как работает", "как устроен", "в чём разница", "в чем разница",
        "чем отличается", "сравни", "что лучше", "кто лучше", "посоветуй",
        "подскажи", "что думаешь", "как думаешь", "стоит ли", "пошути",
        "анекдот", "привет", "как дела", "скучно", "придумай",
        "пообщат", "поболта", "поговор", "как ты", "как сама",
        "ты тут", "ты здесь", "крутыш", "молодец", "умниц", "спасиб",
    )
    if any(good in padded for good in whitelist):
        return True
    if clean.endswith("?"):
        return len(words) >= 3
    return len(words) >= 2


def generate_stream_with_fallback(
    agent: Any,
    config: types.GenerateContentConfig,
    on_step: Any = None,
    prefer_smart: bool = False,
    contents: list[types.Content] | None = None,
    on_sentence: Callable[[str], None] | None = None,
) -> str:
    """Stream Gemini response chunks and emit complete sentences via on_sentence for low-latency TTS."""
    import friday.core.agent as _ag

    assert agent._client is not None
    if hasattr(agent, "_prune_expired_cooldowns"):
        agent._prune_expired_cooldowns()
    now_m = time.monotonic()
    primary = agent.model
    if prefer_smart:
        for smart_cand in _ag.SMART_MODELS:
            if (
                smart_cand not in agent._exhausted_models
                and smart_cand not in agent._dead_models
                and agent._slow_models.get(smart_cand, 0.0) <= now_m
            ):
                primary = smart_cand
                break

    others = [m for m in _ag.FALLBACK_MODELS if m != primary]
    models_order = [
        m for m in ([primary] + others)
        if m not in agent._dead_models and agent._slow_models.get(m, 0.0) <= now_m
    ] or [primary]
    req_contents = agent.history if contents is None else contents
    last_exc: Exception | None = None
    max_key_rotations = max(1, len(agent._api_keys))
    deadline_m = time.monotonic() + 26.0
    cancel_ev = getattr(agent, "_cancel_event", None)

    for candidate_model in models_order:
        if cancel_ev is not None and cancel_ev.is_set():
            return ""
        if last_exc is not None and time.monotonic() >= deadline_m:
            break
        rotations = 0
        while rotations < max_key_rotations:
            if cancel_ev is not None and cancel_ev.is_set():
                return ""
            if last_exc is not None and time.monotonic() >= deadline_m:
                break
            if candidate_model in agent._exhausted_models:
                if not agent._rotate_to_next_key(candidate_model):
                    break
            req_config = agent._config_for_model(config, candidate_model)
            buf = ""
            full_parts: list[str] = []
            emitted_any = False
            try:
                stream = agent._client.models.generate_content_stream(
                    model=candidate_model,
                    contents=req_contents,
                    config=req_config,
                )
                for chunk in stream:
                    if agent._cancel_event.is_set():
                        return ""
                    piece = str(getattr(chunk, "text", "") or "")
                    if not piece:
                        continue
                    full_parts.append(piece)
                    buf += piece
                    if on_sentence is not None:
                        while True:
                            m = re.search(r"([.!?…]+)(?:\s+|\n|$)", buf)
                            if not m:
                                break
                            end_idx = m.end()
                            cand_sent = buf[:end_idx].strip()
                            if len(cand_sent) < 8 and len(buf) < 90:
                                break
                            buf = buf[end_idx:].lstrip()
                            clean_sent = _ag.enforce_assistant_gender(cand_sent)
                            if clean_sent:
                                emitted_any = True
                                try:
                                    on_sentence(clean_sent)
                                except Exception as exc:
                                    _ag.log_event("WARN", f"on_sentence: {exc}")
                if on_sentence is not None and buf.strip():
                    clean_tail = _ag.enforce_assistant_gender(buf.strip())
                    if clean_tail:
                        emitted_any = True
                        try:
                            on_sentence(clean_tail)
                        except Exception as exc:
                            _ag.log_event("WARN", f"on_sentence: {exc}")
                agent.last_used_model = candidate_model
                return _ag.enforce_assistant_gender("".join(full_parts).strip())
            except Exception as exc:
                last_exc = exc
                if emitted_any:
                    return _ag.enforce_assistant_gender("".join(full_parts).strip())
                if is_key_auth_error(exc) or agent._is_daily_quota_error(exc):
                    ttl = parse_retry_after_seconds(exc)
                    rotations += 1
                    if agent._rotate_to_next_key(candidate_model, mark_exhausted=True, cooldown_sec=ttl):
                        continue
                    break
                if agent._is_timeout_error(exc):
                    rotations += 1
                    if agent._rotate_key_on_timeout(candidate_model, rotations, max_key_rotations, on_step):
                        continue
                    break
                if is_overloaded_503_error(exc):
                    agent._slow_models[candidate_model] = time.monotonic() + 90.0
                    break
                if agent._is_retryable_model_error(exc):
                    break
                raise
    if last_exc is not None:
        raise last_exc
    return ""


def build_direct_system_prompt(agent: Any, want_smart: bool = False) -> str:
    """Build lightweight localized system prompt for direct chat and multimodal Vision turns."""
    import friday.core.agent as _ag

    ui_lang = _ag.get_ui_language()
    cur_text = getattr(agent, "_current_user_text", "")
    turn_lang = _ag._detect_turn_language(cur_text)
    eff_lang = turn_lang or ui_lang
    is_en = eff_lang != "ru"
    asst = _ag.get_assistant_name()
    profile_limit = 4500 if want_smart else 1500
    mem_limit = 5500 if want_smart else 1200
    profile_txt = ""
    try:
        profile_txt = (_ag.load_profile_md() or "").strip()[:profile_limit]
    except Exception:
        profile_txt = ""
    mem_txt = ""
    try:
        mem_txt = (_ag.format_memories_for_prompt() or "").strip()[:mem_limit]
    except Exception:
        mem_txt = ""

    if is_en:
        tone = (
            "Brainstorm mode: answer warmly, thoughtfully, and conversationally (2-5 clear sentences). "
            if agent._discussion_mode
            else "Reply warmly, naturally, and concisely in English by default (2-4 crisp sentences, or match the user's language if they write in another language). "
        )
        sys_prompt = (
            f"{_ag.build_persona_header(name=asst, style='direct', lang='en')}"
            f"{tone}"
            "Never brush off the user with dry fragments like 'Okay, got it.' and never invent facts if unsure."
        )
        if profile_txt:
            sys_prompt += f"\n\nUser profile:\n{profile_txt}"
        if mem_txt:
            sys_prompt += f"\n{mem_txt}"
        if agent._rolling_summary:
            sys_prompt += f"\n\nRecent conversation summary:\n{agent._rolling_summary}"
        sys_prompt += f"\n\nCurrent local date and time: {datetime.now().strftime('%Y-%m-%d %H:%M (%A)')}."
        return sys_prompt + _ag._build_turn_language_lock(cur_text)

    tone = (
        "Режим обсуждения: отвечай живо, содержательно и по-дружески (2–5 коротких ясных предложений). "
        if agent._discussion_mode
        else "Отвечай тепло, по-доброму, живо и естественно (2–4 коротких предложения на русском, без канцелярита и длинных списков). "
    )
    sys_prompt = (
        f"{_ag.build_persona_header(name=asst, style='direct', lang=ui_lang)}"
        f"{tone}"
        "Поддерживай разговор по-дружески: НИКОГДА не отмахивайся сухими огрызками вроде «Окей, я тут.», «Окей, поняла.» или «Окей.» и не переходи на «вы» («Чем заняты?»). "
        "Не выдумывай имена и факты, если не уверена — честно скажи."
    )
    if profile_txt:
        sys_prompt += f"\n\nПрофиль пользователя:\n{profile_txt}"
    if mem_txt:
        sys_prompt += f"\n{mem_txt}"
    if agent._rolling_summary:
        sys_prompt += f"\n\nКраткая память прошлых бесед:\n{agent._rolling_summary}"
    sys_prompt += f"\n\nТекущие дата и время пользователя: {_ag._format_ru_datetime_now()}."
    return sys_prompt + _ag._build_turn_language_lock(cur_text)


def _try_direct_for_provider(
    provider: str,
    agent: Any,
    user_text: str,
    sys_prompt: str,
    *,
    want_smart: bool,
    on_step: Any = None,
    on_sentence: Callable[[str], None] | None = None,
    detail_prefix: str = "direct",
) -> str | None:
    """Run a single direct-knowledge attempt via one named provider."""
    import friday.core.agent as _ag

    if provider == "openai_compat":
        is_ok = (
            _ag.is_openai_compat_configured()
            if detail_prefix == "direct"
            else getattr(_ag, "is_cloud_openai_compat_configured", _ag.is_openai_compat_configured)()
        )
        if not is_ok:
            return None
        t_llm = time.perf_counter()
        compat_txt = _ag.try_openai_compat_direct_answer(agent, user_text, sys_prompt, on_step=on_step)
        if compat_txt:
            _ag.record_latency_stage(
                "llm",
                (time.perf_counter() - t_llm) * 1000.0,
                label=str(getattr(agent, "last_used_model", "") or "openai_compat"),
                detail="direct_chat" if detail_prefix == "direct" else "hybrid_compat_fallback",
            )
            return _ag.enforce_assistant_gender(compat_txt)
        return None

    if provider == "groq":
        t_fb = time.perf_counter()
        groq_reply = agent._try_groq_text_fallback(user_text, sys_prompt, on_step=on_step)
        cleaned = (groq_reply or "").strip()
        if cleaned:
            _ag.record_latency_stage(
                "llm",
                (time.perf_counter() - t_fb) * 1000.0,
                label=str(getattr(agent, "last_used_model", "") or "groq"),
                detail="direct_fallback",
            )
            return _ag.enforce_assistant_gender(cleaned)
        return None

    if provider == "gemini" and agent._client is not None:
        with agent._lock:
            hist_tail: list[types.Content] = []
            for item in agent.history[-(_ag.MAX_HISTORY_TURNS * 2) :]:
                if item.role not in {"user", "model"} or not item.parts:
                    continue
                texts = [
                    str(p.text).strip()
                    for p in item.parts
                    if getattr(p, "text", None)
                    and not str(p.text).startswith("[стар")
                    and not getattr(p, "thought", False)
                ]
                joined = " ".join(texts).strip()
                if joined:
                    hist_tail.append(
                        types.Content(role=item.role, parts=[types.Part.from_text(text=joined[:1500])])
                    )
            kept: list[types.Content] = []
            hist_slice = hist_tail[-24:] if want_smart else hist_tail[-8:]
            char_budget = 40000 if want_smart else 6000
            for c in reversed(hist_slice):
                part_len = len(c.parts[0].text or "") if c.parts else 0
                if kept and char_budget - part_len < 0:
                    break
                kept.append(c)
                char_budget -= part_len
            kept.reverse()
            direct_contents = kept + [
                types.Content(role="user", parts=[types.Part.from_text(text=user_text)])
            ]

        try:
            if want_smart:
                cfg = types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    temperature=0.45,
                )
            else:
                cfg = types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    temperature=0.45,
                    http_options=types.HttpOptions(
                        timeout=10000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
            t_llm = time.perf_counter()
            if on_sentence is not None:
                txt = agent._generate_stream_with_fallback(
                    config=cfg,
                    on_step=on_step,
                    prefer_smart=want_smart,
                    contents=direct_contents,
                    on_sentence=on_sentence,
                )
                if txt:
                    _ag.record_latency_stage(
                        "llm",
                        (time.perf_counter() - t_llm) * 1000.0,
                        label=str(getattr(agent, "last_used_model", "") or agent.model),
                        detail="direct_stream",
                    )
                    return txt
            else:
                resp = agent._generate_with_fallback(
                    config=cfg,
                    on_step=on_step,
                    prefer_smart=want_smart,
                    contents=direct_contents,
                )
                txt = _ag.enforce_assistant_gender((resp.text or "").strip())
                if txt:
                    _ag.record_latency_stage(
                        "llm",
                        (time.perf_counter() - t_llm) * 1000.0,
                        label=str(getattr(agent, "last_used_model", "") or agent.model),
                        detail="direct_chat",
                    )
                    return txt
        except Exception as exc:
            _ag.log_event("WARN", f"direct_chat_fallback: {exc}")
    return None


def try_direct_knowledge_answer(
    agent: Any,
    user_text: str,
    on_step: Any = None,
    on_sentence: Callable[[str], None] | None = None,
) -> str | None:
    """Answer pure general-knowledge/conversation in 1 fast call with zero tool schemas."""
    import friday.core.agent as _ag

    agent._current_user_text = user_text
    if getattr(agent, "_last_tool_domain", "") in {"browser", "ayugram"} and len((user_text or "").strip()) <= 120:
        return None
    if _ag.has_active_recall_cursor() and len((user_text or "").strip()) <= 90:
        return None
    if not agent._is_pure_knowledge_or_chat_query(user_text):
        return None

    want_smart = bool(agent._discussion_mode or agent._select_route_tier(user_text) == "smart")
    sys_prompt = agent._build_direct_system_prompt(want_smart=want_smart)
    prov = _ag.get_llm_provider()

    if prov in {"openai_compat", "groq"}:
        if prov == "openai_compat" and not _ag.is_openai_compat_configured():
            return None
        txt = _try_direct_for_provider(
            prov,
            agent,
            user_text,
            sys_prompt,
            want_smart=want_smart,
            on_step=on_step,
            on_sentence=on_sentence,
            detail_prefix="direct",
        )
        if txt:
            return txt
        from friday.core.agent_turn import format_provider_error

        return format_provider_error(agent, prov)

    if prov == "gemini":
        return _try_direct_for_provider(
            "gemini",
            agent,
            user_text,
            sys_prompt,
            want_smart=want_smart,
            on_step=on_step,
            on_sentence=on_sentence,
            detail_prefix="direct",
        )

    # Universal Hybrid routing: primary -> secondary (and legacy cloud compat fallback if configured)
    from friday.config import get_hybrid_primary, get_hybrid_secondary

    primary = get_hybrid_primary()
    secondary = get_hybrid_secondary()
    chain: list[str] = [primary]
    if secondary != "none" and secondary not in chain:
        chain.append(secondary)
    if (
        not os.getenv("FRIDAY_HYBRID_SECONDARY", "").strip()
        and "openai_compat" not in chain
        and getattr(_ag, "is_cloud_openai_compat_configured", _ag.is_openai_compat_configured)()
    ):
        chain.append("openai_compat")

    for idx, p in enumerate(chain):
        txt = _try_direct_for_provider(
            p,
            agent,
            user_text,
            sys_prompt,
            want_smart=want_smart,
            on_step=on_step,
            on_sentence=on_sentence,
            detail_prefix="direct" if idx == 0 else "fallback",
        )
        if txt:
            return txt
    return None
