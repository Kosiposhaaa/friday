"""Entry point for Friday AI Assistant."""

from __future__ import annotations

import argparse
import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

import threading
import time

from friday.core.agent import FridayAgent
from friday.core.bg_pool import shutdown_bg_pool
from friday.core.confirm_gate import set_confirm_ui_callbacks
from friday.core.external_plugins import discover_external_plugins
from friday.core.macro_recorder import cancel_macro_recording
from friday.core.plugin_manager import get_plugin_manager
from friday.core.recall import start_recall_watcher, stop_recall_watcher
from friday.core.scheduler import start_cron_scheduler, stop_cron_scheduler
from friday.core.storage_utils import migrate_legacy_root_data
from friday.core.subagents import configure_subagents, stop_subagents
from friday.logger import log_event
from friday.network import warm_api_connections_async
from friday.runtime import (
    RuntimeContext,
    build_bridge_callbacks,
    build_event_handlers,
    build_voice_turn_callbacks,
    subscribe_runtime_bus_handlers,
)
from friday.tools.app_watcher import set_battery_low_callback, start_app_watcher, stop_app_watcher
from friday.tools.ayugram_bridge import (
    set_ayugram_cameo_callback,
    set_ayugram_incoming_callback,
    start_ayugram_bridge,
    stop_ayugram_bridge,
)
from friday.tools.browser_bridge import start_browser_bridge, stop_browser_bridge
from friday.tools.clipboard_guard import start_clipboard_guard, stop_clipboard_guard
from friday.tools.dev_and_timers import set_timer_notify_callback
from friday.tools.mcp_hub import start_mcp_hub, stop_mcp_hub
from friday.tools.pc_controls import cancel_pending_power_action, set_power_countdown_callback
from friday.tools.spicetify_bridge import start_spicetify_bridge, stop_spicetify_bridge
from friday.tools.telegram_bot import set_phone_incoming_callback, start_telegram_bot, stop_telegram_bot
from friday.tools.tg_call import set_tg_call_mission_callback, start_tg_call_bridge, stop_tg_call_bridge
from friday.ui.cli import run_cli_loop, safe_print
from friday.ui.overlay import FridayOverlay
from friday.ui.tray import TarsTrayIcon
from friday.ui.web_panel import WebControlPanel
from friday.voice.audio_devices import AudioDeviceWatcher
from friday.voice.listener import VoiceListener
from friday.voice.speaker import TarsSpeaker


