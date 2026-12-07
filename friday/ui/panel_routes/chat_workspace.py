"""HTTP routes for web chat, feed, memory, profiles, routines, island preview, and files."""

from __future__ import annotations

import base64
import inspect
import json
import re
import threading
import time
from typing import Any

from friday.config import (
    get_recall_retention_days,
    get_scene_load_hotkey,
    get_scene_save_hotkey,
    is_recall_enabled,
    is_recall_pause_in_games,
    save_auto_skill_learning_enabled,
    save_recall_enabled,
    save_recall_pause_in_games,
    save_recall_retention_days,
)
from friday.core.confirm_gate import get_pending_confirmation, resolve_confirmation
from friday.core.engineer import get_engineer_status, test_engineer_backend
from friday.core.macro_recorder import (
    cancel_macro_recording,
    get_macro_recorder_status,
    start_macro_recording,
    stop_macro_recording,
)
from friday.core.memory import delete_memory_fact, save_memory_fact, save_profile_md
from friday.core.profile_interview import build_profile_md_from_answers
from friday.core.recall import clear_recall, get_recall_stats, prune_recall, recent_recall, search_recall
from friday.core.routines import (
    delete_user_routine,
    draft_routine_from_text,
    execute_user_routine,
    save_user_routine,
)
from friday.core.scheduler import (
    create_cron_job,
    delete_cron_job,
    run_cron_job_now,
    toggle_cron_job,
)
from friday.core.session_archive import search_sessions
from friday.core.skills import delete_skill, save_skill
from friday.core.subagents import cancel_subagent, list_subagents
from friday.core.user_profile import save_user_profile
from friday.logger import log_event
from friday.tools.browser_bridge import browser_open_url
from friday.tools.desktop_scenes import (
    delete_desktop_scene,
    list_desktop_scenes,
    restore_desktop_scene,
    save_desktop_scene,
)
from friday.tools.explorer_fs import fs_open
from friday.tools.file_search import reveal_in_explorer, search_files
from friday.ui.screen_region import capture_screen_region_interactive


def handle_get(panel: Any, path: str, qs: dict[str, list[str]]) -> dict[str, Any] | None:
    """Dispatch GET requests for live feed and file search."""
    if path == "/api/feed":
        try:
            after_val = int((qs.get("after") or ["0"])[0])
        except ValueError:
            after_val = 0
        return panel.get_feed(after=after_val)

    if path == "/api/files/search":
        q_val = str((qs.get("q") or [""])[0]).strip()
        try:
            lim_val = int((qs.get("limit") or ["8"])[0])
        except ValueError:
            lim_val = 8
        if len(q_val) < 1:
            return {"ok": True, "results": {"status": "empty", "count": 0, "matches": []}}
        return {"ok": True, "results": search_files(q_val, limit=lim_val)}

    if path == "/api/sessions/search":
        q_val = str((qs.get("q") or [""])[0]).strip()
        try:
            lim_val = int((qs.get("limit") or ["8"])[0])
        except ValueError:
            lim_val = 8
        hits = search_sessions(query=q_val, limit=lim_val)
        return {"ok": True, "query": q_val, "count": len(hits), "matches": hits}

    if path == "/api/subagents":
        return {"ok": True, "tasks": list_subagents(include_finished=True)}

    if path == "/api/confirm/pending":
        return {"ok": True, "pending": get_pending_confirmation()}

    if path == "/api/recall/stats":
        return {
            "ok": True,
            "enabled": is_recall_enabled(),
            "retention_days": get_recall_retention_days(),
            "pause_in_games": is_recall_pause_in_games(),
            "stats": get_recall_stats(),
        }

    if path == "/api/recall/search":
        q_val = str((qs.get("q") or [""])[0]).strip()
        try:
            lim_val = int((qs.get("limit") or ["10"])[0])
        except ValueError:
            lim_val = 10
        days_raw = (qs.get("days") or [""])[0].strip()
        days_val = int(days_raw) if days_raw.isdigit() else None
        if not q_val:
            items = recent_recall(limit=lim_val, days=days_val or max(1, get_recall_retention_days()))
            return {"ok": True, "query": "", "count": len(items), "matches": items}
        res = search_recall(query=q_val, days=days_val, limit=lim_val)
        return {"ok": True, **res}

    if path == "/api/scenes":
        return {
            "ok": True,
            "scenes": list_desktop_scenes(),
            "save_hotkey": get_scene_save_hotkey(),
            "load_hotkey": get_scene_load_hotkey(),
        }

    if path == "/api/macro_recorder/status":
        return {
            "ok": True,
            **get_macro_recorder_status(),
        }

    if path == "/api/engineer/status":
        return {"ok": True, **get_engineer_status()}

    return None


