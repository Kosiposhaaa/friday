"""Intent dispatch & data-driven multilingual fast routes."""

from __future__ import annotations

from datetime import datetime
import re
import time
from typing import Any

from friday.core.fast_helpers import StepCallback

_EN_APP_MAP: dict[str, str] = {
    "notepad": "notepad",
    "calculator": "calc",
    "calc": "calc",
    "explorer": "explorer",
    "file explorer": "explorer",
    "task manager": "__taskmgr__",
    "settings": "__winsettings__",
    "windows settings": "__winsettings__",
    "brave": "brave",
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "edge",
    "microsoft edge": "edge",
    "firefox": "firefox",
    "opera": "opera",
    "yandex": "yandex",
    "browser": "браузер",
    "spotify": "spotify",
    "telegram": "telegram",
    "discord": "discord",
    "steam": "steam",
    "vscode": "vscode",
    "vs code": "vscode",
    "code": "vscode",
}


def _dispatch_intent(
    intent: str,
    low_no_wake: str,
    on_step: StepCallback | None,
    semantic_score: float | None = None,
) -> str | None:
    """Execute one deterministic single-step intent cleanly across regex & semantic routes."""
    import friday.core.fast_router as fr

    def _log(classic_name: str, classic_args: dict[str, Any], result: dict[str, Any], t0: float) -> None:
        if semantic_score is not None:
            fr._emit(on_step, f"fast_semantic:{intent}", {"score": semantic_score}, result, t0)
        else:
            fr._emit(on_step, classic_name, classic_args, result, t0)

    if intent == "fullscreen_off":
        if not (fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()):
            return None
        t0 = time.perf_counter()
        res = fr.browser_video("exit_fullscreen")
        _log("fast_browser_video", {"action": "exit_fullscreen"}, res, t0)
        if "error" not in res and res.get("status") != "no_video":
            return "Вышла."
        return None

    if intent == "fullscreen_on":
        if not (fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()):
            return None
        t0 = time.perf_counter()
        res = fr.browser_video("fullscreen")
        _log("fast_browser_video", {"action": "fullscreen"}, res, t0)
        if "error" not in res and res.get("status") != "no_video":
            return "Развернула." if res.get("fullscreen") else "Не удалось перевести плеер в полноэкранный режим."
        return None

    if intent == "close_tab":
        if not (fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()):
            return None
        t0 = time.perf_counter()
        res = fr.browser_close_tab()
        _log("fast_browser_close_tab", {}, res, t0)
        if res.get("status") == "protected":
            return str(res.get("error") or "Закреплённую вкладку закрывать нельзя.")
        return "Закрыла." if "error" not in res else None

    if intent in {"next_tab", "prev_tab"}:
        if not (fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()):
            return None
        tabs_res = fr.browser_list_tabs(use_cache=True)
        tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
        if len(tabs) > 1:
            cur_idx = next((i for i, t_item in enumerate(tabs) if t_item.get("active")), 0)
            step = 1 if intent == "next_tab" else -1
            target_tab = tabs[(cur_idx + step) % len(tabs)]
            t0 = time.perf_counter()
            res = fr.browser_switch_tab(int(target_tab["id"]))
            _log("fast_browser_switch_tab", {"tab_id": target_tab["id"]}, res, t0)
            if "error" not in res:
                return "Переключила."
        return None

    if intent in {"volume_up", "volume_down"}:
        act = "volume_up" if intent == "volume_up" else "volume_down"
        t0 = time.perf_counter()
        res = fr.control_system_media(act, steps=3)
        _log("fast_media", {"action": act, "steps": 3}, res, t0)
        return "Погромче." if intent == "volume_up" else "Потише."

    if intent == "mute":
        t0 = time.perf_counter()
        res = fr.control_system_media("mute")
        _log("fast_media", {"action": "mute"}, res, t0)
        is_mute_on = (
            "размуть" not in low_no_wake
            and "включи" not in low_no_wake
            and "верни" not in low_no_wake
        )
        return "Тихо." if is_mute_on else "Звук."

    if intent == "play_pause":
        is_pause = (
            ("пауз" in low_no_wake and "сним" not in low_no_wake)
            or any(w in low_no_wake for w in ("останов", "приостанов", "стопн", "выключ", "выруб", "стоп"))
        )
        short_rep = "Пауза." if is_pause else "Включила."
        wants_video = any(
            w in low_no_wake
            for w in ("видео", "ролик", "видос", "сериал", "фильм", "плеер", "твич", "twitch", "кино")
        ) or (
            any(w in low_no_wake for w in ("ютуб", "youtube"))
            and not any(w in low_no_wake for w in ("ютуб музык", "youtube music", "yt music"))
        )
        wants_music = any(
            w in low_no_wake
            for w in (
                "музык",
                "трек",
                "песн",
                "споти",
                "spotify",
                "яндекс",
                "саундклауд",
                "soundcloud",
                "ютуб музык",
                "youtube music",
                "вк музык",
                "vk music",
            )
        )

        if fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected() and (wants_video or not wants_music):
            tabs_res = fr.browser_list_tabs(use_cache=False)
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            cand_tabs: list[dict[str, Any]] = []
            for tab in tabs:
                if tab.get("active") and tab.get("audible"):
                    cand_tabs.append(tab)
            for tab in tabs:
                if tab.get("audible") and tab not in cand_tabs:
                    cand_tabs.append(tab)
            if wants_video or not (fr.is_plugin_enabled("spicetify") and fr.is_spicetify_connected()):
                for tab in tabs:
                    if tab.get("active") and tab not in cand_tabs:
                        cand_tabs.append(tab)

            vid_act = "pause" if is_pause else "play"
            for tab in cand_tabs[:3]:
                t0 = time.perf_counter()
                tid = int(tab.get("id") or 0)
                v_res = fr.browser_video(vid_act, tab_id=tid)
                _log("fast_browser_video", {"action": vid_act, "tab_id": tid}, v_res, t0)
                if "error" not in v_res and v_res.get("status") not in {"no_video", "error"}:
                    if "paused" not in v_res or bool(v_res.get("paused")) == is_pause:
                        return short_rep

        if wants_video:
            if not (fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()):
                return (
                    "Расширение браузера не подключено — не могу поставить видео на паузу."
                    if is_pause
                    else "Расширение браузера не подключено — не могу управлять видео."
                )
            return "Не нашла активное видео в браузере."

        t0 = time.perf_counter()
        explicit_prov = fr.detect_provider_from_text(low_no_wake)
        if fr.is_plugin_enabled("spicetify") and fr.is_spicetify_connected() and explicit_prov in {"", "spotify"}:
            sp_playing = bool(fr.spicetify_now_playing().get("is_playing"))
            if explicit_prov == "spotify" or sp_playing:
                sp_act = "pause" if is_pause else "play"
                sp_res = fr.spicetify_control(sp_act)
                if "error" in sp_res and not is_pause:
                    sp_res = fr.spicetify_control("toggle")
                if "error" not in sp_res:
                    _log("fast_spicetify", {"action": sp_act}, sp_res, t0)
                    return short_rep

        res = fr.control_music("pause" if is_pause else "play", provider=explicit_prov)
        _log("fast_music_control", {"action": "pause" if is_pause else "play", "provider": explicit_prov}, res, t0)
        return short_rep

    if intent == "next_track":
        t0 = time.perf_counter()
        explicit_prov = fr.detect_provider_from_text(low_no_wake)
        if fr.is_plugin_enabled("spicetify") and fr.is_spicetify_connected() and explicit_prov in {"", "spotify"} and bool(fr.spicetify_now_playing().get("is_playing")):
            sp_res = fr.spicetify_control("next")
            if "error" not in sp_res:
                _log("fast_spicetify", {"action": "next"}, sp_res, t0)
                return "Дальше."
        res = fr.control_music("next", provider=explicit_prov)
        _log("fast_music_control", {"action": "next", "provider": explicit_prov}, res, t0)
        return "Дальше."

    if intent == "prev_track":
        t0 = time.perf_counter()
        explicit_prov = fr.detect_provider_from_text(low_no_wake)
        if fr.is_plugin_enabled("spicetify") and fr.is_spicetify_connected() and explicit_prov in {"", "spotify"} and bool(fr.spicetify_now_playing().get("is_playing")):
            sp_res = fr.spicetify_control("prev")
            if "error" not in sp_res:
                _log("fast_spicetify", {"action": "prev"}, sp_res, t0)
                return "Назад."
        res = fr.control_music("prev", provider=explicit_prov)
        _log("fast_music_control", {"action": "prev", "provider": explicit_prov}, res, t0)
        return "Назад."

    if intent == "now_playing":
        t0 = time.perf_counter()
        np_res = fr.get_music_now_playing(use_cache=False)
        _log("fast_now_playing", {}, np_res, t0)
        lbl = str(np_res.get("provider_label") or "Плеер")
        disp = str(np_res.get("display") or "").strip()
        if np_res.get("is_playing") and disp:
            return f"Сейчас в {lbl} играет: {disp}."
        players = np_res.get("players") or []
        playing = [p for p in players if p.get("likely_playing")]
        if playing:
            p = playing[0]
            return f"Сейчас в {p['app']} играет: {p['window_title']}."
        if disp:
            return f"{lbl} сейчас на паузе ({disp})."
        if players:
            return f"{players[0]['app']} открыт, но сейчас на паузе."
        if fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected():
            tabs_res = fr.browser_list_tabs(use_cache=True)
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            aud_tab = next((tab for tab in tabs if tab.get("audible")), None)
            if aud_tab:
                return f"Сейчас играет в браузере: {aud_tab.get('title') or aud_tab.get('url')}."
        return "Сейчас музыка не играет."

    if intent == "minimize_all":
        t0 = time.perf_counter()
        res = fr.send_hotkey_combo("win+d")
        _log("fast_hotkey", {"keys": "win+d"}, res, t0)
        return "Свернула окна."

    if intent == "pc_status":
        t0 = time.perf_counter()
        st = fr.get_pc_status()
        _log("fast_pc_status", {}, {"status": "ok"}, t0)
        top = ", ".join(f"{p['name']} ({p['ram_mb']} МБ)" for p in st["top_processes"][:3])
        return (
            f"CPU: {st['cpu_percent']}%, RAM: {st['ram_used_gb']}/{st['ram_total_gb']} ГБ "
            f"({st['ram_percent']}%). Топ по памяти: {top}."
        )

    return None


