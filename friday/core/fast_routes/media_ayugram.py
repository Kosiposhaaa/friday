"""Zero-LLM AyuGram messaging & series/video/watch-progress fast routes."""

from __future__ import annotations

import re
import time
from typing import Any

from friday.core.fast_helpers import StepCallback


def try_ayugram_fast_route(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Handle AyuGram open/unread/read/draft/delete/VIP quick-reply routes."""
    ag_open_m = re.fullmatch(
        r"открой(?:\s+мне)?\s+(?:телеграм\s+|тг\s+|аюграм\s+)?чат(?:\s+с|\s+в\s+личк[еу]\s+с)?\s+(.+?)"
        r"(?:\s+на\s+([а-яёa-z0-9_-]+(?:\s+[а-яёa-z0-9_-]+)?)\s+аккаунт[еа]?)?",
        low_no_wake,
    )
    if ag_open_m:
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        c_name = re.sub(r"\b(?:в\s+(?:телег\w*|тг|аюграм\w*))\b", "", ag_open_m.group(1)).strip(" .,!?\"'")
        acc_name = (ag_open_m.group(2) or "").strip()
        if c_name:
            t0 = time.perf_counter()
            res = fr.ayugram_open_chat(contact=c_name, account=acc_name)
            fr._emit(on_step, "fast_ayugram_open", {"contact": c_name, "account": acc_name}, res, t0)
            st = res.get("status")
            if st == "ok":
                opened_c = res.get("opened_chat") or c_name
                return f"Открыла чат с {opened_c}."
            if st in {"account_switch_required", "not_found", "error"} and res.get("error"):
                return str(res["error"])

    if re.fullmatch(
        r"(?:ч[её]|что)\s+(?:там\s+)?(?:нового|по\s+сообщени\w*)(?:\s+в\s+(?:телег\w*|тг|аюграм\w*))?|"
        r"(?:есть(?:\s+ли)?\s+)?(?:новые\s+сообщени\w*|непрочитанн\w*)(?:\s+(?:сообщен\w*|в\s+(?:телег\w*|тг|аюграм\w*)))?|"
        r"(?:покажи\s+|прочитай\s+|проверь\s+)?непрочитанн\w*(?:\s+(?:сообщен\w*|в\s+(?:телег\w*|тг|аюграм\w*)))?|"
        r"кто\s+писал(?:\s+в\s+(?:телег\w*|тг|аюграм\w*))?",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        t0 = time.perf_counter()
        res = fr.ayugram_read_unread(limit=5)
        fr._emit(on_step, "fast_ayugram_unread", {}, res, t0)
        if res.get("status") == "ok":
            chats = res.get("unread_chats") or []
            if not chats:
                return "Непрочитанных личных сообщений нет."
            parts = []
            for ch in chats[:3]:
                sender = str(ch.get("chat") or "Чат").strip()
                acc = str(ch.get("account") or "").strip()
                acc_tag = f" ({acc})" if acc else ""
                msgs = ch.get("last_messages") or []
                snippet = str(msgs[-1] if msgs else "").strip()[:90]
                parts.append(
                    f"{sender}{acc_tag}: «{snippet}»"
                    if snippet
                    else f"{sender}{acc_tag} ({ch.get('unread_count', 1)})"
                )
            return "Непрочитанные личные: " + "; ".join(parts) + "."

    ag_read_m = re.fullmatch(
        r"(?:ч[её]|что)\s+(?:последн\w*\s+)?писал[аи]?\s+(.+)|"
        r"(?:ч[её]|что)\s+(.+?)\s+(?:последн\w*\s+)?писал[аи]?|"
        r"последн\w*\s+сообщен\w*\s+от\s+(.+)",
        low_no_wake,
    )
    if ag_read_m and fr.is_plugin_enabled("ayugram"):
        raw_c = (ag_read_m.group(1) or ag_read_m.group(2) or ag_read_m.group(3) or "").strip(" .,!?\"'")
        contact_q = re.sub(r"\b(?:последн\w*|мне|там|тут|в\s+(?:телег\w*|тг|аюграм\w*))\b", "", raw_c).strip(" .,!?\"'")
        if contact_q and contact_q not in {"он", "она", "они", "кто", "что"}:
            t0 = time.perf_counter()
            res = fr.ayugram_read_chat(contact=contact_q, limit=4)
            fr._emit(on_step, "fast_ayugram_read", {"contact": contact_q}, res, t0)
            if res.get("status") == "ok":
                msgs = res.get("messages") or []
                if msgs:
                    incoming = [m for m in msgs if not m.get("out")]
                    last_m = incoming[-1] if incoming else msgs[-1]
                    chat_name = str(res.get("chat") or contact_q)
                    msg_txt = str(last_m.get("text") or "").strip()[:220]
                    return f"Последнее от {chat_name}: «{msg_txt}»."

    ag_draft_del_m = re.fullmatch(
        r"(?:удали|убери|сотри|очисти|отмени)\s+(?:(?:этот|последн\w*|мой|свой)\s+)?черновик(?:\s+(?:(?:у|для|в\s+чате\s+с|в\s+чате|в\s+диалоге\s+с|с)\s+)?(.+))?",
        low_no_wake,
    )
    if ag_draft_del_m:
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        raw_target = (ag_draft_del_m.group(1) or "").strip(" .,!?\"'")
        target_c = re.sub(
            r"\b(?:в\s+(?:телег\w*|телеграм\w*|тг|аюграм\w*|ayugram)|последн\w*)\b",
            "",
            raw_target,
        ).strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.ayugram_clear_draft(contact=target_c)
        fr._emit(on_step, "fast_ayugram_clear_draft", {"contact": target_c}, res, t0)
        st = res.get("status")
        if st == "draft_cleared":
            rec = str(res.get("recipient") or "").strip()
            return f"Удалила черновик у {rec}." if rec else "Удалила черновик."
        if st == "not_found":
            return "Активных черновиков в AyuGram нет."
        if st in {"no_accounts", "error"}:
            return str(res.get("error") or "Не удалось удалить черновик.")

    ag_del_m = re.fullmatch(
        r"удали\s+(?:последн\w*\s+|это\s+)?сообщен\w*(?:\s+у\s+(?:обоих|двоих))?(?:\s+(?:у|для)\s+(.+?))?(?:\s+у\s+(?:обоих|двоих))?",
        low_no_wake,
    )
    if ag_del_m:
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        raw_target = (ag_del_m.group(1) or "").strip(" .,!?\"'")
        target_c = re.sub(r"\b(?:обоих|двоих|всех)\b", "", raw_target).strip()
        t0 = time.perf_counter()
        res = fr.ayugram_delete_message(contact=target_c, for_everyone=True)
        fr._emit(on_step, "fast_ayugram_delete", {"contact": target_c}, res, t0)
        if res.get("status") in {"ok", "deleted"}:
            return "Удалила сообщение у обоих."

    ag_reply_m = re.fullmatch(r"ответь\s+(?:ей|ему)\s*[:,-]?\s*(.+)", low_no_wake)
    if ag_reply_m and fr.is_plugin_enabled("ayugram"):
        reply_txt = ag_reply_m.group(1).strip()
        if reply_txt and not re.search(
            r"\b(?:что-?нибудь|ч[её]-?нибудь|сама|сам|прикольн\w*|смешн\w*|мил\w*|вежлив\w*|красив\w*|от\s+себя)\b",
            reply_txt,
        ):
            last_in = fr.get_last_incoming_ayugram()
            if last_in and (time.time() - float(last_in.get("ts") or 0)) <= 600.0:
                t0 = time.perf_counter()
                res = fr.ayugram_send_message(
                    contact=str(last_in.get("sender") or ""),
                    text=reply_txt,
                    account=str(last_in.get("account") or ""),
                    confirmed=False,
                )
                fr._emit(on_step, "fast_ayugram_vip_reply", {"contact": last_in.get("sender")}, res, t0)
                st = res.get("status")
                if st == "needs_confirmation":
                    return f"Закинула черновик {last_in.get('sender')}: «{reply_txt}». Отправлять?"
                if st == "sent":
                    return f"Отправила {last_in.get('sender')}."

    return None


_MEDIA_FS_CORE_PAT = r"(?:во\s+весь\s+экран|на\s+весь\s+экран|в\s+полн\w*\s+экран|полн\w*\s+экран|фул+скрин)"
_MEDIA_FS_OPT_TAIL = (
    rf"(?:\s+(?:и\s+)?(?:(?:разверн\w*|откр\w*|сдела\w*|включ\w*|перевед\w*)(?:\s+видео)?\s+)?{_MEDIA_FS_CORE_PAT})?"
)
_MEDIA_FS_TAIL_RE = re.compile(
    rf"(?:\s+(?:и\s+)?(?:(?:разверн\w*|откр\w*|сдела\w*|включ\w*|перевед\w*)(?:\s+видео)?\s+)?)?\b{_MEDIA_FS_CORE_PAT}\b",
)


def _finalize_fullscreen_fallback(
    fr: Any,
    res: dict[str, Any],
    want_fs: bool,
    on_step: StepCallback | None,
    t0: float,
    ok_reply: str,
) -> str | None:
    """Handle post-navigation fullscreen verification failure once without kicking back to LLM."""
    if not isinstance(res, dict):
        return None
    if res.get("status") != "fallback_needed" or res.get("step") != "fullscreen" or not want_fs:
        return None
    tid = int(res.get("tab_id") or 0)
    fs_res = fr.browser_video("fullscreen", tab_id=tid) if tid > 0 else fr.browser_video("fullscreen")
    fr._emit(on_step, "fast_browser_video", {"action": "fullscreen", "tab_id": tid}, fs_res, t0)
    if isinstance(fs_res, dict) and fs_res.get("fullscreen"):
        return ok_reply
    return "Включила нужную серию, но плеер не дал развернуть на весь экран автоматически."
_MEDIA_RESTART_RE = re.compile(r"(?:\s+(?:и\s+)?)?\b(?:с\s+(?:самого\s+)?начала|сначала)\b")
_MEDIA_Q_MAX_RE = re.compile(
    r"(?:\s+(?:и|в|на)\s+)?"
    r"(?:\b(?:в\s+)?(?:максимальн\w*|лучш\w*|высок\w*|топов\w*)\s+качеств\w*(?:\s+видео)?|"
    r"\bкачеств\w*(?:\s+видео)?\s+(?:на\s+)?(?:максимум|максимальн\w*|лучш\w*|высок\w*))"
)
_MEDIA_Q_VAL_RE = re.compile(
    r"(?:\s+(?:и|в|на)\s+)?(?:(?:в\s+)?качеств[оеау](?:\s+видео)?(?:\s+на)?\s+|\bв\s+)?"
    r"\b(4\s*[kк]|2\s*[kк]|uhd|full\s*hd|fhd|фул+\s*хд|(?:2160|1440|1080|720|480|360|240)\s*(?:пиксел\w*|пи|пэ|[pрп]))\b|"
    r"(?:\s+(?:и|в|на)\s+)?\bкачеств[оеау](?:\s+видео)?(?:\s+на)?\s+\b(2160|1440|1080|720|480|360|240)\b"
)


def _parse_media_combo_command(ep_low: str) -> dict[str, Any] | None:
    """Parse multi-modifier voice commands combining series title, season, episode, dubbing, quality & fullscreen."""
    if not ep_low or not re.match(
        r"^(?:(?:включи(?:ть)?|постав(?:ь|ить)|откр(?:ой|ыть)|переключи(?:ть)?(?:ся|сь)?|смени(?:ть)?|поменя(?:й|ть)|сдела(?:й|ть)|выбер(?:и|ать))\b|"
        r"(?:\d{1,2}\s+сезон|\d{1,3}\s+сери|следующ\w*\s+сери|предыдущ\w*\s+сери|прошл\w*\s+сери|качеств\w*|озвучк\w*|максимальн\w*\s+качеств))",
        ep_low,
    ):
        return None
    if re.search(r"\b(?:скорост|громкост|звук|музык|трек|песн|таймер|будильник|яркость|тему|вайфай|блютуз|телеграм|почт|настройк)\b", ep_low):
        return None

    from friday.tools.browser_bridge import _parse_quality_target

    rem = ep_low
    want_fs = bool(_MEDIA_FS_TAIL_RE.search(rem))
    if want_fs:
        rem = _MEDIA_FS_TAIL_RE.sub(" ", rem)

    want_restart = bool(_MEDIA_RESTART_RE.search(rem))
    if want_restart:
        rem = _MEDIA_RESTART_RE.sub(" ", rem)

    target_q: float | None = None
    qm = _MEDIA_Q_MAX_RE.search(rem)
    if qm:
        target_q = 0.0
        rem = rem[: qm.start()] + " " + rem[qm.end() :]
    else:
        qv = _MEDIA_Q_VAL_RE.search(rem)
        if qv:
            raw_q = (qv.group(1) or qv.group(2) or "").strip()
            target_q = _parse_quality_target(raw_q)
            rem = rem[: qv.start()] + " " + rem[qv.end() :]

    rel_delta = 0
    rm = re.search(r"\b(следующ\w*|предыдущ\w*|прошл\w*)\s+сери\w*\b", rem)
    if rm:
        rel_delta = 1 if rm.group(1).startswith("след") else -1
        rem = rem[: rm.start()] + " " + rem[rm.end() :]

    s_num = 0
    sm = re.search(r"\b(\d{1,2})\s+сезон\w*\b|\bсезон\s+(\d{1,2})\b", rem)
    if sm:
        s_num = int(sm.group(1) or sm.group(2))
        rem = rem[: sm.start()] + " " + rem[sm.end() :]

    e_num = 0
    em = re.search(r"\b(\d{1,3})\s+(?:сери\w*|эпизод\w*)\b|\b(?:сери\w*|эпизод\w*)\s+(\d{1,3})\b", rem)
    if em:
        e_num = int(em.group(1) or em.group(2))
        rem = rem[: em.start()] + " " + rem[em.end() :]

    rem = re.sub(
        r"^(?:включи(?:ть)?|постав(?:ь|ить)|откр(?:ой|ыть)|переключи(?:ть)?(?:ся|сь)?|смени(?:ть)?|поменя(?:й|ть)|сдела(?:й|ть)|выбер(?:и|ать))\b",
        " ",
        rem,
    )
    rem = re.sub(r"^\s*(?:мне\b|на\b|и\b)\s*", " ", rem).strip()

    dub_q = ""
    dm = re.search(r"(?:\bв\s+)?озвучк[еуаи](?:\s+на)?\s+(.+?)(?=$|\s+и\s+)|\bперевод(?:\s+в\s+плеере)?\s+на\s+(.+?)(?=$|\s+и\s+)", rem)
    if dm:
        dub_q = (dm.group(1) or dm.group(2) or "").strip(" .,!?\"'")
        rem = rem[: dm.start()] + " " + rem[dm.end() :]
    else:
        dm_inv = re.search(r"^(.+?)\s+озвучк[уаи]\b", rem)
        if dm_inv:
            cand = re.sub(r"^(?:мне|на|в|и)\s+", "", dm_inv.group(1)).strip(" .,!?\"'")
            if cand and not re.search(r"\b(?:сериал|фильм|мульт)\b", cand):
                dub_q = cand
                rem = rem[: dm_inv.start()] + " " + rem[dm_inv.end() :]

    _live_tr_words = ("видео", "звонок", "звонка", "звонков", "созвон", "созвона", "созвонов", "звук", "звука", "речи", "ролика")
    if dub_q and any(dub_q == w or dub_q.startswith(w + " ") for w in _live_tr_words):
        dub_q = ""

    rem = re.sub(r"^(?:сериал[аеу]?|фильм[аеу]?|мультсериал[аеу]?|мультфильм[аеу]?)\b", " ", rem.strip())
    rem = re.sub(r"\b(?:и|в|на|из)\b", " ", rem)
    title = re.sub(r"\s+", " ", rem).strip(" .,!?\"'")
    if re.fullmatch(r"(?:\d+|мне|этот|ту|тут)?", title):
        title = ""

    controls = int(bool(s_num or e_num or rel_delta)) + int(bool(dub_q)) + int(target_q is not None)
    if controls < 2 and not (title and (dub_q or target_q is not None or (want_fs and bool(s_num or e_num)))):
        return None
    return {
        "title": title,
        "season": s_num,
        "episode": e_num,
        "relative": rel_delta,
        "translation": dub_q,
        "quality": target_q,
        "restart": want_restart,
        "fullscreen": want_fs,
    }


def try_series_video_fast_route(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Handle series playback, watch progress bookmarks, episode switching & video speed."""
    if not fr.is_plugin_enabled("browser_bridge"):
        return None
    if fr.is_bridge_connected() and re.fullmatch(
        r"(?:запомни|сохрани)(?:,?\s+пожалуйста)?\s+(?:где\s+(?:я\s+)?остановился|на\s+какой\s+серии(?:\s+(?:я\s+)?остановился)?|серию(?:\s+где\s+(?:я\s+)?остановился)?|прогресс(?:\s+просмотра)?)",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.save_active_watch_progress()
        fr._emit(on_step, "fast_watch_progress_save", {}, res, t0)
        if res.get("status") == "ok":
            s_n, e_n = int(res.get("season") or 0), int(res.get("episode") or 0)
            t_sec = int(float(res.get("current_time") or 0))
            parts = [str(res.get("title") or "Сериал")]
            if s_n > 0:
                parts.append(f"{s_n} сезон")
            if e_n > 0:
                parts.append(f"{e_n} серия")
            if t_sec > 0:
                parts.append(f"на {fr._format_mmss(t_sec)}")
            return "Запомнила: " + ", ".join(parts) + "."
        return str(res.get("error") or "Не удалось запомнить серию.")

    wp_ask_m = re.fullmatch(
        r"на\s+какой\s+серии(?:\s+(.+?))?\s+(?:я\s+)?остановился|где\s+(?:я\s+)?остановился(?:\s+в\s+(.+))?",
        low_no_wake,
    )
    if wp_ask_m:
        wp_q = (wp_ask_m.group(1) or wp_ask_m.group(2) or "").strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.get_watch_progress(wp_q)
        fr._emit(on_step, "fast_watch_progress_get", {"query": wp_q}, res, t0)
        if res.get("status") == "ok":
            s_n, e_n = int(res.get("season") or 0), int(res.get("episode") or 0)
            t_sec = int(float(res.get("current_time") or 0))
            parts = [str(res.get("title") or "Сериал")]
            if s_n > 0:
                parts.append(f"{s_n} сезон")
            if e_n > 0:
                parts.append(f"{e_n} серия")
            if t_sec > 0:
                parts.append(f"минута {fr._format_mmss(t_sec)}")
            return "Остановился на: " + ", ".join(parts) + "."
        return str(res.get("error") or "Закладок пока нет.")

    wp_res_m = re.fullmatch(
        r"(?:включи|открой|поставь|продолжи)(?:\s+мне)?\s+(?:где\s+(?:я\s+)?остановился(?:\s+(.+?))?|сериал\s+(.+?)\s+где\s+(?:я\s+)?остановился)(?:\s+(?:во\s+весь\s+экран|на\s+весь\s+экран|фул+скрин))?",
        low_no_wake,
    )
    if wp_res_m and fr.is_bridge_connected():
        wp_q = (wp_res_m.group(1) or wp_res_m.group(2) or "").strip(" .,!?\"'")
        wp_fs = bool(re.search(r"весь\s+экран|фул+скрин", low_no_wake))
        t0 = time.perf_counter()
        res = fr.resume_watch_progress(wp_q, fullscreen=wp_fs)
        fr._emit(on_step, "fast_watch_progress_resume", {"query": wp_q, "fullscreen": wp_fs}, res, t0)
        if res.get("status") == "ok":
            return f"Включила {res.get('title') or 'сериал'} с сохранённого места."
        if res.get("error"):
            return str(res["error"])

    if fr.is_bridge_connected():
        ep_clean = re.sub(r'["«»„“”]+', " ", low_no_wake)
        ep_clean = re.sub(
            r"(\d+)-(?:ая|яя|я|ой|ый|ий|тий|тья|тью|тьего|тье|ьей|й|ую|юю|ю|ое|ее|е|ого|его|го|ому|ему)\b",
            r"\1",
            ep_clean,
        )
        ep_clean = re.sub(r"(?<!\d)[.!?]+(?!\d)|[,;]+", " ", ep_clean)
        ep_clean = re.sub(r"\s+", " ", ep_clean).strip()
        ep_low = fr._ordinals_to_digits(ep_clean)
        want_restart = bool(re.search(r"\b(?:с\s+(?:самого\s+)?начала|сначала)\b", ep_low))
        want_fs = bool(re.search(r"весь\s+экран|полн\w*\s+экран|фул+скрин", ep_low))

        combo = _parse_media_combo_command(ep_low)
        if combo and fr.is_plugin_enabled("site_recipes"):
            c_title = str(combo["title"] or "")
            c_s = int(combo["season"] or 0)
            c_e = int(combo["episode"] or 0)
            c_rel = int(combo["relative"] or 0)
            c_dub = str(combo["translation"] or "")
            c_q = combo["quality"]
            c_rst = bool(combo["restart"])
            c_fs = bool(combo["fullscreen"])
            t0 = time.perf_counter()
            if c_title:
                saved_url = fr._pick_saved_media_site_url()
                if saved_url:
                    rec_kw: dict[str, Any] = {
                        "url": saved_url,
                        "query": c_title,
                        "season": c_s,
                        "episode": c_e,
                        "autoplay": True,
                        "fullscreen": c_fs,
                        "from_start": c_rst,
                    }
                    if c_dub:
                        rec_kw["translation"] = c_dub
                    if c_q is not None:
                        rec_kw["quality"] = c_q
                    res = fr.run_site_media_recipe(**rec_kw)
                    fr._emit(on_step, "fast_site_media", rec_kw, res, t0)
                    if res.get("status") in {"not_available", "unverified"} and res.get("reason"):
                        return str(res["reason"])
                    fs_fb = _finalize_fullscreen_fallback(fr, res, c_fs, on_step, t0, "Включила и развернула на весь экран.")
                    if fs_fb is not None:
                        return fs_fb
                    if res.get("status") == "ok":
                        parts = ["Включила"]
                        if c_dub:
                            parts.append(f"озвучка {res.get('translation') or c_dub}")
                        if c_q is not None:
                            rq = int(res.get("quality") or 0)
                            if rq > 0:
                                parts.append("4K (2160p)" if rq == 2160 else f"{rq}p")
                        if c_fs:
                            parts.append("на весь экран")
                        return (", ".join(parts) + ".") if len(parts) > 1 else "Включила."
            else:
                sw_kw: dict[str, Any] = {"episode": c_e, "season": c_s, "from_start": c_rst, "fullscreen": c_fs}
                if c_rel:
                    sw_kw["relative"] = c_rel
                if c_dub:
                    sw_kw["translation"] = c_dub
                if c_q is not None:
                    sw_kw["quality"] = c_q
                res = fr.switch_active_tab_episode(**sw_kw)
                fr._emit(on_step, "fast_site_media", sw_kw, res, t0)
                if res.get("status") in {"not_available", "unverified"} and res.get("reason"):
                    return str(res["reason"])
                fs_fb = _finalize_fullscreen_fallback(fr, res, c_fs, on_step, t0, "Включила и развернула на весь экран.")
                if fs_fb is not None:
                    return fs_fb
                if res.get("status") == "ok":
                    done_parts: list[str] = []
                    if c_s > 0 and c_e > 0:
                        done_parts.append(f"{c_s} сезон {c_e} серию")
                    elif c_s > 0:
                        done_parts.append(f"{c_s} сезон")
                    elif c_e > 0:
                        done_parts.append(f"{c_e} серию")
                    elif c_rel:
                        done_parts.append("следующую серию" if c_rel > 0 else "предыдущую серию")
                    if c_dub:
                        done_parts.append(f"озвучка {res.get('translation') or c_dub}")
                    if c_q is not None:
                        rq = int(res.get("quality") or 0)
                        if rq > 0:
                            done_parts.append("4K (2160p)" if rq == 2160 else f"{rq}p")
                    if c_fs:
                        done_parts.append("на весь экран")
                    return "Включила: " + ", ".join(done_parts) + "." if done_parts else "Включила."

        rel_ep_m = re.fullmatch(
            rf"(?:(?:включи|переключи(?:\s+на)?|поставь)\s+)?(следующ\w*|предыдущ\w*|прошл\w*)\s+сери\w*(?:\s+(?:с\s+(?:самого\s+)?начала|сначала))?{_MEDIA_FS_OPT_TAIL}",
            ep_low,
        )
        if rel_ep_m and fr.is_plugin_enabled("site_recipes"):
            delta = 1 if rel_ep_m.group(1).startswith("след") else -1
            t0 = time.perf_counter()
            res = fr.switch_active_tab_episode(relative=delta, from_start=want_restart, fullscreen=want_fs)
            fr._emit(on_step, "fast_site_media", {"relative": delta, "from_start": want_restart, "fullscreen": want_fs}, res, t0)
            if res.get("status") == "ok":
                return "Переключила с самого начала." if want_restart else "Переключила серию."
            fs_fb = _finalize_fullscreen_fallback(fr, res, want_fs, on_step, t0, "Переключила серию и развернула на весь экран.")
            if fs_fb is not None:
                return fs_fb
            if res.get("status") in {"not_available", "unverified"} and res.get("reason"):
                return str(res["reason"])

        if re.fullmatch(
            r"(?:как(?:ая|ие)\s+(?:сейчас|есть|доступн\w*)\s+озвучк[аи]|список\s+озвучек|какой\s+(?:сейчас\s+)?перевод(?:\s+в\s+плеере)?)",
            ep_low,
        ):
            t0 = time.perf_counter()
            ins = fr.browser_inspect_player()
            fr._emit(on_step, "fast_inspect_player", {}, ins, t0)
            if isinstance(ins, dict) and ins.get("status") == "ok":
                cur_tr = str(ins.get("translation") or "").strip()
                avail_tr = [str(x).strip() for x in (ins.get("available_translations") or []) if str(x).strip()]
                if cur_tr or avail_tr:
                    parts = []
                    if cur_tr:
                        parts.append(f"Сейчас озвучка: {cur_tr}")
                    if avail_tr:
                        parts.append(f"Доступны: {', '.join(avail_tr[:8])}")
                    return ". ".join(parts) + "."
                return "В этом плеере список озвучек не найден."

        dub_fs_tail = _MEDIA_FS_OPT_TAIL
        dub_m = re.fullmatch(
            rf"(?:поменяй|переключи|смени|включи|поставь)\s+озвучк[уа](?:\s+на)?\s+(.+?){dub_fs_tail}|"
            rf"(?:поменяй|переключи|смени|включи|поставь)(?:\s+на)?\s+(.+?)\s+озвучк[уаи]{dub_fs_tail}|"
            rf"(?:поменяй|переключи|смени)\s+перевод(?:\s+в\s+плеере)?\s+на\s+(.+?){dub_fs_tail}|"
            rf"(?:включи|поставь)\s+в\s+озвучке\s+(.+?){dub_fs_tail}",
            ep_low,
        )
        if dub_m and fr.is_plugin_enabled("site_recipes"):
            dub_q = (dub_m.group(1) or dub_m.group(2) or dub_m.group(3) or dub_m.group(4) or "").strip(" .,!?\"'")
            dub_q = re.sub(rf"{dub_fs_tail}$", "", dub_q).strip(" .,!?\"'")
            _live_tr_words = ("видео", "звонок", "звонка", "звонков", "созвон", "созвона", "созвонов", "звук", "звука", "речи", "ролика")
            if dub_q and not any(dub_q == w or dub_q.startswith(w + " ") for w in _live_tr_words):
                t0 = time.perf_counter()
                dub_kw: dict[str, Any] = {"translation": dub_q}
                if want_fs:
                    dub_kw["fullscreen"] = True
                res = fr.switch_active_tab_episode(**dub_kw)
                fr._emit(on_step, "fast_switch_dubbing", dub_kw, res, t0)
                if res.get("status") == "ok":
                    picked_t = str(res.get("verified_translation") or res.get("translation") or dub_q).strip()
                    return f"Переключила озвучку: {picked_t} и развернула на весь экран." if want_fs else f"Переключила озвучку: {picked_t}."
                if res.get("status") in {"not_available", "unverified"} and res.get("reason"):
                    return str(res["reason"])

        _se_pair = (
            r"(?:"
            r"(?:(?P<s1>\d{1,2})\s+сезон\w*|сезон\s+(?P<s3>\d{1,2}))"
            r"(?:(?:\s+(?:и|,))?\s+(?:(?P<e1>\d{1,3})\s+(?:сери\w*|эпизод\w*)|(?:сери\w*|эпизод\w*)\s+(?P<e3>\d{1,3})))?"
            r"|(?:(?P<e2>\d{1,3})\s+(?:сери\w*|эпизод\w*)|(?:сери\w*|эпизод\w*)\s+(?P<e4>\d{1,3}))"
            r"(?:(?:\s+(?:из|в|и|,))?\s+(?:(?P<s2>\d{1,2})\s+сезон\w*|сезон\s+(?P<s4>\d{1,2})))?"
            r")"
        )
        _end_mods = (
            r"(?:\s+(?:с\s+(?:самого\s+)?начала|сначала))?"
            + _MEDIA_FS_OPT_TAIL
        )

        cur_ep_m = re.fullmatch(
            rf"(?:(?:включи|поставь|открой|переключи(?:сь)?(?:\s+на)?)(?:\s+мне)?\s+)?{_se_pair}{_end_mods}",
            ep_low,
        )
        if cur_ep_m and fr.is_plugin_enabled("site_recipes"):
            s_raw = cur_ep_m.group("s1") or cur_ep_m.group("s2") or cur_ep_m.group("s3") or cur_ep_m.group("s4")
            e_raw = cur_ep_m.group("e1") or cur_ep_m.group("e2") or cur_ep_m.group("e3") or cur_ep_m.group("e4")
            s_num = int(s_raw) if s_raw else 0
            e_num = int(e_raw) if e_raw else 0
            t0 = time.perf_counter()
            res = fr.switch_active_tab_episode(
                episode=e_num,
                season=s_num,
                from_start=want_restart,
                fullscreen=want_fs,
            )
            fr._emit(
                on_step,
                "fast_site_media",
                {"season": s_num, "episode": e_num, "from_start": want_restart, "fullscreen": want_fs},
                res,
                t0,
            )
            if res.get("status") == "ok":
                if s_num > 0 and e_num == 0:
                    return f"Включила {s_num} сезон."
                return f"Включила {e_num} серию с начала." if want_restart else f"Включила {e_num} серию."
            fs_fb = _finalize_fullscreen_fallback(fr, res, want_fs, on_step, t0, "Переключила и развернула на весь экран.")
            if fs_fb is not None:
                return fs_fb
            if res.get("status") in {"not_available", "unverified"} and res.get("reason"):
                return str(res["reason"])

        series_m = re.fullmatch(
            rf"(?:включи|поставь|отк?рой)\s+(?:мне\s+)?(?:сериал\s+|фильм\s+|мультсериал\s+|мультфильм\s+)?(.+?)\s+{_se_pair}{_end_mods}",
            ep_low,
        )
        series_m_front = None
        if not series_m:
            series_m_front = re.fullmatch(
                rf"(?:включи|поставь|отк?рой)\s+(?:мне\s+)?{_se_pair}\s+(?:(?:из|в)\s+)?(?:сериал[аеу]?\s+|фильм[аеу]?\s+|мультсериал[аеу]?\s+|мультфильм[аеу]?\s+)?(?P<title>.+?){_end_mods}",
                ep_low,
            )
        m_any = series_m or series_m_front
        if m_any and fr.is_plugin_enabled("site_recipes"):
            saved_url = fr._pick_saved_media_site_url()
            raw_title = series_m.group(1) if series_m else series_m_front.group("title")
            s_title = (raw_title or "").strip(" .,!?\"'")
            if (
                saved_url
                and s_title
                and not re.fullmatch(
                    r"(?:\d+|на|мне|этот|ту|тут|с\s+начала|сначала|во\s+весь\s+экран|на\s+весь\s+экран|в\s+полн\w*\s+экран|фул+скрин)",
                    s_title,
                )
            ):
                s_raw = m_any.group("s1") or m_any.group("s2") or m_any.group("s3") or m_any.group("s4")
                e_raw = m_any.group("e1") or m_any.group("e2") or m_any.group("e3") or m_any.group("e4")
                s_num = int(s_raw) if s_raw else 0
                e_num = int(e_raw) if e_raw else 0
                t0 = time.perf_counter()
                res = fr.run_site_media_recipe(
                    url=saved_url,
                    query=s_title,
                    season=s_num,
                    episode=e_num,
                    autoplay=True,
                    fullscreen=want_fs,
                    from_start=want_restart,
                )
                fr._emit(
                    on_step,
                    "fast_site_media",
                    {
                        "url": saved_url,
                        "query": s_title,
                        "season": s_num,
                        "episode": e_num,
                        "from_start": want_restart,
                        "fullscreen": want_fs,
                    },
                    res,
                    t0,
                )
                if res.get("status") in {"not_available", "unverified"} and res.get("reason"):
                    return str(res["reason"])
                fs_fb = _finalize_fullscreen_fallback(fr, res, want_fs, on_step, t0, "Включила и развернула на весь экран.")
                if fs_fb is not None:
                    return fs_fb
                vid = res.get("video") if isinstance(res.get("video"), dict) else {}
                if res.get("status") == "ok" and (not want_fs or vid.get("fullscreen")):
                    if vid.get("found") and vid.get("paused") is True and not vid.get("verified_playing"):
                        return "Открыла нужную серию, но плеер ждёт клик Play."
                    return "Включила с самого начала." if want_restart else "Включила."

        open_media_m = re.fullmatch(
            rf"(включи|поставь|отк?рой|найди)\s+(?:мне\s+)?(?:сериал|фильм|мультсериал|мультфильм)\s+(.+?){_MEDIA_FS_OPT_TAIL}",
            ep_low,
        )
        if open_media_m and fr.is_plugin_enabled("site_recipes"):
            saved_url = fr._pick_saved_media_site_url()
            verb = open_media_m.group(1)
            m_title = open_media_m.group(2).strip(" .,!?\"'")
            want_play = verb in {"включи", "поставь"} or want_fs
            if saved_url and m_title and not re.fullmatch(r"(?:\d+|на|мне|этот|ту|тут)", m_title):
                t0 = time.perf_counter()
                res = fr.run_site_media_recipe(
                    url=saved_url,
                    query=m_title,
                    autoplay=want_play,
                    fullscreen=want_fs,
                )
                fr._emit(
                    on_step,
                    "fast_site_media",
                    {"url": saved_url, "query": m_title, "autoplay": want_play, "fullscreen": want_fs},
                    res,
                    t0,
                )
                if res.get("status") == "ok":
                    return "Включила." if want_play else "Открыла."

        if re.fullmatch(r"(?:обычн\w*|нормальн\w*|стандартн\w*)\s+скорость(?:\s+видео)?|сбрось\s+скорость(?:\s+видео)?", ep_low):
            t0 = time.perf_counter()
            res = fr.browser_video("speed", seconds=1.0)
            fr._emit(on_step, "fast_browser_video", {"action": "speed", "seconds": 1.0}, res, t0)
            if "error" not in res and res.get("status") != "no_video":
                return "Скорость 1.0x."

        spd_m = re.fullmatch(
            r"(?:поставь\s+|сделай\s+|установи\s+)?скорость(?:\s+видео|\s+воспроизведения)?(?:\s+на)?\s+(\d(?:[.,]\d{1,2})?)\s*[xх]?",
            ep_low,
        )
        if spd_m:
            rate = max(0.25, min(4.0, float(spd_m.group(1).replace(",", "."))))
            t0 = time.perf_counter()
            res = fr.browser_video("speed", seconds=rate)
            fr._emit(on_step, "fast_browser_video", {"action": "speed", "seconds": rate}, res, t0)
            if "error" not in res and res.get("status") != "no_video":
                return f"Скорость {rate:g}x."

        q_max_m = re.fullmatch(
            rf"(?:(?:постав\w*|включ\w*|сдела\w*|переключ\w*|смен\w*|поменя\w*)\s+)?(?:максимальн\w*|лучш\w*|высок\w*|топов\w*)\s+качеств\w*(?:\s+видео)?{dub_fs_tail}|"
            rf"(?:(?:постав\w*|включ\w*|сдела\w*|переключ\w*|смен\w*|поменя\w*)\s+)?качеств\w*(?:\s+видео)?\s+(?:на\s+)?(?:максимум|максимальн\w*|лучш\w*|высок\w*){dub_fs_tail}",
            ep_low,
        )
        q_val_m = re.fullmatch(
            rf"(?:(?:постав\w*|включ\w*|сдела\w*|переключ\w*|смен\w*|поменя\w*|выбер\w*)\s+)(?:(?:в\s+)?качеств[оеау](?:\s+видео)?(?:\s+на)?\s+|в\s+)?"
            rf"(4\s*[kк]|2\s*[kк]|uhd|full\s*hd|fhd|фул+\s*хд|(?:2160|1440|1080|720|480|360|240)(?:\s*(?:пиксел\w*|пи|пэ|[pрп]))?){dub_fs_tail}|"
            rf"качеств[оеау](?:\s+видео)?(?:\s+на)?\s+(4\s*[kк]|2\s*[kк]|uhd|full\s*hd|fhd|фул+\s*хд|(?:2160|1440|1080|720|480|360|240)(?:\s*(?:пиксел\w*|пи|пэ|[pрп]))?){dub_fs_tail}",
            ep_low,
        )
        if q_max_m or q_val_m:
            from friday.tools.browser_bridge import _parse_quality_target

            target_q = 0.0 if q_max_m else _parse_quality_target((q_val_m.group(1) or q_val_m.group(2) or "").strip())
            t0 = time.perf_counter()
            res = fr.browser_video("quality", seconds=target_q)
            fr._emit(on_step, "fast_browser_video", {"action": "quality", "quality": int(target_q), "fullscreen": want_fs}, res, t0)
            if isinstance(res, dict) and res.get("status") == "ok":
                picked_q = int(res.get("quality") or 0)
                if want_fs:
                    fs_res = fr.browser_video("fullscreen")
                    fr._emit(on_step, "fast_browser_video", {"action": "fullscreen"}, fs_res, t0)
                q_txt = "4K (2160p)" if picked_q == 2160 else (f"{picked_q}p" if picked_q > 0 else "")
                if q_txt:
                    return f"Поставила качество {q_txt} и развернула на весь экран." if want_fs else f"Поставила качество {q_txt}."
                return "Переключила качество и развернула на весь экран." if want_fs else "Переключила качество."
            if isinstance(res, dict) and res.get("message"):
                return str(res["message"])

    return None
