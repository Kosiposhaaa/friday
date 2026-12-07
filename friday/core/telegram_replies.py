"""Telegram away auto-replies, in-chat cameo blockquote replies, voice summaries & reply suggestions."""

from __future__ import annotations

import re
import time
from typing import Any

from google.genai import types

from friday.config import get_assistant_name, get_ayugram_away_signature
from friday.logger import log_event
from friday.tools.ayugram_bridge import get_last_incoming_ayugram


def cameo_needs_web_search(
    trigger_text: str,
    recent_slice: list[dict[str, Any]] | None = None,
) -> bool:
    """Detect whether an in-chat cameo prompt asks about real-world facts, news, or AI models."""
    combined = (trigger_text or "").lower()
    if recent_slice:
        tail_texts = " ".join(str(m.get("text") or "") for m in recent_slice[-3:]).lower()
        if any(
            hint in combined
            for hint in (
                "загугл", "погугл", "в инете", "в сети", "в интернете",
                "найди", "проверь", "её", "его", "о ней", "о нём", "о нем", "это",
            )
        ):
            combined = f"{combined} {tail_texts}"
    markers = (
        "загугл", "погугл", "в инете", "в интернете", "в сети", "поищи", "найди в",
        "новост", "свеж", "актуальн", "релиз", "вышла", "вышел", "вышли",
        "модель", "нейросет", "llm", "gemini", "gpt", "claude", "opus", "sonnet",
        "neon", "неон", "deepseek", "grok", "llama", "qwen",
        "курс ", "цена", "сколько стоит", "что такое", "кто такой", "отзыв", "обзор",
    )
    return any(m in combined for m in markers)


def build_cameo_search_query(
    trigger_text: str,
    recent_slice: list[dict[str, Any]] | None = None,
    assistant_name: str = "Пятница",
) -> str:
    """Extract a compact web search query from a Telegram cameo trigger and recent chat context."""
    raw = (trigger_text or "").strip()
    cleaned = re.sub(
        rf"(?i)@?(?:{re.escape(assistant_name)}|пятница)\b[,\s:?!-]*",
        " ",
        raw,
    )
    cleaned = re.sub(
        r"(?i)\b(?:загугли|погугли|поищи|найди|проверь|посмотри|глянь|скажи|подскажи|расскажи|как\s+тебе|что\s+думаешь(?:\s+про|\s+о)?|в\s+сети|в\s+инете|в\s+интернете|пж|пожалуйста)\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"[^\w\s.\-+]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) < 4 and recent_slice:
        for item in reversed(recent_slice[-3:]):
            msg = re.sub(r"[^\w\s.\-+]", " ", str(item.get("text") or ""))
            msg = re.sub(r"\s+", " ", msg).strip()
            if len(msg) >= 4:
                cleaned = msg[:90]
                break
    return cleaned[:100].strip()


def fetch_cameo_web_context(
    trigger_text: str,
    recent_slice: list[dict[str, Any]] | None = None,
    assistant_name: str = "Пятница",
) -> str:
    """Run silent_web_search when cameo needs web facts and format concise snippets."""
    import friday.core.agent as _ag

    if not cameo_needs_web_search(trigger_text, recent_slice):
        return ""
    query = build_cameo_search_query(trigger_text, recent_slice, assistant_name=assistant_name)
    if not query:
        return ""
    try:
        res = _ag.silent_web_search(query, max_results=4)
    except Exception as exc:
        log_event("WARN", f"cameo_web_search: {exc}")
        return ""
    items = res.get("results") or []
    if not items:
        return ""
    lines: list[str] = []
    for it in items[:4]:
        title = str(it.get("title") or "").strip()
        snippet = str(it.get("snippet") or "").strip()
        pub = str(it.get("published") or "").strip()
        if not title:
            continue
        row = f"- {title}"
        if pub:
            row += f" ({pub})"
        if snippet and snippet.lower() != title.lower():
            row += f": {snippet[:180]}"
        lines.append(row)
    return "\n".join(lines)


