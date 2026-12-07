"""Fast routes for dev checkpoints, undo, clipper guard, spatial audio, scenes, micro-apps & Wave 3."""

from __future__ import annotations

import re
import time
from typing import Any

from friday.core.fast_helpers import StepCallback


def route_dev_checkpoints_undo(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """VS Code project open, git checkpoints create/list/rollback, and undo stack."""
    vscode_m = re.fullmatch(
        r"(?:открой|запусти)\s+(?:проект\s+(.+?)(?:\s+в\s+(?:vs\s*code|вскод|код))?|(.+?)\s+в\s+(?:vs\s*code|вскод|код))",
        low_no_wake,
    )
    if vscode_m:
        proj = (vscode_m.group(1) or vscode_m.group(2) or "").strip(" .,!?\"'")
        if proj:
            t0 = time.perf_counter()
            res = fr.open_vscode_project(proj)
            fr._emit(on_step, "fast_vscode_open", {"project": proj}, res, t0)
            if res.get("status") == "ok":
                return f"Открыла {res['project']} в VS Code."

    cp_create_m = re.fullmatch(
        r"(?:(?:сделай|создай|сохрани|поставь)\s+(?:git[\s-]?)?(?:чекпоинт|точк[уа]\s+восстановления|снапшот(?:\s+проекта)?)"
        r"(?:\s+(?:в\s+проекте|для\s+проекта|проекта)\s+(?!перед\b|для\b|до\b|на\b)([\w.-]+))?(?:[:,\s-]+(.+))?"
        r"|(?:make|create|save)\s+(?:a\s+)?(?:git\s+)?checkpoint(?:\s+(?:for|in)\s+([\w.-]+))?(?:[:,\s-]+(.+))?)",
        low_no_wake,
    )
    if cp_create_m:
        cp_proj = (cp_create_m.group(1) or cp_create_m.group(3) or "").strip(" .,!?\"'")
        cp_lbl = (cp_create_m.group(2) or cp_create_m.group(4) or "").strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.create_checkpoint(project=cp_proj, label=cp_lbl)
        fr._emit(on_step, "fast_checkpoint", {"project": cp_proj, "label": cp_lbl}, res, t0)
        st = res.get("status")
        if st == "ok":
            if res.get("mode") == "git":
                lbl_note = f" ({res['label']})" if res.get("label") else ""
                return f"Чекпоинт {res['project']} сохранён: {res['commit']}{lbl_note}."
            return f"Снапшот {res['project']} сохранён ({res.get('zip_file') or res.get('checkpoint_id')})."
        if st == "clean":
            return str(res.get("message") or "Несохранённых изменений нет.")
        return str(res.get("error") or "Не удалось создать чекпоинт.")

    cp_list_m = re.fullmatch(
        r"(?:(?:покажи|список|какие(?:\s+есть)?|последние)\s+чекпоинт\w*(?:\s+(?:в\s+проекте|для\s+проекта|проекта)\s+([\w.-]+))?"
        r"|(?:list|show)\s+checkpoints(?:\s+(?:for|in)\s+([\w.-]+))?)",
        low_no_wake,
    )
    if cp_list_m:
        cp_proj = (cp_list_m.group(1) or cp_list_m.group(2) or "").strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.list_checkpoints(project=cp_proj, limit=5)
        fr._emit(on_step, "fast_checkpoint_list", {"project": cp_proj}, res, t0)
        if res.get("status") != "ok":
            return str(res.get("error") or "Не удалось получить список чекпоинтов.")
        cps = res.get("checkpoints") or []
        if not cps:
            return f"В {res.get('project') or 'проекте'} пока нет сохранённых чекпоинтов."
        if res.get("mode") == "git":
            items = ", ".join(f"{c['commit']} ({c['label']})" for c in cps[:4])
            return f"Чекпоинты {res['project']}: {items}."
        items = ", ".join(f"{c['id']} ({c['label']})" for c in cps[:4])
        return f"Снапшоты {res['project']}: {items}."

    cp_roll_m = re.fullmatch(
        r"(?:(?:откати(?:ть)?|верни(?:сь)?)\s+(?:(?:проект\s+)?(?:к\s+(?:последнему\s+)?(?:чекпоинту|снапшоту)|на\s+(?:последний\s+)?(?:чекпоинт|снапшот))|последний\s+(?:чекпоинт|снапшот)|чекпоинт)"
        r"(?:\s+(?:в\s+проекте|для\s+проекта|проекта)\s+([\w.-]+))?(?:[:,\s-]+(.+))?"
        r"|rollback\s+(?:checkpoint|project)(?:\s+(?:for|in)\s+([\w.-]+))?(?:[:,\s-]+(.+))?)",
        low_no_wake,
    )
    if cp_roll_m:
        cp_proj = (cp_roll_m.group(1) or cp_roll_m.group(3) or "").strip(" .,!?\"'")
        cp_ref = (cp_roll_m.group(2) or cp_roll_m.group(4) or "").strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.rollback_checkpoint(project=cp_proj, target_ref=cp_ref)
        fr._emit(on_step, "fast_checkpoint_rollback", {"project": cp_proj, "target_ref": cp_ref}, res, t0)
        st = res.get("status")
        if st == "ok":
            if res.get("mode") == "git":
                stash_note = " (текущие правки сохранила в git stash)" if res.get("stashed") else ""
                return f"Откатила {res['project']} к {res['commit']}{stash_note}."
            return f"Откатила {res['project']} к снапшоту {res.get('checkpoint_id')} (бэкап: {res.get('safety_backup')})."
        if st == "needs_confirmation":
            return "Откат отменён — не получено подтверждение."
        return str(res.get("error") or "Не удалось выполнить откат.")

    if re.fullmatch(
        r"(?:(?:отмени|откати)(?:\s+(?:мо[её]|сво[её]|последнее))?\s+действие|"
        r"отмени\s+последнее|верни\s+как\s+было|отмени\s+что\s+(?:ты\s+)?сделала|"
        r"undo(?:\s+last(?:\s+action)?|\s+that)?)",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.undo_last_action(steps=1)
        fr._emit(on_step, "fast_undo", {}, res, t0)
        return str(res.get("message") or res.get("error") or "Готово.")

    if re.fullmatch(
        r"(?:что\s+можно\s+отменить|история\s+отката|список\s+отката|undo\s+history)",
        low_no_wake,
    ):
        t0 = time.perf_counter()
        res = fr.list_undo_history(limit=5)
        fr._emit(on_step, "fast_undo_list", {}, res, t0)
        items = res.get("items") or []
        if not items:
            return "Список отката пуст."
        lbls = "; ".join(str(it.get("summary") or it.get("kind")) for it in items[:4])
        return f"Можно отменить: {lbls}."

    return None


def route_guard_spatial_scenes(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Clipboard hijack guard & desktop scenes."""
    clip_guard_toggle = re.fullmatch(
        r"(включи|выключи|отключи|выруби)\s+защит[уа]\s+(?:от\s+клиппера|буфера(?:\s+обмена)?)",
        low_no_wake,
    )
    if clip_guard_toggle:
        if not fr.is_plugin_enabled("clipboard_guard"):
            return fr._disabled_reply("clipboard_guard", low_no_wake)
        want_on = clip_guard_toggle.group(1) == "включи"
        t0 = time.perf_counter()
        res = fr.set_clipboard_guard_enabled(want_on)
        fr._emit(on_step, "fast_clipper_guard", {"enabled": want_on}, res, t0)
        return "Защита от клиппера включена." if want_on else "Защита от клиппера выключена."

    if re.fullmatch(
        r"(?:статус\s+защиты\s+(?:буфера|от\s+клиппера)|"
        r"проверь\s+защиту\s+(?:буфера|от\s+клиппера)|"
        r"защита\s+от\s+клиппера|"
        r"clipper\s+guard(?:\s+status)?)",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("clipboard_guard"):
            return fr._disabled_reply("clipboard_guard", low_no_wake)
        t0 = time.perf_counter()
        res = fr.get_clipboard_guard_status()
        fr._emit(on_step, "fast_clipper_guard", {"action": "status"}, res, t0)
        state = "включена" if res.get("enabled") else "выключена"
        blk = int(res.get("blocked_count") or 0)
        return f"Защита от клиппера {state}, перехвачено подмен: {blk}."

    scene_save_m = re.fullmatch(
        r"(?:(?:сохрани|запомни|сделай\s+сейв)\s+(?:(?:текущ\w*|эт\w*|мо[юе])\s+)?"
        r"(?:рабочий\s+стол|рабочее\s+место|сцену(?:\s+рабочего\s+стола)?|раскладку(?:\s+окон)?|сейв)"
        r"(?:\s+(?:под\s+именем|под\s+названием|с\s+именем|назови|как)\s+(.+)|\s+(.+))?|"
        r"быстрый\s+сейв(?:\s+(.+))?|"
        r"сейв\s+(?:рабочего\s+стола|сцены)(?:\s+(.+))?|"
        r"save\s+(?:desktop\s+)?scene(?:\s+(?:as\s+|called\s+)?(.+))?)",
        low_no_wake,
    )
    if scene_save_m:
        if not fr.is_plugin_enabled("desktop_scenes"):
            return fr._disabled_reply("desktop_scenes", low_no_wake)
        s_name = next((g for g in scene_save_m.groups() if g), "") or ""
        s_name = s_name.strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.save_desktop_scene(name=s_name)
        fr._emit(on_step, "fast_scene_save", {"name": s_name or "quicksave"}, res, t0)
        return str(res.get("message") or res.get("error") or "Сцена сохранена.")

    scene_restore_m = re.fullmatch(
        r"(?:(?:восстанови|загрузи|верни|воскреси|открой)\s+(?:сохран[её]нную\s+)?(?:рабочий\s+стол|рабочее\s+место|сцену|сейв)(?:\s+(.+))?|"
        r"быстрая\s+загрузка(?:\s+(.+))?|"
        r"(?:restore|load)\s+(?:desktop\s+)?scene(?:\s+(.+))?)",
        low_no_wake,
    )
    if scene_restore_m:
        if not fr.is_plugin_enabled("desktop_scenes"):
            return fr._disabled_reply("desktop_scenes", low_no_wake)
        s_name = next((g for g in scene_restore_m.groups() if g), "") or ""
        s_name = s_name.strip(" .,!?\"'")
        t0 = time.perf_counter()
        res = fr.restore_desktop_scene(name=s_name)
        fr._emit(on_step, "fast_scene_restore", {"name": s_name or "quicksave"}, res, t0)
        return str(res.get("message") or res.get("error") or "Сцена восстановлена.")

    if re.fullmatch(
        r"(?:список\s+сцен|какие\s+сцены(?:\s+сохранены)?|мои\s+сцены|сейвы\s+рабочего\s+стола|list\s+scenes)",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("desktop_scenes"):
            return fr._disabled_reply("desktop_scenes", low_no_wake)
        t0 = time.perf_counter()
        scenes = fr.list_desktop_scenes()
        fr._emit(on_step, "fast_scene_list", {"count": len(scenes)}, {"status": "ok"}, t0)
        if not scenes:
            return "Сохранённых сцен рабочего стола пока нет."
        names = ", ".join(str(s.get("name") or s.get("scene_id")) for s in scenes[:5])
        return f"Сохранённые сцены ({len(scenes)}): {names}."

    scene_del_m = re.fullmatch(
        r"(?:(?:удали|убери)\s+(?:сцену|сейв)(?:\s+рабочего\s+стола)?\s+(.+)|delete\s+scene\s+(.+))",
        low_no_wake,
    )
    if scene_del_m:
        if not fr.is_plugin_enabled("desktop_scenes"):
            return fr._disabled_reply("desktop_scenes", low_no_wake)
        s_name = (scene_del_m.group(1) or scene_del_m.group(2) or "").strip(" .,!?\"'")
        if s_name:
            t0 = time.perf_counter()
            res = fr.delete_desktop_scene(s_name)
            fr._emit(on_step, "fast_scene_delete", {"name": s_name}, res, t0)
            if res.get("ok"):
                return f"Удалила сцену «{res.get('name') or s_name}»."
            return str(res.get("error") or "Сцена не найдена.")

    return None


def route_wave3_features(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Wave 3 instant voice commands: Macro Recorder."""
    if re.fullmatch(
        r"отмени\s+запись(?:\s+(?:действий|макроса|сценария|команды))?|"
        r"cancel\s+record(?:ing)?(?:\s+(?:macro|routine|actions))?",
        low_no_wake,
    ):
        if not fr.is_plugin_enabled("macro_recorder"):
            return fr._disabled_reply("macro_recorder", low_no_wake)
        t0 = time.perf_counter()
        res = fr.cancel_macro_recording(source="fast_router")
        fr._emit(on_step, "fast_macro_record_cancel", {}, res, t0)
        is_en = fr.detect_text_language(low_no_wake, default_lang="ru") != "ru"
        return "Recording canceled." if is_en else "Запись действий отменена."

    rec_stop_m = re.fullmatch(
        r"(?:стоп\s+запись|останови\s+запись|закончи\s+запись|заверши\s+запись|хватит\s+записывать|сохрани\s+запись)"
        r"(?:\s+(?:как\s+|под\s+названием\s+|назови\s+)?(.+))?|"
        r"(?:stop|finish|save)\s+record(?:ing)?(?:\s+(?:macro|routine|actions))?(?:\s+(?:as\s+|called\s+)?(.+))?",
        low_no_wake,
    )
    if rec_stop_m:
        if not fr.is_plugin_enabled("macro_recorder"):
            return fr._disabled_reply("macro_recorder", low_no_wake)
        rec_name = (rec_stop_m.group(1) or rec_stop_m.group(2) or "").strip(" .,!?\"'«»")
        t0 = time.perf_counter()
        res = fr.stop_macro_recording(name=rec_name, save=True, use_llm=True, source="fast_router")
        fr._emit(on_step, "fast_macro_record_stop", {"name": rec_name}, res, t0)
        is_en = fr.detect_text_language(low_no_wake, default_lang="ru") != "ru"
        if not res.get("ok"):
            return str(res.get("error") or ("No meaningful steps recorded." if is_en else "Не записано значимых шагов."))
        if is_en:
            return f"Saved routine \"{res['name']}\" ({res['clean_count']} steps)."
        return f"Запомнила команду «{res['name']}» ({res['clean_count']} шагов) — запускай по названию."

    rec_start_m = re.fullmatch(
        r"(?:запиши|начни\s+запись|запусти\s+запись|запомни)\s+(?:(?:мои|эти|свои|новые)\s+)?"
        r"(?:действи[яйе]|сценари[йя]|команд[уы]|макрос|как\s+я\s+(?:это\s+)?делаю)(?:\s+(.+))?|"
        r"(?:покажи\s+мышкой|смотри\s+и\s+запоминай|я\s+покажу\s+мышкой)(?:\s+(.+))?|"
        r"(?:start\s+)?record(?:ing)?\s+(?:macro|routine|workflow|actions)(?:\s+(.+))?",
        low_no_wake,
    )
    if rec_start_m:
        if not fr.is_plugin_enabled("macro_recorder"):
            return fr._disabled_reply("macro_recorder", low_no_wake)
        raw_tail = (rec_start_m.group(1) or rec_start_m.group(2) or rec_start_m.group(3) or "").strip(" .,!?\"'«»")
        rec_name = re.sub(
            r"^(?:под\s+названием|назови|как|as|called)\s+",
            "",
            raw_tail,
            flags=re.IGNORECASE,
        ).strip(" .,!?\"'«»")
        t0 = time.perf_counter()
        res = fr.start_macro_recording(name=rec_name, source="fast_router")
        fr._emit(on_step, "fast_macro_record_start", {"name": rec_name}, res, t0)
        is_en = fr.detect_text_language(low_no_wake, default_lang="ru") != "ru"
        if is_en:
            return "Recording actions — perform your steps and say \"stop recording\"."
        return "Записываю действия — делай всё как обычно, потом скажи «стоп запись»."

    return None
