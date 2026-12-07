"""EventBus subscribers, confirmation UI, skill-learned, cron & subagent delivery handlers."""

from __future__ import annotations

from typing import Any
from collections.abc import Callable

from friday.core.confirm_gate import resolve_confirmation
from friday.core.event_bus import (
    TOPIC_CHECKPOINT_CREATED,
    TOPIC_ENGINEER_PROGRESS,
    TOPIC_MACRO_RECORD_START,
    TOPIC_MACRO_RECORD_STEP,
    TOPIC_MACRO_RECORD_STOP,
    TOPIC_NOTIFY_ALERT,
    TOPIC_SCENE_SAVED,
    TOPIC_UNDO_EXECUTED,
    Event,
    subscribe,
)
from friday.i18n import t
from friday.logger import log_event
from friday.runtime.context import RuntimeContext
from friday.tools.app_watcher import is_game_mode_active
from friday.tools.telegram_bot import send_text_to_phone


def build_event_handlers(ctx: RuntimeContext) -> dict[str, Any]:
    """Bind ConfirmGate UI, skill-learned, cron, and subagent callbacks to RuntimeContext."""

    def on_confirm_open(req: dict[str, Any]) -> None:
        req_id = str(req.get("id") or "")
        title = str(req.get("title") or "Подтвердить действие?")
        detail = str(req.get("detail") or "").strip()
        tout_ms = int(round(float(req.get("timeout_sec") or 35.0) * 1000))
        if ctx.overlay is not None:
            ctx.overlay.show_confirm(
                title,
                on_decide=lambda ok, rid=req_id: resolve_confirmation(rid, approved=ok),
                timeout_ms=tout_ms,
            )
        if ctx.panel is not None:
            ctx.panel.push_event(
                "system",
                f"Требуется подтверждение: {title}" + (f" ({detail})" if detail else ""),
                source="confirm_gate",
            )
        if ctx.speaker.enabled and not ctx.speaker.is_speaking:
            ctx.speaker.speak(f"{title} {t('confirm.voice_hint')}")
        try:
            if ctx.voice is not None:
                ctx.voice.open_dialog_window()
        except Exception:
            pass

    def on_confirm_clear(_req_id: str) -> None:
        if ctx.overlay is not None:
            ctx.overlay.clear_confirm()

    def on_skill_learned(saved: dict[str, Any]) -> None:
        s_name = str(saved.get("name") or saved.get("slug") or "Навык").strip()
        if ctx.panel is not None:
            ctx.panel.push_event("system", f"Запомнила новый навык: {s_name}", source="skills")
        if ctx.overlay is not None:
            ctx.overlay.show_toast(f"Новый навык: {s_name}", 0)

    def on_cron_deliver(job: dict[str, Any], result_text: str) -> None:
        j_name = str(job.get("name") or "Автозадача").strip()
        deliver = set(job.get("deliver") or ["island", "telegram"])
        log_event("CRON", f"executed {j_name}", chars=len(result_text))
        if ctx.panel is not None:
            ctx.panel.push_event("assistant", f"[Расписание: {j_name}]\n{result_text}", source="cron")
        if "island" in deliver and ctx.overlay is not None:
            ctx.overlay.show_toast(f"{j_name}: {result_text[:160]}")
        if "telegram" in deliver:
            try:
                send_text_to_phone(f"⏰ {j_name}\n\n{result_text}")
            except Exception as exc:
                log_event("WARN", f"cron_telegram_deliver[{j_name}]: {exc}")
        if "voice" in deliver and ctx.speaker.enabled:
            ctx.speaker.speak(result_text)

    def on_subagent_deliver(task: dict[str, Any]) -> None:
        t_title = str(task.get("title") or "Фоновая задача").strip()
        deliver = set(task.get("deliver") or ["chat"])
        res_txt = str(task.get("result") or task.get("error") or "").strip()
        if not res_txt:
            return
        log_event("SUBAGENT", f"done {task.get('id')} ({t_title})", chars=len(res_txt), ms=task.get("elapsed_ms"))
        if ctx.panel is not None:
            ctx.panel.push_event("assistant", f"[Фоновая задача: {t_title}]\n{res_txt}", source="subagent")
        if "island" in deliver and ctx.overlay is not None:
            ctx.overlay.show_toast(f"{t_title}: {res_txt[:160]}")
        if "telegram" in deliver:
            try:
                send_text_to_phone(f"⚡ {t_title}\n\n{res_txt}")
            except Exception as exc:
                log_event("WARN", f"subagent_telegram_deliver[{t_title}]: {exc}")
        if "voice" in deliver and ctx.speaker.enabled:
            ctx.speaker.speak(res_txt[:320])
        if "call" in deliver:
            try:
                from friday.tools.tg_call import tg_call_owner

                tg_call_owner(opening_text=f"Фоновая задача «{t_title}» завершена. {res_txt[:200]}")
            except Exception as exc:
                log_event("WARN", f"subagent_call_deliver[{t_title}]: {exc}")

    return {
        "on_confirm_open": on_confirm_open,
        "on_confirm_clear": on_confirm_clear,
        "on_skill_learned": on_skill_learned,
        "on_cron_deliver": on_cron_deliver,
        "on_subagent_deliver": on_subagent_deliver,
    }