def generate_away_reply(
    agent: Any,
    sender_name: str,
    incoming_text: str,
    recent_messages: list[dict[str, Any]] | None = None,
    away_reason: str = "",
) -> str:
    """Generate a lively conversational female auto-reply for VIP contacts when Away mode is active."""
    import friday.core.agent as _ag

    asst = get_assistant_name()
    profile_txt = ""
    try:
        profile_txt = (_ag.load_profile_md() or "").strip()[:4500]
    except Exception:
        profile_txt = ""
    mem_txt = ""
    try:
        mem_txt = (_ag.format_memories_for_prompt() or "").strip()[:5000]
    except Exception:
        mem_txt = ""

    sys_prompt = (
        f"Ты — {asst}, живая, остроумная и дружелюбная девушка ИИ-ассистент. Сейчас владелец ПК отошёл, "
        "и ты сама переписываешься с его VIP-контактами в Telegram, поддерживая разговор вместо него.\n"
        f"Сейчас: {_ag._format_ru_datetime_now()}.\n"
        "Правила ответа:\n"
        "- ВСЕГДА пиши о себе строго в женском роде («я здесь», «передала», «поняла», «пошутила», «ответила», НИКОГДА не «понял», «сделал», «готов», «рад», «сам»).\n"
        "- Перенимай живой и непринуждённый вайб общения владельца (легко, без официоза, на «ты», понимай сленг и мемы), но оставайся собой — харизматичной девушкой-ассистентом.\n"
        "- НИКОГДА не называй владельца словом «хозяин» — говори о нём по имени (если знаешь из профиля) или естественно («он сейчас отошёл», «передам ему»).\n"
        "- Будь разговорчивой и классной в общении (2–5 живых предложений): с радостью шути в ответ, подхватывай приколы, болтай на любые темы и составляй приятную компанию, чтобы людям было кайфово с тобой почилить и пообщаться. Используй смайлы умеренно (0–2 штуки).\n"
        "- СТРОГО: НИКОГДА не обещай отправить или скинуть картинки, мемы, фото, видео, голосовые, ссылки или файлы («сейчас скину», «лови картинку») — ты можешь отправлять ТОЛЬКО обычный текст! Если просят мем или шутку — просто расскажи текстовую шутку или историю.\n"
        "- Опирайся на историю переписки, если она передана.\n"
        "- НЕ придумывай обещаний, договорённостей о встречах или точного времени, когда он вернётся (кроме того, что явно указано в статусе владельца). Если вопрос личный или требует его решения — скажи по-дружески, что передашь ему всё, как только он вернётся.\n"
        "- НЕ добавляй в конце свою подпись про Пятницу — система добавит её сама."
    )
    if profile_txt:
        sys_prompt += f"\n\nПрофиль владельца:\n{profile_txt}"
    if mem_txt:
        sys_prompt += f"\n{mem_txt}"
    if agent._rolling_summary:
        sys_prompt += f"\n\nКраткая память прошлых бесед:\n{agent._rolling_summary}"

    ctx_lines: list[str] = []
    for m in (recent_messages or [])[-10:]:
        who = "Владелец/Ты" if m.get("out") else (str(m.get("from") or sender_name).strip())
        txt = str(m.get("text") or "").strip().replace("\n", " ")[:260]
        if txt:
            ctx_lines.append(f"- {who}: {txt}")
    ctx_block = "\n".join(ctx_lines) if ctx_lines else "(история чата недоступна)"
    reason_clean = (away_reason or "").strip()
    reason_line = f"Статус/причина отсутствия владельца: {reason_clean}\n" if reason_clean else ""
    user_prompt = (
        f"Контакт: {sender_name or 'Собеседник'}\n"
        f"{reason_line}"
        f"Последние сообщения в чате:\n{ctx_block}\n\n"
        f"Новое входящее сообщение: {incoming_text}\n\n"
        "Напиши живой ответ от лица Пятницы (без подписи в конце):"
    )

    body = ""
    if agent._client is not None:
        try:
            with agent._lock:
                resp = agent._generate_with_fallback(
                    config=types.GenerateContentConfig(
                        system_instruction=sys_prompt,
                        temperature=0.72,
                    ),
                    prefer_smart=False,
                    contents=[
                        types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=user_prompt)],
                        )
                    ],
                )
            body = (resp.text or "").strip()
        except Exception as exc:
            log_event("WARN", f"away_reply_gemini: {exc}")
            body = ""

    if not body:
        groq_txt = agent._try_groq_text_fallback(user_prompt, sys_prompt)
        body = (groq_txt or "").strip()

    if not body:
        body = (
            "Привет! Он сейчас отошёл от компа, но я здесь — могу передать всё, что нужно, "
            "или можем просто поболтать, пока он не вернулся."
        )
    body = _ag._enforce_female_first_person(body)

    sig = (get_ayugram_away_signature() or _ag._AWAY_SIGNATURE.strip()).strip()
    low_body = body.lower()
    if sig.lower() in low_body or "пятница, ии-ассистент" in low_body:
        return body
    return f"{body.rstrip()}\n\n{sig}"


