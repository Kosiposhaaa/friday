"""Conversation history persistence, compaction, rolling summary & auto-fact extraction for FridayAgent."""

from __future__ import annotations

import json
from typing import Any

from google.genai import types

from friday.core.bg_pool import submit_bg
from friday.core.storage_utils import atomic_write_json, atomic_write_text


def load_persisted_history(agent: Any) -> None:
    """Load recent clean text turns from cache/chat_history.json on startup."""
    import friday.core.agent as _ag

    if not agent._persist_history or not agent._history_path.is_file():
        return
    try:
        raw = json.loads(agent._history_path.read_text(encoding="utf-8"))
    except Exception as exc:
        _ag.log_event("WARN", f"history_load: {exc}")
        return
    if not isinstance(raw, list):
        return
    loaded: list[types.Content] = []
    for entry in raw[-(_ag.MAX_HISTORY_TURNS * 2) :]:
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or "").strip()
        txt = str(entry.get("text") or "").strip()
        if role in {"user", "model"} and txt:
            loaded.append(types.Content(role=role, parts=[types.Part.from_text(text=txt[:2500])]))
    agent.history = loaded


def save_persisted_history(agent: Any) -> None:
    """Persist clean text conversation turns atomically to cache/chat_history.json."""
    import friday.core.agent as _ag

    if not agent._persist_history:
        return
    serialized: list[dict[str, str]] = []
    for item in agent.history:
        if item.role not in {"user", "model"} or not item.parts:
            continue
        texts = [
            str(p.text).strip()
            for p in item.parts
            if getattr(p, "text", None)
            and not str(p.text).startswith("[стар")
            and not getattr(p, "thought", False)
        ]
        joined = "\n".join(t for t in texts if t).strip()
        if joined:
            serialized.append({"role": item.role, "text": joined[:2500]})
    serialized = serialized[-(_ag.MAX_HISTORY_TURNS * 2) :]
    try:
        atomic_write_json(agent._history_path, serialized)
    except Exception as exc:
        _ag.log_event("WARN", f"history_save: {exc}")


def load_rolling_summary(agent: Any) -> None:
    """Load persisted compressed summary of older conversations if present."""
    import friday.core.agent as _ag

    if not agent._persist_history or not agent._summary_path.is_file():
        return
    try:
        agent._rolling_summary = agent._summary_path.read_text(encoding="utf-8").strip()[:1500]
    except Exception as exc:
        _ag.log_event("WARN", f"summary_load: {exc}")


def save_rolling_summary(agent: Any, text: str) -> None:
    """Save updated rolling summary atomically to cache/chat_summary.txt."""
    import friday.core.agent as _ag

    clean = (text or "").strip()[:1500]
    agent._rolling_summary = clean
    if not agent._persist_history:
        return
    try:
        atomic_write_text(agent._summary_path, clean + ("\n" if clean else ""))
    except Exception as exc:
        _ag.log_event("WARN", f"summary_save: {exc}")


def summarize_dropped_history_async(agent: Any, dropped_items: list[types.Content]) -> None:
    """Compress dropped old conversation turns into a concise background summary."""
    import friday.core.agent as _ag

    if not dropped_items or agent._summarizing or agent._client is None:
        return
    lines: list[str] = []
    for item in dropped_items:
        if item.role not in {"user", "model"} or not item.parts:
            continue
        texts = [
            str(p.text).strip()
            for p in item.parts
            if getattr(p, "text", None)
            and not str(p.text).startswith("[стар")
            and not getattr(p, "thought", False)
        ]
        joined = " ".join(texts).strip().replace("\n", " ")[:300]
        if joined:
            who = "Пользователь" if item.role == "user" else "Пятница"
            lines.append(f"- {who}: {joined}")
    if len(lines) < 2:
        return

    agent._summarizing = True
    prev_sum = agent._rolling_summary

    def _worker() -> None:
        try:
            sys_inst = (
                "Сожми старую часть диалога с пользователем в краткую памятку на русском "
                "(до 8 коротких пунктов, максимум 1100 символов). Сохраняй только важные темы, "
                "дела, договорённости, предпочтения и шутки, чтобы ассистент помнил контекст."
            )
            prompt = (
                (f"Прошлая памятка:\n{prev_sum}\n\n" if prev_sum else "")
                + "Новые вытесненные реплики:\n"
                + "\n".join(lines[-24:])
            )
            with agent._lock:
                resp = agent._generate_with_fallback(
                    config=types.GenerateContentConfig(
                        system_instruction=sys_inst,
                        temperature=0.2,
                    ),
                    prefer_smart=False,
                    contents=[
                        types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=prompt)],
                        )
                    ],
                )
            txt = (resp.text or "").strip()
            if txt:
                agent._save_rolling_summary(txt)
        except Exception as exc:
            _ag.log_event("WARN", f"summary_compress: {exc}")
        finally:
            agent._summarizing = False

    if submit_bg("memory-summary", _worker) is None:
        agent._summarizing = False