def _try_i18n_fast_route(low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Data-driven multilingual fast router reading trigger phrases from `friday/i18n/*.json`."""
    import friday.core.fast_router as fr

    if not low_no_wake or re.search(r"[а-яА-ЯёЁ]", low_no_wake):
        return None
    if any(sep in f" {low_no_wake} " for sep in (" and ", " then ", " after ")):
        return None

    reply_lang = fr.detect_text_language(low_no_wake, default_lang="en")
    phrases_map = fr.get_all_fast_phrases()
    matched_intent = ""
    for intent, phrase_list in phrases_map.items():
        if low_no_wake in phrase_list:
            matched_intent = intent
            break

    if matched_intent:
        if matched_intent in {"volume_up", "volume_down", "mute", "unmute"}:
            act = "mute" if matched_intent in {"mute", "unmute"} else matched_intent
            t0 = time.perf_counter()
            res = fr.control_system_media(act, steps=3)
            fr._emit(on_step, "fast_media", {"action": act, "steps": 3}, res, t0)
            rep_key = {
                "volume_up": "volume_up",
                "volume_down": "volume_down",
                "mute": "muted",
                "unmute": "unmuted",
            }[matched_intent]
            return fr.t(f"fast.replies.{rep_key}", lang=reply_lang)

        if matched_intent in {"pause", "resume", "play_pause"}:
            is_pause = matched_intent == "pause"
            res = fr.control_music("pause" if is_pause else "play")
            fr._emit(on_step, "fast_music_control", {"action": "pause" if is_pause else "play"}, res, time.perf_counter())
            return fr.t("fast.replies.paused" if is_pause else "fast.replies.playing", lang=reply_lang)

        if matched_intent in {"next_track", "prev_track", "like_track"}:
            act_map = {"next_track": "next", "prev_track": "prev", "like_track": "like"}
            act = act_map[matched_intent]
            t0 = time.perf_counter()
            res = fr.control_music(act)
            fr._emit(on_step, "fast_music_control", {"action": act}, res, t0)
            return fr.t(f"fast.replies.{matched_intent if matched_intent != 'like_track' else 'liked'}", lang=reply_lang)

        if matched_intent == "now_playing":
            t0 = time.perf_counter()
            np_res = fr.get_music_now_playing(use_cache=False)
            fr._emit(on_step, "fast_now_playing", {}, np_res, t0)
            lbl = str(np_res.get("provider_label") or "Player")
            disp = str(np_res.get("display") or "").strip()
            if np_res.get("is_playing") and disp:
                return fr.t("fast.replies.now_playing_fmt", lang=reply_lang, provider=lbl, track=disp)
            if disp:
                return fr.t("fast.replies.paused_fmt", lang=reply_lang, provider=lbl, track=disp)
            return fr.t("fast.replies.nothing_playing", lang=reply_lang)

        if matched_intent in {"fullscreen_on", "fullscreen_off", "close_tab", "next_tab", "prev_tab"}:
            if not (fr.is_plugin_enabled("browser_bridge") and fr.is_bridge_connected()):
                return fr.t("fast.replies.no_bridge", lang=reply_lang)
            if matched_intent in {"fullscreen_on", "fullscreen_off"}:
                act = "fullscreen" if matched_intent == "fullscreen_on" else "exit_fullscreen"
                t0 = time.perf_counter()
                res = fr.browser_video(act)
                fr._emit(on_step, "fast_browser_video", {"action": act}, res, t0)
                if "error" not in res and res.get("status") != "no_video":
                    return fr.t(f"fast.replies.{matched_intent}", lang=reply_lang)
                return None
            if matched_intent == "close_tab":
                t0 = time.perf_counter()
                res = fr.browser_close_tab()
                fr._emit(on_step, "fast_browser_close_tab", {}, res, t0)
                return fr.t("fast.replies.closed_tab", lang=reply_lang) if "error" not in res else None
            tabs_res = fr.browser_list_tabs(use_cache=True)
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            if len(tabs) > 1:
                cur_idx = next((i for i, tb in enumerate(tabs) if tb.get("active")), 0)
                step = 1 if matched_intent == "next_tab" else -1
                target_tab = tabs[(cur_idx + step) % len(tabs)]
                t0 = time.perf_counter()
                res = fr.browser_switch_tab(int(target_tab["id"]))
                fr._emit(on_step, "fast_browser_switch_tab", {"tab_id": target_tab["id"]}, res, t0)
                if "error" not in res:
                    return fr.t("fast.replies.switched_tab", lang=reply_lang)
            return None

        if matched_intent == "screenshot":
            t0 = time.perf_counter()
            res = fr.take_screenshot(active_window=False)
            fr._emit(on_step, "fast_screenshot", {"active_window": False}, res, t0)
            return fr.t("fast.replies.screenshot_ok", lang=reply_lang) if res.get("status") == "ok" else None

        if matched_intent == "lock_screen":
            t0 = time.perf_counter()
            res = fr.lock_screen()
            fr._emit(on_step, "fast_power", {"action": "lock"}, res, t0)
            return fr.t("fast.replies.locked", lang=reply_lang)

        if matched_intent == "sleep_pc":
            t0 = time.perf_counter()
            res = fr.sleep_pc()
            fr._emit(on_step, "fast_power", {"action": "sleep"}, res, t0)
            return fr.t("fast.replies.sleeping", lang=reply_lang)

        if matched_intent == "time_now":
            fr._emit(on_step, "fast_time_date", {}, {"status": "ok"}, time.perf_counter())
            return fr.t("fast.replies.time_fmt", lang=reply_lang, time=datetime.now().strftime("%H:%M"))

        if matched_intent == "date_now":
            fr._emit(on_step, "fast_time_date", {}, {"status": "ok"}, time.perf_counter())
            return fr.t("fast.replies.date_fmt", lang=reply_lang, date=datetime.now().strftime("%A, %B %d, %Y"))

        if matched_intent == "battery":
            t0 = time.perf_counter()
            res = fr.get_battery_status()
            fr._emit(on_step, "fast_battery", {}, res, t0)
            if res.get("status") == "desktop":
                return fr.t("fast.replies.battery_fmt", lang=reply_lang, pct=100)
            return fr.t("fast.replies.battery_fmt", lang=reply_lang, pct=res.get("percent", 0))

        if matched_intent in {"brightness_up", "brightness_down"}:
            delta = 15 if matched_intent == "brightness_up" else -15
            t0 = time.perf_counter()
            res = fr.adjust_brightness(delta)
            fr._emit(on_step, "fast_brightness", {"delta": f"{delta:+d}"}, res, t0)
            if res.get("status") == "ok":
                return fr.t(f"fast.replies.{matched_intent}", lang=reply_lang)
            return None

        if matched_intent == "cancel_shutdown":
            t0 = time.perf_counter()
            res = fr.cancel_shutdown()
            fr._emit(on_step, "fast_shutdown_cancel", {}, res, t0)
            return fr.t("fast.replies.timer_cancelled", lang=reply_lang)

    vol_m = re.fullmatch(r"(?:set\s+)?volume(?:\s+to)?\s+(\d{1,3})\s*%?", low_no_wake)
    if vol_m:
        pct = max(0, min(100, int(vol_m.group(1))))
        t0 = time.perf_counter()
        ok = fr.set_master_volume(pct / 100.0)
        fr._emit(on_step, "fast_volume", {"percent": pct}, {"status": "ok" if ok else "error"}, t0)
        return fr.t("fast.replies.volume_set", lang=reply_lang, pct=pct)

    tm_m = re.fullmatch(
        r"(?:set\s+(?:a\s+)?)?timer(?:\s+for)?\s+(\d+)\s*(sec(?:onds?)?|min(?:utes?)?|hours?|hr|h|m|s)(?:\s+(?:to|for)\s+(.+))?",
        low_no_wake,
    )
    if tm_m:
        qty = max(1, int(tm_m.group(1)))
        unit = tm_m.group(2).lower()
        msg_txt = (tm_m.group(3) or "Timer is up.").strip()
        mult = 3600 if unit.startswith("h") else (60 if unit.startswith("m") else 1)
        secs = min(86400, qty * mult)
        label = f"{qty} {unit}"
        t0 = time.perf_counter()
        res = fr.set_reminder(seconds=secs, message=msg_txt)
        fr._emit(on_step, "fast_timer", {"seconds": secs}, res, t0)
        return fr.t("fast.replies.timer_set", lang=reply_lang, label=label)

    play_m = re.fullmatch(r"play\s+(.+)", low_no_wake)
    if play_m:
        q_raw = play_m.group(1).strip(" .,!?\"'")
        if q_raw and not any(w in q_raw for w in ("video", "movie", "series", "episode", "season", "youtube")):
            prov = fr.detect_provider_from_text(q_raw)
            q_clean = fr.strip_provider_phrase(q_raw) or q_raw
            t0 = time.perf_counter()
            res = fr.play_music(query=q_clean, provider=prov)
            fr._emit(on_step, "fast_play_music", {"query": q_clean, "provider": prov}, res, t0)
            if isinstance(res, dict) and "error" not in res:
                matched = str(res.get("matched") or q_clean)
                return fr.t("fast.replies.playing_query", lang=reply_lang, query=matched)

    open_m = re.fullmatch(r"open\s+([a-z0-9._\-\s]{2,28})", low_no_wake)
    if open_m:
        tgt = open_m.group(1).strip()
        site_url = fr._QUICK_SITES.get(tgt)
        if site_url:
            t0 = time.perf_counter()
            res = fr.browser_open_url(url=site_url, force_new_tab=True)
            fr._emit(on_step, "fast_open_url", {"url": site_url}, res, t0)
            return fr.t("fast.replies.opened", lang=reply_lang)
        mapped = _EN_APP_MAP.get(tgt)
        if mapped:
            t0 = time.perf_counter()
            if mapped == "__taskmgr__":
                res = fr.open_task_manager()
            elif mapped == "__winsettings__":
                res = fr.open_windows_settings()
            else:
                res = fr.focus_or_open_app(mapped)
            fr._emit(on_step, "fast_open_app", {"app": mapped}, res if isinstance(res, dict) else {"status": "ok"}, t0)
            return fr.t("fast.replies.opened", lang=reply_lang)

    return None