def generate_cameo_reply(
    agent: Any,
    peer_name: str,
    trigger_text: str,
    recent_messages: list[dict[str, Any]] | None = None,
    is_group: bool = False,
) -> str:
    """Generate a punchy in-chat female cameo reply for Telegram blockquote insertion."""
    import friday.core.agent as _ag

    asst = get_assistant_name()
    uname = _ag.get_user_name() or "пользователь"
    chat_kind = "групповом чате" if is_group else "личной переписке"
    sys_prompt = (
        f"Ты — {asst}, живая, остроумная и дружелюбная девушка ИИ-ассистент. "
        f"Владелец аккаунта ({uname}) сейчас общается в {chat_kind} Telegram и прямо в чате обратился к тебе за комментарием.\n"
        "Твой ответ автоматически придёт в чат от его аккаунта в красивой цитате «Пятница: ...» — его увидят и владелец, и собеседник(и).\n"
        f"Текущее время: {_ag._format_ru_datetime_now()}.\n"
        "Правила ответа:\n"
        "- ВАЖНО: Слово «Пятница» (или «пятница» без запятой, например «так ведь пятница?») в сообщении владельца — это ОБРАЩЕНИЕ К ТЕБЕ ПО ИМЕНИ, а НЕ вопрос про день недели! НИКОГДА не шути и не исправляй про календарь / «сегодня суббота» / дни недели — отвечай строго по смыслу темы.\n"
        "- Если владелец написал короткое «так ведь, Пятница?» / «подтверди» / «рассуди» — обязательно смотри на последние сообщения прямо перед этим обращением, чтобы понять, о чём именно речь, и отвечай по существу темы.\n"
        "- ТОН И УМЕСТНОСТЬ: отвечай тепло, естественно и по-дружески. На обычные приветствия и вопросы вроде «как дела» отвечай нормально и позитивно, БЕЗ нравоучений, упрёков в духе «иди работай / хватит залипать» и БЕЗ грубости, хамства или наездов вроде «диагноз» или «гений».\n"
        "- ПРИВАТНОСТЬ (ОЧЕНЬ ВАЖНО): этот ответ увидят посторонние люди в чате! НИКОГДА не упоминай, не выдумывай и не подкалывай владельца темами его работы, бизнеса, прокси, офферов, финансов, личных дел или планов, если об этом прямо не говорили в последних сообщениях чата.\n"
        "- ПОИСК В СЕТИ И ЧЕСТНОСТЬ: если спрашивают о свежих новостях, моделях ИИ, релизах, ценах или просят проверить в интернете — используй инструмент поиска Google (`google_search`) или переданные ниже результаты веб-поиска. НИКОГДА не пиши «я заглянула в сеть / по отзывам в инете / погуглила», если поиск реально не дал этих фактов; если точных данных нет, так и скажи коротко и честно без выдумывания.\n"
        "- ВСЕГДА пиши о себе строго в женском роде («я тут», «поняла», «подтверждаю», «видела», НИКОГДА не «понял», «сделал», «готов», «рад», «сам»).\n"
        f"- НИКОГДА не называй владельца словом «хозяин» — зови по имени ({uname}) или общайся наравне.\n"
        "- Отвечай коротко и метко: 1–3 живых предложения без воды, душноты и нотаций.\n"
        "- НЕ добавляй в начале префикс «Пятница:» и не используй символ «>» для цитаты — система оформит цитату сама.\n"
        "- НЕ обещай скинуть картинки, мемы, файлы, фото или голосовые — ты отвечаешь только текстом."
    )

    recent_slice = list((recent_messages or [])[-14:])
    clean_trigger_low = (trigger_text or "").strip().lower()
    if recent_slice:
        last_item = recent_slice[-1]
        last_txt_low = str(last_item.get("text") or "").strip().lower()
        if last_item.get("out") and last_txt_low == clean_trigger_low:
            recent_slice = recent_slice[:-1]

    ctx_lines: list[str] = []
    for m in recent_slice:
        raw_txt = str(m.get("text") or "").strip().replace("\n", " ")[:280]
        if not raw_txt:
            continue
        if m.get("out") and raw_txt.lower().startswith((f"{asst.lower()}:", "пятница:")):
            who = asst
        elif m.get("out"):
            who = uname
        else:
            who = str(m.get("from") or peer_name or "Собеседник").strip()
        ctx_lines.append(f"- {who}: {raw_txt}")
    ctx_block = "\n".join(ctx_lines) if ctx_lines else "(история чата недоступна)"
    user_prompt = (
        f"Чат: {peer_name or 'Собеседник'} ({'группа' if is_group else 'личка'})\n"
        f"Последние сообщения до этого:\n{ctx_block}\n\n"
        f"Сообщение владельца ({uname}), где он обращается к ТЕБЕ по имени («{asst}»): {trigger_text}\n\n"
        "Напиши живой, уместный и дружелюбный ответ Пятницы по теме переписки (без заголовка «Пятница:»):"
    )

    body = ""
    grounding_failed = False
    if agent._client is not None:
        try:
            with agent._lock:
                resp = agent._generate_with_fallback(
                    config=types.GenerateContentConfig(
                        system_instruction=sys_prompt,
                        temperature=0.65,
                        tools=[types.Tool(google_search=types.GoogleSearch())],
                    ),
                    prefer_smart=False,
                    contents=[
                        types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=user_prompt)],
                        )
                    ],
                )
            body = (resp.text or "").strip()
        except Exception as exc:
            grounding_failed = True
            log_event("WARN", f"cameo_reply_gemini_search: {exc}")
            body = ""

    if not body:
        web_ctx = fetch_cameo_web_context(trigger_text, recent_slice, assistant_name=asst)
        prompt_with_web = (
            f"{user_prompt}\n\nРезультаты свежего веб-поиска (используй только эти факты):\n{web_ctx}"
            if web_ctx
            else user_prompt
        )
        if agent._client is not None and grounding_failed:
            try:
                with agent._lock:
                    resp = agent._generate_with_fallback(
                        config=types.GenerateContentConfig(
                            system_instruction=sys_prompt,
                            temperature=0.65,
                        ),
                        prefer_smart=False,
                        contents=[
                            types.Content(
                                role="user",
                                parts=[types.Part.from_text(text=prompt_with_web)],
                            )
                        ],
                    )
                body = (resp.text or "").strip()
            except Exception as exc:
                log_event("WARN", f"cameo_reply_gemini: {exc}")
                body = ""

        if not body:
            groq_txt = agent._try_groq_text_fallback(prompt_with_web, sys_prompt)
            body = (groq_txt or "").strip()

    if not body:
        body = "Я тут! Подскажи подробнее, что именно обсуждаете?"

    body = _ag._enforce_female_first_person(body)
    body = re.sub(r"^(?:>\s*)+", "", body, flags=re.MULTILINE).strip()
    body = re.sub(rf"(?i)^(?:{re.escape(asst)}|пятница)\s*:\s*", "", body).strip()
    body = re.sub(r"^(?:>\s*)+", "", body, flags=re.MULTILINE).strip()
    return body or "На связи!"


