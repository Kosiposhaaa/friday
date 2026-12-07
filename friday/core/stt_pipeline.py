"""Audio STT routing pipeline (GigaAM-v4 ONNX, Deepgram, Groq Whisper, Gemini)."""

from __future__ import annotations

from typing import Any
from collections.abc import Callable
import time

from google.genai import types

from friday.config import get_assistant_name, get_max_steps, get_wake_words
from friday.core.fast_router import try_fast_route
from friday.core.latency_inspector import (
    begin_latency_turn_if_needed,
    finish_latency_turn,
    record_latency_stage,
    set_latency_route,
    update_latency_query,
)


def transcribe_dictation(agent: Any, wav_bytes: bytes) -> str:
    """Transcribe free-form dictation speech verbatim without stripping wake words."""
    import friday.core.agent as _ag

    if not wav_bytes:
        return ""
    vocab = _ag._build_stt_vocabulary()
    if agent._prefer_gigaam_stt():
        raw_ga = _ag.gigaam_transcribe_wav(wav_bytes)
        if raw_ga and raw_ga.strip().upper() != "EMPTY":
            return _ag.normalize_stt_terms(raw_ga.strip())
    if agent._prefer_deepgram_stt():
        raw_dg = _ag.deepgram_transcribe_wav(wav_bytes)
        if raw_dg and raw_dg.strip().upper() != "EMPTY":
            return _ag.normalize_stt_terms(raw_dg.strip())
    if agent._prefer_groq_stt():
        raw_groq = _ag.groq_transcribe_wav(wav_bytes, vocab_prompt=vocab)
        if raw_groq and raw_groq.strip().upper() != "EMPTY":
            return _ag.normalize_stt_terms(raw_groq.strip())
    voice_client = agent._voice_client or agent._client
    if not voice_client:
        return ""
    prompt = (
        "Расшифруй речь пользователя на русском или английском дословно с пунктуацией. "
        "Не отвечай на текст и ничего не добавляй от себя. "
        "Если на записи полная тишина, верни ровно слово EMPTY."
    )
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                types.Part.from_text(text=prompt),
            ],
        )
    ]
    cfg = types.GenerateContentConfig(temperature=0.0)
    candidates = [agent.model] + [m for m in _ag.FALLBACK_MODELS if m != agent.model]
    for candidate_model in candidates:
        try:
            resp = voice_client.models.generate_content(
                model=candidate_model,
                contents=contents,
                config=cfg,
            )
            clean = (resp.text or "").strip().strip("\"'«»`").strip()
            if not clean or clean.strip(" .!?").upper() == "EMPTY":
                return ""
            return _ag.normalize_stt_terms(clean)
        except Exception as exc:
            if agent._is_daily_quota_error(exc) or agent._is_retryable_model_error(exc):
                continue
            break
    return ""


