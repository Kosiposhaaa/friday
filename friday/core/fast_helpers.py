"""Local normalization, time/date, math, and seek helpers for fast command routing."""

from __future__ import annotations

from datetime import datetime
import math
import re
import time
from typing import Any
from collections.abc import Callable

from friday.config import get_assistant_name, get_wake_words

StepCallback = Callable[[str, dict[str, Any], dict[str, Any], float], None]

_QUICK_SITES: dict[str, str] = {
    "ютуб": "https://www.youtube.com",
    "youtube": "https://www.youtube.com",
    "гугл": "https://www.google.com",
    "google": "https://www.google.com",
    "gemini": "https://gemini.google.com",
    "гемини": "https://gemini.google.com",
    "claude": "https://claude.ai",
    "клод": "https://claude.ai",
    "deepseek": "https://chat.deepseek.com",
    "perplexity": "https://www.perplexity.ai",
    "твич": "https://www.twitch.tv",
    "twitch": "https://www.twitch.tv",
    "вк": "https://vk.com",
    "vk": "https://vk.com",
    "гитхаб": "https://github.com",
    "github": "https://github.com",
    "чатгпт": "https://chatgpt.com",
    "chatgpt": "https://chatgpt.com",
}

_STT_TERM_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"(?<![а-яёa-z0-9])(?:{pat})(?![а-яёa-z0-9])", re.IGNORECASE), repl)
    for pat, repl in (
        (r"джемина[йи]|джимина[йи]|гемини|жемина[йи]|жимина[йи]|джемини|джемена[йи]", "Gemini"),
        (r"чат\s*[жг]пт|чат[жг]пт", "ChatGPT"),
        (r"ауграм\w*|аюграм\w*|айюграм\w*", "AyuGram"),
        (r"брейв\w*|брэйв\w*", "Brave"),
        (r"спотик\w*|спотифай\w*", "Spotify"),
        (r"антигравити\w*", "Antigravity"),
        (r"перплексити\w*", "Perplexity"),
        (r"дипсик\w*", "DeepSeek"),
        (r"харнес\w*|гарнес\w*", "Harness"),
        (r"клауд\s+код\w*|клод\s+код\w*", "Claude Code"),
        (r"клод(?:а|у|ом|е)?", "Claude"),
        (r"ви\s*эс\s*код\w*", "VS Code"),
    )
)

_AI_CTX_RE = re.compile(
    r"(?:расскаж|сравни|кто\s+лучше|что\s+лучше|нейросет|модел|ии|llm|ai|"
    r"gemini|deepseek|chatgpt|gpt|antigravity|harness|codex|cursor)",
    re.IGNORECASE,
)
_REAL_CLOUD_RE = re.compile(r"(?:google\s+cloud|гугл\s+клауд|icloud|облак)", re.IGNORECASE)
_CLOUD_WORD_RE = re.compile(r"(?<![а-яёa-z0-9])(?:cloud|клауд)(?![а-яёa-z0-9])", re.IGNORECASE)


def normalize_stt_terms(text: str) -> str:
    """Correct common Russian STT phonetic distortions of app and AI service names."""
    res = text or ""
    for pat, repl in _STT_TERM_RULES:
        res = pat.sub(repl, res)
    if _CLOUD_WORD_RE.search(res) and _AI_CTX_RE.search(res) and not _REAL_CLOUD_RE.search(res):
        res = _CLOUD_WORD_RE.sub("Claude", res)
    return res

_MULTI_STEP_HINTS = (
    " и ",
    " потом ",
    " затем ",
    " напиши",
    " найди",
    " включи",
    " переключи",
    " сериал",
    " фильм",
    " сезон",
    " сери",
    " аккаунт",
    " скажи",
    " отправ",
    " модель",
)

_OPEN_APP_RE = re.compile(
    r"^(?:открой|включи|вруби|запусти|переключи(?:сь)?\s+на|покажи)(?:\s+мне|\s+пожалуйста|\s+плиз)?\s+(.+)$",
    re.IGNORECASE,
)


def _emit(
    on_step: StepCallback | None,
    name: str,
    args: dict[str, Any],
    result: dict[str, Any],
    t0: float,
) -> None:
    if on_step:
        try:
            on_step(name, args, result, round((time.perf_counter() - t0) * 1000, 1))
        except Exception:
            pass


def _strip_wake_prefix(low_text: str) -> str:
    asst = get_assistant_name().strip().lower()
    words = sorted(
        {w for w in (*get_wake_words(), asst, "пятница", "пятницу", "пятничка", "friday") if w},
        key=len,
        reverse=True,
    )
    alt = "|".join(re.escape(w) for w in words)
    if not alt:
        return low_text
    return re.sub(rf"^(?:(?:hey|ok|yo|эй|хей|окей|слушай)[,\s]+)?(?:{alt})[,\s]+", "", low_text).strip()


_RU_NUM_WORDS: dict[str, int] = {
    "один": 1, "одна": 1, "одну": 1,
    "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18,
    "девятнадцать": 19, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
}


