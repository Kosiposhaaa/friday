"""Groq LPU routing, text fallback, and compact 7-facade tool execution loop."""

from __future__ import annotations

import json
import time
from typing import Any

from friday.config import (
    get_assistant_gender,
    get_assistant_name,
    get_groq_api_key,
    get_groq_model,
    get_hybrid_primary,
    get_hybrid_secondary,
    get_hybrid_secondary_role,
    get_llm_provider,
    get_reply_style,
    get_ui_language,
)
from friday.core.agent_prompts import build_compact_tool_prompt
from friday.core.groq_client import build_openai_tools_schema, groq_chat_completion
from friday.core.recall import has_active_recall_cursor
from friday.core.text_utils import _TurnTruthTracker
from friday.core.tools_facade import get_active_facade_tools
from friday.core.web_booking_prompt import RESEARCH_SMART_MARKERS


def try_groq_text_fallback(
    agent: Any,
    user_text: str,
    system_prompt: str,
    on_step: Any = None,
) -> str | None:
    """Fast fallback to Groq when the Gemini key pool is exhausted."""
    if not get_groq_api_key() or not (user_text or "").strip():
        return None
    compact_sp = system_prompt
    if len(compact_sp) > 4000:
        try:
            compact_sp = agent._build_direct_system_prompt(want_smart=False)
        except Exception:
            compact_sp = build_compact_tool_prompt(agent, char_budget=3800)
        if len(compact_sp) > 4000:
            compact_sp = compact_sp[:4000]
    t0 = time.perf_counter()
    res = groq_chat_completion(
        messages=[
            {"role": "system", "content": compact_sp},
            {"role": "user", "content": user_text},
        ],
        model=get_groq_model(),
    )
    if not res.get("ok"):
        if on_step:
            try:
                on_step(
                    "groq_error",
                    {"model": get_groq_model(), "status_code": res.get("status_code")},
                    {"error": str(res.get("error") or "")[:140]},
                    round((time.perf_counter() - t0) * 1000, 1),
                )
            except Exception:
                pass
        return None
    text = str(res.get("content") or "").strip()
    if text:
        used_m = str(res.get("model") or get_groq_model())
        agent.last_used_model = f"groq:{used_m}"
        if on_step:
            try:
                on_step(
                    "groq_fallback",
                    {"model": used_m},
                    {"status": "ok"},
                    round((time.perf_counter() - t0) * 1000, 1),
                )
            except Exception:
                pass
        return text
    return None


def should_use_groq(agent: Any, user_text: str) -> bool:
    """Decide between fast Groq LPU execution and primary reasoning in hybrid/groq/gemini modes."""
    if agent._discussion_mode:
        return False
    if not get_groq_api_key():
        return False
    prov = get_llm_provider()
    if prov in {"gemini", "openai_compat"}:
        return False
    if prov == "groq":
        return True
    if prov == "hybrid":
        if get_hybrid_primary() == "groq":
            return True
        if get_hybrid_secondary() != "groq" or get_hybrid_secondary_role() != "fast_and_fallback":
            return False
    clean = (user_text or "").strip()
    if has_active_recall_cursor() and len(clean) <= 100:
        return False
    if getattr(agent, "_last_tool_domain", "") in {"ayugram", "browser"} and len(clean) <= 100:
        return False
    low = f" {clean.lower()} "
    gemini_priority_markers = (
        "запиш",
        "забронир",
        "заполн",
        "закаж",
        "оформ",
        "2гис",
        "дубльгис",
        "2gis",
        "барбер",
        "стрижк",
        "ватсап",
        "вотсап",
        "whatsapp",
        "форм",
        "анкет",
        "ближайш",
        "рядом",
        "напиши",
        "ответь",
        "отправ",
        "скинь",
        "смс",
        "сообщен",
        "письмо",
        "черновик",
        "аюграм",
        "ayugram",
        "телег",
        "телеграм",
        "тг ",
        "кто писал",
        "писал",
        "пишет",
        "переписк",
        "чат",
        "непрочитан",
        "посмотри на экран",
        "что на экране",
        "подсвети",
        "покажи где",
        "смотрел",
        "открывал",
        "видел",
        "читал",
        "помнишь",
        "вспомни",
        "не то",
        "не та",
        "не тот",
        "другую",
        "другой",
        "другое",
        "recall",
        "remember",
        "код",
        "скрипт",
        "разберись",
        "проанализируй",
        "объясни",
        "сравни",
        "переведи",
        "придумай",
        "расскаж",
        "html",
        "странич",
        "лендинг",
        "презентац",
        "оверлей",
        "инженер",
        "возможност",
        "фичи",
        "фичах",
        "capabilities",
        *RESEARCH_SMART_MARKERS,
    )
    if any(m in low for m in gemini_priority_markers):
        return False

    pc_action_markers = (
        "открой",
        "открыть",
        "закрой",
        "закрыть",
        "сверни",
        "свернуть",
        "разверни",
        "развернуть",
        "переключи",
        "перемести",
        "включи",
        "включить",
        "выключи",
        "выключить",
        "поставь",
        "убери",
        "удали",
        "очисти",
        "приглуши",
        "тише",
        "громче",
        "громкост",
        "звук",
        "пауз",
        "перемотай",
        "вкладк",
        "браузер",
        "окно",
        "окна",
        "окон",
        "скриншот",
        "файл",
        "папк",
        "загрузк",
        "рабочий стол",
        "таймер",
        "напомни",
        "напоминан",
        "буфер",
        "яркост",
        "раскладк",
        "корзин",
        "скопируй",
        "перенеси",
        "перемести",
        "переименуй",
        "удали ",
        "перезагрузи",
        "спящий",
        "блокируй",
        "порт ",
        "процесс",
        "спотифай",
        "spotify",
        "дискорд",
        "discord",
        "ютуб",
        "youtube",
    )
    return any(m in low for m in pc_action_markers)