def subscribe_runtime_bus_handlers(ctx: RuntimeContext) -> list[Callable[[], None]]:
    """Subscribe EventBus listeners for UI/Overlay/WebPanel notifications."""

    def _on_bus_checkpoint(ev: Event) -> None:
        d = ev.data or {}
        proj = str(d.get("project") or "проект")
        if ev.topic == TOPIC_CHECKPOINT_CREATED:
            ref = str(d.get("commit") or d.get("checkpoint_id") or "")
            lbl = str(d.get("label") or "").strip()
            msg = f"📌 Чекпоинт {proj}: {ref}" + (f" ({lbl})" if lbl else "")
        else:
            ref = str(d.get("to_commit") or d.get("checkpoint_id") or "")
            msg = f"⏪ Откат {proj} к {ref}" + (" (правки в stash)" if d.get("stashed") else "")
        log_event("CHECKPOINT", ev.topic, project=proj, ref=ref)
        if ctx.panel is not None:
            ctx.panel.push_event("system", msg, source="checkpoint")

    def _on_bus_alert(ev: Event) -> None:
        d = ev.data or {}
        msg = str(d.get("text") or "").strip()
        if not msg:
            return
        level = str(d.get("level") or "done").strip() or "done"
        src = str(d.get("source") or ev.source or "bus").strip()
        log_event("ALERT", msg[:160], source=src, level=level)
        if ctx.panel is not None:
            ctx.panel.push_event("system", msg, source=src)
        if ctx.overlay is not None:
            ctx.overlay.show_island(level, msg, auto_hide_ms=int(d.get("auto_hide_ms") or 5200))
        if d.get("speak") and ctx.speaker is not None and ctx.speaker.enabled and not is_game_mode_active() and not ctx.speaker.is_speaking:
            ctx.speaker.speak(msg)

    def _on_bus_undo(ev: Event) -> None:
        d = ev.data or {}
        msg = str(d.get("message") or "").strip()
        if not msg:
            return
        log_event("UNDO", msg[:140], status=str(d.get("status") or ""))
        if ctx.panel is not None:
            ctx.panel.push_event("system", f"↩ {msg}", source="undo")

    def _on_bus_scene(ev: Event) -> None:
        d = ev.data or {}
        name = str(d.get("name") or d.get("scene_id") or "сцена").strip()
        if ev.topic == TOPIC_SCENE_SAVED:
            cnt = d.get("counts") or {}
            msg = (
                f"Сцена «{name}» сохранена "
                f"({cnt.get('windows', 0)} окон, {cnt.get('tabs', 0)} вкладок, {cnt.get('folders', 0)} папок)"
            )
        else:
            rst = d.get("restored") or {}
            msg = (
                f"Сцена «{name}» восстановлена "
                f"({rst.get('windows', 0)} окон, {rst.get('tabs', 0)} вкладок, {rst.get('folders', 0)} папок)"
            )
        log_event("SCENE", ev.topic, scene=name)
        if ctx.panel is not None:
            ctx.panel.push_event("system", msg, source="desktop_scenes")

    def _on_bus_macro_record(ev: Event) -> None:
        d = ev.data or {}
        if ev.topic == TOPIC_MACRO_RECORD_START:
            log_event("MACRO_REC", "start", name_hint=d.get("name_hint", ""))
            if ctx.panel is not None:
                ctx.panel.push_event("system", "Запись действий началась («стоп запись» для сохранения)", source="macro_recorder")
            if ctx.overlay is not None:
                ctx.overlay.show_island("listening", "Запись действий... «стоп запись»", auto_hide_ms=0)
        elif ev.topic == TOPIC_MACRO_RECORD_STEP:
            cnt = int(d.get("count") or 0)
            summary = str(d.get("summary") or "").strip()
            if summary and ctx.overlay is not None:
                ctx.overlay.show_island("listening", f"Запись ({cnt}): {summary}", auto_hide_ms=0)
        elif ev.topic == TOPIC_MACRO_RECORD_STOP:
            if d.get("canceled"):
                log_event("MACRO_REC", "cancel", discarded=d.get("raw_count", 0))
                if ctx.panel is not None:
                    ctx.panel.push_event("system", "Запись действий отменена", source="macro_recorder")
                if ctx.overlay is not None:
                    ctx.overlay.show_toast("Запись отменена", 0)
            elif d.get("ok"):
                name = str(d.get("name") or "сценарий")
                cnt = int(d.get("clean_count") or 0)
                log_event("MACRO_REC", "stop", name=name, steps=cnt, saved=d.get("saved"))
                msg = f"Сохранила команду «{name}» ({cnt} ш.)"
                if ctx.panel is not None:
                    ctx.panel.push_event("system", msg, source="macro_recorder")
                if ctx.overlay is not None:
                    ctx.overlay.show_toast(msg, 0)

    def _on_bus_engineer_progress(ev: Event) -> None:
        d = ev.data or {}
        msg = str(d.get("message") or "").strip()
        if not msg:
            return
        ttl = str(d.get("title") or "Инженер").strip()
        if not d.get("heartbeat"):
            log_event("ENGINEER_PROG", msg[:140], title=ttl)
        if ctx.panel is not None:
            meta = {
                "run_id": str(d.get("run_id") or ""),
                "title": ttl,
                "backend": str(d.get("backend") or ""),
                "workdir": str(d.get("workdir") or ""),
                "step": msg,
                "status": str(d.get("status") or "running"),
                "elapsed_s": int(d.get("elapsed_s") or 0),
                "heartbeat": bool(d.get("heartbeat")),
            }
            ctx.panel.push_event("engineer_progress", f"[{ttl}] {msg}", source="engineer_progress", meta=meta)

    return [
        subscribe("checkpoint.*", _on_bus_checkpoint),
        subscribe(TOPIC_ENGINEER_PROGRESS, _on_bus_engineer_progress),
        subscribe(TOPIC_NOTIFY_ALERT, _on_bus_alert),
        subscribe(TOPIC_UNDO_EXECUTED, _on_bus_undo),
        subscribe("scene.*", _on_bus_scene),
        subscribe("macro.*", _on_bus_macro_record),
    ]
