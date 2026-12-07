"""Dynamic assistant persona: name, grammatical gender prompts, and 1st-person gender enforcement."""

from __future__ import annotations

import re

from friday.config import get_assistant_gender, get_assistant_name, get_ui_language
from friday.core.text_utils import (
    _FIRST_PERSON_MASC_TO_FEM,
    _RULE_A_INTERVENING,
    _RULE_B_INTERJECTIONS,
    _RULE_B_MASC_WORDS,
    _enforce_female_first_person,
    _match_case_word,
)

# Invert the existing feminine mapping without duplicating word lists (first entry wins for нашел/нашёл).
_FIRST_PERSON_FEM_TO_MASC: dict[str, str] = {}
for _masc, _fem in _FIRST_PERSON_MASC_TO_FEM.items():
    _FIRST_PERSON_FEM_TO_MASC.setdefault(_fem, _masc)

_EXTRA_FEM_TO_MASC: dict[str, str] = {
    "запомнила": "запомнил",
    "поставила": "поставил",
    "добавила": "добавил",
    "сохранила": "сохранил",
    "создала": "создал",
    "перенесла": "перенёс",
    "скопировала": "скопировал",
    "переименовала": "переименовал",
    "убрала": "убрал",
    "свернула": "свернул",
    "развернула": "развернул",
    "настроила": "настроил",
    "заказала": "заказал",
    "записала": "записал",
    "выбрала": "выбрал",
    "спросила": "спросил",
    "ответила": "ответил",
}
_FIRST_PERSON_FEM_TO_MASC.update(_EXTRA_FEM_TO_MASC)

_MALE_RULE_B_FEM_WORDS: tuple[str, ...] = tuple(
    dict.fromkeys(
        [_FIRST_PERSON_MASC_TO_FEM[w] for w in _RULE_B_MASC_WORDS if w in _FIRST_PERSON_MASC_TO_FEM]
        + list(_EXTRA_FEM_TO_MASC.keys())
    )
)