def build_groq_system_prompt(agent: Any) -> str:
    """Compact budgeted prompt (~600 tokens) with live context, memory & all active tools inside Groq TPM limits."""
    return build_compact_tool_prompt(agent, char_budget=4200)


def _summarize_completed_steps_after_error(agent: Any) -> str | None:
    """Return a concise confirmation when tool steps already succeeded before a post-tool 429/HTTP error."""
    steps = list(getattr(agent, "_last_turn_steps", None) or [])
    if not steps:
        return None
    last = steps[-1] if isinstance(steps[-1], dict) else {}
    res = last.get("result") if isinstance(last.get("result"), dict) else {}
    status = str(res.get("status") or "").strip().lower()
    if "error" in res or status in {"error", "not_found", "fallback_needed", "needs_confirmation", "cancelled"}:
        return None
    tool = str(last.get("tool") or "").strip().lower()
    args = last.get("args") if isinstance(last.get("args"), dict) else {}
    act = str(args.get("action") or "").strip().lower()
    if tool == "browser" and act in {"open_url", "navigate", "open"}:
        return "Готово, открыла."
    if tool == "browser" and act in {"play_video", "play", "click", "click_text", "media_play", "site_play"}:
        return "Готово, включила."
    if status == "opened":
        return "Готово, открыла."
    return "Готово!"


