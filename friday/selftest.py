"""Local self-test diagnostics for Friday (no live API key required)."""

from __future__ import annotations

import socket
import time
import tkinter as tk

import sounddevice as sd
import vosk
import win32con
import win32gui
from google import genai
from google.genai import types

from friday.config import VOSK_MODEL_DIR, get_assistant_name
from friday.core.agent import AGENT_TOOLS, FridayAgent
from friday.network import build_genai_http_options, check_proxy_connection
from friday.tools.win32_utils import to_windows_short_path
from friday.tools.browser_bridge import (
    BRIDGE_HOST,
    BRIDGE_PORT,
    start_browser_bridge,
    stop_browser_bridge,
)
from friday.tools.spicetify_bridge import (
    SPICETIFY_HOST,
    SPICETIFY_PORT,
    start_spicetify_bridge,
    stop_spicetify_bridge,
)
from friday.tools.system_tools import get_pc_status, run_powershell_safe
from friday.tools.ui_inspector import scan_active_window_ui
from friday.tools.windows_manager import list_open_windows
from friday.ui.web_panel import PANEL_HOST, PANEL_PORT, WebControlPanel
from friday.voice.listener import list_input_devices
from friday.voice.speaker import TarsSpeaker


def run_selftest() -> int:
    """Run local diagnostics without requiring an API key."""
    print(f"=== {get_assistant_name()} Self-Test ===")

    # 1. Open windows via Win32
    t0 = time.perf_counter()
    windows = list_open_windows()
    win_ms = round((time.perf_counter() - t0) * 1000, 2)
    print(f"[1/6] Win32 list_open_windows: OK ({len(windows)} windows in {win_ms} ms)")
    for w in windows[:5]:
        print(f"      - [{w['process_name']}] {w['title'][:65]}")

    # 2. UI Automation scan (no screenshots)
    probe_root: tk.Tk | None = None
    target_hwnd: int | None = None
    if not win32gui.GetForegroundWindow():
        probe_root = tk.Tk()
        probe_root.title("Пятница SelfTest Probe")
        probe_root.geometry("380x160+40+40")
        probe_root.update()
        wid = int(probe_root.winfo_id())
        target_hwnd = int(win32gui.GetAncestor(wid, win32con.GA_ROOT) or wid)
        probe_windows = list_open_windows()
        print(f"      (headless session detected; probe window seen: {len(probe_windows)})")

    try:
        scan_res = scan_active_window_ui(target_hwnd=target_hwnd)
    finally:
        if probe_root is not None:
            probe_root.destroy()

    if "error" in scan_res:
        print(f"[2/6] UIA scan_active_window_ui: FAIL ({scan_res['error']})")
        return 1

    print(
        f"[2/6] UIA scan_active_window_ui: OK "
        f"({scan_res['total_found']} elements in {scan_res['scan_ms']} ms, "
        f"visited={scan_res['visited_nodes']}, window='{scan_res['window_title'][:50]}')"
    )
    for line in (scan_res.get("elements_text") or "").splitlines()[:5]:
        print(f"      {line}")

    # 3. Google GenAI tool schema assembly
    agent = FridayAgent(api_key="SELFTEST_DUMMY_KEY")
    cfg = agent.build_config()
    dummy_client = genai.Client(
        api_key="SELFTEST_DUMMY_KEY",
        http_options=build_genai_http_options(),
    )
    decls = [
        types.FunctionDeclaration.from_callable(client=dummy_client, callable=fn)
        for fn in AGENT_TOOLS
    ]
    print(
        f"[3/6] Gemini tool config & schemas: OK "
        f"({len(cfg.tools or [])} tools, {len(decls)} schemas compiled)"
    )

    # 4. System tools & Tkinter overlay runtime
    pc = get_pc_status()
    guard = run_powershell_safe("Remove-Item C:\\definitely_not_real")
    root = tk.Tk()
    root.withdraw()
    root.update_idletasks()
    root.destroy()
    print(
        f"[4/6] System tools & Tkinter: OK "
        f"(CPU={pc['cpu_percent']}%, RAM={pc['ram_used_gb']}/{pc['ram_total_gb']} GB, "
        f"safety_guard={guard['status']})"
    )

    # 5. SOCKS5 Proxy layer
    proxy_res = check_proxy_connection(test_google=True)
    if not proxy_res.get("enabled"):
        print("[5/6] SOCKS5 Proxy layer: OK (disabled / direct mode)")
    elif proxy_res.get("google_reachable"):
        print(
            f"[5/6] SOCKS5 Proxy layer: OK ({proxy_res['proxy_url']} -> "
            f"Gemini HTTP {proxy_res['http_status']} in {proxy_res['google_ms']} ms)"
        )
    elif proxy_res.get("port_open"):
        print(
            f"[5/6] SOCKS5 Proxy layer: WARN ({proxy_res['proxy_url']} port open, "
            f"Gemini unreachable: {proxy_res.get('error')})"
        )
    else:
        print(
            f"[5/6] SOCKS5 Proxy layer: CLIENT_READY ({proxy_res['proxy_url']} transport initialized; "
            f"local proxy port not listening right now: {proxy_res.get('error')})"
        )

    # 6. Voice engine (sounddevice + optional Vosk Russian wake-word model)
    mics = list_input_devices()
    _ = sd.get_portaudio_version()
    if not VOSK_MODEL_DIR.exists():
        print(
            f"[6/6] Voice engine: WARN (optional Vosk wake model not found at {VOSK_MODEL_DIR}; "
            f"Alt+V / cloud / GigaAM STT still work, {len(mics)} mic(s) detected)"
        )
    else:
        t_vosk = time.perf_counter()
        vosk.SetLogLevel(-1)
        model = vosk.Model(to_windows_short_path(VOSK_MODEL_DIR))
        _ = vosk.KaldiRecognizer(model, 16000)
        vosk_ms = round((time.perf_counter() - t_vosk) * 1000, 1)
        print(
            f"[6/6] Voice engine (sounddevice + Vosk): OK "
            f"(model loaded in {vosk_ms} ms, {len(mics)} mic(s) detected)"
        )
    for m in mics[:3]:
        tag = " [default]" if m["is_default"] else ""
        print(f"      - [{m['index']}] {m['name']}{tag}")

    # 7. Browser Bridge & Spicetify WebSocket servers
    start_browser_bridge()
    with socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=1.0):
        pass
    stop_browser_bridge()
    start_spicetify_bridge()
    with socket.create_connection((SPICETIFY_HOST, SPICETIFY_PORT), timeout=1.0):
        pass
    stop_spicetify_bridge()
    print(
        f"[7/8] WebSocket Bridges: OK (ws://{BRIDGE_HOST}:{BRIDGE_PORT} & ws://{SPICETIFY_HOST}:{SPICETIFY_PORT} listening)"
    )

    # 8. Web Control Panel + TTS Speaker runtime
    panel = WebControlPanel()
    panel.start()
    with socket.create_connection((PANEL_HOST, PANEL_PORT), timeout=1.0):
        pass
    panel.stop()
    _ = TarsSpeaker()
    print(f"[8/8] Web Control Panel & TTS Speaker: OK (http://{PANEL_HOST}:{PANEL_PORT} ready)")

    print("=== SELFTEST PASSED ===")
    return 0
