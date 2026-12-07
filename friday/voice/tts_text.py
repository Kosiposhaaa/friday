"""Text normalization, pronunciation rules, and pacing helpers for Friday TTS."""

from __future__ import annotations

import random
import re

FILLER_PHRASES: dict[str, list[str]] = {
    "wake": ["Слушаю.", "На связи."],
    "thinking": [
        "Секунду.",
        "Сейчас посмотрю.",
        "Поняла, делаю.",
    ],
    "barge_in": ["Слушаю.", "Да-да?"],
}

_CONFIRM_VARIANTS: dict[str, tuple[str, ...]] = {
    "готово": ("Готово.", "Сделано.", "Есть.", "Уже готово.", "Готово, проверяй."),
    "сделала": ("Сделала.", "Готово.", "Сделано.", "Уже.", "Есть, готово."),
    "сделано": ("Сделано.", "Готово.", "Есть.", "Уже готово."),
    "открыла": ("Открыла.", "Готово, открыто.", "Уже открыла.", "Есть, открыла."),
    "включила": ("Включила.", "Есть, включила.", "Готово, включила.", "Уже играет."),
    "закрыла": ("Закрыла.", "Готово, закрыла.", "Есть, закрыла."),
    "переключила": ("Переключила.", "Готово, переключила.", "Есть, переключила."),
}

INSTANT_CONFIRM_PHRASES: tuple[str, ...] = (
    "Готово.",
    "Сделано.",
    "Есть.",
    "Уже.",
    "Уже готово.",
    "Готово, проверяй.",
    "Открыла.",
    "Готово, открыто.",
    "Уже открыла.",
    "Есть, открыла.",
    "Развернула.",
    "Включила.",
    "Есть, включила.",
    "Готово, включила.",
    "Уже играет.",
    "Закрыла.",
    "Готово, закрыла.",
    "Есть, закрыла.",
    "Сделала.",
    "Есть, готово.",
    "Переключила.",
    "Готово, переключила.",
    "Есть, переключила.",
    "Вышла.",
    "Пауза.",
    "Дальше.",
    "Назад.",
    "Звук.",
    "Тихо.",
    "Погромче.",
    "Потише.",
    "Пожалуйста.",
    "Непрочитанных личных сообщений нет.",
    "Хорошо, режим автоответчика включён. Если напишут VIP-контакты — пообщаюсь с ними сама с подписью «Пятница, ИИ-ассистент».",
    "С возвращением! Автоответчик выключила — пока тебя не было, VIP-контакты не писали.",
)


def _clean_for_speech(text: str) -> str:
    """Strip markdown, URLs, code blocks, and emoji so spoken output stays crisp."""
    s = (text or "").strip()
    if not s:
        return ""
    s = re.sub(r"```[\s\S]*?```", " ", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"[*_~#>|•]+", " ", s)
    s = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _match_case(src: str, repl: str) -> str:
    """Preserve initial capitalization when substituting a Russian word."""
    if src and src[0].isupper() and repl:
        return repl[0].upper() + repl[1:]
    return repl


