"""0-token personal profile interview builder producing compact profile.md."""

from __future__ import annotations

from typing import Any

PROFILE_INTERVIEW_QUESTIONS: tuple[dict[str, str], ...] = (
    {"id": "name", "label": "Как к тебе обращаться?", "placeholder": "Например: Алексей"},
    {"id": "tone", "label": "Стиль общения", "placeholder": "concise | witty | friendly"},
    {"id": "occupation", "label": "Чем занимаешься / интересы", "placeholder": "Например: разработка на Python, игры, монтаж"},
    {"id": "media_sites", "label": "Любимые сайты (кино, музыка)", "placeholder": "Например: Кинопоиск, YouTube, Spotify"},
    {"id": "city", "label": "Город / часовой пояс", "placeholder": "Например: Москва"},
    {"id": "avoid", "label": "Что раздражает / чего избегать", "placeholder": "Например: без длинных лекций и лишних извинений"},
)

_TONE_LABELS: dict[str, str] = {
    "concise": "кратко, чётко и без воды",
    "witty": "с лёгким юмором и живым характером",
    "friendly": "дружелюбно, тепло и понятно",
}


def _clean_field(val: Any, limit: int = 140) -> str:
    txt = " ".join(str(val or "").strip().split())
    if len(txt) > limit:
        return txt[: limit - 1].rstrip() + "…"
    return txt


def build_profile_md_from_answers(answers: dict[str, Any], *, max_chars: int = 700) -> str:
    """Build a compact <= max_chars Russian Markdown profile.md strictly without LLM tokens."""
    if not isinstance(answers, dict):
        return ""

    name = _clean_field(answers.get("name"), 60)
    tone_raw = _clean_field(answers.get("tone"), 40).lower()
    tone = _TONE_LABELS.get(tone_raw, _clean_field(answers.get("tone"), 80))
    occupation = _clean_field(answers.get("occupation"), 140)
    media_sites = _clean_field(answers.get("media_sites"), 140)
    city = _clean_field(answers.get("city"), 70)
    avoid = _clean_field(answers.get("avoid"), 140)

    lines: list[str] = ["# О пользователе"]
    if name:
        lines.append(f"- Имя: {name}")
    if tone:
        lines.append(f"- Стиль ответов: {tone}")
    if occupation:
        lines.append(f"- Занятия и интересы: {occupation}")
    if media_sites:
        lines.append(
            f"- Предпочитаемые сайты и сервисы: {media_sites} "
            "(если на названном сайте ничего не нашлось — сначала проверь опечатку на нём, "
            "а при переходе на другой сайт предупреди пользователя)"
        )
    if city:
        lines.append(f"- Город: {city}")
    if avoid:
        lines.append(f"- Избегать: {avoid}")

    if len(lines) <= 1:
        return ""

    out = "\n".join(lines).strip()
    if len(out) > max_chars:
        trimmed: list[str] = []
        used = 0
        for line in lines:
            cost = len(line) + (1 if trimmed else 0)
            if used + cost <= max_chars:
                trimmed.append(line)
                used += cost
            elif trimmed:
                break
        out = "\n".join(trimmed)
        if len(out) > max_chars:
            out = out[: max_chars - 1].rstrip() + "…"
    return out


def merge_profile_md(existing_md: str, generated_md: str, *, replace: bool = True) -> str:
    """Merge or replace existing profile.md content safely."""
    gen = (generated_md or "").strip()
    cur = (existing_md or "").strip()
    if not gen:
        return cur
    if replace or not cur:
        return gen
    if gen in cur:
        return cur
    return f"{cur}\n\n{gen}".strip()
