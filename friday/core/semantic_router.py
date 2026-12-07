"""Ultra-fast local semantic intent router (< 1 ms, zero dependencies, zero cloud)."""

from __future__ import annotations

import math
import re
from collections import Counter

_CLEAN_RE = re.compile(r"[^a-zа-я0-9\s]+", re.IGNORECASE)

_INTENT_EXAMPLES: dict[str, tuple[str, ...]] = {
    "volume_up": (
        "сделай звук погромче",
        "прикрути громкость вверх",
        "добавь громкости",
        "прибавь звук",
        "ничего не слышно сделай громче",
        "погромче чуть чуть",
        "подними громкость",
    ),
    "volume_down": (
        "сделай звук потише",
        "прикрути звук чутка",
        "сбавь громкость",
        "орет сделай тише",
        "слишком громко убавь звук",
        "уменьши громкость",
        "потише чуть чуть",
    ),
    "mute": (
        "выруби звук полностью",
        "убери звук",
        "замуть компьютер",
        "отключи звук на компе",
        "сделай без звука",
        "включи обратно звук",
    ),
    "play_pause": (
        "стопни музыку",
        "останови трек",
        "поставь музыку на паузу",
        "приостанови песню",
        "вруби обратно музыку",
        "продолжи воспроизведение трека",
        "снимет трек с паузы",
    ),
    "next_track": (
        "перелистни трек",
        "скипни эту песню",
        "давай следующую песню",
        "следующий трек пожалуйста",
        "пропусти эту песню",
        "вруби следующий трек",
    ),
    "prev_track": (
        "верни прошлый трек",
        "включи предыдущую песню",
        "отмотай на прошлый трек",
        "назад на предыдущую песню",
    ),
    "now_playing": (
        "какая песня сейчас играет",
        "что там играет в спотике",
        "что играет в spotify",
        "назови текущий трек",
        "подскажи что за песня",
        "какой трек сейчас звучит",
    ),
    "fullscreen_on": (
        "раскрой плеер на весь экран",
        "сделай видео на весь экран",
        "разверни видео полностью",
        "включи полноэкранный режим",
        "на весь экран пожалуйста",
    ),
    "fullscreen_off": (
        "сверни полный экран",
        "убери фуллскрин",
        "выйди из полноэкранного режима",
        "верни обычный размер видео",
    ),
    "close_tab": (
        "прикрой эту вкладку",
        "убери текущую вкладку",
        "закрой активную вкладку",
        "удали эту вкладку в браузере",
    ),
    "next_tab": (
        "перелистни на следующую вкладку",
        "переключи на следующую вкладку",
        "открой правую вкладку",
    ),
    "prev_tab": (
        "верни прошлую вкладку",
        "переключи на предыдущую вкладку",
        "вернись на прошлую вкладку",
    ),
    "minimize_all": (
        "сверни все окна на рабочий стол",
        "покажи рабочий стол",
        "очисти экран сверни все",
        "спрячь все окна",
    ),
    "pc_status": (
        "что грузит систему",
        "сколько памяти занято",
        "проверь нагрузку процессора",
        "сколько оперативки свободно",
        "покажи состояние пк",
    ),
}

_BLOCKED_MARKERS = (
    "открой сайт",
    "найди",
    "поищи",
    "сериал",
    "фильм",
    "сезон",
    "сери",
    "напиши",
    "отправ",
    "скачай",
    "удали файл",
    "создай папок",
    "создай папку",
    "создай файл",
    "перемота",
    "отмота",
    "громкость на ",
    "почт",
    "календар",
    "писем",
    "выключи компьютер",
    "выключи комп",
    "выключи пк",
    "перезагруз",
    "почему",
    "зачем",
    "объясни",
    "плейлист",
    "альбом",
    "жанр",
    "скриншот",
    "папк",
    "файл",
)


def _normalize(text: str) -> str:
    low = (text or "").lower().replace("ё", "е")
    low = _CLEAN_RE.sub(" ", low)
    return " ".join(low.split())


def _featurize(text: str) -> dict[str, float]:
    norm = _normalize(text)
    if not norm:
        return {}
    vec: Counter[str] = Counter()
    words = norm.split()
    for w in words:
        vec[f"w:{w}"] += 1.6
        if len(w) >= 4:
            vec[f"s:{w[:4]}"] += 1.2
        padded = f"^{w}$"
        for i in range(max(1, len(padded) - 2)):
            vec[f"c:{padded[i:i + 3]}"] += 0.8
    for a, b in zip(words, words[1:], strict=False):
        vec[f"b:{a[:4]}_{b[:4]}"] += 1.4
    return dict(vec)


def _l2_normalize(vec: dict[str, float]) -> dict[str, float]:
    mag = math.sqrt(sum(v * v for v in vec.values()))
    if mag <= 1e-9:
        return {}
    return {k: v / mag for k, v in vec.items()}


def _dot(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(val * b[k] for k, val in a.items() if k in b)


def _build_index() -> dict[str, tuple[list[dict[str, float]], dict[str, float]]]:
    index: dict[str, tuple[list[dict[str, float]], dict[str, float]]] = {}
    for intent, examples in _INTENT_EXAMPLES.items():
        ex_vecs: list[dict[str, float]] = []
        centroid_raw: Counter[str] = Counter()
        for ex in examples:
            nv = _l2_normalize(_featurize(ex))
            if nv:
                ex_vecs.append(nv)
                for k, v in nv.items():
                    centroid_raw[k] += v
        index[intent] = (ex_vecs, _l2_normalize(dict(centroid_raw)))
    return index


_INDEX = _build_index()


def match_semantic_intent(
    text: str,
    min_score: float = 0.44,
    min_margin: float = 0.04,
) -> tuple[str, float] | None:
    """Classify short colloquial Russian single-step commands in < 1 ms without cloud LLM."""
    norm = _normalize(text)
    if not norm or len(norm) > 60 or len(norm.split()) > 7:
        return None
    if any(m in norm for m in _BLOCKED_MARKERS):
        return None

    qvec = _l2_normalize(_featurize(norm))
    if not qvec:
        return None

    scored: list[tuple[float, str]] = []
    for intent, (ex_vecs, centroid) in _INDEX.items():
        max_ex = max((_dot(qvec, ev) for ev in ex_vecs), default=0.0)
        c_sim = _dot(qvec, centroid)
        blend = 0.65 * max_ex + 0.35 * c_sim
        scored.append((blend, intent))

    scored.sort(reverse=True)
    best_score, best_intent = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    if best_score < min_score:
        return None
    if (best_score - second_score) < min_margin and best_score < 0.72:
        return None
    return best_intent, round(best_score, 3)