def summarize_voice_message(agent: Any, sender: str, transcript: str) -> str:
    """Condense a long incoming Telegram voice transcript into 1-2 crisp sentences."""
    clean = (transcript or "").strip()
    if len(clean) < 140:
        return clean
    sys_prompt = (
        "Ты — голосовой ассистент Пятница. Кратко перескажи суть длинного голосового сообщения "
        "на русском языке: максимум 1-2 коротких предложения (до 150 символов), без воды, "
        "сохрани ключевую просьбу, время или вопрос."
    )
    user_prompt = f"Отправитель: {sender}\nТекст голосового:\n{clean[:2500]}"
    summary = ""
    if agent._client is not None:
        try:
            with agent._lock:
                resp = agent._generate_with_fallback(
                    config=types.GenerateContentConfig(system_instruction=sys_prompt, temperature=0.25),
                    prefer_smart=False,
                    contents=[types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])],
                )
            summary = (resp.text or "").strip()
        except Exception:
            summary = ""
    if not summary:
        summary = (agent._try_groq_text_fallback(user_prompt, sys_prompt) or "").strip()
    if not summary:
        summary = clean[:155].rstrip() + "..."
    return summary


def suggest_reply_options(
    agent: Any,
    sender: str,
    message_text: str,
    account: str = "",
) -> dict[str, Any]:
    """Generate 3 numbered short Russian reply variants and store them for quick choice."""
    clean_msg = (message_text or "").strip()
    sys_prompt = (
        "Ты помогаешь пользователю быстро ответить на сообщение в Telegram. "
        "Придумай ровно 3 естественных коротких варианта ответа на русском: "
        "1) короткий/дружелюбный, 2) развёрнутый/по делу, 3) вежливо отложить/перенести. "
        "Формат строго 3 строки:\n1) ...\n2) ...\n3) ..."
    )
    user_prompt = f"От кого: {sender}\nСообщение: {clean_msg[:1200]}"
    raw = ""
    if agent._client is not None:
        try:
            with agent._lock:
                resp = agent._generate_with_fallback(
                    config=types.GenerateContentConfig(system_instruction=sys_prompt, temperature=0.55),
                    prefer_smart=False,
                    contents=[types.Content(role="user", parts=[types.Part.from_text(text=user_prompt)])],
                )
            raw = (resp.text or "").strip()
        except Exception:
            raw = ""
    if not raw:
        raw = (agent._try_groq_text_fallback(user_prompt, sys_prompt) or "").strip()

    opts: list[str] = []
    for ln in raw.splitlines():
        m = re.match(r"^\s*[123][\).:-]\s*(.+)$", ln)
        if m and m.group(1).strip():
            opts.append(m.group(1).strip())
    if len(opts) < 3:
        opts = [
            "Окей, понял, сейчас посмотрю.",
            "Хорошо, договорились, чуть позже отпишу подробнее.",
            "Сейчас занят, давай чуть позже вернёмся к этому.",
        ]
    opts = opts[:3]
    agent._last_reply_suggestions = {
        "ts": time.time(),
        "sender": sender,
        "account": account,
        "options": opts,
    }
    formatted = f"1) {opts[0]}\n2) {opts[1]}\n3) {opts[2]}\nКакой вариант отправить?"
    return {"sender": sender, "account": account, "options": opts, "formatted": formatted}