def main() -> int:
    parser = argparse.ArgumentParser(description="Пятница — быстрый AI-ассистент для Windows")
    parser.add_argument(
        "--overlay",
        action="store_true",
        help="Запустить только фоновый хоткей-оверлей (Alt+J / Alt+V) без консоли",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Тихий автозапуск в системный трей без открытия консоли и окна настроек",
    )
    parser.add_argument(
        "--open-panel",
        action="store_true",
        help="Открыть окно Пятницы сразу после запуска",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="Проверить работу Win32, UIA, схем инструментов, прокси, голоса и Tkinter без API-ключа",
    )
    args = parser.parse_args()
    if args.minimized:
        args.overlay = True
    migrate_legacy_root_data()
    if args.selftest:
        from friday.selftest import run_selftest

        return run_selftest()

    warm_api_connections_async()
    agent = FridayAgent()
    log_cb = None if args.overlay else safe_print
    ctx = RuntimeContext(args=args, agent=agent, log_cb=log_cb)

    voice_cb = build_voice_turn_callbacks(ctx)
    bridge_cb = build_bridge_callbacks(ctx)
    event_cb = build_event_handlers(ctx)

    speaker = TarsSpeaker(
        on_speaking_change=voice_cb["on_speaking_change"],
        on_audio_level=voice_cb["on_audio_level"],
    )
    ctx.speaker = speaker

    set_timer_notify_callback(bridge_cb["on_timer_notify"])
    set_ayugram_incoming_callback(bridge_cb["on_ayugram_incoming"])
    set_ayugram_cameo_callback(bridge_cb["on_ayugram_cameo"])
    set_phone_incoming_callback(bridge_cb["on_phone_incoming"])
    set_battery_low_callback(bridge_cb["on_battery_low"])
    set_tg_call_mission_callback(bridge_cb["on_tg_mission_done"])
    set_power_countdown_callback(bridge_cb["on_power_countdown"])

    voice_listener = VoiceListener(
        on_utterance=voice_cb["on_voice_utterance"],
        on_direct_text=voice_cb["on_voice_direct_text"],
        on_status=voice_cb["on_voice_status"],
        on_log=log_cb,
        speaker=speaker,
        on_cancel=voice_cb["on_cancel_command"],
        on_dictation=voice_cb["on_dictation_utterance"],
        on_audio_level=voice_cb["on_audio_level"],
        is_task_active=ctx.task_active.is_set,
    )
    ctx.voice_holder["voice"] = voice_listener

    overlay = FridayOverlay(
        agent=agent,
        on_log=log_cb,
        on_step=voice_cb["step_cb"],
        on_voice_hotkey=voice_listener.trigger_hotkey,
        speaker=speaker,
        on_island_click=voice_cb["on_island_click"],
        on_dictation_hotkey=voice_listener.trigger_dictation_hotkey,
        on_region_hotkey=bridge_cb["on_region_hotkey"],
        on_scene_save_hotkey=bridge_cb["on_scene_save_hotkey"],
        on_scene_load_hotkey=bridge_cb["on_scene_load_hotkey"],
    )
    ctx.overlay_holder["overlay"] = overlay

    web_panel = WebControlPanel(
        agent=agent,
        voice=voice_listener,
        speaker=speaker,
        on_step=voice_cb["step_cb"],
        overlay=overlay,
        on_task_start=voice_cb["on_web_task_start"],
        on_task_end=voice_cb["on_web_task_end"],
    )
    ctx.panel_holder["panel"] = web_panel
    web_panel.start()
    if args.open_panel and not args.minimized:
        threading.Thread(target=web_panel.open_in_browser, daemon=True, name="open-panel").start()

    set_confirm_ui_callbacks(on_open=event_cb["on_confirm_open"], on_clear=event_cb["on_confirm_clear"])
    bus_unsubs = subscribe_runtime_bus_handlers(ctx)
    agent.set_on_skill_learned(event_cb["on_skill_learned"])

    def _start_cron_and_subagents() -> None:
        start_cron_scheduler(
            agent_runner=lambda prompt: agent.ask(prompt, on_step=voice_cb["step_cb"]),
            on_deliver=event_cb["on_cron_deliver"],
        )
        configure_subagents(
            worker_factory=lambda _task, key_offset: FridayAgent(persist_history=False, key_offset=key_offset),
            on_deliver=event_cb["on_subagent_deliver"],
        )

    def _stop_cron_and_subagents() -> None:
        stop_cron_scheduler()
        stop_subagents()

    pm = get_plugin_manager()
    pm.register_lifecycle(
        "browser_bridge",
        start=lambda: start_browser_bridge(on_status_change=bridge_cb["on_bridge_status"]),
        stop=stop_browser_bridge,
    )
    pm.register_lifecycle(
        "spicetify",
        start=lambda: start_spicetify_bridge(on_status_change=bridge_cb["on_spicetify_status"]),
        stop=stop_spicetify_bridge,
    )
    pm.register_lifecycle("ayugram", start=start_ayugram_bridge, stop=stop_ayugram_bridge)
    pm.register_lifecycle("mcp_hub", start=start_mcp_hub, stop=stop_mcp_hub)
    pm.register_lifecycle(
        "app_watcher",
        start=lambda: start_app_watcher(on_change=bridge_cb["on_game_mode_change"]),
        stop=stop_app_watcher,
    )
    pm.register_lifecycle("local_recall", start=start_recall_watcher, stop=stop_recall_watcher)
    pm.register_lifecycle("clipboard_guard", start=start_clipboard_guard, stop=stop_clipboard_guard)
    pm.register_lifecycle("phone_bot", start=lambda: start_telegram_bot(agent), stop=stop_telegram_bot)
    pm.register_lifecycle(
        "tg_calls",
        start=lambda: start_tg_call_bridge(agent, speaker, on_event=bridge_cb["on_tg_call_event"]),
        stop=stop_tg_call_bridge,
    )
    pm.register_lifecycle("cron_subagents", start=_start_cron_and_subagents, stop=_stop_cron_and_subagents)
    pm.register_lifecycle("macro_recorder", stop=cancel_macro_recording)

    plugins_boot_done = threading.Event()

    def _boot_plugins_async() -> None:
        try:
            discover_external_plugins()
            pm.start_enabled_plugins()
        finally:
            plugins_boot_done.set()

    threading.Thread(target=_boot_plugins_async, name="tars-plugin-boot", daemon=True).start()

    shutdown_once = threading.Event()

    audio_watcher: AudioDeviceWatcher | None = None

    def _on_mic_autoswitched(dev_name: str, show_hint: bool) -> None:
        if show_hint:
            web_panel.push_event(
                "system",
                f"Переключилась на микрофон: {dev_name}. Если пользуешься настольным микрофоном — закрепи его в Настройках → Голос.",
                source="audio",
            )

    def _shutdown() -> None:
        if shutdown_once.is_set():
            return
        shutdown_once.set()
        if audio_watcher is not None:
            audio_watcher.stop()
        set_phone_incoming_callback(None)
        set_battery_low_callback(None)
        set_power_countdown_callback(None)
        cancel_pending_power_action(run_os_abort=False)
        set_timer_notify_callback(None)
        set_ayugram_incoming_callback(None)
        set_tg_call_mission_callback(None)
        set_confirm_ui_callbacks(None, None)
        for unsub in bus_unsubs:
            try:
                unsub()
            except Exception:
                pass

        web_panel.close_desktop_clients()
        speaker.stop()
        shutdown_bg_pool(wait=False)
        tray_icon.stop()
        overlay.stop()

        def _stop_plugins() -> None:
            plugins_boot_done.wait(timeout=0.35)
            pm.stop_all_plugins(timeout=0.9)

        stop_tasks = [
            _stop_plugins,
            web_panel.stop,
            voice_listener.stop,
        ]
        threads: list[threading.Thread] = []
        for idx, fn in enumerate(stop_tasks):
            th = threading.Thread(target=fn, name=f"shutdown-{idx}", daemon=True)
            th.start()
            threads.append(th)

        deadline = time.monotonic() + 1.2
        for th in threads:
            rem = max(0.01, deadline - time.monotonic())
            if rem <= 0.01:
                break
            th.join(timeout=rem)

        if args.overlay:
            os._exit(0)

    tray_icon = TarsTrayIcon(
        on_open_panel=web_panel.open_in_browser,
        on_exit=_shutdown,
        voice=voice_listener,
        speaker=speaker,
    )
    tray_icon.start()
    log_event("START", "Friday started", panel=web_panel.url)
    voice_listener.start()
    audio_watcher = AudioDeviceWatcher(voice=voice_listener, on_mic_switched=_on_mic_autoswitched)
    audio_watcher.start()

    if not args.overlay:
        safe_print(f"[dim]Панель настроек: {web_panel.url}  •  Иконка в системном трее активна[/dim]")
        cli_thread = threading.Thread(
            target=run_cli_loop,
            kwargs={
                "agent": agent,
                "on_exit": _shutdown,
                "hotkey_enabled": True,
                "voice_listener": voice_listener,
                "speaker": speaker,
                "on_step": voice_cb["step_cb"],
                "on_feed": lambda kind, text, **kw: web_panel.push_event(
                    kind,
                    text,
                    source=str(kw.get("source", "cli")),
                    meta={"elapsed_ms": kw["elapsed_ms"]} if "elapsed_ms" in kw else None,
                ),
                "on_banner_ready": ctx.banner_ready.set,
            },
            name="tars-cli",
            daemon=True,
        )
        cli_thread.start()

    try:
        overlay.start()
    except KeyboardInterrupt:
        _shutdown()
    finally:
        _shutdown()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
