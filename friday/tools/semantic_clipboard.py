"""Semantic Clipboard (X5): voice/AI-driven transformation & undo for Windows clipboard text."""

from __future__ import annotations

import re
import threading
from typing import Any

from google import genai
from google.genai import types

from friday.config import get_api_key, get_model_name
from friday.core.groq_client import groq_chat_completion
from friday.core.undo import record_undo
from friday.network import build_genai_http_options
from friday.tools.clipboard_guard import mark_self_clipboard_write
from friday.tools.pc_controls import (
    convert_keyboard_layout,
    read_clipboard_text,
    write_clipboard_text,
)
from friday.tools.windows_manager import paste_text_fast

_HISTORY_LOCK = threading.Lock()
_CLIPBOARD_HISTORY: list[str] = []
_MAX_HISTORY = 10

_SYSTEM_EDITOR_PROMPT = (
    "Ты — редактор текста в буфере обмена. Выполни инструкцию пользователя над переданным текстом. "
    "Верни ТОЛЬКО готовый результат — без пояснений, без кавычек, без фраз вроде 'Вот исправленный текст:'."
)


def _push_history(text: str) -> None:
    if not text:
        return
    with _HISTORY_LOCK:
        if not _CLIPBOARD_HISTORY or _CLIPBOARD_HISTORY[-1] != text:
            _CLIPBOARD_HISTORY.append(text)
            if len(_CLIPBOARD_HISTORY) > _MAX_HISTORY:
                del _CLIPBOARD_HISTORY[:-_MAX_HISTORY]


def _try_local_transform(src: str, instruction: str) -> str | None:
    """Apply instant zero-LLM transforms for deterministic formatting instructions."""
    low = (instruction or "").strip().lower()
    if any(k in low for k in ("раскладк", "клавиатур")):
        return convert_keyboard_layout(src)
    if any(k in low for k in ("заглавн", "капс", "верхний регистр", "uppercase")):
        return src.upper()
    if any(k in low for k in ("строчн", "нижний регистр", "lowercase")):
        return src.lower()
    if any(k in low for k in ("лишние пробелы", "убери пробелы", "в одну строку", "одной строкой")):
        return " ".join(src.split())
    return None


def _llm_transform(src: str, instruction: str) -> tuple[str, str]:
    """Run instruction over text via Groq (primary fast) with Gemini fallback."""
    user_msg = f"Инструкция: {instruction}\n\nТекст:\n{src[:12000]}"
    res = groq_chat_completion(
        messages=[
            {"role": "system", "content": _SYSTEM_EDITOR_PROMPT},
            {"role": "user", "content": user_msg},
        ],
        temperature=0.2,
        max_tokens=1500,
    )
    if res.get("ok"):
        out = str(res.get("content") or "").strip()
        if out:
            return out, f"groq:{res.get('model', '')}"

    api_key = get_api_key()
    if api_key:
        try:
            client = genai.Client(api_key=api_key, http_options=build_genai_http_options())
            resp = client.models.generate_content(
                model=get_model_name(),
                contents=user_msg,
                config=types.GenerateContentConfig(
                    system_instruction=_SYSTEM_EDITOR_PROMPT,
                    temperature=0.2,
                    max_output_tokens=1500,
                ),
            )
            out = str(getattr(resp, "text", "") or "").strip()
            if out:
                return out, f"gemini:{get_model_name()}"
        except Exception:
            pass

    return "", ""


def _strip_wrapper_quotes(original: str, result: str) -> str:
    clean = result.strip()
    if len(clean) >= 2 and not original.startswith(('"', "'", "«")) and (
        (clean.startswith('"') and clean.endswith('"'))
        or (clean.startswith("«") and clean.endswith("»"))
    ):
        clean = clean[1:-1].strip()
    return clean


def transform_clipboard_text(
    instruction: str,
    text: str | None = None,
    auto_paste: bool = False,
) -> dict[str, Any]:
    """Transform clipboard (or provided/selected) text per instruction and write back to clipboard."""
    inst = (instruction or "").strip() or "исправь ошибки"
    src = (text or "") if text is not None else ""
    if not src:
        clip = read_clipboard_text()
        src = str(clip.get("text") or "")
    if not src.strip():
        try:
            from friday.core.tools_facade import _read_selected_text

            sel = _read_selected_text()
            src = str(sel.get("text") or "")
        except Exception:
            src = ""

    if not src.strip():
        return {
            "status": "empty",
            "error": "Буфер обмена пуст — сначала скопируй или выдели текст.",
        }

    _push_history(src)

    local_out = _try_local_transform(src, inst)
    if local_out is not None:
        result, backend = local_out, "local"
    else:
        raw_out, backend = _llm_transform(src, inst)
        if not raw_out:
            return {
                "status": "error",
                "error": "Не удалось обработать текст через ИИ — проверь API-ключи.",
            }
        result = _strip_wrapper_quotes(src, raw_out)

    # Strip accidental leading prefix like "Результат:" if LLM added one
    result = re.sub(r"^(?:результат|перевод|исправленный\s+текст)\s*:\s*", "", result, flags=re.IGNORECASE).strip() or result

    mark_self_clipboard_write(result)
    wr = write_clipboard_text(result)
    if "error" in wr:
        return {"status": "error", "error": wr["error"]}

    try:
        record_undo(
            "clipboard_write",
            "изменение текста в буфере обмена",
            {"previous_text": src},
            source="semantic_clipboard",
        )
    except Exception:
        pass

    pasted = False
    if auto_paste:
        try:
            paste_text_fast(result, ensure_target=False)
            pasted = True
        except Exception:
            pasted = False

    return {
        "status": "ok",
        "backend": backend,
        "original_len": len(src),
        "result_len": len(result),
        "preview": result[:160],
        "result": result,
        "pasted": pasted,
    }


def undo_clipboard() -> dict[str, Any]:
    """Restore previous clipboard snapshot saved before semantic transformation."""
    with _HISTORY_LOCK:
        if not _CLIPBOARD_HISTORY:
            return {"status": "empty", "error": "История буфера пуста."}
        prev = _CLIPBOARD_HISTORY.pop()
    mark_self_clipboard_write(prev)
    wr = write_clipboard_text(prev)
    if "error" in wr:
        return {"status": "error", "error": wr["error"]}
    return {"status": "ok", "preview": prev[:120], "result": prev}
