"""Text matching, proxy parsing, QR SVG, desktop detection, and cameo helpers for AyuGram."""

from __future__ import annotations

import difflib
import html
import re
import time
from typing import Any
from urllib.parse import urlparse

import segno
import socks

from friday.config import get_assistant_name, get_ayugram_away_signature
from friday.network import build_telethon_client_proxy_kwargs, build_telethon_proxy

_CYR_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _slugify(label: str) -> str:
    raw = (label or "").strip().lower()
    lat = "".join(_CYR_MAP.get(ch, ch) for ch in raw)
    slug = re.sub(r"[^a-z0-9_-]+", "_", lat).strip("_")
    return slug or f"acc_{int(time.time())}"


def _translit(text: str) -> str:
    s = (text or "").strip().lower()
    return "".join(_CYR_MAP.get(ch, ch) for ch in s)


def _ru_stem(word: str) -> str:
    """Strip common Russian/diminutive case endings so inflected names ('алексею'/'алёше') match 'Alex'."""
    w = (word or "").strip().lower()
    for suf in ("ами", "ями", "ой", "ей", "ом", "ем", "ов", "ев", "ию", "ие", "ия", "е", "и", "у", "ю", "а", "я", "ы"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)]
            break
    if w.endswith("ь") and len(w) >= 4:
        w = w[:-1]
    return w


def _match_score(query: str, name: str, username: str) -> int:
    """Return relevance score (0 = no match, higher = better) with Russian case/diminutive tolerance."""
    q = (query or "").strip().lower().lstrip("@")
    if not q:
        return 0
    nl = (name or "").strip().lower()
    ul = (username or "").strip().lower().lstrip("@")
    if ul and q == ul:
        return 100
    if nl and q == nl:
        return 95
    if ul and q in ul:
        return 86
    if nl and q in nl:
        return 84

    qt = _translit(q)
    nt = _translit(nl)
    if qt and (qt == ul or qt == nt):
        return 82
    if qt and len(qt) >= 3 and ((ul and qt in ul) or (nt and qt in nt)):
        return 78

    q_stem = _ru_stem(q)
    q_stem_t = _translit(q_stem)
    if q_stem_t and len(q_stem_t) >= 3:
        for cand in (ul, nt):
            if not cand:
                continue
            if q_stem_t == cand:
                return 81
            if cand.startswith(q_stem_t):
                return 76
            if q_stem_t in cand:
                return 74

    # Fuzzy transliterated ratio fallback (e.g. slight spelling differences)
    best = 0
    for target_s in (ul, nt):
        if not target_s or not qt:
            continue
        for tok in [target_s, *re.split(r"[\s_.-]+", target_s)]:
            if len(tok) < 3:
                continue
            ratio = difflib.SequenceMatcher(None, qt, tok).ratio()
            if ratio >= 0.72:
                best = max(best, int(round(ratio * 82)))
    return best


def _parse_telethon_proxy() -> dict[str, Any] | None:
    return build_telethon_proxy()


def _build_telethon_proxy_kwargs() -> dict[str, Any]:
    return build_telethon_client_proxy_kwargs()


def _render_qr_svg(url: str) -> str:
    return segno.make(url).svg_data_uri(
        scale=6,
        border=2,
        dark="#0f172a",
        light="#ffffff",
    )


def _sender_title(ent: Any) -> str:
    if ent is None:
        return "Неизвестно"
    first = getattr(ent, "first_name", None) or ""
    last = getattr(ent, "last_name", None) or ""
    full = f"{first} {last}".strip()
    if full:
        return full
    title = getattr(ent, "title", None) or ""
    if title:
        return str(title)
    uname = getattr(ent, "username", None) or ""
    return f"@{uname}" if uname else str(getattr(ent, "id", "Контакт"))


def _detect_desktop_ayugram_window() -> tuple[int, str]:
    """Return (hwnd, title) of the visible desktop AyuGram.exe window if running."""
    try:
        import psutil
        import win32gui
        import win32process
    except Exception:
        return 0, ""

    found: list[tuple[int, str]] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid <= 0:
                return True
            pname = (psutil.Process(pid).name() or "").lower()
            if "ayugram" in pname:
                found.append((hwnd, title))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        return 0, ""
    return found[0] if found else (0, "")


def _clean_window_title(title: str) -> str:
    cleaned = re.sub(r"[\u200e\u200f\ufeff]", "", title or "")
    cleaned = re.sub(r"\(\d+\)\s*$", "", cleaned).strip()
    return cleaned


_CAMEO_BAD_PREFIX_WORDS = (
    "сегодня",
    "завтра",
    "послезавтра",
    "вчера",
    "ура",
    "наконец",
    "наконец-то",
    "день",
    "уже",
    "опять",
    "снова",
    "просто",
    "чёрная",
    "черная",
    "страстная",
    "великая",
    "святая",
)
_CAMEO_VERB_WORDS = (
    "рассуди|подтверди|скажи|ответь|помоги|объясни|загугли|погугли|проверь|глянь|посмотри|"
    "посчитай|переведи|кто|что|как|почему|зачем|сколько|когда|где|ты|верно|правда|согласна|"
    "права|прав|так|давай|ну|выручай|поддержи|оцени|разберись|реши|подскажи|расскажи|напомни|"
    "поясни|докажи|поддакни|выскажись"
)
_CAMEO_TAIL_PHRASES = (
    r"так\s+ведь|верно(?:\s+же)?|правда(?:\s+же)?|согласна|подтверди|рассуди|скажи|помоги|"
    r"объясни|как\s+думаешь|что\s+думаешь|как\s+считаешь|не\s+так\s+ли|правильно(?:\s+же)?|да"
)


