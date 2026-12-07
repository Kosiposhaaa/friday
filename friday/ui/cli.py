"""Rich interactive console interface for Friday."""

from __future__ import annotations

import json
import threading
import time
import webbrowser
from typing import Any

import win32gui
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from friday.tools.win32_utils import load_win32_dll

from friday.config import (
    FALLBACK_MODELS,
    get_assistant_name,
    get_deepgram_api_key,
    get_fish_audio_model,
    get_max_steps,
    get_proxy_url,
    get_raw_voice_api_key,
    get_tts_engine,
    get_tts_voice,
    is_tts_ai_fx_enabled,
    is_tts_enabled,
    is_wake_word_enabled,
    save_api_key,
    save_deepgram_api_key,
    save_max_steps,
    save_mic_device,
    save_model_name,
    save_net_mode,
    save_proxy_url,
    save_voice_api_key,
    save_wake_word_enabled,
)
from friday.core.agent import FridayAgent
from friday.core.memory import load_memories
from friday.network import check_proxy_connection, reload_all_network_clients
from friday.tools.browser_bridge import BRIDGE_PORT, is_bridge_connected
from friday.tools.google_workspace import google_auth_status, google_connect_interactive
from friday.tools.spicetify_bridge import is_spicetify_connected
from friday.tools.ui_inspector import scan_active_window_ui
from friday.tools.windows_manager import (
    list_open_windows,
    register_own_hwnd,
    start_focus_tracker,
)
from friday.voice.listener import get_active_mic_label, list_input_devices

console = Console()
_PRINT_LOCK = threading.Lock()


def safe_print(*args: Any, **kwargs: Any) -> None:
    """Thread-safe console printing."""
    with _PRINT_LOCK:
        console.print(*args, **kwargs)


def log_tool_step(
    tool_name: str,
    args: dict[str, Any],
    result: dict[str, Any],
    elapsed_ms: float,
) -> None:
    """Print live execution timing and brief result for each tool call."""
    args_str = json.dumps(args, ensure_ascii=False)
    if len(args_str) > 90:
        args_str = args_str[:87] + "..."

    if "error" in result:
        status_tag = f"[red]ERR[/red]: {result['error']}"
    elif "scan_ms" in result:
        status_tag = (
            f"[green]{result.get('total_found', 0)} элементов[/green] "
            f"(UIA {result['scan_ms']} мс, узлов: {result.get('visited_nodes', 0)})"
        )
    elif "status" in result:
        target_win = result.get("window_title") or result.get("title")
        win_note = f" ({str(target_win)[:28]})" if target_win else ""
        ui_info = result.get("ui")
        ui_note = ""
        if isinstance(ui_info, dict) and "total_found" in ui_info:
            ui_note = f" + UI {ui_info['total_found']} эл. ({ui_info.get('scan_ms', 0)} мс)"
        page_info = result.get("page")
        if isinstance(page_info, dict) and "total_elements" in page_info:
            ui_note += f" + DOM {page_info['total_elements']} эл."
        status_tag = f"[green]{result['status']}{win_note}{ui_note}[/green]"
    elif "count" in result:
        status_tag = f"[green]{result['count']} окон[/green]"
    else:
        status_tag = "[green]ok[/green]"

    safe_print(
        f"  [dim]• {tool_name}({args_str})[/dim] → {status_tag} [cyan][{elapsed_ms:.1f} мс][/cyan]"
    )


def _print_windows() -> None:
    t0 = time.perf_counter()
    windows = list_open_windows()
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    table = Table(title=f"Открытые окна ({len(windows)}) за {elapsed_ms} мс")
    table.add_column("#", style="dim", width=4)
    table.add_column("Процесс", style="cyan", width=22)
    table.add_column("Заголовок", style="white")
    table.add_column("Статус", style="green", width=12)

    for idx, win in enumerate(windows[:25], start=1):
        state = "активно" if win["is_active"] else ("свёрнуто" if win["is_minimized"] else "открыто")
        table.add_row(str(idx), win["process_name"], win["title"][:70], state)

    safe_print(table)