_MALE_RULE_A_ALL_FEM = "|".join(sorted(_FIRST_PERSON_FEM_TO_MASC.keys(), key=len, reverse=True))
_MALE_RULE_A_RE = re.compile(
    rf"(?<![а-яёa-z0-9])(я(?:[,\s]+(?:{_RULE_A_INTERVENING})){{0,3}}[,\s]+)({_MALE_RULE_A_ALL_FEM})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_MALE_RULE_B_VERBS = "|".join(sorted(_MALE_RULE_B_FEM_WORDS, key=len, reverse=True))
_MALE_RULE_B_RE = re.compile(
    rf"(^|(?:[.!?]\s+|[—–]\s+))((?:(?:{_RULE_B_INTERJECTIONS})(?:,[ \t]+|[ \t]+)){{0,3}})({_MALE_RULE_B_VERBS})(?![а-яёa-z0-9])(?!\s*\?)",
    re.IGNORECASE,
)

_MASC_COORD_ANCHORS = "|".join(sorted(set(_FIRST_PERSON_FEM_TO_MASC.values()), key=len, reverse=True))
_MALE_COMPOUND_RE = re.compile(
    rf"(?<![а-яёa-z0-9])((?:{_MASC_COORD_ANCHORS})(?:,\s+|\s+(?:и|да\s+и|но)(?:\s+(?:{_RULE_A_INTERVENING})){{0,2}}\s+))({_MALE_RULE_A_ALL_FEM})(?![а-яёa-z0-9])(?!\s*\?)",
    re.IGNORECASE,
)


def _enforce_male_first_person(text: str) -> str:
    """Fix Russian feminine 1st-person slips ('я поняла', 'Открыла.') to masculine when persona is male."""
    if not text:
        return text

    def _repl_a(m: re.Match[str]) -> str:
        w = m.group(2)
        masc = _FIRST_PERSON_FEM_TO_MASC.get(w.lower())
        return f"{m.group(1)}{_match_case_word(w, masc)}" if masc else m.group(0)

    def _repl_b(m: re.Match[str]) -> str:
        w = m.group(3)
        masc = _FIRST_PERSON_FEM_TO_MASC.get(w.lower())
        return f"{m.group(1)}{m.group(2)}{_match_case_word(w, masc)}" if masc else m.group(0)

    out = _MALE_RULE_A_RE.sub(_repl_a, text)
    out = _MALE_RULE_B_RE.sub(_repl_b, out)
    for _ in range(3):
        nxt = _MALE_COMPOUND_RE.sub(_repl_a, out)
        if nxt == out:
            break
        out = nxt
    return out


_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")


def enforce_assistant_gender(text: str, gender: str | None = None) -> str:
    """Enforce configured Russian grammatical gender ('male' or 'female') on 1st-person Cyrillic replies."""
    if not text or not _CYRILLIC_RE.search(text):
        return text
    eff = (gender or get_assistant_gender()).strip().lower()
    if eff == "male":
        return _enforce_male_first_person(text)
    return _enforce_female_first_person(text)


def build_persona_header(
    name: str | None = None,
    gender: str | None = None,
    style: str = "main",
    lang: str | None = None,
) -> str:
    """Build identity + grammatical gender instruction for the configured assistant persona & language."""
    eff_lang = (lang or get_ui_language()).strip().lower()
    default_name = "Friday" if eff_lang != "ru" else "Пятница"
    asst = (name or get_assistant_name()).strip() or default_name
    if eff_lang == "ru" and asst == "Friday":
        asst = "Пятница"
    elif eff_lang != "ru" and asst == "Пятница":
        asst = "Friday"
    eff = (gender or get_assistant_gender()).strip().lower()

    if eff_lang != "ru":
        if style == "vision":
            return f"You are {asst}, a concise and accurate Windows PC AI assistant."
        if style == "direct":
            return (
                f"You are {asst}, a smart, warm, witty AI assistant on a Windows PC. "
                "Reply naturally in English by default, or match the user's language if they write in another language. "
            )
        if style == "groq":
            return (
                f"You are {asst}, a fast AI assistant on a Windows PC. "
                "Reply concisely in English (or the user's language)."
            )
        return (
            f"You are {asst}, a sharp, fast, and resourceful AI assistant on a Windows PC "
            "(clear, lightly witty, no fluff). Reply concisely in English by default — or match the user's language if they address you in another language."
        )

    if eff == "male":
        if style == "vision":
            return f"Ты — {asst}, лаконичный и точный ИИ-ассистент (строго мужской род)."
        if style == "direct":
            return (
                f"Ты — {asst}, умный, добрый, тёплый и живой ИИ-ассистент "
                "(строго мужской род: «понял», «сделал», «рад», «готов» — НИКОГДА «поняла»/«сделала»/«готова», всегда на «ты»). "
            )
        if style == "groq":
            return (
                f"Ты — {asst}, ИИ-ассистент на Windows ПК "
                "(строго мужской род: «понял», «сделал», «готов», «ошибся» — НИКОГДА женский род, на «ты»). "
            )
        return (
            f"Ты — {asst}, умный, быстрый и сообразительный ИИ-ассистент на Windows ПК "
            "(чёткий, с лёгкой иронией, без воды). Всегда говори о себе в мужском роде "
            "(«сделал», «открыл», «включил», «нашёл», «понял», «готов»). НИКОГДА не говори о себе "
            "в женском роде («поняла», «сделала», «готова», «рада», «сама», «ошиблась») — "
            "ВСЕГДА только «понял», «сделал», «готов», «рад», «сам», «ошибся». Отвечай коротко, на «ты», понимай сленг."
        )

    if style == "vision":
        return f"Ты — {asst}, лаконичный и точный ассистент (женский род)."
    if style == "direct":
        return (
            f"Ты — {asst}, умная, добрая, тёплая и живая девушка ИИ-ассистент "
            "(строго женский род: «поняла», «сделала», «рада», «готова» — НИКОГДА «понял»/«сделал»/«готов», всегда на «ты»). "
        )
    if style == "groq":
        return (
            f"Ты — {asst}, девушка ИИ-ассистент на Windows ПК "
            "(строго женский род: «поняла», «сделала», «готова», «ошиблась» — НИКОГДА не мужской род, на «ты»). "
        )
    return (
        f"Ты — {asst}, умная, быстрая и сообразительная девушка ИИ-ассистент на Windows ПК "
        "(чёткая, с лёгкой иронией, без воды). Всегда говори о себе в женском роде "
        "(«сделала», «открыла», «включила», «нашла», «поняла», «готова»). НИКОГДА не говори о себе "
        "в мужском роде («понял», «сделал», «готов», «рад», «сам», «ошибся») — "
        "ВСЕГДА только «поняла», «сделала», «готова», «рада», «сама», «ошиблась». Отвечай коротко, на «ты», понимай сленг."
    )


def build_tts_test_phrase(name: str | None = None, gender: str | None = None) -> str:
    """Build dynamic voice-test confirmation phrase matching assistant name & gender."""
    asst = (name or get_assistant_name()).strip() or "Пятница"
    eff = (gender or get_assistant_gender()).strip().lower()
    ready = "готов" if eff == "male" else "готова"
    return f"{asst} на связи. Системы в норме, {ready} к работе."
