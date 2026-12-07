"""Main turn orchestration loop, tool execution, AyuGram polishing & route dispatch for FridayAgent."""

from __future__ import annotations

import concurrent.futures
import os
import re
import time
from typing import Any
from collections.abc import Callable

from google.genai import types


def format_provider_error(agent: Any, provider: str) -> str:
    """Build an honest provider-specific error message (never blames Gemini when Groq/compat failed)."""
    import friday.core.agent as _ag

    err = getattr(agent, "_last_provider_error", None) or {}
    prov = (provider or err.get("provider") or _ag.get_llm_provider() or "").strip().lower()
    kind = str(err.get("error_kind") or "")
    raw = str(err.get("error") or "").strip()[:160]

    if prov == "openai_compat":
        mdl = str(err.get("model") or _ag.get_openai_compat_model() or "model")
        base_url = str(err.get("base_url") or _ag.get_openai_compat_base_url() or "")
        is_loc = _ag.is_local_url(base_url) if hasattr(_ag, "is_local_url") else (":11434" in base_url or "127.0.0.1" in base_url or "localhost" in base_url)
        if kind == "connect_error":
            if is_loc:
                return f"Не удалось подключиться к локальному серверу ({base_url}). Проверь, что Ollama или LM Studio запущен."
            return f"Не удалось подключиться к провайдеру ({base_url}). Проверь интернет или режим сети/прокси во вкладке «Мозг»."
        if kind == "model_not_found":
            return f"Модель «{mdl}» не найдена на сервере ({base_url}). Проверь название модели или выполни `ollama pull {mdl}`."
        if kind == "timeout":
            return f"Модель «{mdl}» не успела ответить вовремя (возможно, сейчас загружается в память или слишком тяжёлая)."
        if kind == "auth":
            st = err.get("status_code") or 401
            return f"Провайдер ({base_url}) отклонил API-ключ (HTTP {st}). Проверь ключ во вкладке «Мозг»."
        if kind == "quota":
            return f"Провайдер ({base_url}) ограничил запросы (HTTP 429). Подожди немного или выбери другую модель."
        if kind == "vision_unsupported":
            return f"Модель «{mdl}» не поддерживает анализ изображений (Vision). Выбери VL-модель (например `qwen2.5vl`) или Gemini."
        if kind == "empty_reply":
            hint = " (лимит токенов ушёл в размышления `<think>`)" if err.get("had_thinking_only") else ""
            return f"Модель «{mdl}» вернула пустой ответ{hint}. Попробуй переформулировать запрос или выбрать другую модель."
        if not _ag.is_openai_compat_configured():
            return "Провайдер OpenAI-compat ещё не настроен — укажи Base URL и модель во вкладке «Мозг»."
        return f"Ошибка провайдера OpenAI-compat ({mdl}): {raw or 'нет ответа'}."

    if prov == "groq":
        if kind == "vision_unsupported":
            return "Groq не поддерживает скриншоты в этой цепочке — для экранных задач включи режим «Гибрид (Groq + Gemini)» во вкладке «Мозг»."
        if not _ag.get_groq_api_key():
            return "API-ключ Groq не задан. Добавь GROQ_API_KEY во вкладке «Мозг»."
        return f"Groq не смог обработать запрос ({raw or 'проверь ключ Groq, интернет или прокси во вкладке «Мозг»'})."

    return (
        "API-ключ Gemini ещё не задан. Вставь ключ через `/key ВАШ_КЛЮЧ` "
        "(бесплатно можно взять на https://aistudio.google.com/apikey) "
        "или настрой OpenRouter / DeepSeek / Ollama во вкладке «Мозг»."
    )