def _print_scan() -> None:
    safe_print("[yellow]Переключись на нужное окно — сканирую UI-дерево через 2 секунды...[/yellow]")
    time.sleep(2.0)
    res = scan_active_window_ui()
    if "error" in res:
        safe_print(f"[red]{res['error']}[/red]")
        return

    safe_print(
        f"[bold green]Окно:[/bold green] {res['window_title']} | "
        f"[cyan]{res['total_found']} элементов[/cyan] за [bold]{res['scan_ms']} мс[/bold] "
        f"(просмотрено узлов: {res['visited_nodes']})"
    )
    if res.get("elements_text"):
        safe_print(res["elements_text"])
    if res.get("hint"):
        safe_print(f"[yellow]{res['hint']}[/yellow]")


def _print_proxy_status() -> None:
    res = check_proxy_connection(test_google=True)
    if not res.get("enabled"):
        safe_print("[yellow]Прокси выключен (прямое соединение).[/yellow]")
        return

    proxy_url = res["proxy_url"]
    if not res.get("port_open"):
        safe_print(f"[red]Прокси {proxy_url} не отвечает:[/red] {res.get('error')}")
        return

    if res.get("google_reachable"):
        safe_print(
            f"[green]Прокси {proxy_url} работает![/green] "
            f"TCP: {res['tcp_ms']} мс • Gemini API: HTTP {res['http_status']} за [bold]{res['google_ms']} мс[/bold]"
        )
    else:
        safe_print(
            f"[yellow]Порт {proxy_url} открыт ({res['tcp_ms']} мс), но до Gemini не достучались:[/yellow] "
            f"{res.get('error')}"
        )


def _print_mics(current_device: int | None = None) -> None:
    try:
        devices = list_input_devices()
    except Exception as exc:
        safe_print(f"[red]Не удалось получить список микрофонов: {exc}[/red]")
        return

    if not devices:
        safe_print("[yellow]Микрофоны не найдены.[/yellow]")
        return

    table = Table(title="Доступные микрофоны")
    table.add_column("ID", style="cyan", width=5)
    table.add_column("Устройство", style="white")
    table.add_column("Каналы", style="dim", width=8)
    table.add_column("Статус", style="green", width=18)

    for dev in devices:
        tags: list[str] = []
        if dev["is_default"]:
            tags.append("система")
        if current_device is not None and dev["index"] == current_device:
            tags.append("выбран")
        elif current_device is None and dev["is_default"]:
            tags.append("активен")
        table.add_row(
            str(dev["index"]),
            dev["name"],
            str(dev["channels"]),
            ", ".join(tags),
        )
    safe_print(table)
    safe_print("[dim]Выбрать: /mic <ID> или /mic default[/dim]")