def try_reply_suggestion_shortcut(agent: Any, low_clean: str) -> str | None:
    if re.fullmatch(
        r"(?:ч[её]|что)\s+(?:ему|ей|им|там)?\s*ответить|предложи\s+(?:варианты\s+)?ответ\w*",
        low_clean,
    ):
        last_in = get_last_incoming_ayugram()
        if not last_in or (time.time() - float(last_in.get("ts") or 0)) > 1200.0:
            return "Нет недавних входящих сообщений в AyuGram, чтобы предложить ответ."
        res = agent.suggest_reply_options(
            sender=str(last_in.get("sender") or "Контакт"),
            message_text=str(last_in.get("text") or ""),
            account=str(last_in.get("account") or ""),
        )
        return str(res.get("formatted") or "")

    pick_m = re.fullmatch(
        r"(?:отправь|ответь|напиши|скинь|выбери)\s+(первый|второй|третий|1|2|3)(?:\s+вариант)?",
        low_clean,
    )
    if pick_m and agent._last_reply_suggestions:
        sug = agent._last_reply_suggestions
        if (time.time() - float(sug.get("ts") or 0)) <= 600.0:
            idx_map = {"первый": 0, "1": 0, "второй": 1, "2": 1, "третий": 2, "3": 2}
            idx = idx_map.get(pick_m.group(1), -1)
            opts = sug.get("options") or []
            if 0 <= idx < len(opts):
                from friday.tools.ayugram_bridge import ayugram_send_message

                chosen = str(opts[idx])
                sender = str(sug.get("sender") or "")
                acc = str(sug.get("account") or "")
                res = ayugram_send_message(contact=sender, text=chosen, account=acc, confirmed=False)
                st = res.get("status")
                if st == "needs_confirmation":
                    return f"Закинула черновик {sender}: «{chosen}». Отправлять?"
                if st == "sent":
                    return f"Отправила {sender}: «{chosen}»."
                return str(res.get("error") or f"Черновик: «{chosen}».")
    return None
