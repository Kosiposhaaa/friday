"""Bridge, hotkey, game-mode, timer, AyuGram & phone-bot runtime callbacks."""

from __future__ import annotations

import time
from typing import Any

from friday.config import is_ayugram_vip_voice
from friday.core.bg_pool import submit_bg
from friday.core.plugin_manager import is_plugin_enabled
from friday.logger import log_event
from friday.runtime.context import RuntimeContext
from friday.tools.app_watcher import is_game_mode_active, pop_game_session_report, record_game_event
from friday.tools.ayugram_bridge import (
    ayugram_read_chat,
    ayugram_send_cameo_quote,
    ayugram_send_message,
    clear_ayugram_cameo_in_flight,
    enqueue_away_message,
    get_ayugram_away_reason,
    is_ayugram_away_mode,
    record_away_reply,
    should_auto_reply_sender,
)
from friday.tools.desktop_scenes import restore_desktop_scene, save_desktop_scene
from friday.ui.cli import safe_print
from friday.ui.screen_region import capture_screen_region_interactive


def build_bridge_callbacks(ctx: RuntimeContext) -> dict[str, Any]:
    """Bind bridge status, AyuGram, phone bot, timers, battery, and overlay hotkeys to RuntimeContext."""

    def on_bridge_status(connected: bool) -> None:
        if not ctx.args.overlay:
            if connected and not ctx.banner_ready.is_set():
                return
            if connected:
                safe_print("\n[green]✓ Браузерный мост подключён (Brave/Chrome на связи)[/green]")
            else:
                safe_print("\n[yellow]• Браузерный мост отключён (ожидание переподключения...)[/yellow]")

    def on_spicetify_status(connected: bool) -> None:
        if not ctx.args.overlay:
            if connected and not ctx.banner_ready.is_set():
                return
            if connected:
                safe_print("\n[green]✓ Spicetify мост подключён (Spotify в фоне готов)[/green]")
            else:
                safe_print("\n[yellow]• Spicetify мост отключён (ожидание Spotify...)[/yellow]")

    def on_timer_notify(msg: str) -> None:
        if is_game_mode_active():
            record_game_event("timer", msg)
        if not ctx.args.overlay:
            safe_print(f"\n[bold magenta]⏰ {msg}[/bold magenta]")
        wp = ctx.panel
        if wp is not None:
            wp.push_event("incoming", f"⏰ {msg}", source="timer")
        ov = ctx.overlay
        if ov is not None:
            ov.show_toast(msg, 0)
        try:
            from friday.voice.audio_utils import play_timer_chime

            play_timer_chime()
        except Exception:
            pass
        if ctx.speaker.enabled and not is_game_mode_active():
            time.sleep(0.35)
            ctx.speaker.speak(msg)

    def on_ayugram_incoming(payload: dict[str, object]) -> None:
        sender = str(payload.get("sender") or "Контакт").strip()
        sender_id = int(payload.get("sender_id") or 0)
        username = str(payload.get("username") or "").strip()
        account = str(payload.get("account") or "").strip()
        text = str(payload.get("text") or "").strip()
        is_voice = bool(payload.get("is_voice"))
        transcribed = bool(payload.get("transcribed"))
        preview = text if len(text) <= 95 else (text[:92] + "...")
        acc_tag = f" ({account})" if account else ""
        icon = "🎤" if is_voice else "💬"
        away_active = is_ayugram_away_mode()
        if not ctx.args.overlay:
            safe_print(f"\n[bold cyan]{icon} {sender}{acc_tag}:[/bold cyan] {text}")
        wp = ctx.panel
        if wp is not None:
            wp.push_event("incoming", f"{icon} {sender}{acc_tag}: {text}", source="ayugram")
        if is_game_mode_active():
            kind_lbl = "ГС от " if (is_voice and transcribed) else ""
            record_game_event("telegram", f"{kind_lbl}{sender}: {preview}")
        ov = ctx.overlay
        voice_summary = ""
        if is_voice and transcribed and len(text) >= 140:
            voice_summary = ctx.agent.summarize_voice_message(sender, text)
        disp_text = voice_summary or preview
        if ov is not None:
            island_txt = (
                f"ГС от {sender}: {disp_text}"
                if (is_voice and transcribed)
                else f"{sender}: {disp_text}"
            )
            ov.show_island("done", island_txt, auto_hide_ms=11000 if is_voice else 9000)

        if away_active:
            contact_target = (f"@{username.lstrip('@')}" if username else "") or (str(sender_id) if sender_id else sender)
            sender_key = f"{account}:{sender_id or contact_target}"
            if text:
                def _flush_away_batch(latest_payload: dict[str, object], combined_text: str) -> None:
                    b_sender = str(latest_payload.get("sender") or sender).strip()
                    b_acc = str(latest_payload.get("account") or account).strip()
                    b_tag = f" ({b_acc})" if b_acc else ""
                    if not should_auto_reply_sender(sender_key, cooldown_sec=4.0, max_per_hour=50):
                        return
                    recent_msgs: list[dict[str, object]] = []
                    try:
                        chat_res = ayugram_read_chat(contact=contact_target, limit=10, account=b_acc)
                        if isinstance(chat_res, dict) and chat_res.get("status") == "ok":
                            recent_msgs = list(chat_res.get("messages") or [])
                    except Exception as exc:
                        log_event("WARN", f"ayugram_incoming_context: {exc}")
                    try:
                        reply_text = ctx.agent.generate_away_reply(
                            sender_name=b_sender,
                            incoming_text=combined_text,
                            recent_messages=recent_msgs,
                            away_reason=get_ayugram_away_reason(),
                        )
                        send_res = ayugram_send_message(
                            contact=contact_target,
                            text=reply_text,
                            account=b_acc,
                            confirmed=True,
                        )
                    except Exception as exc:
                        log_event("AWAY_REPLY_ERR", f"{b_sender}{b_tag}: {exc}")
                        return
                    if isinstance(send_res, dict) and send_res.get("status") == "sent":
                        record_away_reply(b_sender, b_acc, combined_text, reply_text)
                        log_event("AWAY_REPLY", f"{b_sender}{b_tag}: {reply_text[:120]}")
                        wp_now = ctx.panel
                        if wp_now is not None:
                            wp_now.push_event(
                                "assistant",
                                f"🤖 Автоответ → {b_sender}{b_tag}: {reply_text}",
                                source="ayugram",
                            )
                    else:
                        log_event("AWAY_REPLY_ERR", f"{b_sender}{b_tag}: {send_res}")

                enqueue_away_message(
                    sender_key=sender_key,
                    text=text,
                    payload=payload,
                    on_flush=_flush_away_batch,
                    delay_sec=2.8,
                )
            return

        if is_voice and is_ayugram_vip_voice() and not is_game_mode_active() and ctx.speaker.enabled and not ctx.speaker.is_speaking:
            if transcribed and voice_summary:
                spoken = f"Голосовое от {sender}, вкратце: {voice_summary}"
            elif transcribed:
                spoken = f"Голосовое от {sender}: {preview}"
            else:
                spoken = f"Голосовое или кружок от {sender}"
            ctx.speaker.speak(spoken)
            try:
                if ctx.voice is not None:
                    ctx.voice.open_dialog_window()
            except Exception:
                pass

    def on_ayugram_cameo(payload: dict[str, object]) -> None:
        account = str(payload.get("account") or "").strip()
        chat_id = int(payload.get("chat_id") or 0)
        peer_name = str(payload.get("peer_name") or "Собеседник").strip()
        is_group = bool(payload.get("is_group"))
        msg_id = int(payload.get("message_id") or 0)
        trigger_text = str(payload.get("text") or "").strip()
        recent_msgs = list(payload.get("recent_messages") or []) if isinstance(payload.get("recent_messages"), list) else []
        acc_tag = f" ({account})" if account else ""
        try:
            reply_text = ctx.agent.generate_cameo_reply(
                peer_name=peer_name,
                trigger_text=trigger_text,
                recent_messages=recent_msgs,
                is_group=is_group,
            )
            send_res = ayugram_send_cameo_quote(
                account=account,
                chat_id=chat_id,
                text=reply_text,
                reply_to_msg_id=msg_id,
            )
        except Exception as exc:
            log_event("CAMEO_REPLY_ERR", f"{peer_name}{acc_tag}: {exc}")
            return
        finally:
            clear_ayugram_cameo_in_flight(account, chat_id)

        if isinstance(send_res, dict) and send_res.get("status") == "sent":
            log_event("CAMEO_REPLY", f"{peer_name}{acc_tag}: {reply_text[:120]}")
            if not ctx.args.overlay:
                safe_print(f"\n[bold cyan]💬 Цитата Пятницы → {peer_name}{acc_tag}:[/bold cyan] {reply_text}")
            wp_now = ctx.panel
            if wp_now is not None:
                wp_now.push_event(
                    "assistant",
                    f"💬 Цитата Пятницы → {peer_name}{acc_tag}: {reply_text}",
                    source="ayugram",
                )
            ov_now = ctx.overlay
            if ov_now is not None:
                ov_now.show_island("done", f"Пятница ответила в чате с {peer_name}", auto_hide_ms=5000)
        else:
            log_event("CAMEO_REPLY_ERR", f"{peer_name}{acc_tag}: {send_res}")

    def on_game_mode_change(active: bool, app_name: str) -> None:
        ov = ctx.overlay
        wp = ctx.panel
        if active:
            if ov is not None:
                ov.show_island("done", f"🎮 Игровой режим: {app_name} (браузер тише)", auto_hide_ms=4200)
            return
        report = pop_game_session_report()
        events = (report or {}).get("events") or []
        if events:
            lines = [str(ev.get("summary") or "").strip() for ev in events if str(ev.get("summary") or "").strip()]
            summary_txt = "Пока играл: " + "; ".join(lines[:4])
            if len(lines) > 4:
                summary_txt += f" (и ещё {len(lines) - 4})"
            if not ctx.args.overlay:
                safe_print(f"\n[bold cyan]🎮 {summary_txt}[/bold cyan]")
            if wp is not None:
                wp.push_event("incoming", f"🎮 {summary_txt}", source="game")
            if ov is not None:
                ov.show_island("done", summary_txt, auto_hide_ms=9000)
            if ctx.speaker.enabled and not ctx.speaker.is_speaking:
                ctx.speaker.speak(summary_txt)
        elif ov is not None:
            ov.show_island("done", "🎮 Игровой режим выключен", auto_hide_ms=2600)

    def on_battery_low(pct: int) -> None:
        msg = f"Батарея {pct}% — подключи зарядку"
        if not ctx.args.overlay:
            safe_print(f"\n[bold red]🔋 {msg}[/bold red]")
        wp = ctx.panel
        if wp is not None:
            wp.push_event("system", f"🔋 {msg}", source="battery")
        ov = ctx.overlay
        if ov is not None:
            ov.show_island("error", msg, auto_hide_ms=8000)
        if ctx.speaker.enabled and not is_game_mode_active() and not ctx.speaker.is_speaking:
            ctx.speaker.speak(f"Заряд батареи {pct} процентов, подключи зарядку.")

    def on_phone_incoming(payload: dict[str, object]) -> None:
        kind = str(payload.get("kind") or "")
        if kind == "file":
            fname = str(payload.get("filename") or "файл")
            msg = f"С телефона получен файл: {fname}"
        elif kind == "url":
            msg = f"С телефона открыта ссылка: {str(payload.get('url') or '')[:60]}"
        elif kind == "clipboard":
            msg = "С телефона обновлён буфер обмена ПК"
        elif kind == "voice_cmd":
            msg = f"📱 С телефона: {str(payload.get('text') or '')[:60]}"
        else:
            return
        if not ctx.args.overlay:
            safe_print(f"\n[bold cyan]📱 {msg}[/bold cyan]")
        wp = ctx.panel
        if wp is not None:
            wp.push_event("incoming", f"📱 {msg}", source="phone")
        ov = ctx.overlay
        if ov is not None:
            ov.show_island("done", msg, auto_hide_ms=5200)

    def on_tg_call_event(kind: str, txt: str) -> None:
        wp = ctx.panel
        if wp is not None:
            wp.push_event(kind, txt, source="tg_call")

    def on_tg_mission_done(report: dict[str, Any]) -> None:
        contact = str(report.get("contact") or "Контакт")
        summary = str(report.get("summary") or "").strip()
        if not summary:
            return
        wp = ctx.panel
        if wp is not None:
            wp.push_event("assistant", f"[Итог звонка: {contact}]\n{summary}", source="tg_call")
        ov = ctx.overlay
        if ov is not None:
            ov.show_toast(f"Звонок {contact}: {summary[:140]}", 0)

    def on_power_countdown(action: str | None, remaining_sec: int) -> None:
        ov = ctx.overlay
        if ov is None or not action or remaining_sec <= 0:
            return
        lbl = "Перезагрузка" if action == "restart" else "Выключение ПК"
        ov.show_island(
            "warning",
            f"{lbl} через {remaining_sec} с • «отмена» или клик",
            auto_hide_ms=0,
        )

    def on_region_hotkey() -> None:
        def _worker() -> None:
            res = capture_screen_region_interactive()
            if not res or not res.get("bytes"):
                return
            ctx.store_pending_region_image(bytes(res["bytes"]))
            ov = ctx.overlay
            if ov is not None:
                ov.show_island("listening", "Область захвачена • Говори вопрос...", auto_hide_ms=22000)
            vl_cur = ctx.voice
            if vl_cur is not None:
                vl_cur.trigger_hotkey()

        submit_bg("region-hotkey", _worker)

    def on_scene_save_hotkey() -> None:
        if not is_plugin_enabled("desktop_scenes"):
            return

        def _worker() -> None:
            from friday.voice.audio_utils import _play_chime_async

            ov = ctx.overlay
            if ov is not None:
                ov.show_island("acting", "Сохраняю рабочий стол...", auto_hide_ms=0)
            res = save_desktop_scene("quicksave")
            _play_chime_async("confirm")
            if ov is not None:
                ov.show_island(
                    "done" if res.get("ok") else "error",
                    str(res.get("message") or res.get("error") or "Сцена сохранена."),
                    auto_hide_ms=4200,
                )

        submit_bg("scene-save", _worker)

    def on_scene_load_hotkey() -> None:
        if not is_plugin_enabled("desktop_scenes"):
            return

        def _worker() -> None:
            from friday.voice.audio_utils import _play_chime_async

            ov = ctx.overlay
            if ov is not None:
                ov.show_island("acting", "Восстанавливаю сцену...", auto_hide_ms=0)
            res = restore_desktop_scene("quicksave")
            _play_chime_async("confirm" if res.get("ok") else "done")
            if ov is not None:
                ov.show_island(
                    "done" if res.get("ok") else "error",
                    str(res.get("message") or res.get("error") or "Сцена восстановлена."),
                    auto_hide_ms=4500,
                )

        submit_bg("scene-load", _worker)

    return {
        "on_bridge_status": on_bridge_status,
        "on_spicetify_status": on_spicetify_status,
        "on_timer_notify": on_timer_notify,
        "on_ayugram_incoming": on_ayugram_incoming,
        "on_ayugram_cameo": on_ayugram_cameo,
        "on_game_mode_change": on_game_mode_change,
        "on_battery_low": on_battery_low,
        "on_phone_incoming": on_phone_incoming,
        "on_tg_call_event": on_tg_call_event,
        "on_tg_mission_done": on_tg_mission_done,
        "on_power_countdown": on_power_countdown,
        "on_region_hotkey": on_region_hotkey,
        "on_scene_save_hotkey": on_scene_save_hotkey,
        "on_scene_load_hotkey": on_scene_load_hotkey,
    }