def print_banner(
    agent: FridayAgent,
    hotkey_enabled: bool = True,
    voice_listener: Any = None,
) -> None:
    """Display startup banner and quick commands."""
    key_status = (
        f"[green]настроен ({agent.model})[/green]"
        if agent.has_api_key
        else "[yellow]НЕ ЗАДАН[/yellow] — вставь `/key ВАШ_КЛЮЧ` (взять: https://aistudio.google.com/apikey)"
    )
    proxy_url = get_proxy_url()
    proxy_status = (
        f"[green]{proxy_url}[/green]"
        if proxy_url
        else "[yellow]прямое соединение (выключен)[/yellow]"
    )

    asst = get_assistant_name()
    wake_on = (
        voice_listener.wake_enabled
        if voice_listener is not None
        else is_wake_word_enabled()
    )
    hk_tag = "Alt+V + " if hotkey_enabled else ""
    voice_status = (
        f"[green]{hk_tag}имя «{asst}» активны[/green]"
        if wake_on
        else (f"[cyan]Alt+V активен[/cyan] [dim](имя «{asst}» выкл.)[/dim]" if hotkey_enabled else "[dim]выключен[/dim]")
    )
    mic_label = get_active_mic_label(
        voice_listener.device if voice_listener is not None else None
    )
    bridge_status = (
        "[green]подключён[/green]"
        if is_bridge_connected()
        else f"[yellow]ожидает расширение[/yellow] [dim](:{BRIDGE_PORT})[/dim]"
    )
    sp_status = "[green]Spicetify ✓[/green]" if is_spicetify_connected() else "[dim]ожидает[/dim]"

    eng = get_tts_engine()
    if not is_tts_enabled():
        tts_label = "[dim]озвучка выкл.[/dim]"
    elif eng == "fish":
        tts_label = f"[green]Fish Audio ({get_fish_audio_model()})[/green]"
    elif eng == "gemini":
        vk = " [dim](отд. ключ)[/dim]" if get_raw_voice_api_key() else ""
        tts_label = f"[green]Gemini Live ({get_tts_voice()})[/green]{vk}"
    else:
        raw_v = get_tts_voice().strip()
        short_v = raw_v.split("-")[-1] if raw_v.startswith("ru-RU-") else "SvetlanaNeural"
        fx_tag = " + FX" if is_tts_ai_fx_enabled() else ""
        tts_label = f"[green]Edge-TTS ({short_v}{fx_tag})[/green]"

    dg_tag = " • Deepgram Nova-3 ✓" if get_deepgram_api_key() else ""

    info = (
        f"[bold cyan]{asst} v0.3[/bold cyan] — быстрая AI-помощница для Windows (Win32 + UIA + Мосты)\n"
        f"Мозг: {key_status} • Прокси: {proxy_status}\n"
        f"Микрофон: {voice_status} • [dim]{mic_label}[/dim]\n"
        f"Голос {asst}: {tts_label}{dg_tag} • Браузер: {bridge_status} • Spotify: {sp_status}\n\n"
        "[dim]Команды:[/dim] [bold]/windows[/bold] • [bold]/scan[/bold] • [bold]/memory[/bold] • "
        "[bold]/google[/bold] • [bold]/settings[/bold] • [bold]/wake [on|off][/bold] • [bold]/mic [ID][/bold] • "
        "[bold]/model [имя][/bold] • [bold]/proxy [адрес|off][/bold] • "
        "[bold]/deepgramkey <ключ>[/bold] • [bold]/key <ключ>[/bold] • [bold]/voicekey <ключ>[/bold] • [bold]/clear[/bold] • [bold]/exit[/bold]"
    )
    safe_print(Panel(info, border_style="blue"))