def trim_history(agent: Any, max_turns: int | None = None) -> None:
    """Keep at most max_turns user turns and compact bulky old DOM/UIA/image payloads for speed."""
    import friday.core.agent as _ag

    turns_cap = _ag.MAX_HISTORY_TURNS if max_turns is None else max_turns
    user_turn_indices = [
        idx
        for idx, item in enumerate(agent.history)
        if item.role == "user"
        and item.parts
        and any(getattr(p, "text", None) for p in item.parts)
    ]
    if len(user_turn_indices) > turns_cap:
        cut_idx = user_turn_indices[-turns_cap]
        dropped = list(agent.history[:cut_idx])
        agent.history = agent.history[cut_idx:]
        agent._summarize_dropped_history_async(dropped)

    agent._compact_history(keep_recent=2)
    compressed, digest = _ag.compress_history_window(agent.history)
    if digest:
        agent.history = compressed
        _ag.log_event("CONTEXT", "compressed", items=len(agent.history))


def archive_completed_turn(
    agent: Any,
    user_text: str,
    reply: str,
    *,
    source: str = "chat",
    tools_used: list[str] | None = None,
) -> None:
    import friday.core.agent as _ag

    if not agent._persist_history:
        return
    try:
        _ag.archive_turn(user_text, reply, source=source, tools_used=tools_used)
    except Exception as exc:
        _ag.log_event("WARN", f"session_archive: {exc}")


def compact_history(agent: Any, keep_recent: int = 2) -> None:
    """Replace bulky DOM/UIA/screenshot payloads in older history entries to cut LLM latency by 2-3x."""
    cutoff = max(0, len(agent.history) - keep_recent)
    bulky_keys = {"elements_text", "ui", "page", "text", "windows", "tabs"}
    for idx in range(cutoff):
        item = agent.history[idx]
        if not item.parts:
            continue
        new_parts: list[types.Part] = []
        changed = False
        for part in item.parts:
            fr = getattr(part, "function_response", None)
            if fr and isinstance(fr.response, dict):
                resp = fr.response
                if any(k in resp for k in bulky_keys):
                    compact_resp: dict[str, Any] = {}
                    for k, v in resp.items():
                        if k in bulky_keys:
                            compact_resp[k] = "[свёрнуто для скорости]"
                        else:
                            compact_resp[k] = v
                    new_parts.append(
                        types.Part.from_function_response(name=fr.name or "tool", response=compact_resp)
                    )
                    changed = True
                    continue
            inline = getattr(part, "inline_data", None)
            mime = getattr(inline, "mime_type", "") if inline else ""
            if inline and mime.startswith("image/"):
                new_parts.append(types.Part.from_text(text="[старый скриншот свёрнут]"))
                changed = True
                continue
            if inline and mime.startswith("audio/"):
                new_parts.append(types.Part.from_text(text="[старое аудио свёрнуто]"))
                changed = True
                continue
            new_parts.append(part)
        if changed:
            agent.history[idx] = types.Content(role=item.role, parts=new_parts)


def maybe_extract_facts_async(agent: Any, user_text: str) -> None:
    """Silently extract durable personal facts in background (strict local gate = 0 wasted API calls)."""
    import friday.core.agent as _ag

    clean = (user_text or "").strip()
    if not agent._client or len(clean) < 14:
        return
    low = clean.lower()
    markers = (
        "меня зовут",
        "мой ",
        "моя ",
        "мои ",
        "люблю ",
        "предпочитаю",
        "живу ",
        "работаю",
        "ник ",
        "зовут ",
        "любимый ",
        "любимая ",
        "всегда открывай",
    )
    if not any(m in low for m in markers):
        return

    client = agent._client
    candidates = [agent.model] + [m for m in _ag.FALLBACK_MODELS if m != agent.model]
    model_to_use = next((m for m in candidates if m not in agent._exhausted_models), None)
    if not model_to_use:
        return

    def _worker() -> None:
        try:
            prompt = (
                "Извлеки 0-2 долгосрочных личных факта о пользователе (привычки, имена, контакты, предпочтения), "
                "если они явно есть в сообщении. Разовые команды ('открой сайт', 'включи трек') НЕ сохраняй! "
                "Верни JSON-массив объектов {\"key\": \"...\", \"fact\": \"...\"} или [].\n\n"
                f"Сообщение: {clean}"
            )
            resp = client.models.generate_content(
                model=model_to_use,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                ),
            )
            raw = (resp.text or "").strip()
            items = json.loads(raw)
            if isinstance(items, list):
                for item in items[:2]:
                    if isinstance(item, dict):
                        k = str(item.get("key") or "").strip()
                        f = str(item.get("fact") or "").strip()
                        if k and f:
                            _ag.save_memory_fact(k, f, source="auto")
        except Exception as exc:
            _ag.log_event("WARN", f"fact_extract: {exc}")

    submit_bg("memory-extractor", _worker)
