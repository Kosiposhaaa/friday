"""Low-latency Telegram VoIP phone call conversationalist & outbound mission negotiator."""

from __future__ import annotations

import re
import time
from typing import Any

from google.genai import types

from friday.config import (
    get_assistant_name,
    get_groq_api_key,
    get_groq_model,
    get_llm_provider,
    is_openai_compat_configured,
)
from friday.core.groq_client import groq_chat_completion
from friday.logger import log_event


def is_call_tool_command(user_text: str) -> bool:
    """Return True if an in-call utterance requests a PC, Telegram, browser, media, or web action."""
    low = f" {(user_text or '').strip().lower()} "
    if not low.strip():
        return False
    if re.search(
        r"(?:откро[йю]|закро[йю]|включ[иу]|выключ[иу]|постав[ьи]|убер[иу]|запуст[иу]|"
        r"таймер|напомн[иь]|напиш[иу]|отправ[ьи]|скин[ьи]|перешл[иь]|прочита[йю]|непрочитан|"
        r"кто\s+писал|что\s+писал|писал[аи]?\s+мне|погугл[иь]|загугл[иь]|найди\s+в\s+инет|"
        r"свеж\w*\s+новост|погод|курс\w*|доллар\w*|евро|биткоин\w*|крипт\w*|сколько\s+стоит|"
        r"громк|погромче|потише|пауз|дальше|следующ|предыдущ|"
        r"перемота|сери[яюи]|сезон|спотифай|spotify|браузер|вкладк|скрин|экран|"
        r"запомн[иь]|удали|черновик|перезагруз|батаре|заряд|вайфай|wi[\s-]?fi|блютуз|"
        r"автоответчик|vscode|порт\s+\d+|файл|папк|буфер\s+обмен|сколько\s+времен|который\s+час)",
        low,
    ):
        return True
    return False


def ask_call(
    agent: Any,
    user_text: str,
    on_step: Any = None,
) -> str:
    """Low-latency phone call conversationalist (Groq LPU primary for chat, full ask() for commands)."""
    import friday.core.agent as _ag

    agent.clear_cancel()
    clean = (user_text or "").strip()
    if not clean:
        return ""
    if is_call_tool_command(clean):
        return agent.ask(clean, on_step=on_step)

    asst = get_assistant_name()
    uname = _ag.get_user_name()
    now_local = _ag._format_ru_datetime_now()
    profile_txt = ""
    try:
        profile_txt = (_ag.load_profile_md() or "").strip()[:1200]
    except Exception:
        profile_txt = ""
    mem_txt = ""
    try:
        mem_txt = (_ag.format_memories_for_prompt() or "").strip()[:1000]
    except Exception:
        mem_txt = ""

    chat_partner = f"с {uname} (зови {uname})" if uname else "с пользователем"
    sys_prompt = (
        f"Ты — {asst}, умная, живая, остроумная девушка-собеседница, и сейчас ты болтаешь {chat_partner} по телефону.\n"
        "Стиль речи:\n"
        "- Говори о себе СТРОГО в женском роде («поняла», «сделала», «готова», «рада», «сама», «ошиблась», «думаю», «была»). НИКОГДА не говори о себе в мужском роде («понял», «сделал», «готов», «рад», «сам», «ошибся»). На «ты», тепло, живо, с лёгкой иронией.\n"
        "- Вы разговариваете ГОЛОСОМ по телефону — никогда не говори «допиши» или «напиши», говори «договори» или «скажи».\n"
        "- Отвечай как живой близкий человек по телефону: 1–3 короткие, ёмкие, живые фразы, сразу в тему разговора — можешь пошутить, подколоть по-доброму или задать уместный встречный вопрос.\n"
        "- НИКОГДА не используй канцеляризмы и шаблоны ассистента («жду твоих задач», «чем могу помочь», «могу предложить», «готова выполнить команду»).\n"
        "- НИКОГДА не перечисляй наугад игры, сайты или каналы из памяти (CS2, Spotify и т.п.), если пользователь сам о них сейчас не спросил.\n"
        "- Без списков, маркдауна, кавычек и эмодзи — текст пойдёт сразу в живую озвучку.\n"
        f"Сейчас: {now_local}."
    )
    if profile_txt:
        sys_prompt += f"\n\nКоротко о пользователе:\n{profile_txt}"
    if mem_txt:
        sys_prompt += f"\n{mem_txt}"

    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt[:3200]}]
    hist_texts: list[dict[str, str]] = []
    with agent._lock:
        for item in agent.history[-20:]:
            if item.role not in {"user", "model"} or not item.parts:
                continue
            texts = [
                str(p.text).strip()
                for p in item.parts
                if getattr(p, "text", None) and not str(p.text).startswith("[старо")
            ]
            joined = " ".join(texts).strip()
            if joined:
                role = "assistant" if item.role == "model" else "user"
                hist_texts.append({"role": role, "content": joined[:350]})
    messages.extend(hist_texts[-10:])
    messages.append({"role": "user", "content": clean})

    reply = ""
    if get_groq_api_key():
        res = groq_chat_completion(
            messages,
            model=get_groq_model(),
            temperature=0.72,
            max_tokens=220,
        )
        if res.get("ok"):
            reply = str(res.get("content") or "").strip()
            used_m = str(res.get("model") or get_groq_model())
            agent.last_used_model = f"groq:{used_m}"

    if not reply and agent._client is not None:
        contents = [
            types.Content(
                role="model" if m["role"] == "assistant" else "user",
                parts=[types.Part.from_text(text=m["content"])],
            )
            for m in messages[1:]
        ]
        try:
            resp = agent._generate_with_fallback(
                config=types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    temperature=0.72,
                ),
                on_step=on_step,
                prefer_smart=False,
                contents=contents,
            )
            reply = (resp.text or "").strip()
        except Exception as exc:
            log_event("WARN", f"ask_call_gemini_fallback: {exc}")

    if not reply:
        return agent.ask(clean, on_step=on_step)

    reply = _ag._enforce_female_first_person(reply)
    with agent._lock:
        agent.history.append(
            types.Content(role="user", parts=[types.Part.from_text(text=clean)])
        )
        agent.history.append(
            types.Content(role="model", parts=[types.Part.from_text(text=reply)])
        )
        agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
        agent._save_persisted_history()
    agent._maybe_extract_facts_async(clean)
    return reply