_PRONUNCIATION_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"(?<![a-zа-яё0-9]){pat}(?![a-zа-яё0-9])", re.IGNORECASE), repl)
    for pat, repl in (
        (r"vs[\s-]?code|vscode", "Ви Эс Код"),
        (r"fish[\s-]?audio", "Фиш Аудио"),
        (r"edge[-\s]?tts", "Эдж Ти Ти Эс"),
        (r"spotify", "Спотифай"),
        (r"spicetify", "Спайситифай"),
        (r"ayugram", "Аюграм"),
        (r"telegram", "Телеграм"),
        (r"brave", "Брейв"),
        (r"chrome", "Хром"),
        (r"youtube", "Ютуб"),
        (r"deepgram", "Дипграм"),
        (r"gemini", "Джемини"),
        (r"groq", "Грок"),
        (r"chatgpt", "Чат Джипити"),
        (r"deepseek", "Дипсик"),
        (r"perplexity", "Перплексити"),
        (r"claude", "Клод"),
        (r"windows", "Виндоус"),
        (r"discord", "Дискорд"),
        (r"steam", "Стим"),
        (r"github", "Гитхаб"),
        (r"gitlab", "Гитлаб"),
        (r"python", "Пайтон"),
        (r"javascript", "Джаваскрипт"),
        (r"typescript", "Тайпскрипт"),
        (r"docker", "Докер"),
        (r"linux", "Линукс"),
        (r"powershell", "Пауэршелл"),
        (r"minecraft", "Майнкрафт"),
        (r"valorant", "Валорант"),
        (r"dota", "Дота"),
        (r"cs[\s-]?go|cs2", "Кэ Эс"),
        (r"twitch", "Твич"),
        (r"obsidian", "Обсидиан"),
        (r"notion", "Ноушен"),
        (r"whatsapp", "Вотсап"),
        (r"vk", "Вэ Ка"),
        (r"botfather", "Ботфазер"),
        (r"4k", "четыре ка"),
        (r"fullscreen", "фулскрин"),
        (r"pedalboard", "Педалборд"),
        (r"webrtc", "Веб Ар Ти Си"),
        (r"wi[\s-]?fi", "вай фай"),
        (r"bluetooth", "блютуз"),
        (r"socks5", "сокс пять"),
        (r"proxy", "прокси"),
        (r"ping", "пинг"),
        (r"fps", "эф пэ эс"),
        (r"vpn", "ви пи эн"),
        (r"ssd", "эс эс ди"),
        (r"hdd", "эйч ди ди"),
        (r"pdf", "пэ дэ эф"),
        (r"json", "джейсон"),
        (r"html", "эйч ти эм эль"),
        (r"css", "си эс эс"),
        (r"url", "ю эр эль"),
        (r"llm", "эл эл эм"),
        (r"qr", "кью ар"),
        (r"2fa", "два эф а"),
        (r"cpu", "процессор"),
        (r"ram", "оперативка"),
        (r"gpu", "видеокарта"),
        (r"usb", "ю эс би"),
        (r"api", "апи"),
        (r"mcp", "эм си пи"),
        (r"ok", "окей"),
    )
)

_UNIT_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:мс|ms)(?![a-zа-яё0-9])", re.IGNORECASE), r"\1 миллисекунд"),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:ГБ|GB)(?![a-zа-яё0-9])", re.IGNORECASE), r"\1 гигабайт"),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:МБ|MB)(?![a-zа-яё0-9])", re.IGNORECASE), r"\1 мегабайт"),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:ГГц|GHz)(?![a-zа-яё0-9])", re.IGNORECASE), r"\1 гигагерц"),
    (re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:фпс|fps)(?![a-zа-яё0-9])", re.IGNORECASE), r"\1 эф пэ эс"),
)

_YO_MAP: dict[str, str] = {
    "еще": "ещё",
    "ее": "её",
    "вперед": "вперёд",
    "идет": "идёт",
    "идем": "идём",
    "идешь": "идёшь",
    "придет": "придёт",
    "найдет": "найдёт",
    "начнет": "начнёт",
    "включен": "включён",
    "подключен": "подключён",
    "отключен": "отключён",
    "сохранен": "сохранён",
    "удален": "удалён",
    "завершен": "завершён",
    "обновлен": "обновлён",
    "прием": "приём",
    "объем": "объём",
    "счет": "счёт",
    "отчет": "отчёт",
    "расчет": "расчёт",
    "теплый": "тёплый",
    "темный": "тёмный",
    "черный": "чёрный",
    "зеленый": "зелёный",
    "желтый": "жёлтый",
    "четко": "чётко",
    "четкий": "чёткий",
    "легкий": "лёгкий",
    "берет": "берёт",
    "дает": "даёт",
    "ждет": "ждёт",
    "живет": "живёт",
    "пойдет": "пойдёт",
    "пройдет": "пройдёт",
    "вернет": "вернёт",
    "вернется": "вернётся",
    "нажмет": "нажмёт",
    "перейдет": "перейдёт",
    "займет": "займёт",
    "возьмет": "возьмёт",
    "свое": "своё",
    "мое": "моё",
    "твое": "твоё",
    "остается": "остаётся",
    "удается": "удаётся",
    "придется": "придётся",
    "найдется": "найдётся",
}

_YO_WORD_RE = re.compile(
    r"(?<![a-zа-яё0-9])(" + "|".join(_YO_MAP.keys()) + r")(?![a-zа-яё0-9])",
    re.IGNORECASE,
)

