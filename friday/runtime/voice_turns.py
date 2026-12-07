"""Voice turn, step progress, speaking state, dictation, cancel & web-chat handlers."""

from __future__ import annotations

import time
from typing import Any

from friday.config import get_assistant_name, get_dialog_window_sec, is_short_reply_chime, is_tts_streaming_enabled
from friday.core.capabilities import consume_pending_ui_card
from friday.core.confirm_gate import get_pending_confirmation, resolve_confirmation, try_resolve_voice_confirmation
from friday.core.event_bus import (
    TOPIC_TASK_CANCEL,
    TOPIC_TASK_END,
    TOPIC_TASK_START,
    TOPIC_TOOL_STEP,
    TOPIC_VOICE_SPEAKING,
    TOPIC_VOICE_STATUS,
    TOPIC_VOICE_TRANSCRIPT,
    emit,
)
from friday.core.groq_client import polish_dictation_text
from friday.core.latency_inspector import begin_latency_turn, finish_latency_turn, record_latency_stage, record_latency_tts
from friday.logger import log_event
from friday.runtime.context import RuntimeContext
from friday.tools.pc_controls import cancel_pending_power_action, has_pending_power_action
from friday.tools.windows_manager import paste_text_fast
from friday.ui.action_labels import (
    ACTION_LABELS_EN as _ACTION_LABELS_EN,
    ACTION_LABELS_RU as _ACTION_LABELS_RU,
    SILENT_ISLAND_STEPS as _SILENT_ISLAND_STEPS,
    VISIBLE_FAST_STEPS as _VISIBLE_FAST_STEPS,
    is_short_action_confirmation as _is_short_action_confirmation,
)
from friday.ui.cli import log_tool_step, safe_print
from friday.voice.audio_utils import is_pure_stop_command
from friday.voice.listener import play_confirm_chime