def build_call_mission_context(
    contact: str,
    mission: str,
    owner_name: str = "",
    opening_text: str = "",
) -> dict[str, Any]:
    """Create state dictionary for an autonomous outbound 'call & negotiate' mission."""
    clean_contact = (contact or "").strip()
    clean_mission = " ".join((mission or "").split()).strip()
    owner = (owner_name or "").strip()
    asst = get_assistant_name()
    default_opening = (
        f"Здравствуйте! Я {asst}, голосовой ассистент"
        + (f" {owner}" if owner else "")
        + f". Подскажите, пожалуйста: {clean_mission}"
    )
    first_phrase = (opening_text or "").strip() or default_opening[:220]
    transcript: list[dict[str, str]] = [
        {"role": "assistant", "text": first_phrase},
    ]
    return {
        "contact": clean_contact,
        "mission": clean_mission,
        "owner_name": owner,
        "opening_text": first_phrase,
        "transcript": transcript,
        "turns": 0,
        "max_turns": 10,
        "started_at": time.time(),
        "finalized": False,
        "summary": "",
    }


def _call_fastest_llm(
    agent: Any,
    messages: list[dict[str, Any]],
    *,
    sys_prompt: str,
    max_tokens: int = 220,
    temperature: float = 0.45,
) -> str:
    if get_llm_provider() == "openai_compat" and is_openai_compat_configured():
        try:
            from friday.core.openai_compat import openai_compat_chat_completion

            res = openai_compat_chat_completion(
                messages,
                tools=None,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if res.get("ok") and str(res.get("content") or "").strip():
                return str(res["content"]).strip()
        except Exception:
            pass

    if get_groq_api_key():
        res = groq_chat_completion(
            messages,
            model=get_groq_model(),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if res.get("ok") and str(res.get("content") or "").strip():
            return str(res["content"]).strip()

    if is_openai_compat_configured():
        try:
            from friday.core.openai_compat import openai_compat_chat_completion

            res = openai_compat_chat_completion(
                messages,
                tools=None,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            if res.get("ok") and str(res.get("content") or "").strip():
                return str(res["content"]).strip()
        except Exception:
            pass

    client = getattr(agent, "_client", None) if agent is not None else None
    if client is not None and hasattr(agent, "_generate_with_fallback"):
        contents = [
            types.Content(
                role="model" if m["role"] == "assistant" else "user",
                parts=[types.Part.from_text(text=str(m["content"]))],
            )
            for m in messages
            if m["role"] != "system"
        ]
        try:
            resp = agent._generate_with_fallback(
                config=types.GenerateContentConfig(
                    system_instruction=sys_prompt,
                    temperature=temperature,
                ),
                prefer_smart=False,
                contents=contents,
            )
            return (resp.text or "").strip()
        except Exception as exc:
            log_event("WARN", f"mission_call_gemini: {exc}")
    return ""


def ask_call_mission(
    agent: Any,
    mission_ctx: dict[str, Any],
    heard_text: str,
) -> tuple[str, bool]:
    """Generate the next concise phone turn for an outbound mission; return (reply, should_hangup)."""
    import friday.core.agent as _ag

    clean_heard = " ".join((heard_text or "").split()).strip()
    transcript = mission_ctx.setdefault("transcript", [])
    if clean_heard:
        transcript.append({"role": "remote", "text": clean_heard})
    mission_ctx["turns"] = int(mission_ctx.get("turns") or 0) + 1

    asst = get_assistant_name()
    owner = str(mission_ctx.get("owner_name") or "").strip()
    mission = str(mission_ctx.get("mission") or "").strip()
    contact = str(mission_ctx.get("contact") or "").strip()

    sys_prompt = (
        f"Ты — {asst}, голосовой ассистент"
        + (f" {owner}" if owner else "")
        + ". Ты звонишь по телефону собеседнику"
        + (f" ({contact})" if contact else "")
        + f" со следующей миссией:\n«{mission}»\n\n"
        "Правила телефонного диалога:\n"
        "- Говори вежливо, живо и кратко (1–2 коротких предложения без маркдауна и скобок).\n"
        "- Уточняй конкретные детали по миссии (свободное время, цена, условия, подтверждение).\n"
        "- НЕ выдумывай факты или договорённости, которых не было в задании.\n"
        "- Когда цель полностью выполнена, договорённость подтверждена или собеседник отказал / попрощался — "
        "скажи короткое прощание и добавь в самый конец маркер [END_CALL]."
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
    for item in transcript[-12:]:
        role = "assistant" if item.get("role") == "assistant" else "user"
        txt = str(item.get("text") or "").strip()
        if txt:
            messages.append({"role": role, "content": txt})

    raw_reply = _call_fastest_llm(agent, messages, sys_prompt=sys_prompt, max_tokens=180, temperature=0.45)
    should_hangup = "[END_CALL]" in raw_reply.upper() or int(mission_ctx.get("turns") or 0) >= int(
        mission_ctx.get("max_turns") or 10
    )
    clean_reply = re.sub(r"\[END_CALL\]", "", raw_reply, flags=re.IGNORECASE).strip()
    if not clean_reply:
        clean_reply = "Хорошо, поняла, спасибо! Всего доброго." if should_hangup else "Уточните, пожалуйста, чуть подробнее?"
    clean_reply = _ag._enforce_female_first_person(clean_reply)
    transcript.append({"role": "assistant", "text": clean_reply})
    return clean_reply, should_hangup


def summarize_call_mission(agent: Any, mission_ctx: dict[str, Any]) -> str:
    """Summarize an outbound mission call into a concise Russian report for Telegram/Island."""
    contact = str(mission_ctx.get("contact") or "Контакт").strip()
    mission = str(mission_ctx.get("mission") or "").strip()
    transcript = mission_ctx.get("transcript") or []
    remote_lines = [str(it.get("text") or "").strip() for it in transcript if it.get("role") == "remote" and it.get("text")]

    if not remote_lines:
        return f"Звонок контакту {contact} по задаче «{mission[:80]}» завершился без ответа собеседника."

    dialog_txt = "\n".join(
        f"{'Пятница' if it.get('role') == 'assistant' else contact}: {str(it.get('text') or '').strip()}"
        for it in transcript[-16:]
        if str(it.get("text") or "").strip()
    )
    sys_prompt = (
        "Сделай короткую чёткую сводку телефонного разговора на русском (2–4 строки): "
        "удалось ли договориться, конкретные время/цена/детали и следующий шаг. Без воды."
    )
    user_prompt = f"Контакт: {contact}\nМиссия: {mission}\n\nДиалог:\n{dialog_txt}"
    summary = _call_fastest_llm(
        agent,
        [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt}],
        sys_prompt=sys_prompt,
        max_tokens=260,
        temperature=0.2,
    )
    if summary:
        return summary
    return f"Итог звонка с {contact}: {'; '.join(remote_lines[-2:])[:220]}"