def run_cli_loop(
    agent: FridayAgent,
    on_exit: Any = None,
    hotkey_enabled: bool = True,
    voice_listener: Any = None,
    speaker: Any = None,
    on_step: Any = None,
    on_feed: Any = None,
    on_banner_ready: Any = None,
) -> None:
    """Interactive terminal prompt loop."""
    try:
        kernel32 = load_win32_dll("kernel32")
        kernel32.SetConsoleTitleW(get_assistant_name())
        console_hwnd = int(kernel32.GetConsoleWindow() or 0)
        if console_hwnd:
            register_own_hwnd(console_hwnd)
    except Exception:
        pass
    start_focus_tracker()

    # Wait briefly for browser/Spicetify extensions to finish their initial WS handshake
    for _ in range(10):
        if is_bridge_connected():
            break
        time.sleep(0.1)

    print_banner(agent, hotkey_enabled=hotkey_enabled, voice_listener=voice_listener)
    if on_banner_ready:
        try:
            on_banner_ready()
        except Exception:
            pass

    try:
        while True:
            try:
                user_input = input("\nТы > ").strip()
            except (EOFError, KeyboardInterrupt):
                safe_print("\n[dim]Выход...[/dim]")
                break

            try:
                fg_after_input = win32gui.GetForegroundWindow()
                if fg_after_input:
                    register_own_hwnd(fg_after_input)
            except Exception:
                pass

            if not user_input:
                continue

            low = user_input.lower()
            if low in {"/exit", "/quit", "выход"}:
                safe_print("[dim]До связи![/dim]")
                break
            if low == "/windows":
                _print_windows()
                continue
            if low == "/bridge":
                if is_bridge_connected():
                    safe_print(f"[green]✓ Браузерный мост подключён (ws://127.0.0.1:{BRIDGE_PORT})[/green]")
                else:
                    safe_print(
                        f"[yellow]Мост пока не подключён (ws://127.0.0.1:{BRIDGE_PORT}).[/yellow] "
                        f"Проверь в brave://extensions, что расширение {get_assistant_name()} Browser Bridge включено и обновлено."
                    )
                continue
            if low == "/scan":
                _print_scan()
                continue
            if low == "/clear":
                agent.reset()
                safe_print("[green]Память диалога очищена.[/green]")
                continue
            if low == "/settings":
                url = "http://127.0.0.1:18766"
                webbrowser.open(url)
                safe_print(f"[green]Открыта панель настроек:[/green] {url}")
                continue
            if low == "/google":
                st = google_auth_status()
                if st.get("authenticated"):
                    safe_print(f"[green]✓ {st['message']}[/green]")
                elif not st.get("has_credentials"):
                    safe_print(f"[yellow]{st['message']}[/yellow]")
                else:
                    safe_print("[cyan]Открываю браузер для одноразового входа в Google...[/cyan]")
                    try:
                        res = google_connect_interactive()
                        safe_print(f"[green]{res.get('message', 'Готово!')}[/green]")
                    except Exception as exc:
                        safe_print(f"[red]Ошибка входа в Google: {exc}[/red]")
                continue
            if low == "/memory":
                mem = load_memories()
                asst_name = get_assistant_name()
                if not mem:
                    safe_print(f"[dim]Память пуста. Скажи {asst_name}: «запомни, что ...».[/dim]")
                else:
                    table = Table(title=f"Память {asst_name} ({len(mem)})")
                    table.add_column("Ключ", style="cyan", width=20)
                    table.add_column("Факт", style="white")
                    for k, v in mem.items():
                        table.add_row(k, v)
                    safe_print(table)
                continue
            if low == "/wake" or low.startswith("/wake "):
                parts = user_input.split(maxsplit=1)
                asst_name = get_assistant_name()
                if len(parts) < 2 or not parts[1].strip():
                    cur = voice_listener.wake_enabled if voice_listener else is_wake_word_enabled()
                    safe_print(
                        f"[cyan]Ожидание слова «{asst_name}»:[/cyan] {'[green]включено[/green]' if cur else '[yellow]выключено[/yellow]'} "
                        "[dim](переключить: /wake on или /wake off; Alt+V работает всегда)[/dim]"
                    )
                    continue
                arg = parts[1].strip().lower()
                if arg in {"on", "1", "true", "вкл", "да"}:
                    enabled = save_wake_word_enabled(True)
                elif arg in {"off", "0", "false", "выкл", "нет"}:
                    enabled = save_wake_word_enabled(False)
                else:
                    safe_print("[yellow]Формат: /wake on или /wake off[/yellow]")
                    continue
                if voice_listener is not None:
                    voice_listener.set_wake_enabled(enabled)
                safe_print(
                    f"[green]Ожидание слова «{asst_name}» {'включено' if enabled else 'выключено'}.[/green]"
                )
                continue
            if low == "/mic" or low.startswith("/mic "):
                parts = user_input.split(maxsplit=1)
                cur_dev = voice_listener.device if voice_listener is not None else None
                if len(parts) < 2 or not parts[1].strip():
                    _print_mics(cur_dev)
                    continue
                arg = parts[1].strip().lower()
                if arg in {"default", "auto", "система"}:
                    new_dev: int | None = None
                else:
                    try:
                        new_dev = int(arg)
                    except ValueError:
                        safe_print("[yellow]Формат: /mic <ID> или /mic default[/yellow]")
                        continue
                save_mic_device(new_dev)
                if voice_listener is not None:
                    ok = voice_listener.restart_stream(new_dev)
                    if ok:
                        safe_print(f"[green]Микрофон переключён: {get_active_mic_label(new_dev)}[/green]")
                else:
                    safe_print(f"[green]ID микрофона сохранён: {new_dev}[/green]")
                continue
            if low == "/steps" or low.startswith("/steps "):
                parts = user_input.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    safe_print(
                        f"[cyan]Лимит шагов за запрос:[/cyan] [bold]{get_max_steps()}[/bold] "
                        "[dim](изменить: /steps 50, диапазон 5..100)[/dim]"
                    )
                    continue
                try:
                    new_steps = save_max_steps(int(parts[1].strip()))
                    safe_print(f"[green]Лимит шагов обновлён и сохранён в .env: {new_steps}[/green]")
                except ValueError:
                    safe_print("[yellow]Укажи целое число от 5 до 100, например: /steps 50[/yellow]")
                continue
            if low == "/model" or low.startswith("/model "):
                parts = user_input.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    safe_print(
                        f"[cyan]Текущая модель:[/cyan] [bold]{agent.model}[/bold]\n"
                        f"[dim]Доступный авто-резерв: {', '.join(FALLBACK_MODELS)}[/dim]\n"
                        "[dim]Сменить: /model gemini-3.5-flash-lite[/dim]"
                    )
                    continue
                chosen = save_model_name(parts[1].strip())
                agent.set_model(chosen)
                safe_print(f"[green]Модель переключена и сохранена в .env: {chosen}[/green]")
                continue
            if low == "/proxy" or low.startswith("/proxy "):
                parts = user_input.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    _print_proxy_status()
                    continue
                arg = parts[1].strip()
                if arg.lower() in {"auto", "direct"}:
                    save_net_mode(arg.lower())
                    saved = ""
                else:
                    saved = save_proxy_url(arg)
                    save_net_mode("proxy" if saved else "direct")
                reload_all_network_clients()
                agent.reload_network()
                if speaker is not None:
                    speaker.reload_client()
                if saved:
                    safe_print(f"[green]Прокси обновлён и применён ко всем клиентам: {saved}[/green]")
                    _print_proxy_status()
                else:
                    safe_print(f"[yellow]Режим сети: {arg.lower() if arg.lower() in {'auto', 'direct'} else 'direct'}.[/yellow]")
                continue
            if low.startswith("/voicekey"):
                parts = user_input.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    has_vk = bool(get_raw_voice_api_key())
                    safe_print(
                        f"[cyan]Отдельный ключ для голоса:[/cyan] "
                        f"{'[green]задан[/green]' if has_vk else '[dim]не задан (используется основной)[/dim]'}\n"
                        "[dim]Задать: /voicekey ВАШ_GEMINI_API_KEY[/dim]"
                    )
                    continue
                new_vkey = parts[1].strip()
                save_voice_api_key(new_vkey)
                agent.set_voice_api_key(new_vkey)
                if speaker is not None:
                    speaker.reload_client()
                    if speaker.enabled:
                        speaker.warm_fillers_async()
                safe_print(f"[green]GEMINI_VOICE_API_KEY сохранён в .env и применён для голоса {get_assistant_name()}![/green]")
                continue
            if low.startswith("/deepgramkey"):
                parts = user_input.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    has_dg = bool(get_deepgram_api_key())
                    safe_print(
                        f"[cyan]Deepgram Nova-3 ключ:[/cyan] "
                        f"{'[green]задан[/green]' if has_dg else '[dim]не задан (https://console.deepgram.com)[/dim]'}\n"
                        "[dim]Задать: /deepgramkey ВАШ_DEEPGRAM_КЛЮЧ[/dim]"
                    )
                    continue
                save_deepgram_api_key(parts[1].strip())
                safe_print("[green]✓ DEEPGRAM_API_KEY сохранён в .env — Nova-3 активна![/green]")
                continue
            if low.startswith("/key"):
                parts = user_input.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    safe_print("[yellow]Формат: /key ВАШ_GEMINI_API_KEY[/yellow]")
                    continue
                new_key = parts[1].strip()
                save_api_key(new_key)
                agent.set_api_key(new_key)
                if speaker is not None:
                    speaker.reload_client()
                safe_print("[green]GEMINI_API_KEY сохранён в .env и активирован![/green]")
                continue

            if on_feed:
                try:
                    on_feed("user", user_input, source="cli")
                except Exception:
                    pass
            t0 = time.perf_counter()
            step_handler = on_step if on_step is not None else log_tool_step
            try:
                reply = agent.ask(user_input, on_step=step_handler)
            except Exception as exc:
                safe_print(f"[red]Ошибка Gemini API: {exc}[/red]")
                if on_feed:
                    try:
                        on_feed("system", f"Ошибка: {exc}", source="cli")
                    except Exception:
                        pass
                continue

            total_ms = round((time.perf_counter() - t0) * 1000, 1)
            safe_print(f"[bold green]{get_assistant_name()} ({total_ms} мс) >[/bold green] {reply}")
            if on_feed and (reply or "").strip():
                try:
                    on_feed("assistant", reply, source="cli", elapsed_ms=total_ms)
                except Exception:
                    pass
    finally:
        if on_exit:
            on_exit()