def maybe_polish_ayugram_text(
    agent: Any,
    fn_name: str,
    args: dict[str, Any],
    user_text: str,
) -> dict[str, Any]:
    """Use SMART_MODELS to compose natural Telegram messages without slowing other tools."""
    import friday.core.agent as _ag

    if fn_name != "ayugram" or agent._client is None:
        return args
    act = str(args.get("action") or "").strip().lower()
    if act not in {"draft", "send"} or bool(args.get("confirmed")):
        return args
    raw_text = str(args.get("text") or "").strip()
    if len(raw_text.split()) < 3:
        return args
    low_req = (user_text or "").lower()
    if any(tag in low_req for tag in ("слово в слово", "дословно", "ровно так")) or f'"{raw_text.lower()}"' in low_req:
        return args

    contact = str(args.get("contact") or "").strip()
    profile_txt = ""
    try:
        profile_txt = (_ag.load_profile_md() or "").strip()[:1800]
    except Exception:
        profile_txt = ""
    uname = _ag.get_user_name()
    who_ref = f"пользователю ({uname})" if uname else "пользователю"
    sys_prompt = (
        f"Ты помогаешь {who_ref} написать короткое естественное сообщение в Telegram от его/её лица. "
        "Учитывай характер отношений с получателем, если он описан в профиле ниже. "
        "Верни ТОЛЬКО готовый текст сообщения (1–2 живых предложения без кавычек, без префиксов и без пояснений), сохранив исходный смысл."
    )
    if profile_txt:
        sys_prompt += f"\n\nПрофиль пользователя:\n{profile_txt}"
    compose_prompt = (
        f"Получатель: {contact or 'собеседник'}\n"
        f"Исходная просьба пользователя: {(user_text or '')[:300]}\n"
        f"Черновой смысл сообщения: {raw_text}\n\n"
        "Сформулируй естественный текст сообщения для отправки:"
    )
    try:
        resp = agent._generate_with_fallback(
            config=types.GenerateContentConfig(
                system_instruction=sys_prompt,
                temperature=0.6,
            ),
            prefer_smart=True,
            contents=[
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=compose_prompt)],
                )
            ],
        )
        polished = (resp.text or "").strip().strip('«»"\'')
        if polished and len(polished) <= max(240, len(raw_text) * 4):
            updated = dict(args)
            updated["text"] = polished
            return updated
    except Exception as exc:
        _ag.log_event("WARN", f"ayugram_smart_polish: {exc}")
    return args


_LEAF_BLOCK_WORDS = (
    " и ",
    " потом ",
    " затем ",
    " после ",
    " прочитай",
    " прочти",
    " скажи",
    " найди",
    " кликни",
    " нажми",
    " напиши",
    " отправь",
    "?",
)


def _maybe_instant_leaf_reply(
    call_specs: list[tuple[str, dict[str, Any]]],
    executed: list[tuple[dict[str, Any], float]],
    user_text: str,
    step_idx: int,
) -> str | None:
    """Return immediate confirmation for a simple 1-shot tab switch/close without a 2nd LLM turn."""
    if step_idx != 0 or len(call_specs) != 1:
        return None
    fn_name, args = call_specs[0]
    res, _ = executed[0]
    if not isinstance(res, dict) or "error" in res:
        return None
    low = f" {(user_text or '').strip().lower()} "
    if len(low.split()) > 8 or any(w in low for w in _LEAF_BLOCK_WORDS):
        return None
    if fn_name == "browser":
        act = str(args.get("action") or "").strip().lower()
        st = str(res.get("status") or "").strip().lower()
        if act == "switch_tab" and st == "switched":
            return "Переключила."
        if act == "close_tab" and st in {"ok", "closed"}:
            return "Закрыла вкладку."
    return None