def transcribe_audio(agent: Any, wav_bytes: bytes) -> str:
    """Transcribe WAV speech via GigaAM-v4, Deepgram Nova-3, Groq Whisper Turbo, or Gemini STT."""
    import friday.core.agent as _ag

    if not wav_bytes:
        return ""

    vocab = _ag._build_stt_vocabulary()
    asst_name = get_assistant_name()
    wake_set = {
        asst_name.lower(),
        "пятница",
        "пятницу",
        "пятнице",
        "пятничка",
        "friday",
        *{w.lower() for w in get_wake_words()},
    }

    def _strip_and_norm(raw_txt: str) -> str:
        words = raw_txt.strip().split()
        while words and words[0].strip(".,!?:;\"'«»").lower() in wake_set:
            words.pop(0)
        return _ag.normalize_stt_terms(" ".join(words).strip(" .!?\"'«»"))

    if agent._prefer_gigaam_stt():
        t_stt = time.perf_counter()
        raw_ga = _ag.gigaam_transcribe_wav(wav_bytes)
        if raw_ga:
            clean_ga = _strip_and_norm(raw_ga)
            if len(clean_ga) >= 2 and clean_ga.upper() != "EMPTY":
                record_latency_stage("stt", (time.perf_counter() - t_stt) * 1000.0, label="gigaam", detail="локальный ONNX")
                update_latency_query(clean_ga)
                return clean_ga

    if agent._prefer_deepgram_stt():
        t_stt = time.perf_counter()
        raw_dg = _ag.deepgram_transcribe_wav(wav_bytes, keywords=list(get_wake_words()))
        if raw_dg:
            clean_dg = _strip_and_norm(raw_dg)
            if len(clean_dg) >= 2 and clean_dg.upper() != "EMPTY":
                record_latency_stage("stt", (time.perf_counter() - t_stt) * 1000.0, label="deepgram", detail="Nova-3 STT")
                update_latency_query(clean_dg)
                return clean_dg

    if agent._prefer_groq_stt():
        t_stt = time.perf_counter()
        raw_groq = _ag.groq_transcribe_wav(wav_bytes, vocab_prompt=vocab)
        if raw_groq:
            clean_groq = _strip_and_norm(raw_groq)
            if len(clean_groq) >= 2 and clean_groq.upper() != "EMPTY":
                record_latency_stage("stt", (time.perf_counter() - t_stt) * 1000.0, label="groq_whisper", detail="Whisper Turbo")
                update_latency_query(clean_groq)
                return clean_groq

    voice_client = agent._voice_client or agent._client
    if not voice_client:
        return ""
    prompt = (
        "Расшифруй голосовую команду пользователя на русском или английском "
        "(понимай сленг и названия программ/ИИ-сервисов). "
        f"Учитывай частые слова и имена из контекста пользователя: {vocab}. "
        f"Убери обращение '{asst_name}' в начале, если оно есть. Верни ТОЛЬКО текст команды. "
        "Верни ровно слово EMPTY только если на записи полная тишина или вообще нет обращённой к ассистенту речи."
    )
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                types.Part.from_text(text=prompt),
            ],
        )
    ]
    cfg = types.GenerateContentConfig(temperature=0.0)

    exhausted = (
        agent._voice_exhausted_models
        if voice_client is not agent._client
        else agent._exhausted_models
    )
    candidates = [agent.model] + [m for m in _ag.FALLBACK_MODELS if m != agent.model]
    plan = [m for m in candidates if m not in exhausted]
    if not plan:
        exhausted.clear()
        plan = candidates

    last_exc: Exception | None = None
    for candidate_model in plan:
        try:
            t_stt = time.perf_counter()
            resp = voice_client.models.generate_content(
                model=candidate_model,
                contents=contents,
                config=cfg,
            )
            clean = (resp.text or "").strip().strip("\"'«»`").strip()
            if not clean or clean.strip(" .!?").upper() == "EMPTY" or len(clean) < 2:
                return ""
            normed = _ag.normalize_stt_terms(clean)
            record_latency_stage("stt", (time.perf_counter() - t_stt) * 1000.0, label="gemini_stt", detail=candidate_model)
            update_latency_query(normed)
            return normed
        except Exception as exc:
            last_exc = exc
            if agent._is_daily_quota_error(exc):
                exhausted.add(candidate_model)
                continue
            if not agent._is_retryable_model_error(exc):
                raise
    if last_exc is not None:
        raise last_exc
    return ""


