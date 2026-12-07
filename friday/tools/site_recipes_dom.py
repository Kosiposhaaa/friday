"""DOM parsing, Russian morphology stemming, and player/link element matching for site recipes."""

from __future__ import annotations

import re
import time
from typing import Any

from friday.core.wait_utils import poll_until, poll_value

_EL_LINE_RE = re.compile(r'^\[(\d+:\d+)\]\s+(\w+)\s+"([^"]*)"(?:\s+\(([^)]*)\))?$')
_MEDIA_QUALITY_RE = re.compile(
    r"\b(?:4k|8k|2160p|1080p|720p|480p|full\s*hd|fhd|uhd|hd|qhd)\b",
    re.IGNORECASE,
)
_MEDIA_SEASON_EP_RE = re.compile(
    r"(?:(?<!\d)(\d{1,2})\s*(?:-?[йяюео]{1,2}\s*)?(?:сезон[а-я]*|season)"
    r"|\b(?:сезон[а-я]*|season)\s*(\d{1,2})\b"
    r"|(?<!\d)(\d{1,3})\s*(?:-?[йяюео]{1,2}\s*)?(?:сери[яиюей]|эпизод[а-я]*|episode)"
    r"|\b(?:сери[яиюей]|эпизод[а-я]*|episode)\s*(\d{1,3})\b"
    r"|\bs(\d{1,2})\s*e(\d{1,3})\b"
    r"|\b(\d{1,2})\s*x\s*(\d{1,3})\b)",
    re.IGNORECASE,
)
_MEDIA_FILLER_RE = re.compile(
    r"\b(?:смотреть\s+онлайн|посмотреть|смотреть|онлайн|бесплатно|в\s+хорошем\s+качестве"
    r"|на\s+весь\s+экран|во\s+весь\s+экран|включи(?:ть)?|постав(?:ь|ить)|открой|найди)\b",
    re.IGNORECASE,
)


def _sanitize_media_search_query(
    query: str,
    season: int = 0,
    episode: int = 0,
) -> tuple[str, int, int]:
    """Strip season/episode/quality/filler words from media search queries while extracting missing S/E numbers."""
    raw = " ".join((query or "").split()).strip()
    if not raw:
        return "", int(season or 0), int(episode or 0)
    eff_s = int(season or 0)
    eff_e = int(episode or 0)
    for m in _MEDIA_SEASON_EP_RE.finditer(raw):
        s_val = m.group(1) or m.group(2) or m.group(5) or m.group(7)
        e_val = m.group(3) or m.group(4) or m.group(6) or m.group(8)
        if eff_s <= 0 and s_val and int(s_val) > 0:
            eff_s = int(s_val)
        if eff_e <= 0 and e_val and int(e_val) > 0:
            eff_e = int(e_val)

    cleaned = _MEDIA_SEASON_EP_RE.sub(" ", raw)
    cleaned = _MEDIA_QUALITY_RE.sub(" ", cleaned)
    cleaned = _MEDIA_FILLER_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[\"'«»()\[\],;]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .:-")
    return (cleaned or raw), eff_s, eff_e


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-zа-я0-9]+", _norm(text)) if len(t) >= 2]


def _ru_stem_word(word: str) -> str:
    """Trim common Russian case/inflection endings while keeping stem length >= 3."""
    w = (word or "").strip().lower()
    if len(w) <= 3:
        return w
    for suf in (
        "ами", "ями", "ого", "его", "ому", "ему",
        "ой", "ей", "ом", "ем", "ов", "ев",
        "ию", "ие", "ия", "ую", "юю", "ые",
        "а", "я", "у", "ю", "е", "и", "ы", "о",
    ):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def _ru_search_stem_query(query: str) -> str:
    """Convert declined Russian words (>= 4 chars) to search-friendly stems for web search inputs."""
    parts: list[str] = []
    for tok in _tokens(query):
        parts.append(_ru_stem_word(tok) if len(tok) >= 4 else tok)
    return " ".join(parts).strip()


def parse_dom_elements(elements_text: str) -> list[dict[str, Any]]:
    """Parse browser_scan_page elements_text lines into structured element records."""
    parsed: list[dict[str, Any]] = []
    for raw_line in (elements_text or "").splitlines():
        m = _EL_LINE_RE.match(raw_line.strip())
        if not m:
            continue
        ref, tag, text, extra = m.group(1), m.group(2).lower(), m.group(3), m.group(4) or ""
        fid_s, did_s = ref.split(":", 1)
        parsed.append(
            {
                "ref": ref,
                "frame_id": int(fid_s),
                "dom_id": int(did_s),
                "tag": tag,
                "text": text,
                "extra": extra,
            }
        )
    return parsed


