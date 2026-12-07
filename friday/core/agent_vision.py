"""Instant screen/selection shortcuts and multimodal Vision turns for FridayAgent."""

from __future__ import annotations

import re
import time
from typing import Any

from google.genai import types



def _call_vision_gemini(
    agent: Any,
    ag_mod: Any,
    *,
    config: types.GenerateContentConfig,
    on_step: Any,
    contents: Any,
) -> Any:
    """Invoke agent._generate_with_fallback when available, else single-model client call for test stubs."""
    gen_fb = getattr(agent, "_generate_with_fallback", None)
    if callable(gen_fb):
        return gen_fb(config=config, on_step=on_step, contents=contents)
    cand_m = next(
        (m for m in [agent.model, *ag_mod.FALLBACK_MODELS] if m not in agent._dead_models and m not in agent._exhausted_models),
        agent.model,
    )
    resp = agent._client.models.generate_content(model=cand_m, contents=contents)
    agent.last_used_model = cand_m
    return resp


def try_instant_screen_or_selection(
    agent: Any,
    user_text: str,
    on_step: Any = None,
) -> str | None:
    """Execute 1-shot selection or active-window screenshot queries without multi-step tool discovery."""
    import friday.core.agent as _ag

    low = re.sub(r"^(?:пятница|пятничка|friday)[,\s]+", "", (user_text or "").strip().lower()).strip(" .,!?")
    if not low:
        return None

    sel_kind = ""
    use_clipboard_only = False
    if re.fullmatch(r"переведи\s+(?:выделенн\w*|этот?\s+текст)", low):
        sel_kind = "translate"
    elif re.fullmatch(r"объясни\s+(?:выделенн\w*|этот?\s+текст)", low):
        sel_kind = "explain"
    elif re.fullmatch(r"(?:кратко|суммаризируй|сожми)\s+(?:выделенн\w*|этот?\s+текст)", low):
        sel_kind = "summary"
    elif re.fullmatch(r"переведи\s+(?:текст\s+из\s+)?буфер\w*(?:\s+обмена)?", low):
        sel_kind = "translate"
        use_clipboard_only = True
    elif re.fullmatch(
        r"(?:объясни|разбери)\s+(?:текст\s+из\s+)?буфер\w*(?:\s+обмена)?|что\s+за\s+ошибка\s+в\s+буфере(?:\s+обмена)?",
        low,
    ):
        sel_kind = "explain"
        use_clipboard_only = True
    elif re.fullmatch(r"(?:кратко|суммаризируй|сожми)\s+(?:текст\s+из\s+)?буфер\w*(?:\s+обмена)?", low):
        sel_kind = "summary"
        use_clipboard_only = True

    if sel_kind:
        t0 = time.perf_counter()
        sel = _ag.read_clipboard_text() if use_clipboard_only else _ag._read_selected_text()
        if on_step:
            try:
                on_step(
                    "fast_read_clipboard" if use_clipboard_only else "fast_read_selection",
                    {"mode": sel_kind},
                    {"status": sel.get("status"), "len": len(sel.get("text") or "")},
                    round((time.perf_counter() - t0) * 1000, 1),
                )
            except Exception:
                pass
        clip_txt = str(sel.get("text") or "").strip()
        if not clip_txt:
            return (
                "В буфере обмена пусто или не текст."
                if use_clipboard_only
                else "Ничего не выделено (буфер пуст). Выдели текст и повтори команду."
            )

        prompt_map = {
            "translate": "Переведи этот выделенный текст на естественный русский язык, без лишней воды:\n\n",
            "explain": "Кратко и понятно на русском объясни, что означает этот выделенный фрагмент:\n\n",
            "summary": "Сделай краткую выжимку этого текста в 2–3 предложениях на русском:\n\n",
        }
        from friday.tools.clipboard_guard import redact_secrets_in_text

        safe_clip, redacted_kinds = redact_secrets_in_text(clip_txt)
        if redacted_kinds and sel_kind != "translate":
            return (
                f"В буфере обнаружены чувствительные данные ({', '.join(redacted_kinds)}), "
                f"часть скрыта защитой буфера:\n{safe_clip[:600]}"
            )
        full_prompt = prompt_map[sel_kind] + safe_clip[:3500]
        reply: str | None = None
        if _ag.get_groq_api_key():
            gres = _ag.groq_chat_completion(
                messages=[
                    {"role": "system", "content": _ag.build_persona_header(style="vision")},
                    {"role": "user", "content": full_prompt},
                ],
                model=_ag.get_groq_model(),
            )
            if gres.get("ok") and str(gres.get("content") or "").strip():
                reply = str(gres["content"]).strip()
                agent.last_used_model = f"groq:{gres.get('model') or _ag.get_groq_model()}"
        if reply is None and agent._client:
            resp = _call_vision_gemini(
                agent,
                _ag,
                config=types.GenerateContentConfig(),
                on_step=on_step,
                contents=full_prompt,
            )
            reply = (getattr(resp, "text", None) or "").strip() or None
        return reply

    scr_m = re.fullmatch(
        r"(?:что\s+за\s+ошибка(?:\s+на\s+экране)?|"
        r"объясни\s+ошибку(?:\s+на\s+экране)?|"
        r"(?:а\s+)?(?:сейчас\s+)?что\s+(?:у\s+меня\s+)?(?:сейчас\s+)?(?:на\s+экране|открыто(?:\s+на\s+экране)?|видно(?:\s+на\s+экране)?)|"
        r"посмотри\s+(?:на\s+экран|что\s+(?:на\s+экране|открыто|за\s+ошибка)))",
        low,
    )
    if scr_m and agent._client:
        t0 = time.perf_counter()
        shot = _ag.capture_active_window_screenshot(full_screen=True)
        img_bytes = shot.pop("_image_jpeg", None) if isinstance(shot, dict) else None
        if on_step:
            try:
                on_step(
                    "fast_look_at_screen",
                    {"window": str(shot.get("window_title") or "") if isinstance(shot, dict) else ""},
                    {"status": "ok" if img_bytes else "error"},
                    round((time.perf_counter() - t0) * 1000, 1),
                )
            except Exception:
                pass
        if not isinstance(img_bytes, (bytes, bytearray)) or not img_bytes:
            return None

        try:
            cur_wins = _ag.list_open_windows()
        except Exception:
            cur_wins = []
        vis_now = [w for w in cur_wins if not w.get("is_minimized")]
        min_now = [w for w in cur_wins if w.get("is_minimized")]
        if not vis_now:
            min_desc = ", ".join(str(w.get("process_name") or w.get("title") or "")[:30] for w in min_now[:5])
            os_state_hint = (
                "По данным Windows сейчас все окна свёрнуты и на экране рабочий стол"
                + (f" (в фоне свёрнуты: {min_desc})" if min_desc else "")
                + ". Опиши по скриншоту, что реально видно сейчас, не путай со свёрнутыми программами."
            )
        else:
            vis_desc = ", ".join(str(w.get("title") or w.get("process_name") or "")[:35] for w in vis_now[:5])
            os_state_hint = f"По данным Windows сейчас на экране видны окна: {vis_desc}."

        is_err = "ошиб" in low
        vision_prompt = (
            f"Ты — Пятница. {os_state_hint} "
            "Посмотри на актуальный скриншот экрана и в 2–3 коротких предложениях на русском "
            + ("объясни, что за ошибка на экране и как её быстро исправить." if is_err else "опиши, что сейчас открыто на экране.")
        )
        contents = [
            vision_prompt,
            types.Part.from_bytes(data=bytes(img_bytes), mime_type="image/jpeg"),
        ]
        try:
            resp = _call_vision_gemini(
                agent,
                _ag,
                config=types.GenerateContentConfig(temperature=0.35),
                on_step=on_step,
                contents=contents,
            )
            txt = (getattr(resp, "text", None) or "").strip()
            if txt:
                return txt
        except Exception:
            return None

    return None