def _handle_chat_send(panel: Any, data: dict[str, Any]) -> dict[str, Any]:
    txt = str(data.get("text", "")).strip()
    raw_imgs = data.get("images") or []
    decoded_imgs: list[tuple[bytes, str]] = []
    preview_urls: list[str] = []
    if isinstance(raw_imgs, list):
        for item in raw_imgs[:4]:
            d_url = str(item.get("data_url", "") if isinstance(item, dict) else item or "").strip()
            m_img = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)$", d_url)
            if not m_img:
                continue
            mime_t = m_img.group(1).lower()
            try:
                raw_b = base64.b64decode(m_img.group(2), validate=False)
            except Exception:
                continue
            if 0 < len(raw_b) <= 8 * 1024 * 1024:
                decoded_imgs.append((raw_b, mime_t))
                preview_urls.append(d_url)
    if not txt and not decoded_imgs:
        return {"ok": False, "error": "Пустая команда"}
    if panel.agent is None:
        return {"ok": False, "error": "Агент не подключён"}
    speak_flag = bool(data.get("speak", False))
    display_txt = txt or "Что на этом изображении?"
    ev_meta = {"images": preview_urls} if preview_urls else None
    send_lock = getattr(panel, "_chat_send_lock", None)
    if send_lock is None:
        send_lock = threading.Lock()
        panel._chat_send_lock = send_lock
    with send_lock:
        if panel._chat_busy.is_set():
            return {"ok": False, "error": "Дождись завершения текущей команды или нажми Стоп"}
        now_m = time.monotonic()
        last_txt, last_imgs, last_ts = getattr(panel, "_last_web_send", ("", 0, 0.0))
        if display_txt == last_txt and len(decoded_imgs) == last_imgs and (now_m - last_ts) < 1.5:
            log_event("WEB_CHAT", "dedup", chars=len(txt), imgs=len(decoded_imgs))
            return {"ok": True, "deduped": True}
        panel._last_web_send = (display_txt, len(decoded_imgs), now_m)
        panel._chat_busy.set()
        turn_seq = panel.begin_chat_turn() if hasattr(panel, "begin_chat_turn") else None
        log_event("WEB_CHAT", "send", chars=len(txt), imgs=len(decoded_imgs))
        panel.push_event("user", display_txt, source="web", meta=ev_meta)
    try:
        run_kwargs: dict[str, Any] = {}
        if turn_seq is not None:
            try:
                if "turn_seq" in inspect.signature(panel._run_web_command).parameters:
                    run_kwargs["turn_seq"] = turn_seq
            except Exception:
                pass
        threading.Thread(
            target=panel._run_web_command,
            args=(txt or "Что на этом изображении? Опиши кратко и по делу.", speak_flag, decoded_imgs or None),
            kwargs=run_kwargs,
            name="tars-web-chat",
            daemon=True,
        ).start()
    except Exception:
        if hasattr(panel, "cancel_active_turn"):
            panel.cancel_active_turn()
        else:
            panel._chat_busy.clear()
        raise
    return {"ok": True}