def run_groq_tool_loop(
    agent: Any,
    user_text: str,
    system_prompt: str,
    on_step: Any,
    steps_limit: int,
) -> str | None:
    """Execute facade tool calling loop on Groq LPU; return None to fall back to Gemini."""
    import friday.core.agent as _ag

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    recent_texts: list[dict[str, str]] = []
    for item in agent.history[-16:]:
        role = "assistant" if item.role == "model" else "user"
        texts = [
            str(p.text).strip()
            for p in (item.parts or [])
            if getattr(p, "text", None) and not str(p.text).startswith("[старо")
        ]
        joined = " ".join(texts).strip()
        if joined:
            recent_texts.append({"role": role, "content": joined[:450]})
    messages.extend(recent_texts[-8:])
    messages.append({"role": "user", "content": user_text})

    active_names = {fn.__name__ for fn in get_active_facade_tools()}
    active_tools = [fn for fn in _ag.AGENT_TOOLS if fn.__name__ in active_names]
    tools_schema = build_openai_tools_schema(active_tools)
    max_iters = max(1, min(int(steps_limit), 12))
    truth = _TurnTruthTracker(user_text)
    agent._last_turn_steps = []

    for iter_idx in range(max_iters):
        if agent._cancel_event.is_set():
            return ""
        if iter_idx > 0 and len(messages) > 2:
            for m_idx in range(len(messages) - 2):
                m_item = messages[m_idx]
                if m_item.get("role") == "tool":
                    c_val = str(m_item.get("content") or "")
                    if len(c_val) > 280 and '"error"' not in c_val:
                        m_item["content"] = "[ok, свёрнуто]"

        t_llm = time.perf_counter()
        res = groq_chat_completion(messages, tools_schema=tools_schema, model=get_groq_model())
        if agent._cancel_event.is_set():
            return ""
        if not res.get("ok"):
            agent._last_provider_error = {
                "provider": "groq",
                "model": get_groq_model(),
                "status_code": res.get("status_code"),
                "error_kind": "quota" if res.get("status_code") == 429 else "http_error",
                "error": str(res.get("error") or ""),
            }
            if on_step:
                try:
                    on_step(
                        "groq_error",
                        {"model": str(res.get("model") or get_groq_model()), "status_code": res.get("status_code")},
                        {"error": str(res.get("error") or "")[:140]},
                        round((time.perf_counter() - t_llm) * 1000, 1),
                    )
                except Exception:
                    pass
            if truth.did_tool_call:
                done_reply = _summarize_completed_steps_after_error(agent)
                if done_reply:
                    return done_reply
            return None

        used_model = str(res.get("model") or get_groq_model())
        agent.last_used_model = f"groq:{used_model}"
        tool_calls = res.get("tool_calls") or []
        if not tool_calls:
            reply = (res.get("content") or "").strip()
            if not reply:
                return None
            if not truth.did_tool_call and len(reply) <= 100:
                clean_claim = reply.rstrip(" .!?,:;").lower()
                fake_claim_stems = (
                    "готово",
                    "включ",
                    "выключ",
                    "откры",
                    "закры",
                    "сдела",
                    "выполн",
                    "запуст",
                    "постав",
                    "убрал",
                    "убран",
                    "переключ",
                    "сверну",
                    "разверну",
                    "созда",
                    "скопир",
                    "перемест",
                    "перенес",
                    "переименов",
                    "удал",
                    "запис",
                    "запомн",
                    "забуд",
                    "сохран",
                    "отправ",
                    "очист",
                    "почист",
                    "исправ",
                    "напис",
                    "установ",
                    "перезапус",
                    "ок",
                    "окей",
                )
                first_tok = clean_claim.split()[0].rstrip(",.!?:;") if clean_claim.split() else ""
                if any(
                    first_tok == c or (len(c) >= 4 and first_tok.startswith(c))
                    for c in fake_claim_stems
                ):
                    return None
            verdict, msg = truth.evaluate_reply(reply)
            if verdict == "nudge":
                messages.append({"role": "user", "content": msg})
                continue
            return msg

        messages.append(
            {
                "role": "assistant",
                "content": res.get("content") or None,
                "tool_calls": tool_calls,
            }
        )

        for idx, tc in enumerate(tool_calls):
            fn_meta = tc.get("function") if isinstance(tc, dict) else None
            fn_name = str((fn_meta or {}).get("name") or "")
            raw_args = (fn_meta or {}).get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(args, dict):
                    args = {}
            except Exception:
                args = {}

            if agent._cancel_event.is_set():
                return ""
            fn = agent._tool_map.get(fn_name)
            t0 = time.perf_counter()
            if fn is None:
                tool_res: dict[str, Any] = {"error": f"Unknown tool: {fn_name}"}
            else:
                try:
                    raw_res = fn(**args)
                    tool_res = raw_res if isinstance(raw_res, dict) else {"result": raw_res}
                except Exception as exc:
                    tool_res = {"error": f"{type(exc).__name__}: {exc}"}
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            agent._last_turn_steps.append(
                {
                    "tool": fn_name,
                    "args": dict(args),
                    "result": {k: v for k, v in tool_res.items() if k != "_image_jpeg"} if isinstance(tool_res, dict) else tool_res,
                }
            )
            truth.record(fn_name, args, tool_res)
            agent._record_action_note(fn_name, args, tool_res)

            if isinstance(tool_res, dict) and "_image_jpeg" in tool_res:
                tool_res.pop("_image_jpeg", None)
                agent._last_provider_error = {
                    "provider": "groq",
                    "model": get_groq_model(),
                    "error_kind": "vision_unsupported",
                    "error": "Groq tool loop cannot process screenshots.",
                }
                return None

            if on_step:
                try:
                    on_step(fn_name, args, tool_res, elapsed_ms)
                except Exception:
                    pass

            serialized = json.dumps(tool_res, ensure_ascii=False)
            if len(serialized) > 2800:
                serialized = serialized[:2780] + "...\"}"
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or f"call_{idx}"),
                    "content": serialized,
                }
            )

    return None