def ask_with_images(
    agent: Any,
    user_text: str,
    images: list[tuple[bytes, str]],
    on_step: Any = None,
) -> str:
    """Answer a multimodal turn with attached photos/screenshots directly via Gemini Vision."""
    import friday.core.agent as _ag

    prompt_txt = (user_text or "").strip() or "Что на этом изображении? Опиши кратко и по делу."
    valid_imgs = [(raw, mime) for raw, mime in images[:4] if raw and str(mime).startswith("image/")]
    if not valid_imgs:
        return "Не удалось распознать прикреплённое изображение."

    prov = _ag.get_llm_provider()
    if (prov == "openai_compat" or agent._client is None) and _ag.is_openai_compat_configured():
        sys_p = agent._build_direct_system_prompt(want_smart=bool(agent._discussion_mode))
        t_img = time.perf_counter()
        compat_reply = _ag.try_openai_compat_direct_answer(
            agent,
            prompt_txt,
            sys_p,
            on_step=on_step,
            images=valid_imgs,
        )
        if compat_reply:
            compat_reply = _ag.enforce_assistant_gender(compat_reply)
            with agent._lock:
                agent.history.append(
                    types.Content(role="user", parts=[types.Part.from_text(text=f"[Прикреплено фото: {len(valid_imgs)}] {prompt_txt}")])
                )
                agent.history.append(types.Content(role="model", parts=[types.Part.from_text(text=compat_reply)]))
                agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
                agent._save_persisted_history()
            if on_step:
                try:
                    on_step("vision", {"images": len(valid_imgs)}, {"status": "ok"}, round((time.perf_counter() - t_img) * 1000, 1))
                except Exception:
                    pass
            return compat_reply
        if prov == "openai_compat":
            mdl = _ag.get_openai_compat_model() if hasattr(_ag, "get_openai_compat_model") else "текущая модель"
            err = getattr(agent, "_last_provider_error", None) or {}
            if err.get("error_kind") == "connect_error":
                return f"Не удалось подключиться к {err.get('base_url') or 'провайдеру'} для анализа изображения."
            return (
                f"Модель «{mdl}» не смогла обработать изображение (возможно, она не поддерживает Vision — "
                "выбери VL-модель вроде `qwen2.5vl` или переключись на Gemini)."
            )

    if agent._client is None:
        return "Для анализа изображений нужен Gemini API-ключ или Vision-модель (OpenRouter / Ollama VL) во вкладке «Мозг»."

    parts = [types.Part.from_bytes(data=raw, mime_type=mime) for raw, mime in valid_imgs]
    parts.append(types.Part.from_text(text=prompt_txt))

    with agent._lock:
        hist_tail: list[types.Content] = []
        for item in agent.history[-12:]:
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
                hist_tail.append(types.Content(role=item.role, parts=[types.Part.from_text(text=joined[:1200])]))
        contents = hist_tail + [types.Content(role="user", parts=parts)]

    cfg = types.GenerateContentConfig(
        system_instruction=agent._build_direct_system_prompt(want_smart=bool(agent._discussion_mode)),
        temperature=0.45,
    )
    t0 = time.perf_counter()
    try:
        resp = agent._generate_with_fallback(
            config=cfg,
            on_step=on_step,
            prefer_smart=bool(agent._discussion_mode),
            contents=contents,
        )
        if _ag.get_ui_language() != "ru":
            fallback_fail = "Couldn't analyze the image."
        else:
            fallback_fail = "Не смог разобрать изображение." if _ag.get_assistant_gender() == "male" else "Не смогла разобрать изображение."
        reply = _ag.enforce_assistant_gender((resp.text or "").strip()) or fallback_fail
    except Exception as exc:
        compat_reply = ""
        if _ag.is_openai_compat_configured():
            compat_reply = (
                _ag.try_openai_compat_direct_answer(
                    agent,
                    prompt_txt,
                    agent._build_direct_system_prompt(want_smart=bool(agent._discussion_mode)),
                    on_step=on_step,
                    images=valid_imgs,
                )
                or ""
            )
        if compat_reply.strip():
            reply = _ag.enforce_assistant_gender(compat_reply.strip())
        else:
            reply = f"Ошибка анализа фото (Gemini Vision): {exc}"

    if on_step:
        try:
            on_step("vision", {"images": len(valid_imgs)}, {"status": "ok"}, round((time.perf_counter() - t0) * 1000, 1))
        except Exception:
            pass

    with agent._lock:
        agent.history.append(
            types.Content(role="user", parts=[types.Part.from_text(text=f"[Прикреплено фото: {len(valid_imgs)}] {prompt_txt}")])
        )
        agent.history.append(types.Content(role="model", parts=[types.Part.from_text(text=reply)]))
        agent._trim_history(max_turns=_ag.MAX_HISTORY_TURNS)
        agent._save_persisted_history()
    return reply