_RU_ORDINAL_STEMS: tuple[tuple[str, int], ...] = (
    ("пятидесят", 50), ("сороков", 40), ("тридцат", 30),
    ("двадцат", 20), ("девятнадцат", 19), ("восемнадцат", 18), ("семнадцат", 17),
    ("шестнадцат", 16), ("пятнадцат", 15), ("четырнадцат", 14), ("тринадцат", 13),
    ("двенадцат", 12), ("одиннадцат", 11), ("десят", 10), ("девят", 9),
    ("восьм", 8), ("седьм", 7), ("шест", 6), ("пят", 5),
    ("четв[её]рт", 4), ("трет(?:ьего|ьему|ьим|ьем|ья|ью|ье|ьи|ий)", 3), ("втор", 2), ("перв", 1),
)
_RU_ORDINAL_RE = re.compile(
    r"\b(" + "|".join(f"(?:{stem})(?:ый|ой|ий|ая|яя|ое|ее|ую|юю|ого|его|ому|ему|ым|им|ом|ем|ые|ие)?" for stem, _ in _RU_ORDINAL_STEMS) + r")\b",
    re.IGNORECASE,
)


def _ordinals_to_digits(text: str) -> str:
    """Convert Russian ordinal adjectives (e.g. 'третью', 'второй') into cardinal digits."""
    def _repl(m: re.Match[str]) -> str:
        tok = m.group(1).lower()
        for stem, val in _RU_ORDINAL_STEMS:
            if re.match(rf"^(?:{stem})", tok):
                return str(val)
        return tok

    return _RU_ORDINAL_RE.sub(_repl, text or "")


def _words_to_digits(text: str) -> str:
    """Convert basic Russian spoken cardinal words into digits for duration parsing."""
    tokens = text.split()
    out: list[str] = []
    acc = 0
    for tok in tokens:
        val = _RU_NUM_WORDS.get(tok)
        if val is not None:
            if val >= 20 and acc == 0:
                acc = val
            elif acc >= 20 and val < 10:
                acc += val
            else:
                if acc:
                    out.append(str(acc))
                acc = val
        elif tok.isdigit() and acc >= 20 and 1 <= int(tok) <= 9:
            acc += int(tok)
        else:
            if acc:
                out.append(str(acc))
                acc = 0
            out.append(tok)
    if acc:
        out.append(str(acc))
    return " ".join(out)


def _extract_duration_seconds(expr: str) -> int | None:
    """Extract duration/timestamp in seconds from clock ('12:30') or Russian units."""
    norm = _words_to_digits(_ordinals_to_digits(expr.lower().strip()))
    # Reorder conversational 'минут через 10' / 'часа через 2' -> '10 минут' / '2 часа'
    norm = re.sub(
        r"\b(час(?:а|ов)?|ч|минут(?:у|ы|ок)?|мин|секунд(?:у|ы|очек)?|сек)\s+через\s+(\d+)\b",
        r"\2 \1",
        norm,
    )
    clock_m = re.search(r"\b(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?\b", norm)
    if clock_m:
        a = int(clock_m.group(1))
        b = int(clock_m.group(2))
        c = int(clock_m.group(3)) if clock_m.group(3) else None
        return (a * 3600 + b * 60 + c) if c is not None else (a * 60 + b)

    total = 0
    matched = False
    if "полчаса" in norm:
        total += 1800
        matched = True
    if "полминуты" in norm or "пол минуты" in norm:
        total += 30
        matched = True

    for hm in re.finditer(r"\b(?:(\d+)\s+)?(?:час(?:а|ов)?|ч)\b", norm):
        val = int(hm.group(1)) if hm.group(1) else 1
        total += val * 3600
        matched = True
    for mm in re.finditer(r"\b(?:(\d+)\s+)?(?:минут(?:у|ы)?|мин)\b", norm):
        val = int(mm.group(1)) if mm.group(1) else 1
        total += val * 60
        matched = True
    for sm in re.finditer(r"\b(?:(\d+)\s+)?(?:секунд(?:у|ы)?|сек)\b", norm):
        val = int(sm.group(1)) if sm.group(1) else 1
        total += val
        matched = True

    if matched:
        return total
    return None


def _parse_russian_video_seek(text: str) -> tuple[str, int] | None:
    """Parse instant Russian video seek commands into ('seek'|'forward'|'backward', seconds)."""
    low = (text or "").strip().lower()
    if not low:
        return None
    if re.search(r"(?:перемота|верн|мота)\w*\s+(?:в\s+начал|на\s+начал|сначал)|^в\s+начал[оа]\s+видео$", low):
        return ("seek", 0)

    has_seek_verb = bool(re.search(r"\b(?:перемота\w*|отмота\w*|мота\w*)\b", low))
    is_dir_offset = bool(re.match(r"^(?:впер[её]д|назад)\s+на\s+", low))
    if not has_seek_verb and not is_dir_offset:
        return None

    secs = _extract_duration_seconds(low)
    if secs is None:
        return None

    if "отмота" in low or "назад" in low:
        return ("backward", secs)
    if "вперёд" in low or "вперед" in low or "ещё на" in low or "еще на" in low or is_dir_offset:
        return ("forward", secs)
    return ("seek", secs)