_SAFE_VSE_RE = re.compile(
    r"(?<![a-zа-яё0-9])(все)(?=\s+(?:готово|сделано|работает|чисто|в\s+порядке|"
    r"хорошо|отлично|норм\w*|ок|окей|равно|еще|ещё|время|тут|здесь|на\s+месте|"
    r"удалено|закрыто|открыто|включено|выключено|сохранено|подключено|"
    r"понятно|ясно|верно|точно)(?![a-zа-яё0-9]))",
    re.IGNORECASE,
)

_EDGE_VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-[A-Za-z0-9]+Neural$")

_ALERT_WORDS_RE = re.compile(
    r"(?:ошибка|не удалось|лимит|перегрев|осторожно|внимание|не найден|исчерпан|отключ)",
    re.IGNORECASE,
)


def _prepare_russian_pronunciation(text: str) -> str:
    """Normalize IT slang, units, and ё-spelling for natural Russian TTS (< 0.2 ms)."""
    out = _clean_for_speech(text)
    if not out:
        return ""
    if not re.search(r"[а-яА-ЯёЁ]", out):
        return out
    for pat, repl in _UNIT_RULES:
        out = pat.sub(repl, out)
    for pat, repl in _PRONUNCIATION_RULES:
        out = pat.sub(repl, out)
    out = _SAFE_VSE_RE.sub(lambda m: _match_case(m.group(1), "всё"), out)
    out = _YO_WORD_RE.sub(lambda m: _match_case(m.group(1), _YO_MAP[m.group(1).lower()]), out)
    return out


def _resolve_edge_voice() -> str:
    """Resolve Edge-TTS voice name from config or UI language and assistant gender."""
    import friday.voice.speaker as _sp
    from friday.config import get_assistant_gender, get_ui_language
    from friday.i18n import get_speech_language_meta

    v = _sp.get_tts_voice().strip()
    if _EDGE_VOICE_RE.match(v):
        return v
    meta = get_speech_language_meta(get_ui_language())
    return meta["edge_male"] if get_assistant_gender() == "male" else meta["edge_female"]


def _resolve_gemini_voice() -> str:
    """Resolve Gemini prebuilt voice name from config."""
    import friday.voice.speaker as _sp

    v = _sp.get_tts_voice().strip()
    return "Kore" if (not v or "Neural" in v) else v


def _compute_edge_rate(speed: float, text: str = "", jitter: bool = False) -> str:
    """Compute context-aware Edge-TTS speaking rate with optional +/-3% jitter."""
    spd = max(0.70, min(1.40, float(speed)))
    pct = int(round((spd - 1.0) * 100.0 + 6.0))
    clean = (text or "").strip()
    if clean:
        if _ALERT_WORDS_RE.search(clean):
            pct -= 5
        elif "?" in clean:
            pct -= 2
        elif len(clean) <= 28:
            pct += 4
    if jitter:
        pct += random.randint(-3, 3)
    pct = max(-35, min(50, pct))
    return f"{pct:+d}%"


def _split_edge_chunks(text: str) -> list[tuple[str, float]]:
    """Split long replies into [(chunk_text, gap_ms_after)] keeping chunk 0 concise for fast start."""
    clean = (text or "").strip()
    if not clean:
        return []
    if len(clean) <= 360:
        return [(clean, 0.0)]
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    if not sents:
        return [(clean, 0.0)]
    merged: list[str] = []
    for sent in sents:
        if merged:
            max_join = 160 if len(merged) == 1 else 240
            if len(merged[-1]) < 40 or len(merged[-1]) + len(sent) + 1 <= max_join:
                merged[-1] = f"{merged[-1]} {sent}"
                continue
        merged.append(sent)
    chunks: list[tuple[str, float]] = []
    for idx, part in enumerate(merged):
        gap = 0.0 if idx == len(merged) - 1 else 70.0
        chunks.append((part, gap))
    return chunks


def _pacing_instruction(speed: float) -> str:
    """Return Russian speaking-rate guidance matching user TTS speed setting."""
    if speed <= 0.85:
        return "Говори заметно медленно, размеренно и спокойно, с мягкими паузами."
    if speed <= 0.95:
        return "Говори спокойно, не спеша и без суеты."
    if speed <= 1.05:
        return "Говори в спокойном, уверенном и естественном темпе, не торопясь."
    if speed <= 1.20:
        return "Говори бодро, чётко и чуть быстрее обычного."
    return "Говори заметно быстро, энергично и чётко, без лишних пауз."
