"""Zero-token deterministic fast-route for capability discovery & command examples."""

from __future__ import annotations

import re
import time
from typing import Any

from friday.core.capabilities import get_capabilities_snapshot, set_pending_ui_card
from friday.core.fast_helpers import StepCallback

_CREATIVE_OR_TOPIC_BYPASS_RE = re.compile(
    r"(?:"
    r"подробн|детальн|страниц|сайт|лендинг|html|презентац|пост|стать|"
    r"напиши|сделай|создай|генерир|подготовь|"
    r"detailed|page|website|write|build|create|"
    r"\b(?:про|о|об|about)\s+\w+"
    r")",
    re.IGNORECASE,
)

_RU_TRIGGERS = {
    "что ты умеешь",
    "что ты можешь",
    "что умеешь",
    "что ты умеешь делать",
    "что можешь делать",
    "какие у тебя команды",
    "какие команды",
    "список команд",
    "мои команды",
    "твои команды",
    "твои функции",
    "какие у тебя функции",
    "твои возможности",
    "какие у тебя возможности",
    "твои фичи",
    "какие у тебя фичи",
    "помощь",
    "справка",
    "чем ты можешь помочь",
    "как тобой пользоваться",
}

_EN_TRIGGERS = {
    "what can you do",
    "what are your capabilities",
    "what are your features",
    "what commands do you have",
    "your capabilities",
    "your features",
    "your commands",
    "list commands",
    "show commands",
    "commands",
    "help",
    "how can you help",
}

_POLITE_STRIP_RE = re.compile(
    r"^(?:пожалуйста|плиз|подскажи|скажи|расскажи|покажи|please|tell me|show me)\s+|\s+(?:пожалуйста|плиз|please)$",
    re.IGNORECASE,
)


def route_capabilities(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Handle standalone 'what can you do / commands / help' locally with 0 LLM tokens."""
    clean = re.sub(r"[?!.,:;\"'«»\-]+", " ", (low_no_wake or "").strip().lower()).strip()
    clean = re.sub(r"\s+", " ", clean)
    if not clean:
        return None
    if _CREATIVE_OR_TOPIC_BYPASS_RE.search(clean):
        return None

    for _ in range(2):
        stripped = _POLITE_STRIP_RE.sub("", clean).strip()
        if stripped == clean:
            break
        clean = stripped

    if clean in _RU_TRIGGERS:
        lang = "ru"
    elif clean in _EN_TRIGGERS:
        lang = "en"
    else:
        return None

    t0 = time.perf_counter()
    snap = get_capabilities_snapshot(lang=lang)
    set_pending_ui_card(snap["card"])
    fr._emit(
        on_step,
        "fast_capabilities",
        {"lang": lang},
        {"status": "ok", "ready_count": snap["ready_count"]},
        t0,
    )
    return str(snap["spoken_summary"])