def build_voice_turn_callbacks(ctx: RuntimeContext) -> dict[str, Any]:
    """Bind voice, step, cancellation, dictation, and web-task callbacks to RuntimeContext."""

    def step_cb(name: str, step_args: dict, result: dict, elapsed_ms: float) -> None:
        if isinstance(result, dict):
            log_event(
                "STEP",
                name,
                elapsed_ms=elapsed_ms,
                status=result.get("status") or "",
                err=str(result.get("error") or "")[:120] if "error" in result else "",
            )
        else:
            log_event("STEP", name, elapsed_ms=elapsed_ms)
        if not ctx.args.overlay:
            log_tool_step(name, step_args, result, elapsed_ms)
        emit(
            TOPIC_TOOL_STEP,
            {"name": name, "args": step_args, "result": result, "elapsed_ms": elapsed_ms},
            source="agent",
        )
        wp = ctx.panel
        if wp is not None:
            wp.push_step(name, step_args, result, elapsed_ms)
        if getattr(ctx.agent, "is_cancelled", False) or name in _SILENT_ISLAND_STEPS:
            return
        if name.startswith("fast_") and name not in _VISIBLE_FAST_STEPS:
            return
        ov = ctx.overlay
        if ov is not None:
            is_en = ctx.task_is_en()
            labels_map = _ACTION_LABELS_EN if is_en else _ACTION_LABELS_RU
            act = str(step_args.get("action") or "").strip().lower()
            base = (
                labels_map.get(f"{name}:{act}")
                or labels_map.get(name)
                or ("Working..." if is_en else "Выполняю задачу...")
            )
            ctx.task_step_count[0] += 1
            step_n = ctx.task_step_count[0]
            label = (
                (f"Step {step_n} · {base}" if is_en else f"Шаг {step_n} · {base}")
                if step_n >= 2
                else base
            )
            now_m = time.monotonic()
            if (now_m - ctx.last_island_ts[0]) >= 0.18 or label != ctx.last_island_label[0]:
                ctx.last_island_label[0] = label
                ctx.last_island_ts[0] = now_m
                ov.show_island("acting", label, auto_hide_ms=0 if ctx.task_active.is_set() else 3200)

    def on_speaking_change(is_speaking: bool) -> None:
        emit(TOPIC_VOICE_SPEAKING, {"speaking": bool(is_speaking)}, source="speaker")
        ov = ctx.overlay
        vl = ctx.voice
        wp = ctx.panel
        is_en = ctx.task_is_en()
        if is_speaking:
            speak_lbl = "Speaking..." if is_en else "Отвечаю голосом..."
            if wp is not None:
                wp.set_voice_state("speaking", speak_lbl)
            if ov is not None:
                ov.show_island("speaking", speak_lbl, auto_hide_ms=60000)
            return

        opened_dialog = vl.open_dialog_window() if vl is not None else False
        work_lbl = ctx.last_island_label[0] or ("Working..." if is_en else "Работаю...")
        dlg_lbl = "Listening for follow-up..." if is_en else "Слушаю продолжение..."
        if wp is not None:
            if ctx.task_active.is_set():
                wp.set_voice_state("thinking", work_lbl)
            elif opened_dialog:
                wp.set_voice_state("dialog", dlg_lbl)
            else:
                wp.set_voice_state("idle", "")
        if ov is not None:
            if ctx.task_active.is_set():
                ov.show_island("acting", work_lbl, auto_hide_ms=0)
            else:
                pending = has_pending_power_action()
                if pending:
                    lbl = "Перезагрузка" if pending["action"] == "restart" else "Выключение ПК"
                    ov.show_island(
                        "warning",
                        f"{lbl} через {pending['remaining_seconds']} с • «отмена» или клик",
                        auto_hide_ms=0,
                    )
                elif opened_dialog:
                    sec_d = max(2, get_dialog_window_sec())
                    ov.show_island("dialog", "", auto_hide_ms=sec_d * 1000)
                else:
                    ov.hide_island()

    def on_audio_level(level: float) -> None:
        ov = ctx.overlay
        if ov is not None:
            ov.set_audio_level(level)

    def on_cancel_command() -> None:
        pending_power = has_pending_power_action()
        canceled_power = cancel_pending_power_action(run_os_abort=True)
        was_power = bool(pending_power or canceled_power.get("had_pending") or canceled_power.get("os_aborted"))
        log_event("CANCEL", "voice/user cancel", was_power=was_power)

        ctx.agent.cancel()
        if ctx.voice is not None and hasattr(ctx.voice, "suppress_dialog_window"):
            ctx.voice.suppress_dialog_window(3.0)
        ctx.speaker.stop()
        if get_pending_confirmation() is not None:
            resolve_confirmation(approved=False)
        ctx.task_active.clear()
        emit(TOPIC_TASK_CANCEL, {"was_power": was_power}, source="cancel")

        wp = ctx.panel
        ov = ctx.overlay
        if wp is not None:
            if hasattr(wp, "cancel_active_turn"):
                wp.cancel_active_turn()
            else:
                wp.set_voice_state("idle", "")
        if was_power:
            act = str(
                canceled_power.get("canceled_action")
                or (pending_power.get("action") if pending_power else "")
                or "shutdown"
            )
            msg = "Перезагрузка отменена" if act == "restart" else "Выключение отменено"
            if wp is not None:
                wp.push_event("system", f"⏹ {msg}", source="voice")
            if not ctx.args.overlay:
                safe_print(f"\n[green]⏹ {msg}[/green]")
            if ov is not None:
                ov.show_island("done", msg, auto_hide_ms=2800)
            if ctx.speaker.enabled:
                ctx.speaker.speak("Отменила.")
            return

        if wp is not None:
            wp.push_event("system", "⏹ Остановлено", source="voice")
        if not ctx.args.overlay:
            safe_print("\n[yellow]⏹ Остановлено[/yellow]")
        if ov is not None:
            ov.show_island("error", "⏹ Остановлено", auto_hide_ms=1600)

    def on_island_click() -> bool:
        if has_pending_power_action():
            on_cancel_command()
            return True
        return False

    def _finish_voice_reply(reply: str, query_text: str, elapsed_ms: float, stream_sess: Any) -> None:
        ov = ctx.overlay
        wp = ctx.panel
        vl_cur = ctx.voice
        if wp is not None:
            ev_meta: dict[str, Any] = {"elapsed_ms": elapsed_ms}
            card = consume_pending_ui_card()
            if card:
                ev_meta["card"] = card
            wp.push_event("assistant", reply, source="voice", meta=ev_meta)
        if ov is not None and not has_pending_power_action():
            ov.show_toast(reply, elapsed_ms)
        if vl_cur is not None:
            vl_cur.configure_dialog_followup(query_text, reply)
        already_streamed = bool(stream_sess is not None and stream_sess.has_pushed)
        if already_streamed:
            if vl_cur is not None and not ctx.speaker.is_speaking:
                opened_d = vl_cur.open_dialog_window()
                ctx.sync_panel_idle_or_dialog(opened_d)
                ctx.show_dialog_island_if_open(opened_d, has_pending_power_action)
            elif not ctx.speaker.is_speaking:
                ctx.sync_panel_idle_or_dialog(False)
        elif is_short_reply_chime() and _is_short_action_confirmation(reply):
            play_confirm_chime()
            record_latency_tts(5.0, engine="chime", cached=True)
            opened_d = vl_cur.open_dialog_window() if vl_cur is not None else False
            ctx.sync_panel_idle_or_dialog(opened_d)
            ctx.show_dialog_island_if_open(opened_d, has_pending_power_action)
        elif ctx.speaker.enabled:
            ctx.speaker.speak(reply)
        else:
            opened_d = vl_cur.open_dialog_window() if vl_cur is not None else False
            ctx.sync_panel_idle_or_dialog(opened_d)
            ctx.show_dialog_island_if_open(opened_d, has_pending_power_action)

    def on_voice_utterance(wav_bytes: bytes) -> None:
        dur_sec = max(0.0, (len(wav_bytes) - 44) / 32000.0)
        if not ctx.args.overlay:
            safe_print(f"\n[bold cyan]🎙 Голос ({dur_sec:.1f} с) >[/bold cyan] обработка...")
        ov = ctx.overlay

        heard_text = [""]
        region_imgs = ctx.consume_pending_region_image()
        ev_meta = ctx.region_preview_meta(region_imgs)

        def _on_transcript(text: str) -> None:
            heard_text[0] = text
            emit(TOPIC_VOICE_TRANSCRIPT, {"text": text, "source": "voice"}, source="voice")
            if not ctx.args.overlay:
                safe_print(f"[bold cyan]🎙 Ты >[/bold cyan] {text}")
            wp = ctx.panel
            if wp is not None:
                wp.push_event("user", text, source="voice", meta=ev_meta)
            if ov is not None:
                ctx.last_island_label[0] = text[:42]
                ctx.last_island_ts[0] = time.monotonic()
                ov.show_island("thinking", text, auto_hide_ms=0)

        t0 = time.perf_counter()
        vl = ctx.voice
        local_tr = vl.last_local_transcript if vl is not None else ""
        if local_tr and is_pure_stop_command(local_tr) and (
            ctx.task_active.is_set()
            or ctx.speaker.is_speaking
            or has_pending_power_action()
            or get_pending_confirmation() is not None
        ):
            on_cancel_command()
            return
        if get_pending_confirmation() is not None:
            spoken_c = (local_tr or ctx.agent.transcribe_audio(wav_bytes) or "").strip()
            if spoken_c:
                _on_transcript(spoken_c)
                vc = try_resolve_voice_confirmation(spoken_c)
                if vc is not None:
                    msg_c = str(vc.get("reply") or "Готово.")
                    if ov is not None:
                        ov.show_toast(msg_c, 0)
                    wp_c = ctx.panel
                    if wp_c is not None:
                        wp_c.push_event("assistant", msg_c, source="voice")
                    if ctx.speaker.enabled and not ctx.speaker.is_speaking:
                        ctx.speaker.speak(msg_c)
                    return
                local_tr = spoken_c

        ctx.task_step_count[0] = 0
        ctx.last_island_label[0] = ""
        ctx.last_island_ts[0] = 0.0
        ctx.task_active.set()
        emit(TOPIC_TASK_START, {"source": "voice", "text": local_tr}, source="voice")
        if ov is not None:
            ov.show_island("thinking", "Thinking..." if ctx.task_is_en(local_tr) else "Думаю...", auto_hide_ms=0)

        audio_stream_sess: list[Any] = [None]
        lat_turn_id = begin_latency_turn(source="voice", query=local_tr, vad_ms=round(dur_sec * 1000.0, 1))

        def _on_audio_sentence(sent: str) -> None:
            if not ctx.speaker.enabled or ctx.agent.is_cancelled:
                return
            if audio_stream_sess[0] is None:
                audio_stream_sess[0] = ctx.speaker.start_stream()
            if audio_stream_sess[0] is not None:
                audio_stream_sess[0].push_sentence(sent)

        try:
            if region_imgs is not None:
                spoken_q = local_tr or ctx.agent.transcribe_audio(wav_bytes)
                if not spoken_q.strip():
                    spoken_q = "Что на этом фрагменте экрана? Объясни кратко и по делу."
                _on_transcript(spoken_q)
                reply = ctx.agent.ask(spoken_q, on_step=step_cb, images=region_imgs)
            elif local_tr and get_pending_confirmation() is not None:
                reply = ctx.agent.ask(
                    local_tr,
                    on_step=step_cb,
                    on_sentence=_on_audio_sentence if (ctx.speaker.enabled and is_tts_streaming_enabled()) else None,
                )
            else:
                reply = ctx.agent.ask_audio(
                    wav_bytes,
                    on_step=step_cb,
                    on_transcript=_on_transcript,
                    local_transcript=local_tr,
                    on_sentence=_on_audio_sentence if (ctx.speaker.enabled and is_tts_streaming_enabled()) else None,
                )
        except Exception as exc:
            err_msg = str(exc)
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                reply = (
                    "Лимит бесплатного Gemini API сейчас исчерпан (подожди ~15 мин или обнови ключ через /key). "
                    "Локальные команды (звук, треки, открытие программ, рутины) работают без API!"
                )
            else:
                reply = f"Ошибка Gemini API: {exc}"
        finally:
            if audio_stream_sess[0] is not None:
                audio_stream_sess[0].finish()
            ctx.task_active.clear()
            ctx.speaker.cancel_filler()
            finish_latency_turn(
                status="cancelled" if ctx.agent.is_cancelled else "ok",
                model=str(getattr(ctx.agent, "last_used_model", "") or ""),
                turn_id=lat_turn_id,
            )
            emit(TOPIC_TASK_END, {"source": "voice", "cancelled": bool(ctx.agent.is_cancelled)}, source="voice")

        if ctx.agent.is_cancelled:
            ctx.sync_panel_idle_or_dialog(False)
            return
        if not reply.strip():
            if not ctx.args.overlay:
                safe_print("[dim]🎙 (тишина / речь не распознана)[/dim]")
            ctx.sync_panel_idle_or_dialog(False)
            if ov is not None:
                ov.hide_island()
            return
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        if not ctx.args.overlay:
            safe_print(f"[bold green]{get_assistant_name()} ({elapsed_ms} мс) >[/bold green] {reply}")
        _finish_voice_reply(reply, heard_text[0] or local_tr, elapsed_ms, audio_stream_sess[0])

    def on_voice_direct_text(text: str) -> None:
        if not text.strip():
            return
        log_event("VOICE_IN", text[:180])
        if is_pure_stop_command(text) and (
            ctx.task_active.is_set()
            or ctx.speaker.is_speaking
            or has_pending_power_action()
            or get_pending_confirmation() is not None
        ):
            on_cancel_command()
            return
        if get_pending_confirmation() is not None:
            vc = try_resolve_voice_confirmation(text)
            if vc is not None:
                msg_c = str(vc.get("reply") or "Готово.")
                wp_c = ctx.panel
                if wp_c is not None:
                    wp_c.push_event("user", text, source="voice")
                    wp_c.push_event("assistant", msg_c, source="voice")
                ov_c = ctx.overlay
                if ov_c is not None:
                    ov_c.show_toast(msg_c, 0)
                if ctx.speaker.enabled and not ctx.speaker.is_speaking:
                    ctx.speaker.speak(msg_c)
                return

        region_imgs = ctx.consume_pending_region_image()
        ev_meta = ctx.region_preview_meta(region_imgs)
        if not ctx.args.overlay:
            safe_print(f"\n[bold cyan]🎙 Ты >[/bold cyan] {text}")
        emit(TOPIC_VOICE_TRANSCRIPT, {"text": text, "source": "voice_direct"}, source="voice")
        wp = ctx.panel
        if wp is not None:
            wp.push_event("user", text, source="voice", meta=ev_meta)
        ov = ctx.overlay
        ctx.task_step_count[0] = 0
        ctx.last_island_label[0] = text[:42]
        ctx.last_island_ts[0] = time.monotonic()
        ctx.task_active.set()
        emit(TOPIC_TASK_START, {"source": "voice_direct", "text": text}, source="voice")
        if ov is not None:
            ov.show_island("thinking", text, auto_hide_ms=0)

        t0 = time.perf_counter()
        stream_sess: list[Any] = [None]
        lat_turn_id = begin_latency_turn(source="voice_direct", query=text)
        record_latency_stage("stt", 0.0, label="deepgram_live", detail="потоковый 1-breath STT", turn_id=lat_turn_id)

        def _on_stream_sentence(sent: str) -> None:
            if not ctx.speaker.enabled or ctx.agent.is_cancelled:
                return
            if stream_sess[0] is None:
                stream_sess[0] = ctx.speaker.start_stream()
            if stream_sess[0] is not None:
                stream_sess[0].push_sentence(sent)

        try:
            reply = ctx.agent.ask(
                text,
                on_step=step_cb,
                on_sentence=_on_stream_sentence if (ctx.speaker.enabled and is_tts_streaming_enabled()) else None,
                images=region_imgs,
            )
        except Exception as exc:
            err_msg = str(exc)
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                reply = (
                    "Лимит бесплатного Gemini API сейчас исчерпан (подожди ~15 мин или обнови ключ через /key). "
                    "Локальные команды (звук, треки, открытие программ, рутины) работают без API!"
                )
            else:
                reply = f"Ошибка Gemini API: {exc}"
        finally:
            if stream_sess[0] is not None:
                stream_sess[0].finish()
            ctx.task_active.clear()
            ctx.speaker.cancel_filler()
            finish_latency_turn(
                status="cancelled" if ctx.agent.is_cancelled else "ok",
                model=str(getattr(ctx.agent, "last_used_model", "") or ""),
                turn_id=lat_turn_id,
            )
            emit(TOPIC_TASK_END, {"source": "voice_direct", "cancelled": bool(ctx.agent.is_cancelled)}, source="voice")

        if ctx.agent.is_cancelled:
            ctx.sync_panel_idle_or_dialog(False)
            return
        if not reply.strip():
            ctx.sync_panel_idle_or_dialog(False)
            if ov is not None:
                ov.hide_island()
            return
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        log_event("VOICE_OUT", reply[:180], elapsed_ms=elapsed_ms, model=ctx.agent.last_used_model)
        if not ctx.args.overlay:
            safe_print(f"[bold green]{get_assistant_name()} ({elapsed_ms} мс) >[/bold green] {reply}")
        _finish_voice_reply(reply, text, elapsed_ms, stream_sess[0])

    def on_voice_status(status_text: str) -> None:
        if status_text == "__IDLE__" and ctx.task_active.is_set():
            return
        emit(TOPIC_VOICE_STATUS, {"status": status_text}, source="voice")
        ov = ctx.overlay
        wp = ctx.panel
        if wp is not None:
            if status_text == "__IDLE__":
                wp.set_voice_state("idle", "")
            else:
                low = str(status_text).lower()
                if any(k in low for k in ("слушаю", "говори", "диктовк", "listening", "speak", "dictat")):
                    wp.set_voice_state("listening", str(status_text))
                elif any(k in low for k in ("отменена", "подожди", "cancel", "error", "ошибк")):
                    wp.set_voice_state("idle", "")
                else:
                    wp.set_voice_state("thinking", str(status_text))
        if ov is not None:
            ov.show_voice_badge(status_text)

    def on_web_task_start(text: str) -> None:
        ctx.task_step_count[0] = 0
        ctx.last_island_label[0] = ""
        ctx.last_island_ts[0] = 0.0
        ctx.task_active.set()
        emit(TOPIC_TASK_START, {"source": "web", "text": text}, source="web_panel")
        ov = ctx.overlay
        if ov is not None:
            ov.show_island("thinking", "Thinking..." if ctx.task_is_en(text) else "Думаю...", auto_hide_ms=0)

    def on_web_task_end(reply: str, cancelled: bool) -> None:
        ctx.task_active.clear()
        ctx.task_step_count[0] = 0
        emit(TOPIC_TASK_END, {"source": "web", "cancelled": bool(cancelled)}, source="web_panel")
        wp_e = ctx.panel
        if wp_e is not None and not ctx.speaker.is_speaking:
            wp_e.set_voice_state("idle", "")
        ov = ctx.overlay
        if ov is not None:
            if cancelled:
                ov.hide_island()
            elif (reply or "").strip() and not has_pending_power_action() and not ctx.speaker.is_speaking:
                ov.show_toast(reply, 0)

    def on_dictation_utterance(wav_bytes: bytes) -> None:
        ov = ctx.overlay
        wp = ctx.panel
        try:
            raw = ctx.agent.transcribe_dictation(wav_bytes)
        except Exception:
            raw = ""
        cleaned = polish_dictation_text(raw)
        if not cleaned:
            if ov is not None:
                ov.hide_island()
            return
        try:
            paste_text_fast(cleaned, ensure_target=False)
        except Exception as exc:
            if not ctx.args.overlay:
                safe_print(f"\n[yellow]✍ Диктовка не вставилась: {exc}[/yellow]")
            if ov is not None:
                ov.show_island("error", f"Ошибка вставки: {exc}", auto_hide_ms=2600)
            return
        preview = cleaned if len(cleaned) <= 55 else (cleaned[:52] + "...")
        if not ctx.args.overlay:
            safe_print(f"\n[bold green]✍ Диктовка >[/bold green] {cleaned}")
        if wp is not None:
            wp.push_event("assistant", f"✍ {cleaned}", source="dictation")
        if ov is not None:
            ov.show_island("done", f"Вставлено: {preview}", auto_hide_ms=2200)

    return {
        "step_cb": step_cb,
        "on_speaking_change": on_speaking_change,
        "on_audio_level": on_audio_level,
        "on_voice_utterance": on_voice_utterance,
        "on_voice_direct_text": on_voice_direct_text,
        "on_voice_status": on_voice_status,
        "on_web_task_start": on_web_task_start,
        "on_web_task_end": on_web_task_end,
        "on_cancel_command": on_cancel_command,
        "on_island_click": on_island_click,
        "on_dictation_utterance": on_dictation_utterance,
    }
