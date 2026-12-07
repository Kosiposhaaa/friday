"""Autonomous post-turn SKILL.md extraction after complex multi-step workflows."""

from __future__ import annotations

import json
import re
from typing import Any
from collections.abc import Callable

from google.genai import types

from friday.config import (
    FALLBACK_MODELS,
    get_llm_provider,
    is_auto_skill_learning_enabled,
)
from friday.core.bg_pool import submit_bg
from friday.core.skills import _slugify_skill_name, list_skills, save_skill
from friday.core.subagents import is_inside_subagent
from friday.logger import log_event

_SECRET_ARG_RE = re.compile(r"(?:password|pass|secret|token|api_key|vault)", re.IGNORECASE)
_BULKY_RES_KEYS = {"elements_text", "ui", "page", "som_marks", "_image_jpeg", "windows", "tabs"}
_FAIL_REPLY_RE = re.compile(
    r"(?:ошибк|не\s+удалось|не\s+смогла?|лимит|требует\s+подтвержд|достигнут\s+лимит|отмен)",
    re.IGNORECASE,
)


def _tokenize_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zа-яё0-9]{4,}", (text or "").lower())}


def _sanitize_steps_for_skill(executed_steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip secrets, vault refs, and bulky DOM payloads from recorded tool steps."""
    cleaned: list[dict[str, Any]] = []
    for step in executed_steps[:16]:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool") or "").strip()
        if not tool:
            continue
        raw_args = step.get("args") or {}
        safe_args: dict[str, Any] = {}
        if isinstance(raw_args, dict):
            for k, v in raw_args.items():
                ks = str(k)
                vs = str(v) if not isinstance(v, (bool, int, float)) else v
                if _SECRET_ARG_RE.search(ks) or (isinstance(vs, str) and "vault:" in vs.lower()):
                    safe_args[ks] = "<SECRET_REDACTED>"
                elif isinstance(vs, str) and len(vs) > 160:
                    safe_args[ks] = vs[:157] + "..."
                else:
                    safe_args[ks] = vs

        raw_res = step.get("result") or {}
        safe_res: dict[str, Any] = {}
        if isinstance(raw_res, dict):
            for k, v in raw_res.items():
                if k in _BULKY_RES_KEYS:
                    continue
                if isinstance(v, str) and len(v) > 120:
                    safe_res[k] = v[:117] + "..."
                elif isinstance(v, (str, int, float, bool)):
                    safe_res[k] = v
        cleaned.append({"tool": tool, "args": safe_args, "result": safe_res})
    return cleaned


def should_extract_skill(
    user_text: str,
    executed_steps: list[dict[str, Any]],
    final_reply: str,
    *,
    existing_skills: list[dict[str, Any]] | None = None,
) -> bool:
    """Gate auto-skill extraction: require >= 3 successful non-memory steps and no duplicate skill."""
    if not is_auto_skill_learning_enabled():
        return False
    if is_inside_subagent():
        return False
    clean_user = " ".join((user_text or "").split()).strip()
    if len(clean_user) < 12:
        return False
    if not (final_reply or "").strip():
        return False
    if _FAIL_REPLY_RE.search(final_reply or ""):
        return False

    good_steps = 0
    for st in executed_steps or []:
        if not isinstance(st, dict):
            continue
        tool = str(st.get("tool") or "").strip().lower()
        if not tool or tool == "memory":
            continue
        res = st.get("result") or {}
        if isinstance(res, dict):
            if "error" in res:
                continue
            status = str(res.get("status") or "").strip().lower()
            if status in {"error", "not_found", "needs_confirmation", "cancelled"}:
                continue
        good_steps += 1
    if good_steps < 3:
        return False

    skills = list_skills() if existing_skills is None else existing_skills
    user_words = _tokenize_words(clean_user)
    user_slug = _slugify_skill_name(clean_user[:48])
    for sk in skills:
        slug = str(sk.get("slug") or "")
        if slug and slug == user_slug:
            return False
        trig_words = _tokenize_words(f"{sk.get('name', '')} {sk.get('triggers', '')}")
        if len(user_words & trig_words) >= 2:
            return False
    return True


def _parse_json_object(raw: str) -> dict[str, Any] | None:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def extract_and_save_skill(
    agent: Any,
    user_text: str,
    executed_steps: list[dict[str, Any]],
    final_reply: str,
) -> dict[str, Any] | None:
    """Synthesize and persist a reusable SKILL.md if the recorded workflow is worth remembering."""
    if not should_extract_skill(user_text, executed_steps, final_reply):
        return None

    safe_steps = _sanitize_steps_for_skill(executed_steps)
    if len(safe_steps) < 3:
        return None

    prompt = (
        "Проанализируй выполненную многошаговую задачу ассистента.\n"
        "Нужно ли сохранить её как переиспользуемый пошаговый навык SKILL.md (например, сценарий работы с сайтом, программой, настройкой), "
        "который пользователь может повторять в будущем?\n"
        "НЕ сохраняй разовые бытовые мелочи без общего алгоритма (разовый поиск факта, простая смена громкости/темы).\n"
        "НИКОГДА не включай личные пароли, секреты и токены.\n\n"
        "Верни СТРОГО JSON-объект:\n"
        '{"should_save": true|false, "name": "Короткое название", '
        '"description": "Когда применять (1 фраза)", '
        '"triggers": "3-5 ключевых слов через запятую", '
        '"instructions": "Чёткий Markdown-чек-лист шагов 1..N с названиями инструментов"}\n\n'
        f"Запрос пользователя: {(user_text or '')[:350]}\n"
        f"Шаги инструментов: {json.dumps(safe_steps, ensure_ascii=False)[:2200]}\n"
        f"Итоговый ответ: {(final_reply or '')[:300]}"
    )

    raw_text = ""
    use_compat = get_llm_provider() == "openai_compat"
    if use_compat:
        try:
            from friday.core.openai_compat import is_openai_compat_configured, openai_compat_chat_completion

            if is_openai_compat_configured():
                res = openai_compat_chat_completion(
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.1,
                    max_tokens=700,
                )
                if res.get("ok"):
                    raw_text = str(res.get("content") or "")
        except Exception:
            raw_text = ""

    if not raw_text and getattr(agent, "_client", None) is not None:
        candidates = [getattr(agent, "model", FALLBACK_MODELS[0])] + [
            m for m in FALLBACK_MODELS if m != getattr(agent, "model", "")
        ]
        exhausted = getattr(agent, "_exhausted_models", set())
        dead = getattr(agent, "_dead_models", set())
        model_to_use = next((m for m in candidates if m not in exhausted and m not in dead), None)
        if model_to_use:
            try:
                resp = agent._client.models.generate_content(
                    model=model_to_use,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.1,
                        response_mime_type="application/json",
                    ),
                )
                raw_text = str(getattr(resp, "text", "") or "")
            except Exception:
                raw_text = ""

    if not raw_text:
        try:
            from friday.core.openai_compat import is_openai_compat_configured, openai_compat_chat_completion

            if is_openai_compat_configured():
                res = openai_compat_chat_completion(
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.1,
                    max_tokens=700,
                )
                if res.get("ok"):
                    raw_text = str(res.get("content") or "")
        except Exception:
            raw_text = ""

    parsed = _parse_json_object(raw_text)
    if not parsed or not bool(parsed.get("should_save")):
        return None

    name = str(parsed.get("name") or "").strip()[:80]
    instructions = str(parsed.get("instructions") or "").strip()
    if not name or len(instructions) < 25:
        return None

    saved = save_skill(
        name=name,
        description=str(parsed.get("description") or "").strip()[:220],
        instructions=instructions,
        triggers=str(parsed.get("triggers") or "").strip()[:180],
    )
    if saved.get("status") == "saved":
        log_event("SKILL_LEARNED", saved.get("slug", ""), name=name)
        return saved
    return None


def maybe_learn_skill_async(
    agent: Any,
    user_text: str,
    executed_steps: list[dict[str, Any]],
    final_reply: str,
    on_learned: Callable[[dict[str, Any]], None] | None = None,
) -> None:
    """Spawn a daemon thread to extract a reusable SKILL.md without blocking user reply."""
    cancel_ev = getattr(agent, "_cancel_event", None)
    if getattr(agent, "is_cancelled", False) or (cancel_ev is not None and cancel_ev.is_set()):
        return
    steps_copy = list(executed_steps or [])
    if not should_extract_skill(user_text, steps_copy, final_reply):
        return

    def _worker() -> None:
        try:
            saved = extract_and_save_skill(agent, user_text, steps_copy, final_reply)
            if saved and on_learned is not None:
                on_learned(saved)
        except Exception as exc:
            log_event("WARN", f"skill_learner: {exc}")

    submit_bg("skill-learner", _worker)
