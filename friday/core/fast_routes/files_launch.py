"""Fast routes for ports, timers, shutdown schedules, file search & app/site/semantic launch."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from friday.core.fast_helpers import StepCallback


def route_ports_and_timers(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Port inspect/kill, shutdown countdown scheduling & voice timers/reminders."""
    port_kill_m = re.fullmatch(r"(?:убей|закрой|освободи)\s+(?:процесс\s+на\s+)?порт[уе]?\s*(\d{2,5})", low_no_wake)
    if port_kill_m:
        pnum = int(port_kill_m.group(1))
        t0 = time.perf_counter()
        res = fr.kill_port_process(pnum)
        fr._emit(on_step, "fast_port_kill", {"port": pnum}, res, t0)
        if res.get("status") == "ok":
            names = ", ".join(k["name"] for k in res.get("killed", []))
            return f"Убила {names} на порту {pnum}."
        if res.get("status") == "empty":
            return f"На порту {pnum} никого нет."
        return str(res.get("error") or f"Не удалось освободить порт {pnum}.")

    port_chk_m = re.fullmatch(
        r"(?:что|ч[её]|кто)(?:\s+сейчас)?\s+(?:висит|запущено|работает)?\s*на\s+порт[уе]?\s*(\d{2,5})",
        low_no_wake,
    )
    if port_chk_m:
        pnum = int(port_chk_m.group(1))
        t0 = time.perf_counter()
        res = fr.inspect_port(pnum)
        fr._emit(on_step, "fast_port_check", {"port": pnum}, res, t0)
        procs = res.get("processes") or []
        if not procs:
            return f"Порт {pnum} свободен."
        desc = ", ".join(f"{p['name']} (PID {p['pid']})" for p in procs[:3])
        return f"На порту {pnum}: {desc}."

    shut_m = re.fullmatch(r"выключи\s+(?:ноут|комп|компьютер|пк)\s+через\s+(.+)", low_no_wake)
    if shut_m:
        secs = fr._extract_duration_seconds(shut_m.group(1))
        if secs and secs >= 60:
            mins = max(1, round(secs / 60))
            t0 = time.perf_counter()
            res = fr.schedule_shutdown(mins)
            fr._emit(on_step, "fast_shutdown_timer", {"minutes": mins}, res, t0)
            if res.get("status") == "ok":
                return f"Выключу ПК через {mins} мин (в {res['shutdown_at']})."

    timer_m = re.fullmatch(
        r"(?:поставь\s+(?:таймер|напоминание)\s+(?:на\s+)?|"
        r"напомни(?:\s+мне)?\s+(?:(?:через|за|спустя)\s+|(?=(?:час\w*|мин\w*|сек\w*|полчаса|полминуты)\s+через\b)))(.+)",
        low_no_wake,
    )
    if timer_m:
        tail = timer_m.group(1).strip()
        secs = fr._extract_duration_seconds(tail)
        if secs and secs > 0:
            norm_tail = fr._words_to_digits(tail)
            norm_tail = re.sub(
                r"\b(?:час(?:а|ов)?|ч|минут(?:у|ы|ок)?|мин|секунд(?:у|ы|очек)?|сек)\s+через\s+\d+\b",
                " ",
                norm_tail,
            ).strip()
            msg_clean = re.sub(
                r"^(?:(?:через|на)\s+)?(?:(?:\d+\s+)?(?:сек\w*|мин\w*|час\w*|полчаса|полминуты)\b\s*)+",
                "",
                norm_tail,
            )
            msg_clean = re.sub(
                r"^(?:чтобы\s+я\s+|что(?:бы)?\s+|о\s+том\s+что\s+|мне\s+)",
                "",
                msg_clean.strip(" .,:-"),
            ).strip(" .,:-")
            t0 = time.perf_counter()
            res = fr.set_reminder(seconds=secs, message=msg_clean or "Таймер сработал.")
            fr._emit(on_step, "fast_timer", {"seconds": secs, "message": msg_clean}, res, t0)
            if msg_clean:
                return f"Поставила таймер (сработает в {res['fires_at']}) — напомню: {msg_clean}."
            return f"Поставила таймер (сработает в {res['fires_at']})."

    return None