def _find_search_input(elements: list[dict[str, Any]], hints: list[str]) -> dict[str, Any] | None:
    inputs = [
        el
        for el in elements
        if el["tag"] in {"input", "textbox", "textarea"}
        and el["extra"].lower() not in {"button", "submit", "checkbox", "radio", "hidden"}
    ]
    if not inputs:
        return None
    norm_hints = [_norm(h) for h in hints if h]
    for el in inputs:
        hay = _norm(f"{el['text']} {el['extra']}")
        if any(h in hay for h in norm_hints):
            return el
    return inputs[0]


def _find_best_link(
    elements: list[dict[str, Any]],
    query: str,
    nav_skip: list[str] | None = None,
) -> dict[str, Any] | None:
    q_norm = _norm(query)
    q_toks = _tokens(query)
    if not q_toks:
        q_toks = [q_norm] if q_norm else []
    if not q_toks:
        return None
    q_stems = [_ru_stem_word(t) for t in q_toks]

    skip_patterns = tuple((nav_skip or []) + ["javascript:", "#"])
    spinoff_words = ("последний дозор", "один день", "фильм о фильме", "трейлер", "документальн")
    best: tuple[float, dict[str, Any]] | None = None

    for el in elements:
        if el["tag"] != "a":
            continue
        txt_norm = _norm(el["text"])
        if not txt_norm:
            continue
        href_low = el["extra"].lower()
        if any(sk in href_low for sk in skip_patterns):
            continue

        el_toks = set(_tokens(el["text"]))
        el_stems = {_ru_stem_word(t) for t in el_toks}
        matched = sum(
            1
            for qt, qs in zip(q_toks, q_stems, strict=True)
            if qt in el_toks or qt in txt_norm or (len(qs) >= 3 and (qs in el_stems or qs in txt_norm))
        )
        if matched == 0:
            continue
        ratio = matched / len(q_toks)
        if ratio < 0.6 and q_norm not in txt_norm:
            continue

        score = ratio * 10.0
        if q_norm in txt_norm:
            score += 6.0
        if re.search(r"/\d+[-_]|watch\?v=", href_low):
            score += 2.0
        if el["frame_id"] == 0:
            score += 0.5
        for sw in spinoff_words:
            if sw in txt_norm and sw not in q_norm:
                score -= 2.5
        if best is None or score > best[0]:
            best = (score, el)

    return best[1] if best is not None else None


