"""Local obsidian-dark Web Settings, MCP Store & Control Panel for Пятница (http://127.0.0.1:18766)."""

from __future__ import annotations

from collections import deque
import hmac
import html as _html
import importlib.util
import json
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlparse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from friday.config import (
    PROJECT_ROOT,
    get_api_keys,
    get_assistant_name,
    get_groq_api_key,
    get_ui_appearance,
    get_ui_language,
    is_onboarding_done,
    is_openai_compat_configured,
)
from friday.core.capabilities import consume_pending_ui_card
from friday.core.confirm_gate import get_pending_confirmation
from friday.core.latency_inspector import begin_latency_turn, finish_latency_turn
from friday.core.security import (
    is_allowed_local_host,
    is_allowed_panel_origin,
    is_allowed_sec_fetch_site,
)
from friday.i18n import get_locale_pack
from friday.network import build_clean_subprocess_env
from friday.tools.autostart import _resolve_pythonw
from friday.ui.panel_routes import dispatch_get, dispatch_post
from friday.ui.tray import build_friday_ico_bytes
from friday.voice.voiceprint import WebVoiceprintSession

PANEL_HOST = "127.0.0.1"
PANEL_PORT = 18766

_STATIC_DIR: Path = Path(__file__).resolve().parent / "static"
_PANEL_HTML_PATH: Path = _STATIC_DIR / "panel.html"
_FAVICON_ICO_BYTES: bytes | None = None

_JS_BUNDLE_ORDER: tuple[str, ...] = (
    "api.js",
    "i18n.js",
    "nav.js",
    "appearance.js",
    "state.js",
    "live.js",
    "voice.js",
    "brain.js",
    "profile.js",
    "memory.js",
    "telegram.js",
    "apps.js",
    "mcp.js",
    "health.js",
    "plugins.js",
    "onboarding.js",
    "app.js",
)
_JS_BUNDLE_CACHE: tuple[str, bytes] = ("", b"")
_JS_IMPORT_RE = re.compile(r"^\s*import\s+[\s\S]*?from\s+['\"]\.\/[^'\"]+\.js['\"];?\s*$", re.M)
_JS_EXPORT_RE = re.compile(r"^export\s+(?=(?:async\s+)?(?:function|const|let|var|class)\b)", re.M)


class _PanelHTTPServer(ThreadingHTTPServer):
    """Local panel HTTP server with a larger listen backlog for simultaneous static/API startup requests."""

    request_queue_size = 64
    allow_reuse_address = True


def _get_favicon_ico() -> bytes:
    global _FAVICON_ICO_BYTES
    if _FAVICON_ICO_BYTES is None:
        _FAVICON_ICO_BYTES = build_friday_ico_bytes()
    return _FAVICON_ICO_BYTES


_STATIC_MIME_TYPES: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def _load_panel_html() -> str:
    return _PANEL_HTML_PATH.read_text(encoding="utf-8")


def _shade_hex(hex_str: str, delta: int) -> str:
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", (hex_str or "").strip())
    if not m:
        return "#a1a1aa"
    n = int(m.group(1), 16)
    r, g, b = (n >> 16) & 255, (n >> 8) & 255, n & 255
    cr, cg, cb = (max(0, min(255, c + delta)) for c in (r, g, b))
    return f"#{cr:02x}{cg:02x}{cb:02x}"


def _contrast_text_hex(hex_str: str) -> str:
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", (hex_str or "").strip())
    if not m:
        return "#09090b"
    n = int(m.group(1), 16)
    r, g, b = (n >> 16) & 255, (n >> 8) & 255, n & 255
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    return "#09090b" if lum > 154 else "#ffffff"