def run_turn_loop(
    agent: Any,
    on_step: Any,
    steps_limit: int,
    prefer_smart: bool = False,
    user_text: str = "",
) -> str:
    """Execute Gemini function-calling loop with truth-tracking & Vision screenshot attachment."""
    import friday.core.agent as _ag

    config = agent.build_config()
    consecutive_scans = 0
    consecutive_errors = 0
    escalated_smart = bool(prefer_smart)
    truth = _ag._TurnTruthTracker(user_text)
    turn_used_browser = bool(getattr(agent, "_last_tool_domain", "") == "browser")
    agent._last_turn_steps = []

    for _step in range(steps_limit):
        if agent._cancel_event.is_set():
            return ""
        if _step > 0:
            agent._compact_history(keep_recent=2)
        try:
            t_llm = time.perf_counter()
            response = agent._generate_with_fallback(
                config=config,
                on_step=on_step,
                prefer_smart=escalated_smart,
            )
            _ag.record_latency_stage(
                "llm",
                (time.perf_counter() - t_llm) * 1000.0,
                label=str(getattr(agent, "last_used_model", "") or agent.model),
                detail=f"step {_step + 1}",
            )
        except Exception:
            if agent.history and agent.history[-1].role == "user":
                agent.history.pop()
            raise
        if agent._cancel_event.is_set():
            return ""

        candidate = response.candidates[0] if response.candidates else None
        if candidate and candidate.content:
            agent.history.append(candidate.content)

        function_calls = list(response.function_calls or [])
        if not function_calls:
            reply = (response.text or "").strip() or "Готово."
            if _ag.has_repetition_loop(reply):
                if candidate and candidate.content and agent.history and agent.history[-1] is candidate.content:
                    agent.history.pop()
                if not escalated_smart:
                    escalated_smart = True
                    continue
                return "Сбой генерации ответа (зацикливание модели). Повтори запрос, пожалуйста."
            verdict, msg = truth.evaluate_reply(reply)
            if verdict == "nudge":
                agent.history.append(types.Content(role="user", parts=[types.Part.from_text(text=msg)]))
                continue
            return msg

        call_specs = [(fc.name or "", dict(fc.args or {})) for fc in function_calls]
        all_readonly = len(call_specs) > 1 and all(
            str(args.get("action") or "").strip().lower() in _ag._READ_ONLY_ACTIONS
            for _, args in call_specs
        )
        all_non_ui = len(call_specs) > 1 and all(fn_name not in _ag._UI_TOOL_NAMES for fn_name, _ in call_specs)

        def _exec_one(fn_name: str, args: dict[str, Any]) -> tuple[dict[str, Any], float]:
            if agent._cancel_event.is_set():
                return {"status": "cancelled", "error": "Отменено пользователем."}, 0.0
            if (
                turn_used_browser
                and fn_name == "desktop_ui"
                and str(args.get("action") or "").strip().lower() in {"click_coords", "click_xy", "click"}
            ):
                return {
                    "error": (
                        "ЗАПРЕЩЕНО кликать по сайтам в браузере через desktop_ui(click_coords) — "
                        "на масштабе 125% экранные координаты не совпадают со скриншотом вкладки. "
                        "Используй browser(action='click_text', query='...') или browser(action='click_point', text='x,y') в координатах 0..1000!"
                    )
                }, 0.0
            fn = agent._tool_map.get(fn_name)
            t0 = time.perf_counter()
            if fn is None:
                res: dict[str, Any] = {"error": f"Unknown tool: {fn_name}"}
            else:
                try:
                    call_args = agent._maybe_polish_ayugram_text(fn_name, args, user_text)
                    raw_res = fn(**call_args)
                    res = raw_res if isinstance(raw_res, dict) else {"result": raw_res}
                except Exception as exc:
                    res = {"error": f"{type(exc).__name__}: {exc}"}
            return res, round((time.perf_counter() - t0) * 1000, 1)

        if all_readonly or all_non_ui:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(call_specs))) as pool:
                futures = [pool.submit(_exec_one, fn_name, args) for fn_name, args in call_specs]
                executed = [fut.result() for fut in futures]
        else:
            executed = [_exec_one(fn_name, args) for fn_name, args in call_specs]

        if agent._cancel_event.is_set():
            return ""

        response_parts: list[types.Part] = []
        extra_image_parts: list[types.Part] = []
        prev_domain = getattr(agent, "_last_tool_domain", "")
        for (fn_name, args), (result, elapsed_ms) in zip(call_specs, executed, strict=True):
            if fn_name == "browser":
                turn_used_browser = True
            res_dict = result if isinstance(result, dict) else {}
            _ag.record_latency_tool(
                fn_name,
                elapsed_ms,
                ok=("error" not in res_dict),
                detail=str(args.get("action") or ""),
            )
            agent._last_turn_steps.append(
                {
                    "tool": fn_name,
                    "args": dict(args),
                    "result": {k: v for k, v in res_dict.items() if k != "_image_jpeg"},
                }
            )
            truth.record(fn_name, args, res_dict)
            agent._record_action_note(fn_name, args, res_dict)
            if (
                prev_domain == "browser"
                and fn_name == "desktop_ui"
                and str(args.get("action") or "").strip().lower() in {"click_coords", "click_xy", "click"}
                and isinstance(result, dict)
                and "error" not in result
            ):
                result["warning"] = (
                    "СТОП: НЕ кликай по сайтам в браузере через desktop_ui — координаты экрана не совпадают "
                    "со скриншотом вкладки! Используй browser(action='click_text', query='...') или browser(action='click_point', text='x,y')."
                )
            is_scan = (fn_name == "browser" and args.get("action") == "scan_page") or (
                fn_name == "desktop_ui" and args.get("action") == "scan"
            )
            if is_scan:
                consecutive_scans += 1
            else:
                consecutive_scans = 0

            if isinstance(result, dict) and ("error" in result or result.get("status") in {"not_found", "launch_error"}):
                consecutive_errors += 1
            else:
                consecutive_errors = 0

            if not escalated_smart and (consecutive_errors >= 2 or consecutive_scans >= 3):
                escalated_smart = True

            if isinstance(result, dict) and "_image_jpeg" in result:
                img_bytes = result.pop("_image_jpeg")
                if isinstance(img_bytes, (bytes, bytearray)) and img_bytes:
                    extra_image_parts.append(
                        types.Part.from_bytes(data=bytes(img_bytes), mime_type="image/jpeg")
                    )

            if consecutive_scans >= 3 and isinstance(result, dict):
                result["loop_warning"] = (
                    "Ты уже просканировал этот экран 3 раза подряд без действий. "
                    "НЕ сканируй повторно впустую — либо вызови `desktop_ui(action='look_at_screen')` "
                    "чтобы увидеть окно глазами, либо кликни/введи в найденный элемент, либо честно объясни пользователю."
                )

            if on_step:
                try:
                    on_step(fn_name, args, result, elapsed_ms)
                except Exception:
                    pass

            response_parts.append(
                types.Part.from_function_response(name=fn_name, response=result)
            )

        response_parts.extend(extra_image_parts)
        agent.history.append(types.Content(role="user", parts=response_parts))
        leaf_reply = _maybe_instant_leaf_reply(call_specs, executed, user_text, _step)
        if leaf_reply is not None:
            agent.history.append(types.Content(role="model", parts=[types.Part.from_text(text=leaf_reply)]))
            return leaf_reply

    return f"Достигнут лимит шагов за один запрос ({steps_limit}). Подскажи, на чём продолжить!"