def _find_season_dropdown_trigger(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Locate a collapsed season selector trigger inside player iframes or page."""
    trig_re = re.compile(r"(?:^|\b)(?:сезон\w*\s*\d*|\d+\s*сезон|выбрать\s+сезон|season\s*\d*)(?:\b|$)", re.IGNORECASE)
    best: tuple[int, dict[str, Any]] | None = None
    for el in elements:
        if el["tag"] == "option":
            continue
        txt = _norm(el["text"])
        if not txt or len(txt) > 36:
            continue
        if not trig_re.search(txt):
            continue
        score = 6
        if el["frame_id"] != 0:
            score += 6
        if el["tag"] in {"button", "select", "div", "span", "pjsdiv"}:
            score += 2
        if best is None or score > best[0]:
            best = (score, el)
    return best[1] if best is not None else None


def _find_episode_dropdown_trigger(elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Locate a collapsed episode/playlist selector trigger inside player iframes or page."""
    trig_re = re.compile(
        r"(?:^|\b)(?:сери[яюи]\s*\d*|\d+\s*сери[яюи]|серии|плейлист|список\s+серий|выбрать\s+серию|episode\s*\d*|playlist)(?:\b|$)",
        re.IGNORECASE,
    )
    best: tuple[int, dict[str, Any]] | None = None
    for el in elements:
        if el["tag"] == "option":
            continue
        txt = _norm(el["text"])
        if not txt or len(txt) > 40:
            continue
        if not trig_re.search(txt):
            continue
        score = 6
        if el["frame_id"] != 0:
            score += 6
        if "player-" in el["extra"]:
            score += 4
        if el["tag"] in {"button", "select", "div", "span", "pjsdiv"}:
            score += 2
        if best is None or score > best[0]:
            best = (score, el)
    return best[1] if best is not None else None


def _find_season_element(elements: list[dict[str, Any]], season: int) -> dict[str, Any] | None:
    s_str = str(int(season))
    s_pad = s_str.zfill(2)
    season_re = re.compile(
        rf"(?:^|\b)(?:0?{s_str}(?:-?\s*[йяи])?\s*(?:сезон|с\.?)|сезон\s*0?{s_str}|с\s*0?{s_str}|season\s*0?{s_str})(?:\b|$)",
        re.IGNORECASE,
    )
    best: tuple[int, dict[str, Any]] | None = None
    for el in elements:
        txt = _norm(el["text"])
        if not txt:
            continue
        score = 0
        if season_re.search(txt):
            score = 12
        elif txt in {s_str, s_pad} and (
            "player-season" in el["extra"]
            or (el["frame_id"] != 0 and any(w in el["extra"].lower() for w in ("season", "сезон")))
        ):
            score = 10
        if score > 0:
            if el["tag"] == "option":
                score += 6
            elif el["frame_id"] != 0:
                score += 5
            if "player-season" in el["extra"]:
                score += 4
            if el["tag"] in {"button", "option", "a", "div", "span", "pjsdiv", "li"}:
                score += 1
            if best is None or score > best[0]:
                best = (score, el)
    return best[1] if best is not None else None


def _pick_saved_media_site_url() -> str:
    import friday.tools.site_recipes as _sr

    markers = ("кино", "фильм", "сериал", "movie", "cinema", "watch", "player")
    try:
        for line in _sr.load_profile_md().splitlines():
            if any(w in line.lower() for w in markers):
                m = re.search(r"https?://[^\s)\"'<>]+", line)
                if m:
                    return m.group(0)
    except Exception:
        pass
    try:
        for k, fact in _sr.load_memories().items():
            hay = f"{k} {fact}".lower()
            if any(w in hay for w in markers):
                m = re.search(r"https?://[^\s)\"'<>]+", str(fact))
                if m:
                    return m.group(0)
    except Exception:
        pass
    return ""


def _find_episode_element(
    elements: list[dict[str, Any]],
    episode: int,
    season: int = 0,
) -> dict[str, Any] | None:
    ep_str = str(int(episode))
    ep_pad = ep_str.zfill(2)
    ep_word_re = re.compile(
        rf"(?:^|\b)(?:0?{ep_str}\s*(?:сери[яюи]|сер\.?|с\.?|эпизод)|(?:сери[яюи]|сер\.?|эпизод|ep\.?|episode)\s*0?{ep_str})(?:\b|$)",
        re.IGNORECASE,
    )
    iframe_nums = sum(1 for el in elements if el["frame_id"] != 0 and el["text"].strip().isdigit())

    best: tuple[int, dict[str, Any]] | None = None
    for el in elements:
        txt = _norm(el["text"])
        if not txt:
            continue
        extra_low = el["extra"].lower()
        score = 0
        if ep_word_re.search(txt):
            score = 12
        elif txt in {ep_str, ep_pad} and ("player-ep" in extra_low or el["frame_id"] != 0 or iframe_nums >= 2):
            score = 10
        elif el["frame_id"] != 0 and re.fullmatch(rf"0?{ep_str}(?:\s*(?:серия|сер\.?|эпизод))?", txt):
            score = 11
        if season > 0 and str(season) in txt and ("сезон" in txt or "season" in txt):
            score -= 6
        if "player-season" in extra_low:
            score -= 6
        if score > 0:
            if el["tag"] == "option":
                score += 6
            elif el["frame_id"] != 0:
                score += 5
            elif "page/" in extra_low or "/page" in extra_low:
                score -= 8
            if "player-ep" in extra_low:
                score += 4
            if el["tag"] in {"button", "option", "a", "div", "span", "pjsdiv", "li"}:
                score += 1
            if best is None or score > best[0]:
                best = (score, el)
    return best[1] if best is not None else None


def _find_relative_episode_element(elements: list[dict[str, Any]], delta: int) -> dict[str, Any] | None:
    """Locate explicit next/previous episode control or infer cur+delta from selected option."""
    if delta > 0:
        btn_re = re.compile(r"(?:следующ\w*\s+(?:сери\w*|эпизод)|next\s*(?:ep|episode))", re.IGNORECASE)
    else:
        btn_re = re.compile(r"(?:предыдущ\w*\s+(?:сери\w*|эпизод)|прошл\w*\s+сери\w*|prev\w*\s*(?:ep|episode))", re.IGNORECASE)
    for el in elements:
        if btn_re.search(_norm(el["text"])):
            return el

    for el in elements:
        if el["tag"] == "option" and "selected" in el["extra"].lower():
            m = re.search(r"(?:^|\b)(\d{1,3})\s*(?:сери|сер\.?|эпизод)|(?:сери[яюи]|эпизод|ep\.?)\s*(\d{1,3})", _norm(el["text"]))
            if m:
                cur_ep = int(m.group(1) or m.group(2))
                target_ep = max(1, cur_ep + delta)
                if target_ep != cur_ep:
                    return _find_episode_element(elements, target_ep)
    return None


def _has_iframe_els(page: Any) -> bool:
    """Return True if parsed page elements contain at least one sub-frame item."""
    return isinstance(page, dict) and any(
        el["frame_id"] != 0 for el in parse_dom_elements(str(page.get("elements_text") or ""))
    )


def _poll_scan(
    tab_id: int,
    ready: Any,
    *,
    timeout: float = 0.60,
    interval: float = 0.12,
    initial_delay: float = 0.14,
    filter_query: str = "",
) -> dict[str, Any]:
    """Poll fresh DOM scan until ready predicate returns True or timeout expires."""
    import friday.tools.site_recipes as _sr

    def _scan() -> dict[str, Any]:
        if filter_query:
            return _sr.browser_scan_page(filter_query=filter_query, tab_id=tab_id, use_cache=False)
        return _sr.browser_scan_page(tab_id=tab_id, use_cache=False)

    return poll_value(_scan, ready, timeout=timeout, interval=interval, initial_delay=initial_delay)


def _poll_video_found(
    tab_id: int,
    *,
    timeout: float = 0.45,
    initial_delay: float = 0.10,
) -> dict[str, Any] | None:
    """Poll active player status until an active video element reports found."""
    import friday.tools.site_recipes as _sr

    def _check() -> dict[str, Any] | None:
        st = _sr.browser_video("status", tab_id=tab_id)
        return st if isinstance(st, dict) and st.get("found") else None

    return poll_until(_check, timeout=timeout, interval=0.09, initial_delay=initial_delay)


def _forget_cached_item(recipes: dict[str, dict[str, Any]], domain: str, item_key: str) -> None:
    """Remove dead or broken cached item URL so Guardian can re-learn via live search."""
    rec = recipes.get(domain)
    if isinstance(rec, dict) and isinstance(rec.get("items"), dict):
        rec["items"].pop(item_key, None)


def _learn_selector(
    recipes: dict[str, dict[str, Any]],
    domain: str,
    action_key: str,
    selector: str,
) -> None:
    """Persist a verified stable CSS selector for fast selector-first replay."""
    sel = str(selector or "").strip()
    if not domain or not action_key or not sel:
        return
    rec = recipes.setdefault(domain, {})
    actions = rec.setdefault("actions", {})
    if isinstance(actions, dict):
        actions[action_key] = sel
    if action_key == "search_input":
        rec["search_selector"] = sel


def _learn_player_profile(
    recipes: dict[str, dict[str, Any]],
    domain: str,
    *,
    player_host: str = "",
    select_method: str = "",
    play_method: str = "",
    fullscreen_method: str = "",
    healed: bool = False,
) -> None:
    """Record winning player iframe host & playback/fullscreen methods per domain."""
    if not domain:
        return
    rec = recipes.setdefault(domain, {})
    prof = rec.setdefault("player", {})
    if not isinstance(prof, dict):
        prof = {}
        rec["player"] = prof
    if player_host:
        prof["host"] = player_host
    if select_method:
        prof["select_method"] = select_method
    if play_method:
        prof["play_method"] = play_method
    if fullscreen_method:
        prof["fullscreen_method"] = fullscreen_method
    prof["success_count"] = int(prof.get("success_count") or 0) + 1
    if healed:
        prof["heal_count"] = int(prof.get("heal_count") or 0) + 1
    prof["updated_at"] = int(time.time())