def _build_initial_appearance_script(csrf_token: str = "") -> str:
    """Build tiny synchronous <script> injected before stylesheets to prevent color flash on load."""
    cfg = get_ui_appearance()
    theme = str(cfg.get("theme") or "obsidian")
    a1 = str(cfg.get("accent") or "#e4e4e7")
    a2 = _shade_hex(a1, -28)
    btn_txt = _contrast_text_hex(a1)
    glass_pct = max(0, min(100, int(cfg.get("glass", 72))))
    blur_px = int(round(8 + (glass_pct / 100.0) * 30))
    card_alpha = f"{0.86 - (glass_pct / 100.0) * 0.42:.2f}"
    side_alpha = f"{0.94 - (glass_pct / 100.0) * 0.30:.2f}"
    win_alpha = f"{0.92 - (glass_pct / 100.0) * 0.44:.2f}"
    glow_pct = max(0, min(100, int(cfg.get("glow", 28))))
    glow_op = f"{glow_pct / 100.0:.2f}"
    cfg_json = json.dumps(cfg, ensure_ascii=False, separators=(",", ":"))
    ui_lang = get_ui_language()
    ui_pack = get_locale_pack(ui_lang).get("ui", {})
    i18n_payload = {"lang_code": ui_lang, **({k: v for k, v in ui_pack.items()} if isinstance(ui_pack, dict) else {})}
    i18n_json = json.dumps(i18n_payload, ensure_ascii=False, separators=(",", ":"))
    token_js = f"window.__FRIDAY_TOKEN__={json.dumps(csrf_token)};" if csrf_token else ""
    return (
        "<script>(function(){"
        f"var r=document.documentElement,c={cfg_json};"
        f"r.lang={json.dumps(ui_lang)};"
        f"r.dataset.theme={json.dumps(theme)};"
        f"r.style.setProperty('--a1',{json.dumps(a1)});"
        f"r.style.setProperty('--a2',{json.dumps(a2)});"
        f"r.style.setProperty('--btn-text',{json.dumps(btn_txt)});"
        f"r.style.setProperty('--glass-blur','{blur_px}px');"
        f"r.style.setProperty('--card-alpha','{card_alpha}');"
        f"r.style.setProperty('--side-alpha','{side_alpha}');"
        f"r.style.setProperty('--win-alpha','{win_alpha}');"
        f"r.style.setProperty('--glow-opacity','{glow_op}');"
        "window.__INITIAL_APPEARANCE__=c;"
        f"window.__INITIAL_I18N__={i18n_json};"
        f"{token_js}"
        "try{localStorage.setItem('friday_appearance_v1',JSON.stringify(c));}catch(e){}"
        "})();</script>"
    )


def _static_version_token() -> str:
    """Return compact mtime token across static CSS/JS files so WebView2 never serves mixed cached modules."""
    newest_ns = 0
    for sub in ("css", "js"):
        d = _STATIC_DIR / sub
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if f.is_file():
                try:
                    newest_ns = max(newest_ns, int(f.stat().st_mtime_ns))
                except OSError:
                    continue
    return str(newest_ns or int(time.time()))


def _build_panel_js_bundle() -> bytes:
    """Concatenate panel ES modules into one self-contained IIFE bundle so startup never fails on partial cache."""
    global _JS_BUNDLE_CACHE
    ver = _static_version_token()
    if _JS_BUNDLE_CACHE[0] == ver and _JS_BUNDLE_CACHE[1]:
        return _JS_BUNDLE_CACHE[1]

    js_dir = _STATIC_DIR / "js"
    known = set(_JS_BUNDLE_ORDER)
    extras = sorted(p.name for p in js_dir.glob("*.js") if p.name not in known) if js_dir.is_dir() else []
    ordered_names = [n for n in _JS_BUNDLE_ORDER[:-1]] + extras + [_JS_BUNDLE_ORDER[-1]]

    parts: list[str] = ["(function(){\n'use strict';\n"]
    for name in ordered_names:
        fpath = js_dir / name
        if not fpath.is_file():
            continue
        src = fpath.read_text(encoding="utf-8")
        src = _JS_IMPORT_RE.sub("", src)
        src = _JS_EXPORT_RE.sub("", src)
        parts.append(f"// --- {name} ---\n{src}\n")
    parts.append("})();\n")
    bundle_bytes = "\n".join(parts).encode("utf-8")
    _JS_BUNDLE_CACHE = (ver, bundle_bytes)
    return bundle_bytes


