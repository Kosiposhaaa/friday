"""Zero-LLM Windows hardware, power, clipboard, phone bridge & status fast routes."""

from __future__ import annotations

import re
import time
from typing import Any

from friday.core.fast_helpers import StepCallback


def try_hardware_and_phone_fast_route(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Handle native Windows radios/brightness/power/clipboard, PC->Phone bridge & PC stats/mkdir/layout."""
    # 1f. Native Windows hardware, power, radios, brightness, screenshot & utilities
    bt_m = re.fullmatch(r"(включи|выключи|выруби|отключи)\s+(?:блютуз|bluetooth)", low_no_wake)
    if bt_m:
        on_flag = bt_m.group(1) == "включи"
        t0 = time.perf_counter()
        res = fr.set_radio_state("bluetooth", on_flag)
        fr._emit(on_step, "fast_bluetooth", {"enabled": on_flag}, res, t0)
        if res.get("status") == "ok":
            return "Блютуз включён." if on_flag else "Блютуз выключен."
        return str(res.get("error") or "Не удалось переключить Bluetooth.")

    wf_m = re.fullmatch(r"(включи|выключи|выруби|отключи)\s+(?:вайфай|вай[\s-]?фай|wi[\s-]?fi)", low_no_wake)
    if wf_m:
        on_flag = wf_m.group(1) == "включи"
        t0 = time.perf_counter()
        res = fr.set_radio_state("wifi", on_flag)
        fr._emit(on_step, "fast_wifi", {"enabled": on_flag}, res, t0)
        if res.get("status") == "ok":
            return "Вайфай включён." if on_flag else "Вайфай выключен."
        return str(res.get("error") or "Не удалось переключить Wi-Fi.")

    air_m = re.fullmatch(r"(включи|выключи|выруби|отключи)\s+(?:режим\s+пол[её]та|пол[её]тный\s+режим|авиарежим|авиа\s+режим)", low_no_wake)
    if air_m:
        on_flag = air_m.group(1) == "включи"
        t0 = time.perf_counter()
        res = fr.set_airplane_mode(on_flag)
        fr._emit(on_step, "fast_airplane_mode", {"enabled": on_flag}, res, t0)
        if res.get("status") == "ok":
            return "Режим полёта включён." if on_flag else "Режим полёта выключен."
        return str(res.get("error") or "Не удалось переключить режим полёта.")

    br_pct_m = re.fullmatch(r"(?:(?:поставь|сделай|установи)\s+)?яркость(?:\s+экрана)?(?:\s+на)?\s+(\d{1,3})\s*(?:%|процент(?:а|ов)?)?", low_no_wake)
    if br_pct_m:
        pct = max(0, min(100, int(br_pct_m.group(1))))
        t0 = time.perf_counter()
        res = fr.set_brightness(pct)
        fr._emit(on_step, "fast_brightness", {"percent": pct}, res, t0)
        if res.get("status") == "ok":
            return f"Яркость {pct}%."
        return str(res.get("error") or "Этот монитор не поддерживает изменение яркости.")

    if re.fullmatch(r"(?:(?:сделай|чуть)\s+)?(?:поярче|ярче)|(?:прибавь|увеличь|подними)\s+яркость(?:\s+экрана)?|максимальн\w*\s+яркость", low_no_wake):
        t0 = time.perf_counter()
        res = fr.set_brightness(100) if "максимальн" in low_no_wake else fr.adjust_brightness(15)
        fr._emit(on_step, "fast_brightness", {"delta": "+15"}, res, t0)
        if res.get("status") == "ok":
            return f"Яркость {res['percent']}%."
        return str(res.get("error") or "Не удалось изменить яркость.")

    if re.fullmatch(r"(?:(?:сделай|чуть)\s+)?(?:потемнее|темнее|тусклее)|(?:убавь|уменьши|снизь)\s+яркость(?:\s+экрана)?|минимальн\w*\s+яркость", low_no_wake):
        t0 = time.perf_counter()
        res = fr.set_brightness(10) if "минимальн" in low_no_wake else fr.adjust_brightness(-15)
        fr._emit(on_step, "fast_brightness", {"delta": "-15"}, res, t0)
        if res.get("status") == "ok":
            return f"Яркость {res['percent']}%."
        return str(res.get("error") or "Не удалось изменить яркость.")

    if re.fullmatch(r"(?:какая|текущая)\s+яркость(?:\s+экрана)?", low_no_wake):
        t0 = time.perf_counter()
        res = fr.get_brightness()
        fr._emit(on_step, "fast_brightness", {"action": "get"}, res, t0)
        if res.get("status") == "ok":
            return f"Яркость экрана {res['percent']}%."
        return str(res.get("error") or "Не удалось прочитать яркость.")

    if re.fullmatch(r"(?:сколько\s+(?:заряда|батареи|процентов)|заряд\s+батареи|уровень\s+заряда|статус\s+батареи)", low_no_wake):
        t0 = time.perf_counter()
        res = fr.get_battery_status()
        fr._emit(on_step, "fast_battery", {}, res, t0)
        if res.get("status") == "desktop":
            return "Стационарное питание, батареи нет."
        plug = "на зарядке" if res.get("plugged") else (f"осталось ~{res['minutes_left']} мин" if res.get("minutes_left") else "от батареи")
        return f"Заряд {res.get('percent', 0)}%, {plug}."

    shot_m = re.fullmatch(r"(?:сделай\s+|сними\s+)?скриншот(?:\s+(?:активного\s+)?(окна|экрана))?", low_no_wake)
    if shot_m:
        win_only = (shot_m.group(1) or "").strip() == "окна"
        t0 = time.perf_counter()
        res = fr.take_screenshot(active_window=win_only)
        fr._emit(on_step, "fast_screenshot", {"active_window": win_only}, res, t0)
        if res.get("status") == "ok":
            clip_note = " и в буфере обмена" if res.get("copied_to_clipboard") else ""
            return f"Скриншот сохранён{clip_note}."
        return str(res.get("error") or "Не удалось сделать скриншот.")

    if re.fullmatch(r"заблокируй\s+(?:экран|компьютер|комп|ноут|пк|windows)|блокировка\s+экрана", low_no_wake):
        t0 = time.perf_counter()
        res = fr.lock_screen()
        fr._emit(on_step, "fast_power", {"action": "lock"}, res, t0)
        return "Заблокировала."

    if re.fullmatch(r"(?:погаси|выключи|отключи)\s+(?:экран|монитор|дисплей)", low_no_wake):
        t0 = time.perf_counter()
        res = fr.turn_off_display()
        fr._emit(on_step, "fast_power", {"action": "display_off"}, res, t0)
        return "Гашу экран."

    if re.fullmatch(r"(?:отправь\s+(?:пк|комп|компьютер|ноут)\s+в\s+сон|переведи\s+(?:пк|комп|ноут)\s+в\s+спящий\s+режим|спящий\s+режим|усыпи\s+(?:пк|комп|компьютер|ноут))", low_no_wake):
        t0 = time.perf_counter()
        res = fr.sleep_pc()
        fr._emit(on_step, "fast_power", {"action": "sleep"}, res, t0)
        return "Отправляю в сон."

    if re.fullmatch(r"(?:отправь\s+в\s+)?гибернаци[юя]|усыпи\s+в\s+гибернацию", low_no_wake):
        t0 = time.perf_counter()
        res = fr.hibernate_pc()
        fr._emit(on_step, "fast_power", {"action": "hibernate"}, res, t0)
        return "Перевожу в гибернацию."

    if re.fullmatch(r"(?:выключи|выруби)\s+(?:ноут|комп|компьютер|пк)(?:\s+сейчас)?", low_no_wake):
        t0 = time.perf_counter()
        res = fr.shutdown_now_safe(delay_sec=15)
        fr._emit(on_step, "fast_power", {"action": "shutdown"}, res, t0)
        if res.get("status") == "ok":
            return "Выключу ПК через 15 секунд."
        return str(res.get("error") or "Не удалось запустить выключение.")

    if re.fullmatch(r"перезагрузи\s+(?:ноут|комп|компьютер|пк)(?:\s+сейчас)?", low_no_wake):
        t0 = time.perf_counter()
        res = fr.restart_now_safe(delay_sec=15)
        fr._emit(on_step, "fast_power", {"action": "restart"}, res, t0)
        if res.get("status") == "ok":
            return "Перезагружу ПК через 15 секунд."
        return str(res.get("error") or "Не удалось запустить перезагрузку.")

    theme_m = re.fullmatch(r"(?:включи|поставь)\s+(т[её]мн\w+|светл\w+|бел\w+)\s+тем[уа](?:\s+(?:windows|винды))?", low_no_wake)
    if theme_m:
        is_dark = theme_m.group(1).startswith(("тём", "тем"))
        t0 = time.perf_counter()
        res = fr.set_windows_theme(dark=is_dark)
        fr._emit(on_step, "fast_theme", {"dark": is_dark}, res, t0)
        return "Тёмная тема включена." if is_dark else "Светлая тема включена."

    if re.fullmatch(r"очисти\s+корзину", low_no_wake):
        t0 = time.perf_counter()
        res = fr.empty_recycle_bin()
        fr._emit(on_step, "fast_recycle_bin", {}, res, t0)
        if res.get("status") == "already_empty":
            return "Корзина и так пуста."
        return "Корзина очищена." if res.get("status") == "ok" else "Не удалось очистить корзину."

    if re.fullmatch(r"перезапусти\s+проводник", low_no_wake):
        t0 = time.perf_counter()
        res = fr.restart_explorer()
        fr._emit(on_step, "fast_explorer", {}, res, t0)
        return "Проводник перезапущен."

    if re.fullmatch(r"(?:открой|запусти)\s+диспетчер\s+задач", low_no_wake):
        t0 = time.perf_counter()
        res = fr.open_task_manager()
        fr._emit(on_step, "fast_task_manager", {}, res, t0)
        return "Открыла диспетчер задач."

    wset_m = re.fullmatch(r"открой\s+(?:параметры|настройки)(?:\s+(windows|винды|блютуз\w*|вайфай\w*|звук\w*|экран\w*|диспле\w*|батаре\w*|питани\w*|сет\w*|обновлен\w*))?", low_no_wake)
    if wset_m:
        sub_p = (wset_m.group(1) or "").strip()
        if sub_p not in {"пятницы", "панели"}:
            t0 = time.perf_counter()
            res = fr.open_windows_settings(page=sub_p)
            fr._emit(on_step, "fast_win_settings", {"page": sub_p}, res, t0)
            return "Открыла параметры Windows."

    if re.fullmatch(r"очисти\s+буфер(?:\s+обмена)?", low_no_wake):
        t0 = time.perf_counter()
        res = fr.clear_clipboard()
        fr._emit(on_step, "fast_clipboard", {"action": "clear"}, res, t0)
        return "Буфер обмена очищен."

    if re.fullmatch(r"(?:что|ч[её])\s+в\s+буфере(?:\s+обмена)?|прочитай\s+буфер(?:\s+обмена)?", low_no_wake):
        t0 = time.perf_counter()
        res = fr.read_clipboard_text()
        fr._emit(on_step, "fast_clipboard", {"action": "read"}, res, t0)
        txt = str(res.get("text") or "").strip()
        if not txt:
            return "В буфере обмена пусто или не текст."
        return f"В буфере: {txt[:220]}"

    clip_mem_m = re.fullmatch(
        r"(?:запомни|сохрани)\s+(?:текст\s+из\s+)?буфер\w*(?:\s+обмена)?(?:\s+в\s+память)?",
        low_no_wake,
    )
    if clip_mem_m:
        t0 = time.perf_counter()
        res = fr.read_clipboard_text()
        txt = str(res.get("text") or "").strip()
        if not txt:
            fr._emit(on_step, "fast_clipboard_remember", {}, {"status": "empty"}, t0)
            return "В буфере обмена пусто."
        key_lbl = f"буфер {time.strftime('%d.%m %H:%M')}"
        save_res = fr.save_memory_fact(key=key_lbl, fact=txt[:600], source="clipboard")
        fr._emit(on_step, "fast_clipboard_remember", {"key": key_lbl}, save_res, t0)
        return "Запомнила текст из буфера."

    if re.fullmatch(
        r"(?:верни|отмени|откати)\s+(?:буфер(?:\s+обмена)?|текст\s+в\s+буфере(?:\s+обмена)?)(?:\s+назад)?",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.undo_clipboard()
        fr._emit(on_step, "fast_clipboard_undo", {}, res, t0)
        if res.get("status") == "ok":
            return "Вернула прошлый текст в буфер."
        return str(res.get("error") or "История буфера пуста.")

    clip_tr_m = re.fullmatch(
        r"(?:переведи|исправь(?:\s+ошибки)?|поправь(?:\s+ошибки)?|проверь(?:\s+орфографи[юи])?|перепиши|перефразируй|"
        r"сожми|сократи|сделай(?:\s+вежлив\w*|\s+официальн\w*|\s+короче|\s+делов\w*|\s+дружелюбн\w*|\s+заглавн\w*|\s+строчн\w*|\s+списком)?|"
        r"оформи|почини\s+раскладку|исправь\s+раскладку|убери\s+лишние\s+пробелы)\s+"
        r"(?:текст\s+)?(?:в\s+|из\s+)?(?:буфер\w*(?:\s+обмена)?|скопированн\w*(?:\s+текст)?|выделенн\w*(?:\s+текст)?)(?:\s+.*)?|"
        r"буфер(?:\s+обмена)?\s+(?:переведи|исправь|поправь|проверь|перепиши|перефразируй|сожми|сократи|сделай|оформи|почини|убери).*",
        low_no_wake,
    )
    if clip_tr_m:
        t0 = time.perf_counter()
        res = fr.transform_clipboard_text(instruction=low_no_wake)
        fr._emit(on_step, "fast_clipboard_transform", {"instruction": low_no_wake}, res, t0)
        if res.get("status") == "ok":
            prev = str(res.get("preview") or "").strip()
            if prev and len(prev) <= 90 and "\n" not in prev:
                return f"Готово, обновила буфер ({prev}) — жми Ctrl+V."
            return "Готово, обновила буфер — жми Ctrl+V."
        return str(res.get("error") or "Не удалось обработать буфер обмена.")

    watch_m = re.fullmatch(
        r"(?:сообщи|напомни|скажи|уведоми),?\s+(?:когда|как)\s+(?:завершит\w*|закончит\w*|закроет\w*|доделает\w*)\s+(?:процесс\s+|билд\s+|сборка\s+|скрипт\s+)?(.+)",
        low_no_wake,
    )
    if watch_m:
        proc_q = watch_m.group(1).strip(" .,!?\"'")
        if proc_q:
            t0 = time.perf_counter()
            res = fr.watch_process_exit(proc_q)
            fr._emit(on_step, "fast_watch_process", {"process": proc_q}, res, t0)
            if res.get("status") == "ok":
                return f"Хорошо, сообщу, когда {res['process']} завершится."
            return str(res.get("error") or f"Процесс «{proc_q}» не найден.")

    # 1g. Two-way PC -> Phone Telegram Bridge routes
    if re.fullmatch(
        r"(?:скинь|отправь|перешли|кинь)\s+(?:(?:этот|выделенный)\s+)?файл\s+на\s+телефон|"
        r"(?:скинь|отправь|перешли|кинь)\s+на\s+телефон\s+(?:этот|выделенный)\s+файл",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("phone_bot"):
            return fr._disabled_reply("phone_bot", low_no_wake)
        t0 = time.perf_counter()
        res = fr.send_file_to_phone("")
        fr._emit(on_step, "fast_phone", {"action": "send_selected_file"}, res, t0)
        if res.get("status") == "ok":
            return f"Отправила на телефон: {res['filename']}."
        return str(res.get("error") or "Не удалось отправить файл на телефон.")

    ph_file_m = re.fullmatch(
        r"(?:скинь|отправь|перешли|кинь)\s+(?:файл\s+(.+?)\s+на\s+телефон|на\s+телефон\s+файл\s+(.+))",
        low_no_wake,
    )
    if ph_file_m:
        fq = (ph_file_m.group(1) or ph_file_m.group(2) or "").strip(" .,!?\"'")
        if fq:
            if not fr.is_plugin_enabled("phone_bot"):
                return fr._disabled_reply("phone_bot", low_no_wake)
            t0 = time.perf_counter()
            res = fr.send_file_to_phone(fq)
            fr._emit(on_step, "fast_phone", {"action": "send_file", "query": fq}, res, t0)
            if res.get("status") == "ok":
                return f"Отправила на телефон: {res['filename']}."
            return str(res.get("error") or f"Не удалось отправить файл «{fq}».")

    if re.fullmatch(
        r"(?:скинь|отправь|перешли|кинь)\s+(?:буфер(?:\s+обмена)?\s+на\s+телефон|на\s+телефон\s+буфер(?:\s+обмена)?)",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("phone_bot"):
            return fr._disabled_reply("phone_bot", low_no_wake)
        t0 = time.perf_counter()
        res = fr.send_clipboard_to_phone()
        fr._emit(on_step, "fast_phone", {"action": "send_clipboard"}, res, t0)
        if res.get("status") == "ok":
            return "Отправила буфер обмена на телефон."
        return str(res.get("error") or "Не удалось отправить буфер на телефон.")

    if re.fullmatch(
        r"(?:скинь|отправь|перешли|кинь)\s+(?:(?:эту|текущую)\s+)?(?:вкладку|ссылку|страницу)\s+на\s+телефон|"
        r"(?:скинь|отправь|перешли|кинь)\s+на\s+телефон\s+(?:(?:эту|текущую)\s+)?(?:вкладку|ссылку|страницу)",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("phone_bot"):
            return fr._disabled_reply("phone_bot", low_no_wake)
        t0 = time.perf_counter()
        res = fr.send_active_tab_to_phone()
        fr._emit(on_step, "fast_phone", {"action": "send_tab"}, res, t0)
        if res.get("status") == "ok":
            return "Отправила ссылку на телефон."
        return str(res.get("error") or "Не удалось отправить вкладку на телефон.")

    ph_shot_m = re.fullmatch(
        r"(?:скинь|отправь|перешли|кинь)\s+(?:скрин(?:шот)?(?:\s+(окна))?\s+на\s+телефон|на\s+телефон\s+скрин(?:шот)?(?:\s+(окна))?)",
        low_no_wake,
    )
    if ph_shot_m:
        if not fr.is_plugin_enabled("phone_bot"):
            return fr._disabled_reply("phone_bot", low_no_wake)
        win_only = bool((ph_shot_m.group(1) or ph_shot_m.group(2) or "").strip())
        t0 = time.perf_counter()
        res = fr.send_screenshot_to_phone(active_window=win_only)
        fr._emit(on_step, "fast_phone", {"action": "send_screenshot", "active_window": win_only}, res, t0)
        if res.get("status") == "ok":
            return "Скриншот отправлен на телефон."
        return str(res.get("error") or "Не удалось отправить скриншот на телефон.")

    ph_txt_m = re.fullmatch(r"(?:скинь|отправь|перешли|кинь)\s+на\s+телефон\s+(.+)", low_no_wake)
    if ph_txt_m:
        msg_txt = ph_txt_m.group(1).strip(" .,!?\"'")
        if msg_txt:
            if not fr.is_plugin_enabled("phone_bot"):
                return fr._disabled_reply("phone_bot", low_no_wake)
            t0 = time.perf_counter()
            res = fr.send_text_to_phone(msg_txt)
            fr._emit(on_step, "fast_phone", {"action": "send_text"}, res, t0)
            if res.get("status") == "ok":
                return "Отправила на телефон."
            return str(res.get("error") or "Не удалось отправить текст на телефон.")

    if re.fullmatch(r"(?:позвони|набери)(?:\s+мне)?(?:\s+в\s+телег[уе])?", low_no_wake):
        if not fr.is_plugin_enabled("ayugram"):
            return fr._disabled_reply("ayugram", low_no_wake)
        if not fr.is_plugin_enabled("tg_calls"):
            return fr._disabled_reply("tg_calls", low_no_wake)
        t0 = time.perf_counter()
        res = fr.tg_call_owner()
        fr._emit(on_step, "fast_tg_call", {"action": "dial"}, res, t0)
        if res.get("ok"):
            return "Звоню тебе в Telegram!"
        return str(res.get("error") or "Не удалось позвонить в Telegram.")

    snap_m = re.fullmatch(r"(?:прижми\s+|сдвинь\s+)?окно\s+(влево|вправо)", low_no_wake)
    if snap_m:
        dir_key = "win+left" if snap_m.group(1) == "влево" else "win+right"
        t0 = time.perf_counter()
        res = fr.send_hotkey_combo(dir_key)
        fr._emit(on_step, "fast_hotkey", {"keys": dir_key}, res, t0)
        return "Сдвинула окно."

    # 1c-5. Zero-LLM PC status (CPU / RAM) & folder creation & explicit layout fix
    if (
        re.search(r"\b(?:загрузк\w*|нагрузк\w*|сколько|статус|состояние)\b", low_no_wake)
        and re.search(r"\b(?:процессор\w*|cpu|цп|оперативк\w*|оперативн\w*|память|памяти|ram|озу|пк|комп\w*)\b", low_no_wake)
        and not any(w in low_no_wake for w in ("убей", "закрой", "очисти", "браузер", "диск"))
    ):
        t0 = time.perf_counter()
        st = fr.get_pc_status()
        fr._emit(on_step, "fast_pc_status", {}, st, t0)
        free_gb = max(0.0, round(float(st["ram_total_gb"]) - float(st["ram_used_gb"]), 1))
        return f"Процессор: {st['cpu_percent']}%, свободно {free_gb} из {st['ram_total_gb']} ГБ ОЗУ."

    mk_m = re.fullmatch(
        r"(?:создай|сделай)\s+(?:новую\s+)?папку\s+(.+?)\s+"
        r"(на\s+рабочем\s+столе|в\s+загрузках|в\s+документах|в\s+проектах|тут|здесь|(?:в|внутри)\s+[a-z]:\\.+)",
        low_no_wake,
        flags=re.IGNORECASE,
    )
    if mk_m:
        dir_name = mk_m.group(1).strip(" \"'")
        loc_raw = mk_m.group(2).strip()
        loc_clean = re.sub(r"^(?:в|внутри)\s+(?=[a-z]:\\)", "", loc_raw, flags=re.IGNORECASE).strip()
        base_dir = fr.resolve_user_path(loc_clean)
        if dir_name and not any(ch in dir_name for ch in '<>:"/\\|?*'):
            t0 = time.perf_counter()
            res = fr.fs_mkdir(str(base_dir / dir_name))
            fr._emit(on_step, "fast_fs_mkdir", {"path": str(base_dir / dir_name)}, res, t0)
            if res.get("status") == "ok":
                return f"Создала папку {dir_name}."

    tr_m = re.fullmatch(
        r"переведи\s+([a-z\[\];',.`/]+(?:\s+[a-z\[\];',.`/]+)*)\s+(?:на\s+русский|в\s+русскую\s+раскладку)",
        low_no_wake,
    )
    if tr_m:
        raw_lat = tr_m.group(1).strip()
        tokens = [tok for tok in raw_lat.split() if tok]
        vowelless = sum(1 for tok in tokens if not re.search(r"[aeiouy]", tok))
        if "раскладк" in low_no_wake or (tokens and vowelless * 2 >= len(tokens)):
            t0 = time.perf_counter()
            conv = fr.convert_keyboard_layout(raw_lat)
            fr._emit(on_step, "fast_layout_text", {"raw": raw_lat, "converted": conv}, {"status": "ok"}, t0)
            return f"В русской раскладке: {conv}."

    return None