def handle_post(panel: Any, path: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch POST requests for chat, routines, memory, profiles, screen capture, and files."""
    if path == "/api/routine/run":
        return execute_user_routine(str(data.get("name", "")))
    if path == "/api/routine/save":
        steps_raw = data.get("steps_json")
        if steps_raw is None and isinstance(data.get("steps"), list):
            steps_raw = json.dumps(data.get("steps"), ensure_ascii=False)
        return save_user_routine(
            str(data.get("name", "")),
            str(steps_raw or "[]"),
            str(data.get("triggers_csv", "")),
            reply=str(data.get("reply", "")),
        )
    if path == "/api/routine/delete":
        return delete_user_routine(str(data.get("name", "")))
    if path == "/api/routine/generate":
        return draft_routine_from_text(str(data.get("prompt", "")), agent=panel.agent)

    if path == "/api/memory/add":
        return save_memory_fact(str(data.get("key", "")), str(data.get("fact", "")), source="web")
    if path == "/api/memory/delete":
        return delete_memory_fact(str(data.get("key", "")))

    if path == "/api/profile":
        return save_profile_md(str(data.get("content", "")))
    if path == "/api/profile/interview_build":
        answers = data.get("answers") if isinstance(data.get("answers"), dict) else data
        preview_md = build_profile_md_from_answers(answers)
        final_md = str(data.get("custom_md") or "").strip() or preview_md
        should_save = bool(data.get("save", False))
        if should_save and final_md:
            save_profile_md(final_md)
            from friday.core.user_profile import load_user_profile

            cur_up = load_user_profile()
            upd = dict(cur_up)
            u_name = str(answers.get("name") or "").strip()
            u_city = str(answers.get("city") or "").strip()
            if u_name and not str(upd.get("full_name") or "").strip():
                upd["full_name"] = u_name
            if u_city and not str(upd.get("city") or "").strip():
                upd["city"] = u_city
            if upd != cur_up:
                save_user_profile(upd)
        return {
            "ok": True,
            "preview_md": final_md,
            "chars": len(final_md),
            "saved": bool(should_save and final_md),
        }
    if path == "/api/user-profile":
        return save_user_profile(data if isinstance(data, dict) else {})

    if path == "/api/skills/save":
        res = save_skill(
            name=str(data.get("name", "")),
            description=str(data.get("description", "")),
            instructions=str(data.get("instructions", "")),
            triggers=str(data.get("triggers", "")),
        )
        return {"ok": res.get("status") == "saved", **res}
    if path == "/api/skills/delete":
        res = delete_skill(str(data.get("slug") or data.get("name") or ""))
        return {"ok": res.get("status") == "deleted", **res}
    if path == "/api/skills/auto":
        en = save_auto_skill_learning_enabled(bool(data.get("enabled", True)))
        return {"ok": True, "enabled": en}

    if path == "/api/cron/add":
        res = create_cron_job(
            name=str(data.get("name", "")),
            schedule=str(data.get("schedule", "")),
            prompt=str(data.get("prompt", "")),
            mode=str(data.get("mode", "agent")),
            deliver=data.get("deliver") or "island,telegram",
        )
        return {"ok": res.get("status") == "created", **res}
    if path == "/api/cron/delete":
        res = delete_cron_job(str(data.get("id") or data.get("name") or ""))
        return {"ok": res.get("status") == "deleted", **res}
    if path == "/api/cron/toggle":
        en = data.get("enabled") if "enabled" in data else None
        res = toggle_cron_job(str(data.get("id") or data.get("name") or ""), enabled=en)
        return {"ok": res.get("status") == "ok", **res}
    if path == "/api/cron/run":
        res = run_cron_job_now(str(data.get("id") or data.get("name") or ""))
        return {"ok": res.get("status") == "ok", **res}

    if path == "/api/subagents/cancel":
        res = cancel_subagent(str(data.get("id") or data.get("title") or ""))
        return {"ok": res.get("status") in {"cancelled", "cancelling"}, **res}

    if path == "/api/confirm/decide":
        return resolve_confirmation(
            req_id=str(data.get("id") or "").strip(),
            approved=bool(data.get("approved")),
        )

    if path == "/api/client_error":
        kind = str(data.get("kind") or "js_error")[:40]
        msg = str(data.get("message") or "")[:300]
        src = str(data.get("source") or "")[:120]
        try:
            line = int(data.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        log_event("PANEL_JS_ERR", f"{kind}: {msg}", source=src, line=line)
        return {"ok": True}

    if path == "/api/chat/send":
        return _handle_chat_send(panel, data)
    if path == "/api/chat/cancel":
        if hasattr(panel, "cancel_active_turn"):
            panel.cancel_active_turn()
        else:
            if hasattr(panel, "_chat_busy"):
                panel._chat_busy.clear()
            panel.set_voice_state("idle", "")
        if panel.agent is not None:
            try:
                panel.agent.cancel()
            except Exception:
                pass
        if getattr(panel, "on_task_end", None) is not None:
            try:
                panel.on_task_end("", True)
            except Exception:
                pass
        if panel.speaker is not None:
            try:
                panel.speaker.stop()
            except Exception:
                pass
        ov = getattr(panel, "overlay", None)
        if ov is not None:
            try:
                ov.show_island("error", "⏹ Остановлено", auto_hide_ms=1400)
            except Exception:
                try:
                    ov.hide_island()
                except Exception:
                    pass
        panel.set_voice_state("idle", "")
        panel.push_event("system", "⏹ Остановлено с веб-панели", source="web")
        return {"ok": True, "busy": False}
    if path == "/api/feed/clear":
        reset_flag = bool(data.get("reset_agent", False))
        return panel.clear_feed(reset_agent=reset_flag)

    if path == "/api/island/preview":
        st = str(data.get("state") or "listening").strip() or "listening"
        txt = str(data.get("text") or "Вот так выглядит твой островок!").strip()
        if panel.overlay is not None:
            try:
                panel.overlay.show_island(st, txt, auto_hide_ms=3200)
            except Exception:
                pass
        return {"ok": True}

    if path == "/api/screen/capture_region":
        cap = capture_screen_region_interactive()
        if not cap or not cap.get("bytes"):
            return {"ok": False, "cancelled": True}
        b64 = base64.b64encode(bytes(cap["bytes"])).decode("ascii")
        mime = str(cap.get("mime") or "image/jpeg")
        return {
            "ok": True,
            "mime": mime,
            "width": int(cap.get("width") or 0),
            "height": int(cap.get("height") or 0),
            "data_url": f"data:{mime};base64,{b64}",
        }

    if path == "/api/files/open":
        fpath = str(data.get("path") or "").strip()
        reveal_flag = bool(data.get("reveal", False))
        if not fpath:
            return {"ok": False, "error": "Укажи путь к файлу."}
        res = reveal_in_explorer(fpath) if reveal_flag else fs_open(fpath)
        return {"ok": "error" not in res and res.get("status") == "ok", **res}

    if path == "/api/recall/settings":
        if "enabled" in data:
            save_recall_enabled(bool(data["enabled"]))
        if "retention_days" in data:
            try:
                save_recall_retention_days(int(data["retention_days"]))
                prune_recall()
            except (TypeError, ValueError):
                pass
        if "pause_in_games" in data:
            save_recall_pause_in_games(bool(data["pause_in_games"]))
        return {
            "ok": True,
            "enabled": is_recall_enabled(),
            "retention_days": get_recall_retention_days(),
            "pause_in_games": is_recall_pause_in_games(),
        }

    if path == "/api/recall/clear":
        older_raw = data.get("older_than_days")
        older_v = int(older_raw) if str(older_raw or "").isdigit() else None
        res = clear_recall(older_than_days=older_v)
        return {**res, "stats": get_recall_stats()}

    if path == "/api/recall/open":
        target_u = str(data.get("url") or "").strip()
        if not target_u:
            return {"ok": False, "error": "Укажи URL или путь"}
        if target_u.startswith(("http://", "https://")):
            res = browser_open_url(url=target_u)
            return {"ok": "error" not in res, **res}
        res = fs_open(target_u)
        return {"ok": "error" not in res and res.get("status") == "ok", **res}

    if path == "/api/scenes/save":
        res = save_desktop_scene(
            name=str(data.get("name") or "").strip(),
            note=str(data.get("note") or "").strip(),
        )
        return {**res, "scenes": list_desktop_scenes()}

    if path == "/api/scenes/restore":
        return restore_desktop_scene(
            name=str(data.get("name") or "").strip(),
            close_extra=bool(data.get("close_extra", False)),
            restore_music=bool(data.get("restore_music", True)),
            restore_geometry=bool(data.get("restore_geometry", True)),
        )

    if path == "/api/scenes/delete":
        res = delete_desktop_scene(str(data.get("name") or "").strip())
        return {**res, "scenes": list_desktop_scenes()}

    if path == "/api/macro_recorder/start":
        return start_macro_recording(
            name=str(data.get("name") or "").strip(),
            triggers_csv=str(data.get("triggers_csv") or "").strip(),
            source="web_panel",
        )

    if path == "/api/macro_recorder/stop":
        return stop_macro_recording(
            name=str(data.get("name") or "").strip(),
            triggers_csv=str(data.get("triggers_csv") or "").strip(),
            save=bool(data.get("save", True)),
            use_llm=bool(data.get("use_llm", True)),
            source="web_panel",
        )

    if path == "/api/macro_recorder/cancel":
        return cancel_macro_recording(source="web_panel")

    if path == "/api/engineer/test":
        return test_engineer_backend(backend=str(data.get("backend") or "").strip())

    return None