def _render_panel_html(csrf_token: str = "") -> str:
    """Load panel.html, inject current appearance + i18n + brand name, and bust stale CSS/JS module cache."""
    html = _load_panel_html()
    ui_lang = get_ui_language()
    html = html.replace('<html lang="ru">', f'<html lang="{_html.escape(ui_lang, quote=True)}">', 1)
    asst_name = get_assistant_name()
    if ui_lang != "ru" and asst_name == "Пятница":
        asst_name = "Friday"
    brand_safe = _html.escape(asst_name, quote=True)
    if brand_safe and brand_safe != "Пятница":
        html = html.replace("<title>Пятница</title>", f"<title>{brand_safe}</title>", 1)
        html = html.replace("data-brand-name>Пятница<", f"data-brand-name>{brand_safe}<")
    is_first_run = (
        not is_onboarding_done()
        and not get_api_keys()
        and not get_groq_api_key()
        and not is_openai_compat_configured()
    )
    if is_first_run:
        html = html.replace("<body>", '<body class="ob-first-run">', 1)
    script_tag = _build_initial_appearance_script(csrf_token=csrf_token)
    marker = "<!--__INITIAL_APPEARANCE__-->"
    if marker in html:
        html = html.replace(marker, script_tag, 1)
    else:
        html = html.replace("</head>", f"{script_tag}\n</head>", 1)
    ver = _static_version_token()
    for asset in (
        "/static/css/tokens.css",
        "/static/css/layout.css",
        "/static/css/components.css",
        "/static/css/sections.css",
    ):
        html = html.replace(f'"{asset}"', f'"{asset}?v={ver}"')
    html = html.replace(
        '<script type="module" src="/static/js/app.js"></script>',
        f'<script defer src="/static/js/app.js?bundle=1&v={ver}"></script>',
    )
    html = html.replace('"/static/js/app.js"', f'"/static/js/app.js?bundle=1&v={ver}"')
    return html


_HTML_PAGE: str = _load_panel_html()