def extract_chat_cameo_trigger(text: str, assistant_name: str = "") -> tuple[bool, str]:
    """Detect intentional outgoing invocations of Friday in Telegram chat while rejecting weekday talk."""
    clean = (text or "").strip()
    if not clean or len(clean) > 1000:
        return False, ""

    asst = (assistant_name or get_assistant_name() or "Пятница").strip() or "Пятница"
    asst_low = asst.lower()
    low = clean.lower()

    # Reject Friday's own formatted replies / Away signatures immediately.
    sig_low = (get_ayugram_away_signature() or "").strip().lower()
    if (
        low.startswith(f"{asst_low}:")
        or low.startswith("пятница:")
        or low.startswith("— пятница")
        or low.startswith("⚡ пятница")
        or (sig_low and sig_low in low)
    ):
        return False, ""

    base_names = ["пятница", "пятничка", "friday"]
    if asst_low not in base_names:
        base_names.append(asst_low)
    name_pat = "|".join(re.escape(n) for n in base_names)

    # Mask casual weekday expressions so they never trigger cameo on their own,
    # while keeping genuine vocative calls in another part of the sentence intact.
    masked = re.sub(
        rf"(?i)\b(?:в|на|до|с|со|к|по|про|за|после|перед|ближе\s+к)\s+(?:эту\s+|следующую\s+|прошлую\s+|ближайшую\s+|каждую\s+)?(?:пятниц[уыеао]\w*|{name_pat})\b",
        " ",
        clean,
    )
    masked = re.sub(
        r"(?i)\b(?:сегодня|завтра|послезавтра|вчера|уже|наконец(?:-то)?|ура|ч[её]рная|страстная|великая|святая)\s*,?\s*пятниц[аыуе]\b",
        " ",
        masked,
    )
    masked = re.sub(
        r"(?i)\bпятница\s+(?:13(?:-?е)?|тринадцат\w*|вечер(?:ом)?|утром|дн[её]м|ночью|развратница|пришла|наступила|кончилась|прошла|будет|была|уже|сегодня|завтра|наконец|ура|кайф|топ|огонь|выходн\w*)\b",
        " ",
        masked,
    )
    masked = re.sub(r"\s+", " ", masked).strip()
    if not masked:
        return False, ""

    # a) Explicit @пятница / @friday mention anywhere
    if re.search(rf"(?i)(?:^|[\s(])@(?:{name_pat})(?=$|[\s,.:;!?)\-])", masked):
        return True, clean

    # b) Starts with optional conversational filler + vocative name + punctuation/end
    if re.match(
        rf"(?i)^(?:(?:эй|хей|слушай|ну|а|слышь)[\s,]+)?(?:@?(?:{name_pat}))(?:[,:!?]+(?:\s|$)|\s*[?!.]+\s*$|\s*$)",
        masked,
    ):
        return True, clean

    # c) Starts with name followed directly (without comma) by an invocation/question/verb word
    if re.match(rf"(?i)^@?(?:{name_pat})\s+(?:{_CAMEO_VERB_WORDS})\b", masked):
        return True, clean

    # d) Ends with a confirmation/question phrase + name ("так ведь пятница?", "подтверди, пятница")
    if re.search(rf"(?i)(?:^|[\s,(—-])(?:{_CAMEO_TAIL_PHRASES})[\s,]+@?(?:{name_pat})[?!.\s]*$", masked):
        return True, clean

    # e) Ends with ", Пятница" / ", Пятница?" unless preceded by a weekday/celebration word
    end_comma_m = re.search(rf"(?i)([а-яёa-z0-9-]+)?\s*,\s*@?(?:{name_pat})[?!.\s]*$", masked)
    if end_comma_m:
        prev_word = (end_comma_m.group(1) or "").strip().lower()
        if prev_word not in _CAMEO_BAD_PREFIX_WORDS:
            return True, clean

    # f) Mid-sentence vocative surrounded by commas ("Скажи, Пятница, это норм?")
    mid_m = re.search(rf"(?i)([а-яёa-z0-9-]+)?\s*,\s*@?(?:{name_pat})\s*,", masked)
    if mid_m:
        prev_word = (mid_m.group(1) or "").strip().lower()
        if prev_word not in _CAMEO_BAD_PREFIX_WORDS:
            return True, clean

    return False, ""


def format_cameo_blockquote_html(reply_text: str, assistant_name: str = "") -> str:
    """Format Friday's in-chat cameo reply as a native Telegram HTML blockquote."""
    asst = (assistant_name or get_assistant_name() or "Пятница").strip() or "Пятница"
    body = (reply_text or "").strip()
    prefix_re = re.compile(rf"(?i)^(?:{re.escape(asst)}|пятница)\s*:\s*")
    body = re.sub(r"^(?:>\s*)+", "", body, flags=re.MULTILINE).strip()
    body = prefix_re.sub("", body).strip()
    body = re.sub(r"^(?:>\s*)+", "", body, flags=re.MULTILINE).strip()
    if not body:
        body = "На связи."
    safe_name = html.escape(asst, quote=False)
    safe_body = html.escape(body, quote=False)
    return f"<blockquote><b>{safe_name}:</b>\n{safe_body}</blockquote>"

