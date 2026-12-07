"""Russian persona normalization, turn truth-tracking, and local datetime formatting helpers."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any
from urllib.parse import urlparse

_EMOJI_RE = re.compile(
    r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE00-\uFE0F\u200D]+"
)


def strip_emoji(text: str) -> str:
    """Remove Unicode emoji/pictographs so Windows Segoe UI never renders square tofu boxes."""
    cleaned = _EMOJI_RE.sub(" ", text or "")
    return " ".join(cleaned.split()).strip()


def extract_url_domain(
    url: str,
    *,
    require_http: bool = False,
    strip_mirror_prefix: bool = False,
) -> str:
    """Extract normalized lowercase domain from URL without leading www."""
    raw = str(url or "").strip()
    if require_http and not raw.startswith(("http://", "https://")):
        return ""
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or parsed.netloc or "").lower().removeprefix("www.")
        if strip_mirror_prefix:
            parts = host.split(".")
            if len(parts) >= 3 and len(parts[0]) <= 4 and parts[0].startswith("v"):
                return ".".join(parts[1:])
        return host
    except Exception:
        return ""

_FIRST_PERSON_MASC_TO_FEM: dict[str, str] = {
    "понял": "поняла",
    "недопонял": "недопоняла",
    "сделал": "сделала",
    "открыл": "открыла",
    "закрыл": "закрыла",
    "включил": "включила",
    "выключил": "выключила",
    "нашёл": "нашла",
    "нашел": "нашла",
    "проверил": "проверила",
    "посмотрел": "посмотрела",
    "глянул": "глянула",
    "отправил": "отправила",
    "удалил": "удалила",
    "переключил": "переключила",
    "запустил": "запустила",
    "сохранил": "сохранила",
    "записал": "записала",
    "поставил": "поставила",
    "убрал": "убрала",
    "написал": "написала",
    "ответил": "ответила",
    "сказал": "сказала",
    "подумал": "подумала",
    "думал": "думала",
    "решил": "решила",
    "забыл": "забыла",
    "вспомнил": "вспомнила",
    "увидел": "увидела",
    "услышал": "услышала",
    "узнал": "узнала",
    "знал": "знала",
    "хотел": "хотела",
    "смог": "смогла",
    "мог": "могла",
    "успел": "успела",
    "попробовал": "попробовала",
    "старался": "старалась",
    "постарался": "постаралась",
    "ошибся": "ошиблась",
    "запутался": "запуталась",
    "разобрался": "разобралась",
    "справился": "справилась",
    "вернулся": "вернулась",
    "подключился": "подключилась",
    "отвлёкся": "отвлеклась",
    "отвлекся": "отвлеклась",
    "задумался": "задумалась",
    "удивился": "удивилась",
    "соскучился": "соскучилась",
    "устал": "устала",
    "сам": "сама",
    "готов": "готова",
    "рад": "рада",
    "уверен": "уверена",
    "согласен": "согласна",
    "занят": "занята",
    "должен": "должна",
    "виноват": "виновата",
    "прав": "права",
    "свободен": "свободна",
    "сидел": "сидела",
    "ждал": "ждала",
    "пропустил": "пропустила",
    "пошутил": "пошутила",
    "перепутал": "перепутала",
}

_RULE_B_MASC_WORDS: tuple[str, ...] = (
    "понял",
    "недопонял",
    "сделал",
    "открыл",
    "закрыл",
    "включил",
    "выключил",
    "нашёл",
    "нашел",
    "проверил",
    "посмотрел",
    "глянул",
    "отправил",
    "удалил",
    "переключил",
    "запустил",
    "забыл",
    "подумал",
    "ошибся",
    "запутался",
    "разобрался",
    "справился",
    "рад",
    "готов",
    "уверен",
    "согласен",
    "услышал",
    "увидел",
    "хотел",
    "смог",
    "перепутал",
    "пошутил",
    "пропустил",
)

_RULE_A_INTERVENING = (
    r"не|уже|же|тут|просто|только|что|вроде|случайно|сразу|ещ[её]|"
    r"тебя|тебе|это|вс[её]|его|е[её]|их|бы|вот|вообще|даже|"
    r"правда|честно|сейчас|тогда|потом|раньше|пока|снова|опять|точно|кажется"
)
_RULE_A_ALL_MASC = "|".join(sorted(_FIRST_PERSON_MASC_TO_FEM.keys(), key=len, reverse=True))
_RULE_A_RE = re.compile(
    rf"(?<![а-яёa-z0-9])(я(?:[,\s]+(?:{_RULE_A_INTERVENING})){{0,3}}[,\s]+)({_RULE_A_ALL_MASC})(?![а-яёa-z0-9])",
    re.IGNORECASE,
)

_RULE_B_INTERJECTIONS = (
    r"а|ой|ох|ну|да|ок|окей|ладно|хорошо|вс[её]|кстати|блин|"
    r"сорян|извини|прости|уже|сейчас|не|вроде|кажется|случайно|честно|просто|точно|почти"
)
_RULE_B_VERBS = "|".join(sorted(_RULE_B_MASC_WORDS, key=len, reverse=True))
_RULE_B_RE = re.compile(
    rf"(^|(?:[.!?]\s+|[—–]\s+))((?:(?:{_RULE_B_INTERJECTIONS})(?:,[ \t]+|[ \t]+)){{0,3}})({_RULE_B_VERBS})(?![а-яёa-z0-9])(?!\s*\?)",
    re.IGNORECASE,
)

_FEM_COORD_ANCHORS = "|".join(sorted(set(_FIRST_PERSON_MASC_TO_FEM.values()), key=len, reverse=True))
_COMPOUND_FEM_RE = re.compile(
    rf"(?<![а-яёa-z0-9])((?:{_FEM_COORD_ANCHORS})[,\s]+(?:и|да\s+и|но)(?:\s+(?:{_RULE_A_INTERVENING})){{0,2}}\s+)({_RULE_A_ALL_MASC})(?![а-яёa-z0-9])(?!\s*\?)",
    re.IGNORECASE,
)


def _match_case_word(src: str, repl: str) -> str:
    if src and src.isupper() and len(src) > 1:
        return repl.upper()
    if src and src[0].isupper() and repl:
        return repl[0].upper() + repl[1:]
    return repl


def _enforce_female_first_person(text: str) -> str:
    """Fix occasional Russian masculine 1st-person slips ('я понял' / 'А, понял') to feminine."""
    if not text:
        return text

    def _repl_a(m: re.Match[str]) -> str:
        w = m.group(2)
        fem = _FIRST_PERSON_MASC_TO_FEM.get(w.lower())
        return f"{m.group(1)}{_match_case_word(w, fem)}" if fem else m.group(0)

    def _repl_b(m: re.Match[str]) -> str:
        w = m.group(3)
        fem = _FIRST_PERSON_MASC_TO_FEM.get(w.lower())
        return f"{m.group(1)}{m.group(2)}{_match_case_word(w, fem)}" if fem else m.group(0)

    out = _RULE_A_RE.sub(_repl_a, text)
    out = _RULE_B_RE.sub(_repl_b, out)
    out = _COMPOUND_FEM_RE.sub(_repl_a, out)
    return out


_TRIUMPH_WORDS_RE = re.compile(
    r"^(?:готово|открыла|включила|сделала|развернула|удалила|отправила|запустила|переключила|записала|запомнила|сохранила|забыла|ок|выполнено)[.! ]*$",
    re.IGNORECASE,
)


def _is_false_success_reply(reply: str) -> bool:
    """Return True when a short reply claims completion/success without reporting any failure."""
    clean = (reply or "").strip()
    if not clean:
        return False
    low = clean.lower()
    if any(neg in low for neg in ("не получ", "не удал", "не наш", "ошибк", "нет ", "пока не", "не смог")):
        return False
    if _TRIUMPH_WORDS_RE.match(clean):
        return True
    if len(clean) <= 80 and any(
        w in low
        for w in (
            "готово",
            "открыла",
            "включила",
            "сделала",
            "развернула",
            "удалила",
            "уже играет",
            "записала",
            "запомнила",
            "сохранила",
            "забыла",
        )
    ):
        return True
    return False


class _TurnTruthTracker:
    """Tracks real tool outcomes inside a turn so agents cannot lie 'Готово.' on failed steps."""

    def __init__(self, user_text: str = "") -> None:
        low = (user_text or "").lower()
        self.wants_playback = bool(re.search(r"сериал|фильм|сезон|сери[яюи]|полн\w*\s+экран|весь\s+экран|фул+скрин", low))
        self.wants_fullscreen = bool(re.search(r"полн\w*\s+экран|весь\s+экран|фул+скрин", low))
        self.wants_episode_switch = bool(re.search(r"сезон|сери[яюи]|эпизод", low))
        self.wants_web_booking = bool(
            re.search(r"запиш|забронир|барбер|стрижк|2гис|2gis|заполн\w*\s+форм|оформ\w*\s+заказ|доставк", low)
        )
        creative_topic = bool(
            re.search(
                r"(?:песн|трек|альбом|книг|стих|рэп|реп|артист|писател|поэт|композитор|автор|фильм|скрипт)",
                low,
            )
        )
        self.wants_chat_read = (not creative_topic) and bool(
            re.search(
                r"(?:что\s+(?:последн\w*\s+)?(?:мне\s+)?(?:на)?писал\w*\s+(?:в\s+(?:телег|тг|аюграм|чат|личк)|[а-яёa-z]+\s+в\s+(?:телег|тг|аюграм))|"
                r"(?:мне|нам)\s+(?:кто\s+|что\s+)?(?:на)?писал|"
                r"кто\s+(?:последн\w*\s+)?писал|"
                r"последн\w*\s+сообщ|"
                r"что\s+нового\s+в\s+(?:телег|тг|аюграм)|"
                r"непрочитан)",
                low,
            )
        )
        self.wants_memory_write = (
            not self.wants_web_booking
            and "?" not in low
            and not re.search(r"\b(?:умеешь|как\s+ты|объясни|расскажи)\b", low)
            and not re.search(r"(?:сцен[ауы]|раскладк\w*\s+окон|рабоч\w+\s+(?:стол|мест))", low)
            and bool(
                re.search(
                    r"(?:\bзапомни\b|запиши\s+(?:себе|в\s+память|что|факт|код|номер|это)|"
                    r"закинь\s+(?:себе\s+)?в\s+(?:голову|память)|"
                    r"не\s+забудь\s+(?:что|про)|сохрани\s+(?:в\s+память|факт|код|это)|"
                    r"\bзабудь\b(?:\s+(?:про|что|о|факт|код|это))?|удали\s+из\s+памяти)",
                    low,
                )
            )
        )
        self.did_tool_call = False
        self.did_browser_action = False
        self.did_chat_read = False
        self.did_memory_write = False
        self.memory_write_ok = False
        self.playback_ok = False
        self.episode_ok = False
        self.last_fail_reason = ""
        self.honesty_nudged = False

    def record(self, fn_name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        self.did_tool_call = True
        if fn_name == "browser":
            self.did_browser_action = True
        if not isinstance(result, dict):
            self.last_fail_reason = ""
            return
        act = str(args.get("action") or "").strip().lower()
        st = str(result.get("status") or "").strip().lower()
        err = str(result.get("error") or result.get("reason") or "").strip()

        if fn_name == "memory" and act in {"remember", "forget", "profile_set", "episode_save"}:
            self.did_memory_write = True

        if err or st in {
            "fallback_needed",
            "no_video",
            "not_found",
            "not_available",
            "account_switch_required",
            "partial",
            "unverified",
            "error",
        }:
            self.last_fail_reason = err or f"{fn_name}:{act} -> {st}"
            return
        if fn_name == "ayugram" and act in {"read", "unread"}:
            self.did_chat_read = True
            self.last_fail_reason = ""
            return
        if fn_name == "memory" and act in {"remember", "forget", "profile_set", "episode_save"}:
            self.memory_write_ok = True
            self.last_fail_reason = ""
            return
        if result.get("changed") is False and fn_name == "browser" and act == "click":
            self.last_fail_reason = "клик в браузере не изменил страницу"
            return

        if fn_name == "browser" and act == "play_site_media" and st == "ok":
            self.episode_ok = True
            vid = result.get("video") if isinstance(result.get("video"), dict) else {}
            if self.wants_fullscreen and not vid.get("fullscreen"):
                self.last_fail_reason = "видео найдено, но полноэкранный режим не подтверждён"
            else:
                self.playback_ok = True
                self.last_fail_reason = ""
            return

        if fn_name == "browser" and act == "video" and st != "no_video":
            if self.wants_episode_switch and not self.episode_ok:
                if not self.last_fail_reason:
                    self.last_fail_reason = "нужный сезон или серия ещё не переключены"
                return
            if self.wants_fullscreen:
                if result.get("fullscreen"):
                    self.playback_ok = True
                    self.last_fail_reason = ""
                else:
                    self.last_fail_reason = "плеер не перешёл в полноэкранный режим"
            else:
                self.playback_ok = True
                self.last_fail_reason = ""
            return

        self.last_fail_reason = ""

    def evaluate_reply(self, reply: str) -> tuple[str, str]:
        """Return ('ok', reply) or ('nudge', msg) or ('replace', honest_reply)."""
        if self.wants_chat_read and not self.did_chat_read:
            if not self.honesty_nudged:
                self.honesty_nudged = True
                return (
                    "nudge",
                    "СТОП! Ты НЕ вызвала ayugram(action='read' или 'unread') — НИКОГДА не выдумывай текст переписки из памяти! "
                    "Сначала вызови ayugram(action='read', contact=...) и прочитай реальное сообщение.",
                )
            return "replace", "Не удалось прочитать сообщения из AyuGram — уточни имя контакта или попробуй ещё раз."
        if self.wants_web_booking and not self.did_browser_action:
            low_rep = (reply or "").lower()
            refusal_markers = (
                "нет доступа",
                "не могу",
                "не умею",
                "посмотри сам",
                "посмотришь сам",
                "сделай сам",
                "лазить по",
                "сервисам записи",
                "нет возможности",
            )
            if any(m in low_rep for m in refusal_markers) and not self.honesty_nudged:
                self.honesty_nudged = True
                return (
                    "nudge",
                    "СТОП! НЕ отказывайся — у тебя ЕСТЬ полный доступ к браузеру (`browser`) и 2ГИС! "
                    "Прямо сейчас вызови `browser(action='open_url', url='https://2gis.ru/search/...')` по запросу пользователя, "
                    "затем посмотри страницу через `browser(action='screenshot')` или `read_text` и покажи пользователю реальные варианты.",
                )
        if self.wants_memory_write and not self.did_memory_write:
            low_rep = (reply or "").lower()
            claims_memory_done = _is_false_success_reply(reply) or bool(
                re.search(r"(?:записал|запомнил|сохранил|забыл|удалил|на\s+подкорк|не\s+забуд)", low_rep)
            )
            if claims_memory_done:
                if not self.honesty_nudged:
                    self.honesty_nudged = True
                    return (
                        "nudge",
                        "СТОП! Ты НЕ вызвала инструмент `memory` (`remember` / `forget`) — НИКОГДА не говори «записала/запомнила/забыла», "
                        "пока реально не вызвала `memory(...)`! Вызови `memory` прямо сейчас.",
                    )
                return "replace", "Не удалось обновить память — повтори запрос чуть конкретнее."
        if not self.did_tool_call:
            return "ok", reply
        failed = bool(self.last_fail_reason) or (self.wants_playback and not self.playback_ok)
        if not failed or not _is_false_success_reply(reply):
            return "ok", reply
        reason = self.last_fail_reason or "плеер или нужная серия не запустились"
        if not self.honesty_nudged:
            self.honesty_nudged = True
            return (
                "nudge",
                f"СТОП! НЕ пиши «Готово.» — предыдущий шаг не сработал ({reason}). "
                "Либо честно доведи задачу до реального успеха другим шагом (с правильным 'frameId:domId' из scan_page), "
                "либо честно скажи пользователю, что именно не получилось.",
            )
        return "replace", f"Не получилось довести до конца ({reason})."


_RU_WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
_RU_MONTHS_GEN = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def _format_ru_datetime_now(dt: datetime | None = None) -> str:
    """Format current local date & time with explicit Russian weekday & month (locale-independent)."""
    cur = dt or datetime.now().astimezone()
    wd = _RU_WEEKDAYS[cur.weekday()]
    mo = _RU_MONTHS_GEN[cur.month - 1]
    tz = cur.strftime("%z") or ""
    tz_part = f" ({tz})" if tz else ""
    return f"{wd}, {cur.day} {mo} {cur.year}, {cur.strftime('%H:%M')}{tz_part}"