class WebControlPanel:
    """Lightweight local HTTP server serving obsidian settings, QR auth, and MCP Store UI."""

    _FEED_STEP_LABELS = {
        "browser:scan_page": "Смотрит страницу",
        "browser:click": "Клик в браузере",
        "browser:type": "Ввод в браузере",
        "browser:video": "Управление видео",
        "browser:play_site_media": "Включает серию на сайте",
        "browser:read_text": "Читает страницу",
        "browser:list_tabs": "Читает список вкладок",
        "browser:switch_tab": "Переключает вкладку",
        "browser:open_url": "Открывает сайт",
        "browser:find_saved": "Ищет в закладках",
        "desktop_ui:list_windows": "Смотрит окна",
        "desktop_ui:focus_or_open": "Открывает окно/программу",
        "desktop_ui:manage_window": "Управляет окном",
        "desktop_ui:scan": "Сканирует UI окна",
        "desktop_ui:click": "Нажимает элемент UI",
        "desktop_ui:type": "Вводит текст",
        "desktop_ui:hotkey": "Нажимает клавиши",
        "desktop_ui:look_at_screen": "Смотрит на экран",
        "media:play_spotify": "Включает трек в Spotify",
        "media:now_playing": "Проверяет текущий трек",
        "media:like": "Ставит лайк треку",
        "media:queue": "Добавляет в очередь",
        "system:pc_status": "Проверяет ПК",
        "system:git_checkpoint": "Создаёт чекпоинт проекта",
        "system:git_checkpoints": "Смотрит чекпоинты проекта",
        "system:git_rollback": "Откатывает проект к чекпоинту",
        "system:undo_last": "Отменяет последнее действие",
        "system:undo_list": "Смотрит историю отката",
        "system:clipper_guard": "Управляет защитой от клиппера",
        "system:fs_search": "Ищет файлы",
        "system:fs_find_open": "Ищет и открывает файл",
        "system:timer": "Ставит таймер",
        "system:powershell": "PowerShell команда",
        "ayugram:unread": "Проверяет Telegram",
        "ayugram:read": "Читает чат Telegram",
        "ayugram:find": "Ищет контакт Telegram",
        "ayugram:draft": "Делает черновик в Telegram",
        "ayugram:send": "Отправляет в Telegram",
        "ayugram:delete": "Удаляет сообщение",
        "fast_briefing": "Собирает сводку",
        "fast_site_media": "Включает сериал",
        "fast_look_at_screen": "Смотрит на экран",
        "fast_read_selection": "Читает выделенный текст",
        "fast_checkpoint": "Создаёт чекпоинт проекта",
        "fast_checkpoint_list": "Смотрит чекпоинты",
        "fast_checkpoint_rollback": "Откатывает чекпоинт",
        "fast_undo": "Отменяет последнее действие",
        "fast_undo_list": "Смотрит историю отката",
        "fast_clipper_guard": "Проверяет защиту от клиппера",
    }

    def __init__(
        self,
        agent: Any = None,
        voice: Any = None,
        speaker: Any = None,
        on_step: Any = None,
        host: str = PANEL_HOST,
        port: int = PANEL_PORT,
        overlay: Any = None,
        on_task_start: Any = None,
        on_task_end: Any = None,
    ) -> None:
        self.agent = agent
        self.voice = voice
        self.speaker = speaker
        self.on_step = on_step
        self.host = host
        self.port = port
        self.overlay = overlay
        self.on_task_start = on_task_start
        self.on_task_end = on_task_end
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._vp_session = WebVoiceprintSession()
        self._feed: deque[dict[str, Any]] = deque(maxlen=250)
        self._feed_lock = threading.Lock()
        self._feed_seq = 0
        self._chat_turn_seq = 0
        self._chat_busy = threading.Event()
        self._chat_send_lock = threading.Lock()
        self._last_web_send: tuple[str, int, float] = ("", 0, 0.0)
        self._voice_state: dict[str, str] = {"state": "idle", "text": ""}
        self._gui_procs: list[subprocess.Popen[Any]] = []
        self._csrf_token: str = secrets.token_urlsafe(24)

    def begin_chat_turn(self) -> int:
        """Reserve a monotonic turn token for the next web command."""
        with self._feed_lock:
            self._chat_turn_seq += 1
            return self._chat_turn_seq

    def cancel_active_turn(self) -> int:
        """Invalidate any in-flight turn and immediately clear busy/thinking UI state."""
        with self._feed_lock:
            self._chat_turn_seq += 1
            self._voice_state = {"state": "idle", "text": ""}
            seq = self._chat_turn_seq
        self._chat_busy.clear()
        return seq

    def set_voice_state(self, state: str, text: str = "") -> None:
        """Update current voice/overlay state displayed inside the chat window."""
        with self._feed_lock:
            self._voice_state = {
                "state": str(state or "idle"),
                "text": str(text or "")[:120],
            }

    def push_event(
        self,
        kind: str,
        text: str,
        *,
        source: str = "system",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append an activity/chat item to the live web feed ring buffer."""
        with self._feed_lock:
            self._feed_seq += 1
            ev: dict[str, Any] = {
                "id": self._feed_seq,
                "ts": time.time(),
                "time": time.strftime("%H:%M:%S"),
                "kind": str(kind or "system"),
                "source": str(source or "system"),
                "text": str(text or ""),
                "meta": dict(meta or {}),
            }
            self._feed.append(ev)
            return ev

    def push_step(
        self,
        name: str,
        step_args: dict[str, Any],
        result: dict[str, Any],
        elapsed_ms: float,
    ) -> dict[str, Any] | None:
        """Record a concise tool execution step for the live feed."""
        if name in {"model_fallback", "key_rotate", "groq_fallback"}:
            return None
        act = str((step_args or {}).get("action") or "").strip().lower()
        label = (
            self._FEED_STEP_LABELS.get(f"{name}:{act}")
            or self._FEED_STEP_LABELS.get(name)
            or f"{name}:{act}" if act else name
        )
        arg_parts: list[str] = []
        for k, v in (step_args or {}).items():
            if k == "action" or v in (None, "", False):
                continue
            sv = str(v).replace("\n", " ").strip()
            if len(sv) > 48:
                sv = sv[:45] + "..."
            arg_parts.append(f"{k}={sv}")
            if len(arg_parts) >= 2:
                break
        ok = "error" not in (result or {})
        meta: dict[str, Any] = {
            "ok": ok,
            "elapsed_ms": round(float(elapsed_ms or 0.0), 1),
            "arg": ", ".join(arg_parts),
        }
        if not ok:
            err_txt = str((result or {}).get("error") or "ошибка")
            meta["arg"] = err_txt[:80]
        return self.push_event("step", label, source="tool", meta=meta)

    def get_feed(self, after: int = 0) -> dict[str, Any]:
        """Return buffered live feed events with id > after."""
        with self._feed_lock:
            events = [ev for ev in self._feed if int(ev.get("id", 0)) > after]
            last_id = self._feed_seq
            if self._voice_state.get("state") == "dialog" and self.voice is not None:
                dialog_until = float(getattr(self.voice, "_dialog_until", 0.0) or 0.0)
                if dialog_until <= 0.0 or time.monotonic() >= dialog_until:
                    self._voice_state = {"state": "idle", "text": ""}
            voice_state = dict(self._voice_state)
        return {
            "ok": True,
            "events": events,
            "last_id": last_id,
            "busy": self._chat_busy.is_set(),
            "voice_state": voice_state,
            "assistant_name": get_assistant_name(),
            "pending_confirm": get_pending_confirmation(),
        }

    def clear_feed(self, reset_agent: bool = False) -> dict[str, Any]:
        """Clear feed buffer and optionally reset active agent conversation."""
        with self._feed_lock:
            self._feed.clear()
        if reset_agent and self.agent is not None:
            try:
                self.agent.reset()
            except Exception:
                pass
        return {"ok": True}

    def _run_web_command(
        self,
        text: str,
        speak: bool = False,
        images: list[tuple[bytes, str]] | None = None,
        turn_seq: int | None = None,
    ) -> None:
        if self.agent is None:
            self.push_event("system", "Агент не подключён.", source="web")
            return
        if turn_seq is None:
            turn_seq = self.begin_chat_turn()
        self._chat_busy.set()
        t0 = time.perf_counter()
        if self.on_task_start:
            try:
                self.on_task_start(text)
            except Exception:
                pass

        def _step(name: str, step_args: dict[str, Any], result: dict[str, Any], elapsed_ms: float) -> None:
            if self.on_step is not None:
                self.on_step(name, step_args, result, elapsed_ms)
            else:
                self.push_step(name, step_args, result, elapsed_ms)

        reply = ""
        is_current_turn = True
        lat_turn_id = begin_latency_turn(source="web", query=text)
        try:
            reply = self.agent.ask(text, on_step=_step, images=images)
        except Exception as exc:
            reply = f"Ошибка: {exc}"
        finally:
            with self._feed_lock:
                is_current_turn = (self._chat_turn_seq == turn_seq)
                if is_current_turn:
                    self._chat_busy.clear()
                    if not (self.voice is not None and getattr(self.voice, "_busy", False)):
                        cur_vs = self._voice_state.get("state")
                        if cur_vs in {"thinking", "acting"}:
                            self._voice_state = {"state": "idle", "text": ""}
            was_cancelled = (not is_current_turn) or bool(getattr(self.agent, "is_cancelled", False))
            finish_latency_turn(
                status="cancelled" if was_cancelled else "ok",
                model=str(getattr(self.agent, "last_used_model", "") or ""),
                turn_id=lat_turn_id,
            )
            if is_current_turn and self.on_task_end:
                try:
                    self.on_task_end(reply, was_cancelled)
                except Exception:
                    pass

        if not is_current_turn or getattr(self.agent, "is_cancelled", False):
            return
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        if (reply or "").strip():
            ev_meta: dict[str, Any] = {"elapsed_ms": elapsed_ms}
            card = consume_pending_ui_card()
            if card:
                ev_meta["card"] = card
            self.push_event("assistant", reply, source="web", meta=ev_meta)
            if speak and self.speaker is not None and self.speaker.enabled:
                self.speaker.speak(reply)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @staticmethod
    def _find_native_gui_exe() -> Path | None:
        for cand in (
            PROJECT_ROOT / "friday-settings.exe",
            PROJECT_ROOT / "desktop_app" / "target" / "release" / "friday-settings.exe",
        ):
            if cand.is_file():
                return cand
        return None

    @staticmethod
    def _has_pywebview() -> bool:
        try:
            return importlib.util.find_spec("webview") is not None
        except Exception:
            return False

    def open_in_browser(self) -> None:
        try:
            import win32con
            import win32gui

            hwnd = (
                win32gui.FindWindow(None, "Пятница")
                or win32gui.FindWindow(None, "Пятница — Настройки")
                or win32gui.FindWindow(None, "Friday")
                or win32gui.FindWindow(None, "Friday — Settings")
            )
            if hwnd:
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                return
        except Exception:
            pass

        launch_url = f"{self.url}/?v={_static_version_token()}"
        self._gui_procs = [p for p in self._gui_procs if p.poll() is None]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        clean_env = build_clean_subprocess_env()
        exe = self._find_native_gui_exe()
        if exe is not None:
            try:
                ico_path = PROJECT_ROOT / "cache" / "friday_icon.ico"
                if not ico_path.is_file() or ico_path.stat().st_size < 100:
                    ico_path.parent.mkdir(parents=True, exist_ok=True)
                    ico_path.write_bytes(_get_favicon_ico())
            except Exception:
                pass
            try:
                proc = subprocess.Popen([str(exe), launch_url], env=clean_env, creationflags=flags)
                self._gui_procs.append(proc)
                return
            except Exception:
                pass

        if self._has_pywebview():
            try:
                py_exe = _resolve_pythonw()
                proc = subprocess.Popen(
                    [str(py_exe), "-m", "friday.ui.desktop_window", launch_url],
                    cwd=str(PROJECT_ROOT),
                    env=clean_env,
                    creationflags=flags,
                )
                self._gui_procs.append(proc)
                return
            except Exception:
                pass

        webbrowser.open(launch_url)

    def close_desktop_clients(self) -> None:
        """Close all open Friday desktop settings windows and terminate GUI client processes."""
        try:
            import win32con
            import win32gui

            def _close_matching_hwnd(hwnd: int, _extra: Any) -> None:
                try:
                    title = win32gui.GetWindowText(hwnd) or ""
                    if title in {"Пятница", "Пятница — Настройки", "Friday", "Friday — Settings"}:
                        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                except Exception:
                    pass

            win32gui.EnumWindows(_close_matching_hwnd, None)
        except Exception:
            pass

        for proc in list(self._gui_procs):
            try:
                if proc.poll() is None:
                    proc.terminate()
            except Exception:
                pass
        self._gui_procs.clear()

        try:
            import psutil

            root_norm = str(PROJECT_ROOT).replace("/", "\\").lower().rstrip("\\")
            for proc in psutil.process_iter(["name", "exe", "cmdline"]):
                try:
                    info = proc.info
                    name = (info.get("name") or "").lower()
                    exe_path = (info.get("exe") or "").replace("/", "\\").lower()
                    cmd = " ".join(info.get("cmdline") or []).replace("/", "\\").lower()
                    if name == "friday-settings.exe" and (not root_norm or root_norm in exe_path):
                        proc.terminate()
                    elif "friday.ui.desktop_window" in cmd and (not root_norm or root_norm in cmd):
                        proc.terminate()
                except Exception:
                    continue
        except Exception:
            pass

    def start(self) -> None:
        if self._server is not None:
            return
        panel = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt: str, *_args: Any) -> None:
                return

            def _safe_write(self, data: bytes) -> None:
                try:
                    self.wfile.write(data)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass

            def _send_json(self, obj: dict[str, Any], code: int = 200) -> None:
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                self.send_header("Pragma", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self._safe_write(raw)

            def _drain_request_body(self, max_bytes: int = 65536) -> None:
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except (TypeError, ValueError):
                    length = 0
                if length <= 0:
                    return
                remaining = min(length, max_bytes)
                try:
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 8192))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                except Exception:
                    pass

            def _reject_403(self, error_msg: str) -> None:
                self._drain_request_body()
                self._send_json({"ok": False, "error": error_msg}, code=403)

            def _check_request_security(self, *, require_csrf_for_browser: bool = False) -> bool:
                expected_port = int(panel._server.server_port if panel._server is not None else panel.port)
                if not is_allowed_local_host(self.headers.get("Host", ""), expected_port):
                    self._reject_403("Forbidden Host header.")
                    return False
                if not is_allowed_panel_origin(self.headers.get("Origin", ""), expected_port):
                    self._reject_403("Forbidden Origin header.")
                    return False
                if not is_allowed_sec_fetch_site(self.headers.get("Sec-Fetch-Site", "")):
                    self._reject_403("Cross-site request blocked.")
                    return False
                if require_csrf_for_browser:
                    supplied_tok = self.headers.get("X-Friday-Token", "")
                    browser_ctx = bool(
                        self.headers.get("Origin")
                        or self.headers.get("Referer")
                        or self.headers.get("Sec-Fetch-Mode")
                        or supplied_tok
                    )
                    if browser_ctx and not hmac.compare_digest(supplied_tok, panel._csrf_token):
                        self._reject_403("Invalid or missing CSRF token.")
                        return False
                return True

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0 or length > 20 * 1024 * 1024:
                    return {}
                raw = self.rfile.read(length)
                return json.loads(raw.decode("utf-8"))

            def do_GET(self) -> None:
                if not self._check_request_security(require_csrf_for_browser=False):
                    return
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)

                if path in {"/", "/index.html"}:
                    try:
                        body = _render_panel_html(csrf_token=panel._csrf_token).encode("utf-8")
                    except Exception:
                        fallback_html = _HTML_PAGE
                        if panel._csrf_token and "</head>" in fallback_html:
                            tok_tag = f"<script>window.__FRIDAY_TOKEN__={json.dumps(panel._csrf_token)};</script>"
                            fallback_html = fallback_html.replace("</head>", f"{tok_tag}</head>", 1)
                        body = fallback_html.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                    self.send_header("Pragma", "no-cache")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("X-Frame-Options", "DENY")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self._safe_write(body)
                    return

                if path == "/favicon.ico":
                    ico = _get_favicon_ico()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/x-icon")
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.send_header("Content-Length", str(len(ico)))
                    self.end_headers()
                    self._safe_write(ico)
                    return

                if path.startswith("/static/"):
                    rel_raw = path[len("/static/") :].lstrip("/")
                    if not rel_raw or "\\" in rel_raw or ".." in Path(rel_raw).parts:
                        self.send_response(404)
                        self.end_headers()
                        return
                    try:
                        static_root = _STATIC_DIR.resolve()
                        target = (static_root / rel_raw).resolve()
                        if not target.is_relative_to(static_root) or not target.is_file():
                            self.send_response(404)
                            self.end_headers()
                            return
                        if rel_raw == "js/app.js" and qs.get("bundle") == ["1"]:
                            data_bytes = _build_panel_js_bundle()
                        else:
                            data_bytes = target.read_bytes()
                            if target.suffix.lower() in {".js", ".mjs"}:
                                ver = _static_version_token()
                                rewritten_js = re.sub(
                                    r"""(from\s+['"])(\./[^'"?]+\.js)(['"])""",
                                    rf"\g<1>\g<2>?v={ver}\g<3>",
                                    data_bytes.decode("utf-8"),
                                )
                                data_bytes = rewritten_js.encode("utf-8")
                    except Exception:
                        self.send_response(404)
                        self.end_headers()
                        return
                    ctype = _STATIC_MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                    self.send_header("Pragma", "no-cache")
                    self.send_header("Content-Length", str(len(data_bytes)))
                    self.end_headers()
                    self._safe_write(data_bytes)
                    return

                try:
                    res = dispatch_get(panel, path, qs)
                except Exception as exc:
                    self._send_json({"ok": False, "error": f"Internal error: {exc}"}, code=500)
                    return
                if res is not None:
                    self._send_json(res)
                    return

                if path.startswith("/api/"):
                    self._send_json({"ok": False, "error": f"Not found: {path}"}, code=404)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                if not self._check_request_security(require_csrf_for_browser=True):
                    return
                path = urlparse(self.path).path

                if path == "/api/webrtc_audio":
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    raw = self.rfile.read(min(length, 262144)) if length > 0 else b""
                    if raw and panel.voice is not None:
                        panel.voice.feed_external_pcm(raw)
                    self._send_json({"ok": True, "bytes": len(raw)})
                    return

                try:
                    data = self._read_json()
                except Exception:
                    data = {}

                try:
                    res = dispatch_post(panel, path, data)
                except Exception as exc:
                    self._send_json({"ok": False, "error": f"Internal error: {exc}"}, code=500)
                    return
                if res is not None:
                    self._send_json(res)
                    return

                if path.startswith("/api/"):
                    self._send_json({"ok": False, "error": f"Not found: {path}"}, code=404)
                    return
                self.send_response(404)
                self.end_headers()

        try:
            self._server = _PanelHTTPServer((self.host, self.port), _Handler)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="tars-web-panel",
                daemon=True,
            )
            self._thread.start()
        except OSError:
            self._server = None

    def stop(self) -> None:
        self.close_desktop_clients()
        srv = self._server
        self._server = None
        if srv is not None:
            t = threading.Thread(target=srv.shutdown, name="panel-http-stop", daemon=True)
            t.start()
            t.join(timeout=0.35)
            try:
                srv.server_close()
            except Exception:
                pass