def _format_mmss(total_sec: int) -> str:
    sec = max(0, int(total_sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


_RU_WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_RU_MONTHS = (
    "", "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def _format_calc_num(val: float) -> str:
    if not math.isfinite(val):
        return "бесконечность"
    if abs(val - round(val)) < 1e-7:
        return str(int(round(val)))
    return f"{val:.4f}".rstrip("0").rstrip(".")


def _parse_num_token(tok: str) -> float:
    return float(tok.replace(" ", "").replace(",", "."))


def _answer_local_time_date(low_no_wake: str, now_dt: datetime | None = None) -> str | None:
    now = now_dt or datetime.now()
    clean = re.sub(r"^(?:а\s+|ну\s+|скажи\s+|подскажи\s+)+", "", (low_no_wake or "").strip(" .,!?")).strip()
    has_time = bool(
        re.search(
            r"\b(?:сколько|который)(?:\s+сейчас)?\s+(?:час|времени|время)\b|"
            r"\bвремя\s+сколько\b|\bвремя\s+сейчас\b|\bкоторый\s+час\b",
            clean,
        )
    )
    has_date = bool(
        re.search(
            r"\b(?:какое|какая)(?:\s+сегодня)?\s+(?:число|дата)\b|"
            r"\b(?:число|дата)\s+сегодня\b|"
            r"\b(?:какой|что)(?:\s+сегодня)?\s+день\s+недели\b|"
            r"\bсегодня\s+какое\s+число\b",
            clean,
        )
    )
    if has_time and has_date:
        wd = _RU_WEEKDAYS[now.weekday()]
        mon = _RU_MONTHS[now.month]
        return f"Сегодня {wd}, {now.day} {mon} {now.year} года, сейчас {now.strftime('%H:%M')}."
    if has_time and len(clean.split()) <= 6:
        return f"Сейчас {now.strftime('%H:%M')}."
    if has_date and len(clean.split()) <= 6:
        wd = _RU_WEEKDAYS[now.weekday()]
        mon = _RU_MONTHS[now.month]
        return f"Сегодня {wd}, {now.day} {mon} {now.year} года."
    return None


def _eval_local_russian_math(low_no_wake: str) -> str | None:
    s = re.sub(
        r"^(?:а\s+)?(?:посчитай|вычисли|сколько\s+будет|чему\s+равн[оа]|сколько\s+составит)\s+",
        "",
        low_no_wake.strip(" .,!?"),
    ).strip()
    if not s:
        return None
    s = _words_to_digits(s)
    num_p = r"(-?\d+(?:[.,]\d+)?)"

    pct_of = re.fullmatch(rf"{num_p}\s*(?:%|процент\w*)\s+от\s+{num_p}", s)
    if pct_of:
        p, base = _parse_num_token(pct_of.group(1)), _parse_num_token(pct_of.group(2))
        return f"{_format_calc_num(base * p / 100.0)}."

    pct_adj = re.fullmatch(rf"{num_p}\s+(плюс|минус|\+|-)\s+{num_p}\s*(?:%|процент\w*)", s)
    if pct_adj:
        base = _parse_num_token(pct_adj.group(1))
        op = pct_adj.group(2)
        p = _parse_num_token(pct_adj.group(3))
        res = base * (1.0 + p / 100.0) if op in {"плюс", "+"} else base * (1.0 - p / 100.0)
        return f"{_format_calc_num(res)}."

    sqrt_m = re.fullmatch(rf"(?:квадратный\s+)?корень\s+из\s+{num_p}", s)
    if sqrt_m:
        v = _parse_num_token(sqrt_m.group(1))
        if v < 0:
            return "Нельзя извлечь корень из отрицательного числа."
        return f"{_format_calc_num(math.sqrt(v))}."

    pow_m = re.fullmatch(rf"{num_p}\s+в\s+(?:(квадрате|кубе)|степени\s+{num_p})", s)
    if pow_m:
        base = _parse_num_token(pow_m.group(1))
        exp = 2.0 if pow_m.group(2) == "квадрате" else (3.0 if pow_m.group(2) == "кубе" else _parse_num_token(pow_m.group(3)))
        if abs(exp) > 20:
            return None
        return f"{_format_calc_num(base ** exp)}."

    bin_m = re.fullmatch(
        rf"{num_p}\s*(плюс|минус|умножить\s+на|на|разделить\s+на|поделить\s+на|делить\s+на|[+\-*/×÷xх])\s*{num_p}",
        s,
    )
    if bin_m:
        a = _parse_num_token(bin_m.group(1))
        op = re.sub(r"\s+", " ", bin_m.group(2).strip())
        b = _parse_num_token(bin_m.group(3))
        if op in {"плюс", "+"}:
            return f"{_format_calc_num(a + b)}."
        if op in {"минус", "-"}:
            return f"{_format_calc_num(a - b)}."
        if op in {"умножить на", "на", "*", "×", "x", "х"}:
            return f"{_format_calc_num(a * b)}."
        if b == 0:
            return "На ноль делить нельзя."
        return f"{_format_calc_num(a / b)}."
    return None