def route_file_search(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Instant Everything/local file search, open and recent files list."""
    file_open_m = re.fullmatch(
        r"(?:найди\s+и\s+открой|открой\s+найденный)\s+(?:файл\s+|документ\s+|папку\s+)?(.+)",
        low_no_wake,
    )
    if file_open_m:
        q_file = file_open_m.group(1).strip(" .,!?\"'")
        if q_file:
            t0 = time.perf_counter()
            res = fr.search_and_open_file(q_file)
            fr._emit(on_step, "fast_file_open", {"query": q_file}, res, t0)
            if res.get("status") == "ok":
                return f"Открыла {res.get('name') or q_file}."
            return f"Не нашла файл «{q_file}»."

    file_find_m = re.fullmatch(
        r"(?:найди|где\s+(?:лежит|находится))\s+(?:файл|документ)\s+(.+)",
        low_no_wake,
    )
    if file_find_m:
        q_file = file_find_m.group(1).strip(" .,!?\"'")
        if q_file:
            t0 = time.perf_counter()
            res = fr.search_files(q_file, limit=6)
            fr._emit(on_step, "fast_file_search", {"query": q_file}, res, t0)
            matches = res.get("matches") or []
            if matches:
                top_txt = "; ".join(f"{m['name']} ({m['dir']})" for m in matches[:3])
                return f"Нашла: {top_txt}."
            return f"Файл «{q_file}» не найден."

    recent_m = re.fullmatch(
        r"(?:покажи\s+|какие\s+)?последние\s+(?:скачанные\s+)?файлы(?:\s+(на\s+рабочем\s+столе|в\s+загрузках|в\s+документах|тут|здесь))?|"
        r"(?:что|чего)\s+я\s+(?:только\s+что|недавно)\s+скачал[а]?",
        low_no_wake,
    )
    if recent_m:
        folder_hint = (recent_m.group(1) or "").strip() if recent_m.lastindex else ""
        if "скачал" in low_no_wake and not folder_hint:
            folder_hint = "загрузки"
        t0 = time.perf_counter()
        res = fr.get_recent_files(folder=folder_hint, limit=5)
        fr._emit(on_step, "fast_recent_files", {"folder": folder_hint}, res, t0)
        items = res.get("files") or []
        if items:
            lbls = ", ".join(f"{f['name']} ({f['modified']})" for f in items[:4])
            return f"Недавние файлы: {lbls}."
        return "Недавних файлов не нашла."

    return None


def route_launch_and_semantic(fr: Any, low_no_wake: str, on_step: StepCallback | None) -> str | None:
    """Folder open, direct single-app/site/shortcut launch, and semantic intent fallback."""
    if any(hint in f" {low_no_wake} " for hint in fr._MULTI_STEP_HINTS):
        return None

    folder_m = re.fullmatch(
        r"(?:открой|покажи)\s+(?:папк[уа]\s+(.+)|(загрузки|рабочий\s+стол|документы|музыка|видео|картинки|изображения|скриншоты|projects|downloads|desktop|documents))",
        low_no_wake,
    )
    if folder_m:
        folder_arg = (folder_m.group(1) or folder_m.group(2) or "").strip(" .,!?\"'")
        cand_dir = fr.resolve_user_path(folder_arg)
        if not cand_dir.is_dir():
            hits = fr.search_files(folder_arg, limit=6).get("matches") or []
            for hit in hits:
                p_hit = Path(str(hit.get("path") or ""))
                if hit.get("is_dir") and p_hit.is_dir():
                    cand_dir = p_hit
                    break
        if cand_dir.is_dir():
            t0 = time.perf_counter()
            res = fr.fs_open(str(cand_dir))
            fr._emit(on_step, "fast_fs_open", {"path": str(cand_dir)}, res, t0)
            if "error" not in res:
                return f"Открыла папку {cand_dir.name or str(cand_dir)}."

    move_m = re.fullmatch(
        r"(?:перенеси|перемести)\s+(?:файл\s+|папку\s+)?(.+?)\s+(?:в|на)\s+(?:папк[уа]\s+)?(.+)",
        low_no_wake,
    )
    if move_m:
        src_raw = move_m.group(1).strip(" .,!?\"'")
        dst_raw = move_m.group(2).strip(" .,!?\"'")
        dst_dir = fr.resolve_user_path(dst_raw)
        if dst_dir.is_dir():
            src_cand = fr.resolve_user_path(src_raw)
            if not src_cand.exists():
                hits = fr.search_files(src_raw, limit=3).get("matches") or []
                for hit in hits:
                    p_hit = Path(str(hit.get("path") or ""))
                    if p_hit.exists():
                        src_cand = p_hit
                        break
            if src_cand.exists():
                t0 = time.perf_counter()
                res = fr.fs_move(str(src_cand), str(dst_dir))
                fr._emit(on_step, "fast_fs_move", {"src": str(src_cand), "dst": str(dst_dir)}, res, t0)
                if res.get("status") == "ok":
                    return f"Перенесла {src_cand.name} в {dst_dir.name or str(dst_dir)}."
                if res.get("error"):
                    return str(res["error"])

    match = fr._OPEN_APP_RE.match(low_no_wake)
    if match:
        target = match.group(1).strip(" .,!?")
        if target and len(target.split()) <= 3:
            if target in fr._QUICK_SITES:
                url = fr._QUICK_SITES[target]
                t0 = time.perf_counter()
                res = fr.browser_open_url(url=url)
                fr._emit(on_step, "fast_open_url", {"url": url}, res, t0)
                return f"Открыла {target}."

            alias = fr._resolve_alias(target)
            if alias or fr._find_matching_window(target, fr.list_open_windows()):
                t0 = time.perf_counter()
                res = fr.focus_or_open_app(app_name=target)
                fr._emit(on_step, "fast_focus_app", {"app_name": target}, res, t0)
                status = res.get("status")
                if status in {"focused_existing", "woken_from_tray", "launched_and_focused", "launched"}:
                    title = res.get("title") or target
                    return f"Готово, открыла {title}."
                return None

            saved = fr.find_saved_sites(query=target)
            t_key = fr._phonetic_key(target)
            for tile in saved.get("new_tab_shortcuts", []):
                title_low = tile["title"].strip().lower()
                if title_low == target or (t_key and fr._phonetic_key(title_low) == t_key):
                    t0 = time.perf_counter()
                    res = fr.browser_open_url(url=tile["url"], browser_name=tile.get("browser", ""))
                    fr._emit(on_step, "fast_open_saved", {"title": tile["title"], "url": tile["url"]}, res, t0)
                    return f"Открыла {tile['title']} ({tile['url']})."

    if len(low_no_wake) <= 55 and not match:
        sem_hit = fr.match_semantic_intent(low_no_wake)
        if sem_hit:
            sem_intent, sem_score = sem_hit
            sem_reply = fr._dispatch_intent(sem_intent, low_no_wake, on_step, semantic_score=sem_score)
            if sem_reply is not None:
                return sem_reply

    return None