def _append_history_pair(agent: Any, user_text: str, reply_text: str) -> None:
    import friday.core.agent as _ag

    with agent._lock:
        agent.history.append(types.Content(role="user", parts=[types.Part.from_text(text=user_text)]))
        agent.history.append(types.Content(role="model", parts=[types.Part.from_text(text=reply_text)]))
        agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
        agent._save_persisted_history()


def ask_impl(
    agent: Any,
    user_text: str,
    on_step: Any = None,
    max_steps: int | None = None,
    on_sentence: Callable[[str], None] | None = None,
    images: list[tuple[bytes, str]] | None = None,
    turn_id: str = "",
) -> str:
    """Full turn routing pipeline: Vision -> discussion mode -> fast-path -> shortcuts -> direct -> LLM tool loop."""
    import friday.core.agent as _ag

    agent._last_turn_steps = []
    agent._last_provider_error = None
    if images:
        _ag.set_latency_route(
            "vision",
            model=str(getattr(agent, "last_used_model", "") or agent.model),
            reason="анализ вложенного изображения (Vision)",
            turn_id=turn_id,
        )
        return agent._ask_with_images(user_text, images, on_step=on_step)

    low_clean = re.sub(r"^(?:пятница|пятничка|friday)[,\s]+", "", (user_text or "").strip().lower()).strip(" .,!?")
    if agent._discussion_mode and re.fullmatch(
        r"(?:выйди\s+из\s+режим\w*(?:\s+обсуждени\w*)?|обычн\w+\s+режим|хватит\s+обсуждать|закончили(?:\s+обсуждени\w*)?|спасибо[,\s]+вс[её])",
        low_clean,
    ):
        agent._discussion_mode = False
        _ag.set_latency_route("fast_path", model="local", reason="выход из режима обсуждения (0 токенов)", turn_id=turn_id)
        return "Вышла из режима обсуждения, вернулась в быстрый режим."

    disc_m = re.fullmatch(
        r"(?:давай\s+подумаем|включи\s+режим\s+обсуждения|режим\s+обсуждения|давай\s+обсудим(?:\s+(.+))?|поболтаем(?:\s+о\s+(.+))?)",
        low_clean,
    )
    if disc_m:
        agent._discussion_mode = True
        tail_topic = (disc_m.group(1) or disc_m.group(2) or "").strip()
        if not tail_topic:
            _ag.set_latency_route("fast_path", model="local", reason="включён режим обсуждения (0 токенов)", turn_id=turn_id)
            return "Режим обсуждения включён — слушаю, что будем разбирать?"

    t_fast = time.perf_counter()
    fast_reply = _ag.try_fast_route(user_text, on_step=on_step)
    if agent._cancel_event.is_set():
        return ""
    if fast_reply is not None:
        _ag.record_latency_stage(
            "router",
            (time.perf_counter() - t_fast) * 1000.0,
            label="fast_router",
            detail="zero-LLM",
            turn_id=turn_id,
        )
        _ag.set_latency_route(
            "fast_path",
            model="local",
            reason="локальный fast-path (0 токенов)",
            turn_id=turn_id,
        )
        agent.last_used_model = "local"
        fast_reply = _ag.enforce_assistant_gender(fast_reply)
        _append_history_pair(agent, user_text, fast_reply)
        agent._archive_completed_turn(user_text, fast_reply, source="fast")
        return fast_reply

    sug_reply = agent._try_reply_suggestion_shortcut(low_clean)
    if sug_reply is not None:
        _append_history_pair(agent, user_text, sug_reply)
        return sug_reply

    instant_reply = agent._try_instant_screen_or_selection(user_text, on_step=on_step)
    if instant_reply is not None:
        _append_history_pair(agent, user_text, instant_reply)
        return instant_reply

    direct_reply = agent._try_direct_knowledge_answer(
        user_text,
        on_step=on_step,
        on_sentence=on_sentence,
    )
    if agent._cancel_event.is_set():
        return ""
    if direct_reply is not None:
        want_smart_d = bool(agent._discussion_mode or agent._select_route_tier(user_text) == "smart")
        if agent._discussion_mode:
            d_reason = "режим обсуждения (smart tier, без инструментов)"
        elif want_smart_d:
            d_reason = "сложный аналитический вопрос (smart tier, без инструментов)"
        else:
            d_reason = "общий вопрос без инструментов (fast tier)"
        _ag.set_latency_route(
            "direct_chat",
            model=str(getattr(agent, "last_used_model", "") or agent.model),
            reason=d_reason,
            turn_id=turn_id,
        )
        _ag.log_event("ROUTE", "direct_chat", chars=len(user_text))
        _append_history_pair(agent, user_text, direct_reply)
        agent._archive_completed_turn(user_text, direct_reply, source="direct")
        agent._maybe_extract_facts_async(user_text)
        return direct_reply

    steps_limit = max_steps or _ag.get_max_steps()
    prov = _ag.get_llm_provider()

    def _run_compat_tools() -> str | None:
        if not _ag.is_openai_compat_configured():
            return None
        _ag.log_event("ROUTE", "openai_compat_tools", chars=len(user_text))
        _ag.set_latency_route(
            "openai_compat",
            model=_ag.get_openai_compat_model(),
            reason="активен провайдер OpenAI-compat",
            turn_id=turn_id,
        )
        sys_prompt_c = str(agent.build_config().system_instruction or "")
        compat_reply = _ag.run_openai_compat_tool_loop(
            agent,
            user_text=user_text,
            system_prompt=sys_prompt_c,
            on_step=on_step,
            steps_limit=steps_limit,
        )
        if agent._cancel_event.is_set():
            return ""
        if compat_reply is not None and (compat_reply or "").strip():
            compat_reply = _ag.enforce_assistant_gender(compat_reply)
            _append_history_pair(agent, user_text, compat_reply)
            agent._archive_completed_turn(user_text, compat_reply, source="openai_compat")
            agent._maybe_extract_facts_async(user_text)
            _ag.maybe_learn_skill_async(
                agent,
                user_text,
                agent._last_turn_steps,
                compat_reply,
                on_learned=agent._on_skill_learned,
            )
            return compat_reply
        return "" if agent._cancel_event.is_set() else None

    def _run_groq_tools() -> str | None:
        if not _ag.get_groq_api_key():
            return None
        _ag.log_event("ROUTE", "groq_tools", chars=len(user_text))
        _ag.set_latency_route(
            "groq_tools",
            model=_ag.get_groq_model(),
            reason="быстрый вызов инструментов через Groq LPU",
            turn_id=turn_id,
        )
        sys_prompt = agent._build_groq_system_prompt()
        groq_reply = agent._run_groq_tool_loop(
            user_text=user_text,
            system_prompt=sys_prompt,
            on_step=on_step,
            steps_limit=steps_limit,
        )
        if agent._cancel_event.is_set():
            return ""
        if groq_reply is not None and (groq_reply or "").strip():
            groq_reply = _ag.enforce_assistant_gender(groq_reply)
            _append_history_pair(agent, user_text, groq_reply)
            agent._archive_completed_turn(user_text, groq_reply, source="groq")
            agent._maybe_extract_facts_async(user_text)
            return groq_reply
        return "" if agent._cancel_event.is_set() else None

    def _run_gemini_tools() -> str | None:
        if not agent._client:
            return None
        route_smart = bool(
            agent._discussion_mode
            or agent._select_route_tier(user_text) == "smart"
            or (getattr(agent, "_last_tool_domain", "") == "browser" and len((user_text or "").strip()) <= 120)
        )
        if agent._discussion_mode:
            g_reason = "режим обсуждения (smart tier)"
        elif agent._select_route_tier(user_text) == "smart":
            g_reason = "обнаружен маркер сложной задачи (smart tier)"
        elif getattr(agent, "_last_tool_domain", "") == "browser" and len((user_text or "").strip()) <= 120:
            g_reason = "контекст активной сессии браузера (smart tier)"
        else:
            g_reason = "стандартная цепочка инструментов (fast tier)"
        _ag.set_latency_route(
            "gemini_tools",
            model=str(agent.model),
            reason=g_reason,
            turn_id=turn_id,
        )
        g_steps = max(steps_limit, 12) if (route_smart and max_steps is None) else steps_limit
        _ag.log_event("ROUTE", "gemini_tools", tier="smart" if route_smart else "fast", chars=len(user_text))

        with agent._lock:
            agent.history.append(types.Content(role="user", parts=[types.Part.from_text(text=user_text)]))
            agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
            reply = agent._run_turn_loop(
                on_step=on_step,
                steps_limit=g_steps,
                prefer_smart=route_smart,
                user_text=user_text,
            )
            if agent._cancel_event.is_set() or not (reply or "").strip():
                return ""
            reply = _ag.enforce_assistant_gender(reply)
            if agent.history and agent.history[-1].role == "model" and agent.history[-1].parts:
                last_txt = getattr(agent.history[-1].parts[-1], "text", None)
                if isinstance(last_txt, str):
                    agent.history[-1].parts[-1] = types.Part.from_text(text=reply)
            agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
            agent._save_persisted_history()
        agent._archive_completed_turn(user_text, reply, source="tools")
        agent._maybe_extract_facts_async(user_text)
        _ag.maybe_learn_skill_async(
            agent,
            user_text,
            agent._last_turn_steps,
            reply,
            on_learned=agent._on_skill_learned,
        )
        return reply

    if prov == "openai_compat":
        compat_reply = _run_compat_tools()
        if agent._cancel_event.is_set():
            return ""
        if compat_reply is not None:
            return compat_reply
        return format_provider_error(agent, "openai_compat")

    if prov == "groq":
        groq_reply = _run_groq_tools()
        if agent._cancel_event.is_set():
            return ""
        if groq_reply is not None:
            return groq_reply
        return format_provider_error(agent, "groq")

    if prov == "gemini":
        if not agent._client:
            return format_provider_error(agent, "gemini")
        try:
            g_reply = _run_gemini_tools()
            if g_reply is not None:
                return g_reply
        except Exception:
            if agent._cancel_event.is_set():
                return ""
            raise
        return format_provider_error(agent, "gemini")

    # Universal Hybrid: build ordered provider chain respecting primary, secondary, and role.
    from friday.config import (
        get_hybrid_primary,
        get_hybrid_secondary,
        get_hybrid_secondary_role,
    )

    primary = get_hybrid_primary()
    secondary = get_hybrid_secondary()
    role = get_hybrid_secondary_role()

    chain: list[str] = [primary]
    if secondary != "none" and secondary not in chain:
        chain.append(secondary)

    # Preempt primary when secondary is configured as fast-router for lightweight turns
    if secondary != "none" and secondary != primary and role == "fast_and_fallback":
        if secondary == "groq" and agent._should_use_groq(user_text):
            chain = ["groq"] + [p for p in chain if p != "groq"]
        elif (
            secondary == "openai_compat"
            and not agent._discussion_mode
            and agent._select_route_tier(user_text) != "smart"
            and getattr(_ag, "is_cloud_openai_compat_configured", _ag.is_openai_compat_configured)()
        ):
            chain = ["openai_compat"] + [p for p in chain if p != "openai_compat"]

    if (
        not os.getenv("FRIDAY_HYBRID_SECONDARY", "").strip()
        and "openai_compat" not in chain
        and getattr(_ag, "is_cloud_openai_compat_configured", _ag.is_openai_compat_configured)()
    ):
        # Preserve legacy automatic fallback to cloud OpenAI-compat before Groq when hybrid secondary is unset
        insert_idx = len(chain) - 1 if (chain and chain[-1] == "groq") else len(chain)
        chain.insert(insert_idx, "openai_compat")

    last_gemini_exc: Exception | None = None
    for idx, p in enumerate(chain):
        if agent._cancel_event.is_set():
            return ""
        if p == "openai_compat":
            if p != primary and not getattr(_ag, "is_cloud_openai_compat_configured", _ag.is_openai_compat_configured)():
                continue
            c_reply = _run_compat_tools()
            if c_reply is not None:
                return c_reply
        elif p == "groq":
            g_tool_reply = _run_groq_tools()
            if g_tool_reply is not None:
                return g_tool_reply
            # Only fall back to pure-text Groq on the final step when no tool actions succeeded yet
            has_ok_tool_steps = any(
                isinstance(s, dict)
                and isinstance(s.get("result"), dict)
                and "error" not in s["result"]
                and str(s["result"].get("status") or "").lower()
                not in {"error", "not_found", "fallback_needed", "needs_confirmation", "cancelled"}
                for s in (getattr(agent, "_last_turn_steps", None) or [])
            )
            if idx == len(chain) - 1 and not has_ok_tool_steps:
                fb_reply = agent._try_groq_text_fallback(
                    user_text,
                    str(agent.build_config().system_instruction or ""),
                    on_step=on_step,
                )
                if fb_reply:
                    fb_reply = _ag.enforce_assistant_gender(fb_reply)
                    _append_history_pair(agent, user_text, fb_reply)
                    return fb_reply
        elif p == "gemini":
            if not agent._client:
                continue
            try:
                gem_reply = _run_gemini_tools()
                if gem_reply is not None:
                    return gem_reply
            except Exception as exc:
                if agent._cancel_event.is_set():
                    return ""
                _ag.log_event("WARN", f"gemini_tools_failed: {str(exc)[:180]}")
                last_gemini_exc = exc

    if last_gemini_exc is not None:
        raise last_gemini_exc
    return format_provider_error(agent, primary)