def ask_audio(
    agent: Any,
    wav_bytes: bytes,
    on_step: Any = None,
    max_steps: int | None = None,
    on_transcript: Callable[[str], None] | None = None,
    local_transcript: str = "",
    on_sentence: Callable[[str], None] | None = None,
) -> str:
    """Process speech via zero-quota fast-path, Audio-Direct 1-hop turn, or STT fallback."""
    import friday.core.agent as _ag

    agent.clear_cancel()
    turn_id, own_turn = begin_latency_turn_if_needed(source="voice", query=local_transcript)
    local_clean = _ag.normalize_stt_terms((local_transcript or "").strip())
    if local_clean:
        update_latency_query(local_clean, turn_id=turn_id)
        t_fast = time.perf_counter()
        fast_reply = try_fast_route(local_clean, on_step=on_step)
        if fast_reply is not None:
            record_latency_stage(
                "router",
                (time.perf_counter() - t_fast) * 1000.0,
                label="fast_router",
                detail="zero-LLM",
                turn_id=turn_id,
            )
            set_latency_route(
                "fast_path",
                model="local",
                reason="локальный fast-path (0 токенов)",
                turn_id=turn_id,
            )
            if on_transcript:
                try:
                    on_transcript(local_clean)
                except Exception:
                    pass
            with agent._lock:
                agent.history.append(
                    types.Content(role="user", parts=[types.Part.from_text(text=local_clean)])
                )
                agent.history.append(
                    types.Content(role="model", parts=[types.Part.from_text(text=fast_reply)])
                )
                agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
                agent._save_persisted_history()
            if own_turn:
                finish_latency_turn(status="ok", model="local", turn_id=turn_id)
            return fast_reply

    if not (
        agent._voice_client
        or agent._client
        or agent._prefer_gigaam_stt()
        or agent._prefer_groq_stt()
        or agent._prefer_deepgram_stt()
    ):
        return (
            "Распознавание речи (STT) не настроено: скачай локальный GigaAM (бесплатно офлайн во вкладке «Голос») "
            "или добавь ключ Deepgram / Groq / Gemini во вкладке «Мозг»."
        )

    # Single-key mode (when Gemini STT is chosen): send audio directly in 1 round-trip
    dedicated_voice_key = agent._voice_client is not None and agent._voice_client is not agent._client
    if (
        not dedicated_voice_key
        and not agent._prefer_gigaam_stt()
        and not agent._prefer_groq_stt()
        and not agent._prefer_deepgram_stt()
        and agent._client is not None
        and (not local_clean or len(local_clean.split()) >= 4)
    ):
        vocab = _ag._build_stt_vocabulary()
        asst_name = get_assistant_name()
        direct_prompt = (
            f"Выполни голосовую команду пользователя из аудио. Частые термины/имена: {vocab}. "
            f"Игнорируй обращение '{asst_name}' в начале. "
            "Если на аудио нет команды к ассистенту (тишина/фон), ответь ровно словом EMPTY."
        )
        if on_transcript and local_clean:
            try:
                on_transcript(local_clean)
            except Exception:
                pass
        steps_limit = max_steps or get_max_steps()
        route_smart = agent._select_route_tier(local_clean) == "smart"
        if route_smart and max_steps is None:
            steps_limit = max(steps_limit, 12)
        set_latency_route(
            "audio_direct",
            model=str(getattr(agent, "last_used_model", "") or agent.model),
            reason="прямой аудио-запрос в Gemini (1 хоп, без отдельного STT)",
            turn_id=turn_id,
        )
        if local_clean:
            agent._current_user_text = local_clean
        try:
            with agent._lock:
                agent.history.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                            types.Part.from_text(text=direct_prompt),
                        ],
                    )
                )
                agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
                reply = agent._run_turn_loop(
                    on_step=on_step,
                    steps_limit=steps_limit,
                    prefer_smart=route_smart,
                    user_text=local_clean,
                )
                if reply.strip(" .!?").upper() == "EMPTY":
                    while agent.history and agent.history[-1].role == "model":
                        agent.history.pop()
                    if agent.history and agent.history[-1].role == "user":
                        agent.history.pop()
                    return ""
                agent._save_persisted_history()
            if local_clean:
                agent._maybe_extract_facts_async(local_clean)
            return reply
        finally:
            if own_turn:
                finish_latency_turn(
                    status="cancelled" if agent.is_cancelled else "ok",
                    model=str(getattr(agent, "last_used_model", "") or agent.model),
                    turn_id=turn_id,
                )

    text = agent.transcribe_audio(wav_bytes)
    if not text:
        if own_turn:
            finish_latency_turn(status="empty", turn_id=turn_id)
        return ""
    if on_transcript:
        try:
            on_transcript(text)
        except Exception:
            pass
    try:
        return agent.ask(text, on_step=on_step, max_steps=max_steps, on_sentence=on_sentence)
    finally:
        if own_turn:
            finish_latency_turn(
                status="cancelled" if agent.is_cancelled else "ok",
                model=str(getattr(agent, "last_used_model", "") or ""),
                turn_id=turn_id,
            )
