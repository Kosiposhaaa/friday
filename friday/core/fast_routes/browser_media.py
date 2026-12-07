"""Fast routes for browser tabs/video, master volume, window management, briefing & music."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import quote_plus

from friday.core.fast_helpers import StepCallback

_APP_VOL_NAMES = r"(?:brave|брейв[аеу]?|брэйв[аеу]?|браузер[аеу]?|edge|эдж[аеу]?|yandex|яндекс[аеу]?|opera|опер[ауе]|firefox|фаерфокс[аеу]?|vivaldi|вивальди|spotify|спотифа[йяюе]|спотик[аеу]?|discord|дискорд[аеу]?|ayugram|аюграм[аеу]?|телег[ауе]|телеграм[аеу]?|telegram|chrome|хром[аеу]?|steam|стим[аеу]?|vlc)"

_FULLSCREEN_FILLER_RE = re.compile(
    r"\b(?:"
    r"включи|поставь|сделай|разверни|раскрой|переведи|"
    r"видео|плеер|сериал|фильм|кино|ролик|мультик|аниме|трансляцию|стрим|"
    r"во|на|в|весь|полный|полном|полноэкранный|полноэкранном|режим|режиме|экран|экране|"
    r"фулскрин|фуллскрин|пожалуйста|плиз|мне|это|этот"
    r")\b",
    re.IGNORECASE,
)


def _is_standalone_fullscreen_request(low_no_wake: str) -> bool:
    if not re.search(r"\b(?:во\s+весь\s+экран|на\s+весь\s+экран|полн\w*\s+экран\w*|фул+скрин\w*)\b", low_no_wake):
        return False
    if re.search(r"(?:\bи\b|найд\w*|перемота\w*|открой\w*|сезон\w*|сери[юияй]\b|\d)", low_no_wake):
        return False
    leftover = re.sub(r"[\s.,!?:;\"'«»\-]+", " ", _FULLSCREEN_FILLER_RE.sub(" ", low_no_wake)).strip()
    return not leftover


def route_browser_tabs_and_video(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Flexible browser video fullscreen/exit, tab cycling, reload, mute, search & seek."""
    br_ready = fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()

    if br_ready and re.search(
        r"\b(?:выйд\w*|выход\w*|убер\w*|сверн\w*|закр\w*|выключ\w*)\b.*\b(?:полн\w*\s+экран\w*|весь\s+экран|фул+скрин\w*)\b",
        low_no_wake,
    ):
        reply = fr._dispatch_intent("fullscreen_off", low_no_wake, on_step)
        if reply is not None:
            return reply

    if br_ready and _is_standalone_fullscreen_request(low_no_wake):
        reply = fr._dispatch_intent("fullscreen_on", low_no_wake, on_step)
        if reply is not None:
            return reply

    if br_ready and re.fullmatch(
        r"(?:закрой|убери)(?:\s+(?:эту|текущую|активную))?\s+вкладку",
        low_no_wake,
    ):
        reply = fr._dispatch_intent("close_tab", low_no_wake, on_step)
        if reply is not None:
            return reply

    if re.fullmatch(
        r"(?:верни|восстанови|открой(?:\s+заново)?)\s+(?:закрытую|последнюю(?:\s+закрытую)?|прошлую)\s+вкладк[ау]",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        if br_ready:
            fr.focus_or_open_app("браузер")
            time.sleep(0.08)
        res = fr.send_hotkey_combo("ctrl+shift+t", ensure_target=True)
        fr._emit(on_step, "fast_browser_reopen_tab", {}, res, t0)
        return "Вернула вкладку."

    if br_ready and re.fullmatch(
        r"(?:обнови|перезагрузи)(?:\s+(?:эту|текущую))?\s+(?:страницу|вкладку)",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.browser_reload_tab()
        fr._emit(on_step, "fast_browser_reload", {}, res, t0)
        if "error" not in res:
            return "Обновила."

    tab_mute_m = re.fullmatch(
        r"(?:(выключи|выруби|отключи|убери|замуть)|(включи|верни|размуть))(?:\s+звук)?\s+(?:на\s+(?:этой|текущей)\s+вкладке|эту\s+вкладку|вкладку)",
        low_no_wake,
    )
    if tab_mute_m and br_ready:
        want_mute = bool(tab_mute_m.group(1))
        t0 = time.perf_counter()
        res = fr.browser_mute_tab(mute=want_mute)
        fr._emit(on_step, "fast_browser_mute_tab", {"muted": want_mute}, res, t0)
        if "error" not in res:
            return "Убрала звук на вкладке." if want_mute else "Вернула звук на вкладке."

    if br_ready and re.fullmatch(
        r"(?:скопируй|возьми)\s+ссылку(?:\s+(?:этой\s+|текущей\s+)?(?:вкладки|страницы))?",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        tabs_res = fr.browser_list_tabs(use_cache=False)
        tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
        active_tab = next((t for t in tabs if t.get("active")), None)
        tab_url = str((active_tab or {}).get("url") or "").strip()
        if tab_url:
            wres = fr.write_clipboard_text(tab_url)
            fr._emit(on_step, "fast_copy_tab_url", {"url": tab_url}, wres, t0)
            if wres.get("status") == "ok":
                return "Ссылка в буфере обмена."

    yt_play_m = re.fullmatch(
        r"(?:открой|включи|запусти|поставь)\s+(?:на\s+(?:ютубе|youtube)\s+)?(?:(?:какое-?нибудь|любое|интересное|свежее)\s+)?"
        r"(?:видео|ролик|видос)(?:\s+на\s+(?:ютубе|youtube))?(?:\s+(?:какое-?нибудь|любое|интересное|свежее))?"
        r"\s+(?:про|о|об|по|на\s+тему)\s+(.+)",
        low_no_wake,
    ) or re.fullmatch(
        r"(?:открой|включи|запусти|поставь)\s+на\s+(?:ютубе|youtube)\s+(?:(?:какое-?нибудь|любое|интересное|свежее)\s+)?"
        r"(?:видео|ролик|видос)\s+(?!\d+\b|перв|втор|трет|четв|пят|шест|седьм|восьм|девят|десят)(.+)",
        low_no_wake,
    )
    if yt_play_m:
        yt_q = re.sub(r"^(?:про|о|об|по|на\s+тему)\s+", "", yt_play_m.group(1).strip(" .,!?\"'")).strip()
        yt_q = re.sub(r"\s+на\s+(?:ютубе|youtube)$", "", yt_q).strip(" .,!?\"'")
        if yt_q:
            yt_url = f"https://www.youtube.com/results?search_query={quote_plus(yt_q)}"
            t0 = time.perf_counter()
            res = fr.browser_open_url(url=yt_url, force_new_tab=False, scan_after=bool(br_ready))
            fr._emit(on_step, "fast_open_url", {"url": yt_url}, res, t0)
            if br_ready:
                t1 = time.perf_counter()
                v_res = fr.browser_open_video_index(index=1)
                if not isinstance(v_res, dict) or v_res.get("status") != "ok":
                    time.sleep(0.8)
                    v_res = fr.browser_open_video_index(index=1)
                fr._emit(on_step, "fast_open_video_index", {"index": 1, "query": yt_q}, v_res, t1)
                if isinstance(v_res, dict) and v_res.get("status") == "ok":
                    vtitle = str(v_res.get("title") or "").strip()
                    return f"Включила видео про {yt_q}: {vtitle[:60]}." if vtitle else f"Включила видео про {yt_q}."
            return f"Открыла на Ютубе: {yt_q}."

    yt_search_m = re.fullmatch(
        r"(?:найди|поищи|посмотри)\s+на\s+(?:ютубе|youtube)\s+(.+)",
        low_no_wake,
    )
    if yt_search_m:
        yt_q = yt_search_m.group(1).strip(" .,!?\"'")
        if yt_q:
            yt_url = f"https://www.youtube.com/results?search_query={quote_plus(yt_q)}"
            t0 = time.perf_counter()
            res = fr.browser_open_url(url=yt_url, force_new_tab=True)
            fr._emit(on_step, "fast_open_url", {"url": yt_url}, res, t0)
            return f"Ищу на Ютубе: {yt_q}."

    gg_search_m = re.fullmatch(
        r"(?:погугли|загугли|(?:найди|поищи)\s+в\s+гугле)\s+(.+)",
        low_no_wake,
    )
    if gg_search_m:
        gg_q = gg_search_m.group(1).strip(" .,!?\"'")
        if gg_q:
            gg_url = f"https://www.google.com/search?q={quote_plus(gg_q)}"
            t0 = time.perf_counter()
            res = fr.browser_open_url(url=gg_url, force_new_tab=True)
            fr._emit(on_step, "fast_open_url", {"url": gg_url}, res, t0)
            return f"Ищу в Гугле: {gg_q}."

    tab_cycle = re.fullmatch(
        r"(?:переключи(?:сь)?\s+(?:на\s+)?)?(следующ(?:ая|ую)|предыдущ(?:ая|ую)|прошл(?:ая|ую))\s+вкладк[ау]",
        low_no_wake,
    )
    if tab_cycle and br_ready:
        t_intent = "next_tab" if tab_cycle.group(1).startswith("след") else "prev_tab"
        reply = fr._dispatch_intent(t_intent, low_no_wake, on_step)
        if reply is not None:
            return reply

    tab_sw = re.fullmatch(
        r"(?:переключи(?:сь)?\s+на(?:\s+вкладку)?|открой\s+вкладку)\s+(.+)",
        low_no_wake,
    )
    if tab_sw and br_ready:
        tab_q = tab_sw.group(1).strip(" .,!?")
        needles = fr._TAB_ALIAS_KEYWORDS.get(tab_q, (tab_q,))
        tabs_res = fr.browser_list_tabs(use_cache=True)
        tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
        for tab in tabs:
            hay = f"{tab.get('title', '')} {tab.get('url', '')}".lower()
            if any(n in hay for n in needles):
                t0 = time.perf_counter()
                res = fr.browser_switch_tab(int(tab["id"]))
                fr._emit(on_step, "fast_browser_switch_tab", {"tab_id": tab["id"]}, res, t0)
                if "error" not in res:
                    return "Переключила."

    seek_cmd = fr._parse_russian_video_seek(low_no_wake)
    if seek_cmd and br_ready:
        seek_act, seek_sec = seek_cmd
        t0 = time.perf_counter()
        res = fr.browser_video(seek_act, seconds=seek_sec)
        fr._emit(on_step, "fast_browser_video", {"action": seek_act, "seconds": seek_sec}, res, t0)
        if "error" not in res and res.get("status") != "no_video":
            ts = fr._format_mmss(seek_sec)
            if seek_act == "seek":
                return "Перемотала в начало." if seek_sec == 0 else f"Перемотала на {ts}."
            if seek_act == "forward":
                return f"Перемотала вперёд на {ts}."
            return f"Отмотала назад на {ts}."

    norm_vid = fr._ordinals_to_digits(low_no_wake)
    vid_idx_m = re.fullmatch(
        r"(?:открой|включи|покажи|запусти)(?:\s+(?:мне|пожалуйста))?\s+(\d{1,2})\s+(?:видео|ролик|видос)(?:\s+(?:на\s+странице|тут|здесь|по\s+сч[её]ту|на\s+ютубе))?",
        norm_vid,
    )
    if vid_idx_m and br_ready:
        idx = max(1, min(30, int(vid_idx_m.group(1))))
        t0 = time.perf_counter()
        res = fr.browser_open_video_index(index=idx)
        fr._emit(on_step, "fast_open_video_index", {"index": idx}, res, t0)
        if isinstance(res, dict) and res.get("status") == "ok":
            vtitle = str(res.get("title") or "").strip()
            return f"Открыла видео №{idx}: {vtitle[:60]}." if vtitle else f"Открыла видео №{idx}."

    return None


def route_volume_media_windows(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Master volume %, global media playback, audio device switch, layout fix & window actions."""
    vol_pct = re.fullmatch(
        r"(?:поставь\s+|сделай\s+|установи\s+)?(?:громкость|звук)(?:\s+на)?\s+(\d{1,3})\s*(?:%|процент(?:а|ов)?)?",
        low_no_wake,
    )
    if vol_pct:
        pct = max(0, min(100, int(vol_pct.group(1))))
        t0 = time.perf_counter()
        ok = fr.set_master_volume(pct / 100.0)
        fr._emit(on_step, "fast_volume_pct", {"percent": pct}, {"status": "ok" if ok else "err"}, t0)
        if ok:
            return f"Громкость {pct}%."

    app_rel_m = (
        re.fullmatch(rf"(?:сделай\s+|чуть\s+)?({_APP_VOL_NAMES})(?:\s+чуть)?\s+(погромче|громче|потише|тише)", low_no_wake)
        or re.fullmatch(rf"(?:сделай\s+|чуть\s+)?(погромче|громче|потише|тише)\s+(?:в\s+|у\s+)?({_APP_VOL_NAMES})", low_no_wake)
        or re.fullmatch(rf"(прибавь|увеличь|подними|убавь|уменьши|снизь)\s+(?:(?:звук|громкость)\s+)?(?:в\s+|у\s+)?({_APP_VOL_NAMES})", low_no_wake)
    )
    if app_rel_m:
        g1, g2 = app_rel_m.group(1).strip(), app_rel_m.group(2).strip()
        up_words = ("погромче", "громче", "прибавь", "увеличь", "подними")
        if any(w in g1 for w in (*up_words, "потише", "тише", "убавь", "уменьши", "снизь")):
            dir_word, app_target = g1, g2
        else:
            app_target, dir_word = g1, g2
        delta = 15 if any(w in dir_word for w in up_words) else -15
        t0 = time.perf_counter()
        res = fr.adjust_app_volume(app_target, delta)
        fr._emit(on_step, "fast_app_volume_rel", {"app": app_target, "delta": delta}, res, t0)
        if res.get("status") == "ok":
            return f"Громкость {app_target}: {res['volume_percent']}%."
        if res.get("status") == "not_found":
            return f"Не вижу активного звука у {app_target}."

    if re.fullmatch(
        r"(?:сделай\s+|чуть\s+)?(?:погромче|громче)|(?:прибавь|увеличь|подними)\s+(?:звук|громкость)",
        low_no_wake,
    ):
        return fr._dispatch_intent("volume_up", low_no_wake, on_step)

    if re.fullmatch(
        r"(?:сделай\s+|чуть\s+)?(?:потише|тише)|(?:убавь|уменьши|снизь)\s+(?:звук|громкость)",
        low_no_wake,
    ):
        return fr._dispatch_intent("volume_down", low_no_wake, on_step)

    if re.fullmatch(
        r"(?:выключи|выруби|отключи|включи|верни)\s+звук|без\s+звука|мут|замуть|размуть",
        low_no_wake,
    ):
        return fr._dispatch_intent("mute", low_no_wake, on_step)

    if re.fullmatch(
        r"(?:пауза|плей|продолжи|стоп|"
        r"(?:(?:поставь|сделай)\s+)?(?:(?:музыку|трек|песню|плеер|видео|ролик)\s+)?на\s+паузу|"
        r"сними\s+(?:(?:музыку|трек|песню|плеер|видео|ролик)\s+)?с\s+паузы|"
        r"(?:останови|приостанови|выключи|выруби|включи|продолжи|поставь|пауза)\s+(?:музыку|трек|песню|плеер|видео|ролик))",
        low_no_wake,
    ):
        return fr._dispatch_intent("play_pause", low_no_wake, on_step)

    if re.fullmatch(
        r"(?:следующий\s+трек|следующая\s+песня|дальше|скип|скипни(?:\s+(?:трек|песню|музыку))?|"
        r"(?:переключи|пропусти|включи|поставь)\s+(?:следующий\s+)?(?:трек|песню|музыку|следующую(?:\s+песню)?))",
        low_no_wake,
    ):
        return fr._dispatch_intent("next_track", low_no_wake, on_step)

    if re.fullmatch(
        r"(?:предыдущий\s+трек|предыдущая\s+песня|назад\s+трек|"
        r"(?:верни|включи|переключи\s+на)\s+(?:предыдущий|прошлый)\s+(?:трек|песню)|верни\s+(?:трек|песню))",
        low_no_wake,
    ):
        return fr._dispatch_intent("prev_track", low_no_wake, on_step)

    if re.fullmatch(
        r"(?:ч[её]|что|какой|какая)(?:\s+сейчас)?\s+(?:(?:трек|песня|музыка)\s+)?играет(?:\s+(?:в\s+(?:споти\w*|spotify)|на\s+фоне))?|"
        r"что\s+за\s+(?:трек|песня)(?:\s+(?:сейчас\s+)?играет)?|"
        r"какой\s+сейчас\s+(?:трек|песня)",
        low_no_wake,
    ):
        return fr._dispatch_intent("now_playing", low_no_wake, on_step)

    other_win_m = re.fullmatch(
        r"(закрой|сверни)\s+(?:все\s+(?:остальные\s+)?окна(?:\s+кроме\s+(?:этого|текущего|активного))?|остальные\s+окна)",
        low_no_wake,
    )
    if other_win_m:
        act_w = "close" if other_win_m.group(1) == "закрой" else "minimize"
        t0 = time.perf_counter()
        res = fr.manage_other_windows(act_w)
        fr._emit(on_step, "fast_manage_other_windows", {"action": act_w}, res, t0)
        if res.get("status") == "ok":
            cnt = int(res.get("affected_count") or 0)
            verb_done = "Закрыла" if act_w == "close" else "Свернула"
            return f"{verb_done} остальные окна ({cnt})." if cnt > 0 else "Других окон нет."
        return str(res.get("error") or "Не удалось управлять окнами.")

    if re.fullmatch(
        r"(?:исправь|поменяй|переведи|перепечатай)\s+раскладк\w*(?:\s+(?:текста|выделенного))?",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.fix_selected_keyboard_layout()
        fr._emit(on_step, "fast_fix_layout", {}, res, t0)
        if res.get("status") == "ok":
            return f"Исправила: {res.get('converted', '')[:60]}."
        return str(res.get("error") or "Не удалось исправить раскладку.")

    out_dev_m = re.fullmatch(
        r"(?:(?:переключи|поставь|сделай|выведи)\s+)?звук\s+на\s+(наушники|гарнитур\w*|колонки|динамики)",
        low_no_wake,
    )
    if out_dev_m:
        raw_t = out_dev_m.group(1)
        target_mode = "headphones" if raw_t.startswith(("науш", "гарнит")) else "speakers"
        t0 = time.perf_counter()
        res = fr.switch_playback_device(target_mode)
        fr._emit(on_step, "fast_audio_output", {"target": target_mode}, res, t0)
        if res.get("status") == "ok":
            lbl = "наушники" if target_mode == "headphones" else "колонки"
            return f"Переключила звук на {lbl} ({res.get('device')})."
        return str(res.get("error") or "Не удалось переключить устройство звука.")

    win_cmd = re.fullmatch(r"(сверни|закрой|разверни)\s+(.+)", low_no_wake)
    if win_cmd and win_cmd.group(2).strip() not in {"все", "всё", "все окна", "всё окна", "видео", "сериал", "фильм"}:
        verb, w_target = win_cmd.group(1), win_cmd.group(2).strip()
        if len(w_target.split()) <= 2 and fr._find_matching_window(w_target, fr.list_open_windows()):
            act_map = {"сверни": "minimize", "закрой": "close", "разверни": "maximize"}
            t0 = time.perf_counter()
            res = fr.manage_window_state(act_map[verb], w_target)
            fr._emit(on_step, "fast_manage_window", {"action": act_map[verb], "app_name": w_target}, res, t0)
            if res.get("status") == "ok":
                return f"Готово ({verb}: {res.get('title') or w_target})."

    if low_no_wake in {"сверни все", "сверни всё", "рабочий стол", "покажи рабочий стол"}:
        return fr._dispatch_intent("minimize_all", low_no_wake, on_step)

    if low_no_wake in {"статус пк", "загрузка пк", "че грузит комп", "что грузит комп", "сколько оперативки"}:
        return fr._dispatch_intent("pc_status", low_no_wake, on_step)

    return None


def route_briefing_and_music(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Morning/daily briefing, per-app audio mixer & Spicetify/music playback controls."""
    brief_m = re.fullmatch(
        r"(?:(?:скажи|дай|сделай|расскажи|прочитай|озвучь)\s+)?сводк[уа](?:\s+(?:по\s+городу|в\s+городе|в)\s+(.+))?",
        low_no_wake,
    )
    if brief_m:
        city_ov = (brief_m.group(1) or "").strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.build_briefing_summary(city_override=city_ov)
        fr._emit(on_step, "fast_briefing", {"city": res.get("city") or ""}, res, t0)
        return str(res.get("summary") or "Всё спокойно.")

    if not re.search(r"\b(?:завтра|послезавтра|недел|выходн|прогноз\s+на)\b", low_no_wake):
        wx_m = re.fullmatch(
            r"(?:(?:какая|что\s+с|как\s+там)\s+(?:сейчас|сегодня)?\s*погод\w*(?:\s+(?:сейчас|сегодня|за\s+окном|на\s+улице))*|"
            r"(?:скажи|подскажи|покажи|проверь|узнай)?\s*погод[ауы]\s*(?:сейчас|сегодня|за\s+окном|на\s+улице)*|"
            r"сколько\s+(?:сейчас\s+)?градус\w*(?:\s+(?:сейчас|сегодня|на\s+улице|за\s+окном))*)"
            r"(?:\s+(?:в|по)\s+(?:городе\s+)?(.+))?",
            low_no_wake,
        )
        if wx_m:
            city_raw = (wx_m.group(1) or "").strip(" .,!?\"'")
            if city_raw.lower() in {"улице", "окном", "сейчас", "сегодня"}:
                city_raw = ""
            city = city_raw or fr.resolve_default_weather_city()
            if not city:
                return "Подскажи город или укажи его в профиле — сразу проверю погоду."
            t0 = time.perf_counter()
            wx_txt = fr.fetch_weather_ru(city)
            fr._emit(on_step, "fast_weather", {"city": city, "ok": bool(wx_txt)}, {"weather": wx_txt}, t0)
            if wx_txt:
                return wx_txt + "."
            return f"Не удалось быстро получить погоду для города {city}."

    app_vol_m = re.fullmatch(
        rf"(?:(?:поставь|сделай|установи)\s+)?(?:громкость|звук)?\s*({_APP_VOL_NAMES})"
        r"(?:\s+(тише|потише|громче|погромче))?(?:\s+(?:до|на))?\s+(\d{1,3})\s*(?:%|процент(?:а|ов)?)?",
        low_no_wake,
    )
    if app_vol_m:
        app_target = app_vol_m.group(1).strip()
        rel_dir = (app_vol_m.group(2) or "").strip()
        pct = max(0, min(100, int(app_vol_m.group(3))))
        t0 = time.perf_counter()
        if rel_dir:
            delta = -pct if rel_dir.startswith(("тиш", "потиш")) else pct
            res = fr.adjust_app_volume(app_target, delta)
            fr._emit(on_step, "fast_app_volume_rel", {"app": app_target, "delta": delta}, res, t0)
            if res.get("status") == "ok":
                return f"Громкость {app_target}: {res['volume_percent']}%."
            if res.get("status") == "not_found":
                return f"Не вижу активного звука у {app_target}."
        if app_target.startswith(("spotify", "спотиф", "спотик")) and fr.is_plugin_enabled("spicetify") and fr.is_spicetify_connected():
            res = fr.spicetify_control("set_volume", value=pct)
            fr._emit(on_step, "fast_spicetify_volume", {"percent": pct}, res, t0)
            if "error" not in res:
                return f"Громкость Spotify {pct}%."
        res = fr.set_app_volume(app_target, pct)
        fr._emit(on_step, "fast_app_volume", {"app": app_target, "percent": pct}, res, t0)
        if res.get("status") == "ok":
            return f"Громкость {app_target}: {pct}%."
        if res.get("status") == "not_found":
            return f"Не вижу активного звука у {app_target}."

    app_mute_m = re.fullmatch(
        rf"(замуть|выключи\s+звук\s+в|выруби\s+звук\s+в|отключи\s+звук\s+в|размуть|включи\s+звук\s+в)\s+({_APP_VOL_NAMES})",
        low_no_wake,
    )
    if app_mute_m:
        want_mute = not app_mute_m.group(1).startswith(("размуть", "включи"))
        app_target = app_mute_m.group(2).strip()
        t0 = time.perf_counter()
        res = fr.mute_app(app_target, mute=want_mute)
        fr._emit(on_step, "fast_app_mute", {"app": app_target, "mute": want_mute}, res, t0)
        if res.get("status") == "ok":
            return f"Замутила {app_target}." if want_mute else f"Включила звук в {app_target}."

    if re.fullmatch(
        r"(?:лайкни|добавь\s+в\s+любимые|поставь\s+лайк)(?:\s+(?:этот\s+)?трек|\s+песню)?",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.control_music("like")
        fr._emit(on_step, "fast_music_like", {}, res, t0)
        if "error" not in res:
            if res.get("source") == "spicetify" and "liked" in res:
                return "Добавила в любимые." if res.get("liked") else "Убрала из любимых."
            lbl = res.get("provider_label") or "плеере"
            return f"Лайкнула в {lbl}."

    if fr.is_plugin_enabled("spicetify") and fr.is_spicetify_connected():
        sp_queue_m = re.fullmatch(r"добавь\s+в\s+очередь(?:\s+в\s+(?:споти\w*|spotify))?\s+(.+)", low_no_wake)
        if sp_queue_m:
            q_txt = sp_queue_m.group(1).strip(" .,!?\"'")
            if q_txt:
                t0 = time.perf_counter()
                res = fr.spicetify_play(q_txt, add_to_queue=True)
                fr._emit(on_step, "fast_spicetify_queue", {"query": q_txt}, res, t0)
                if "error" not in res:
                    return f"Добавила в очередь: {res.get('matched') or q_txt}."

    music_play_m = re.fullmatch(
        r"(?:включи|поставь)\s+(?:"
        r"(?:трек|песню)\s+(.+)"
        r"|(?:в|на|через)\s+(?:споти\w*|spotify|яндекс\s*музык\w*|yandex\s*music|ютуб\s*музык\w*|youtube\s*music|yt\s*music|саунд\s*клауд\w*|саундклауд\w*|soundcloud|вк\s*музык\w*|vk\s*music|вк)\s+(.+)"
        r"|(.+?)\s+(?:в|на|через)\s+(?:споти\w*|spotify|яндекс\s*музык\w*|yandex\s*music|ютуб\s*музык\w*|youtube\s*music|yt\s*music|саунд\s*клауд\w*|саундклауд\w*|soundcloud|вк\s*музык\w*|vk\s*music|вк)"
        r")",
        low_no_wake,
    )
    if music_play_m and not any(
        w in low_no_wake for w in ("следующ", "предыдущ", "видео", "ролик", "сериал", "фильм", "сезон", "сери", "озвуч")
    ):
        raw_q = (music_play_m.group(1) or music_play_m.group(2) or music_play_m.group(3) or "").strip(" .,!?\"'")
        prov = fr.detect_provider_from_text(low_no_wake)
        q_txt = fr.strip_provider_phrase(re.sub(r"^(?:трек|песню)\s+", "", raw_q).strip())
        if q_txt.lower() in {"музыку", "музыка", "песню", "трек"} and prov:
            q_txt = ""
        if q_txt or prov:
            t0 = time.perf_counter()
            res = fr.play_music(query=q_txt, provider=prov)
            fr._emit(on_step, "fast_music_play", {"query": q_txt, "provider": prov}, res, t0)
            if "error" not in res:
                lbl = str(res.get("provider_label") or "").strip()
                matched = str(res.get("matched") or q_txt or lbl).strip()
                if q_txt and lbl and matched.lower() != lbl.lower():
                    return f"Включила {matched} ({lbl})."
                return f"Включила {matched}."

    return None
