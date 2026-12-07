"""Semantic Record & Replay ('Покажи мышкой — я запомню'): captures URLs, apps, UIA element names & hotkeys."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import re
import threading
import time
from typing import Any
from urllib.parse import urlparse

import uiautomation as auto
import win32gui

from friday.config import get_api_key, get_groq_api_key, get_model_name, is_openai_compat_configured
from friday.core.event_bus import (
    TOPIC_MACRO_RECORD_START,
    TOPIC_MACRO_RECORD_STEP,
    TOPIC_MACRO_RECORD_STOP,
    emit,
)
from friday.core.groq_client import groq_chat_completion
from friday.core.openai_compat import openai_compat_chat_completion
from friday.core.routines import _normalize_step, save_user_routine
from friday.network import build_genai_http_options
from friday.tools.browser_bridge import browser_list_tabs, is_bridge_connected
from friday.tools.ui_cache import record_ui_element
from friday.tools.win32_utils import load_win32_dll
from friday.tools.windows_manager import _get_process_name, is_own_window

_USER32 = load_win32_dll("user32")

_PROC_TO_ALIAS: dict[str, str] = {
    "brave.exe": "brave",
    "chrome.exe": "chrome",
    "msedge.exe": "edge",
    "code.exe": "code",
    "discord.exe": "discord",
    "spotify.exe": "spotify",
    "ayugram.exe": "ayugram",
    "telegram.exe": "telegram",
    "obs64.exe": "obs",
    "explorer.exe": "explorer",
    "notepad.exe": "notepad",
    "steam.exe": "steam",
    "windowsterminal.exe": "terminal",
    "powershell.exe": "powershell",
    "figma.exe": "figma",
    "blender.exe": "blender",
    "winword.exe": "word",
    "excel.exe": "excel",
}

_SHELL_CLASSES: set[str] = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "TaskListThumbnailWnd",
}

_IGNORED_UI_NAMES: set[str] = {
    "",
    "desktop",
    "рабочий стол",
    "taskbar",
    "панель задач",
    "running applications",
    "работающие приложения",
    "notification chevron",
    "start",
    "пуск",
    "show desktop",
}

_BROWSER_APPS: set[str] = {"brave", "chrome", "edge", "firefox", "opera", "vivaldi"}
_OWN_HOTKEYS: set[str] = {"alt+v", "alt+x", "alt+f5", "alt+f9"}

_MOD_CTRL_VKS = {0x11, 0xA2, 0xA3}
_MOD_ALT_VKS = {0x12, 0xA4, 0xA5}
_MOD_SHIFT_VKS = {0x10, 0xA0, 0xA1}
_MOD_WIN_VKS = {0x5B, 0x5C}
_ALL_MOD_VKS = _MOD_CTRL_VKS | _MOD_ALT_VKS | _MOD_SHIFT_VKS | _MOD_WIN_VKS

_VK_KEY_NAMES: dict[int, str] = {
    **{code: chr(code).lower() for code in range(0x41, 0x5B)},  # A..Z
    **{code: chr(code) for code in range(0x30, 0x3A)},  # 0..9
    **{0x70 + i: f"f{i + 1}" for i in range(12)},  # F1..F12
    0x08: "backspace",
    0x09: "tab",
    0x0D: "enter",
    0x1B: "esc",
    0x20: "space",
    0x21: "pageup",
    0x22: "pagedown",
    0x23: "end",
    0x24: "home",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x2E: "delete",
}

_VK_LBUTTON = 0x01


def normalize_app_name(proc_name: str) -> str:
    """Normalize Windows process filename (e.g. 'brave.exe') to canonical Friday app alias."""
    clean = (proc_name or "").strip().lower()
    if not clean:
        return ""
    if clean in _PROC_TO_ALIAS:
        return _PROC_TO_ALIAS[clean]
    if clean.endswith(".exe"):
        clean = clean[:-4]
    return clean


def detect_modifier_hotkey(pressed_vks: set[int], newly_pressed_vks: set[int]) -> str | None:
    """Return normalized hotkey combo (e.g. 'ctrl+shift+s') when Ctrl/Alt/Win + key is pressed.

    Shift-only combinations and plain typing keys are ignored so regular text input is never logged.
    """
    has_ctrl = bool(pressed_vks & _MOD_CTRL_VKS)
    has_alt = bool(pressed_vks & _MOD_ALT_VKS)
    has_win = bool(pressed_vks & _MOD_WIN_VKS)
    if not (has_ctrl or has_alt or has_win):
        return None
    has_shift = bool(pressed_vks & _MOD_SHIFT_VKS)

    mods: list[str] = []
    if has_ctrl:
        mods.append("ctrl")
    if has_alt:
        mods.append("alt")
    if has_shift:
        mods.append("shift")
    if has_win:
        mods.append("win")

    for vk in sorted(newly_pressed_vks):
        if vk in _ALL_MOD_VKS:
            continue
        key_name = _VK_KEY_NAMES.get(vk)
        if not key_name:
            continue
        combo = "+".join([*mods, key_name])
        if combo in _OWN_HOTKEYS:
            return None
        return combo
    return None


def _is_http_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return low.startswith("http://") or low.startswith("https://")


def _extract_control_label(ctrl: Any) -> str:
    try:
        name = (ctrl.Name or "").strip().replace("\r", " ").replace("\n", " ")
        if name:
            return name[:100]
    except Exception:
        pass
    try:
        help_t = (ctrl.GetPropertyValue(auto.PropertyId.HelpTextProperty) or "").strip()
        if help_t:
            return help_t.replace("\r", " ").replace("\n", " ")[:100]
    except Exception:
        pass
    try:
        auto_id = (ctrl.AutomationId or "").strip()
        if auto_id and len(auto_id) <= 60 and not auto_id.isdigit():
            return auto_id.replace("\r", " ").replace("\n", " ")
    except Exception:
        pass
    return ""


def _inspect_clicked_ui_control(x: int, y: int) -> dict[str, Any] | None:
    """Resolve clicked screen point to semantic UI Automation name + app alias (no coordinates saved)."""
    try:
        hwnd = win32gui.WindowFromPoint((int(x), int(y)))
        if not hwnd:
            return None
        root_hwnd = win32gui.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT = 2
        if is_own_window(root_hwnd):
            return None
        cls = win32gui.GetClassName(root_hwnd) or ""
        if cls in _SHELL_CLASSES:
            return None
        proc_raw = _get_process_name(root_hwnd)
        app_alias = normalize_app_name(proc_raw)
        win_rect = win32gui.GetWindowRect(root_hwnd)
    except Exception:
        return None

    with auto.UIAutomationInitializerInThread():
        try:
            ctrl = auto.ControlFromPoint(int(x), int(y))
        except Exception:
            ctrl = None
        if ctrl is None:
            return None
        try:
            if bool(ctrl.GetPropertyValue(auto.PropertyId.IsPasswordProperty)):
                return None
        except Exception:
            pass
        try:
            ctrl_type = (ctrl.ControlTypeName or "").strip()
        except Exception:
            ctrl_type = ""
        label = _extract_control_label(ctrl)

    if label.lower() in _IGNORED_UI_NAMES:
        return None

    try:
        record_ui_element(proc_raw, label, int(x), int(y), win_rect)
    except Exception:
        pass

    step: dict[str, Any] = {
        "action": "click_ui",
        "target": label,
    }
    if app_alias:
        step["app"] = app_alias
    if ctrl_type:
        step["control_type"] = ctrl_type
    return step


def _poll_active_browser_url() -> tuple[str, str]:
    """Return (url, title) of the active browser tab if bridge is connected and URL is http(s)."""
    if not is_bridge_connected():
        return "", ""
    try:
        res = browser_list_tabs(use_cache=False)
    except Exception:
        return "", ""
    tabs = res.get("tabs", []) if isinstance(res, dict) else []
    active = next((tb for tb in tabs if tb.get("active")), None)
    if not isinstance(active, dict):
        return "", ""
    url = str(active.get("url") or "").strip()
    title = str(active.get("title") or "").strip()
    if not _is_http_url(url):
        return "", ""
    return url, title


def _is_internal_or_blank_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low:
        return True
    if low.startswith(("chrome://", "brave://", "edge://", "about:", "chrome-extension://")):
        return True
    host = (urlparse(low).netloc or "").split("@")[-1].lower()
    return host in {"127.0.0.1:18766", "localhost:18766"}


def _step_summary(step: dict[str, Any]) -> str:
    act = str(step.get("action") or "")
    tgt = str(step.get("target") or "")
    if act == "open_app":
        return f"Приложение: {tgt}"
    if act == "open_url":
        host = urlparse(tgt).netloc or tgt
        return f"Сайт: {host}"
    if act == "click_ui":
        app_s = f" ({step['app']})" if step.get("app") else ""
        return f"Кнопка: «{tgt[:34]}»{app_s}"
    if act == "browser_click_text":
        return f"Элемент сайта: «{tgt[:34]}»"
    if act == "hotkey":
        return f"Хоткей: {tgt}"
    return f"{act}: {tgt}"


def format_steps_summary_ru(steps: list[dict[str, Any]], max_items: int = 4) -> str:
    """Format recorded macro steps as a concise human-readable Russian preview."""
    parts: list[str] = []
    for st in (steps or [])[:max_items]:
        act = str(st.get("action") or "").strip().lower()
        tgt = str(st.get("target") or "").strip()
        if act == "open_url":
            host = (urlparse(tgt).netloc or tgt).removeprefix("www.")
            parts.append(f"открыть {host}")
        elif act == "open_app":
            parts.append(f"открыть {tgt}")
        elif act in {"click_ui", "browser_click_text"}:
            parts.append(f"нажать «{tgt[:28]}»")
        elif act == "hotkey":
            parts.append(f"нажать {tgt}")
        elif tgt:
            parts.append(f"{act} {tgt[:24]}")
    if len(steps or []) > max_items:
        parts.append(f"и ещё {len(steps) - max_items}")
    return " → ".join(parts)


def _build_natural_triggers(name: str) -> list[str]:
    base = " ".join((name or "").strip().lower().split())
    if not base:
        return []
    out: list[str] = []
    for cand in (base, f"запусти {base}", f"включи {base}"):
        if cand not in out:
            out.append(cand)
    return out


def clean_steps_locally(raw_steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministically clean raw recorded events into semantic, coordinate-free routine steps."""
    if not isinstance(raw_steps, list):
        return []

    filtered: list[dict[str, Any]] = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            continue
        act = str(raw.get("action") or "").strip().lower()
        tgt = str(raw.get("target") or "").strip()
        if not act:
            continue
        if act == "click_ui" and tgt.lower() in _IGNORED_UI_NAMES:
            continue
        if act == "open_url" and (not _is_http_url(tgt) or _is_internal_or_blank_url(tgt)):
            continue
        if act == "hotkey" and tgt.lower() in _OWN_HOTKEYS:
            continue
        # Preserve ts temporarily for transient switch pruning, never emit x/y/rect
        clean_item: dict[str, Any] = {"action": act, "target": tgt}
        if raw.get("app"):
            clean_item["app"] = str(raw["app"]).strip().lower()
        if raw.get("control_type"):
            clean_item["control_type"] = str(raw["control_type"]).strip()
        if raw.get("ts") is not None:
            try:
                clean_item["_ts"] = float(raw["ts"])
            except (TypeError, ValueError):
                pass
        filtered.append(clean_item)

    # Prune transient short window switches (< 0.85s) immediately followed by another app switch
    pruned: list[dict[str, Any]] = []
    n = len(filtered)
    for idx, cur in enumerate(filtered):
        if idx + 1 < n and cur["action"] == "open_app":
            nxt = filtered[idx + 1]
            if nxt["action"] == "open_app":
                ts0 = cur.get("_ts")
                ts1 = nxt.get("_ts")
                if ts0 is not None and ts1 is not None and (ts1 - ts0) < 0.85:
                    continue
                if cur["target"].lower() == nxt["target"].lower():
                    continue
        pruned.append(cur)

    # Prune redundant browser open_app immediately before open_url
    no_redundant_browser: list[dict[str, Any]] = []
    for idx, cur in enumerate(pruned):
        if (
            idx + 1 < len(pruned)
            and cur["action"] == "open_app"
            and cur["target"].lower() in _BROWSER_APPS
            and pruned[idx + 1]["action"] == "open_url"
        ):
            continue
        no_redundant_browser.append(cur)

    # Deduplicate consecutive identical steps and normalize through routines._normalize_step
    final_steps: list[dict[str, Any]] = []
    last_sig: tuple[str, str, str] | None = None
    for item in no_redundant_browser:
        item.pop("_ts", None)
        norm = _normalize_step(item)
        if norm is None:
            continue
        sig = (norm["action"], norm["target"].lower(), str(norm.get("app") or "").lower())
        if sig == last_sig:
            continue
        last_sig = sig
        final_steps.append(norm)
        if len(final_steps) >= 25:
            break

    return final_steps


def _default_macro_name(steps: list[dict[str, Any]], name_hint: str = "") -> str:
    hint = (name_hint or "").strip().lower()
    if hint:
        return hint
    for st in steps:
        act = st["action"]
        tgt = st["target"]
        if act == "open_url":
            host = (urlparse(tgt).netloc or "").removeprefix("www.")
            if host:
                return f"макрос {host.split('.')[0]}"
        if act == "open_app" and tgt:
            return f"макрос {tgt.lower()}"
        if act == "click_ui" and tgt:
            return f"макрос {tgt[:24].lower()}"
    return f"записанный сценарий {time.strftime('%H-%M')}"


def clean_recorded_steps(
    raw_steps: list[dict[str, Any]],
    *,
    name_hint: str = "",
    triggers_csv: str = "",
    use_llm: bool = True,
) -> dict[str, Any]:
    """Clean raw recorded steps deterministically and optionally refine via LLM into a reusable routine."""
    local_clean = clean_steps_locally(raw_steps)
    if not local_clean:
        return {
            "ok": False,
            "error": "Не записано ни одного значимого шага (открытий, URL, UI-кнопок или хоткеев).",
            "steps": [],
        }

    default_name = _default_macro_name(local_clean, name_hint=name_hint)
    explicit_triggers = [t.strip().lower() for t in (triggers_csv or "").split(",") if t.strip()]
    default_triggers = explicit_triggers or _build_natural_triggers(default_name) or [default_name]
    default_reply = "Готово, выполнила."

    had_power = any(s["action"] in {"power", "close_all_apps"} for s in local_clean)

    if use_llm:
        sys_prompt = (
            "You clean a recorded desktop macro into a concise, reliable Friday automation routine. "
            "Merge redundant steps, remove accidental misclicks, keep exact URLs, app names, UIA control names, and hotkeys. "
            "NEVER invent destructive 'power' or 'close_all_apps' actions. "
            "Reply ONLY with strict JSON: "
            '{"name": "<short russian command name>", "triggers": ["<voice phrase 1>", "<voice phrase 2>"], '
            '"reply": "<short russian confirmation>", "steps": [...]}.'
        )
        user_msg = json.dumps(
            {
                "name_hint": name_hint or default_name,
                "recorded_steps": local_clean,
            },
            ensure_ascii=False,
        )
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_msg},
        ]

        raw_ai = ""
        if get_groq_api_key().strip():
            gres = groq_chat_completion(messages=messages, temperature=0.1, max_tokens=900)
            if gres.get("ok"):
                raw_ai = str(gres.get("content") or "").strip()
        if not raw_ai and is_openai_compat_configured():
            ores = openai_compat_chat_completion(messages=messages, temperature=0.1, max_tokens=900, timeout=15.0)
            if ores.get("ok"):
                raw_ai = str(ores.get("content") or "").strip()
        if not raw_ai and get_api_key().strip():
            try:
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=get_api_key().strip(), http_options=build_genai_http_options())
                resp = client.models.generate_content(
                    model=get_model_name() or "gemini-2.5-flash",
                    contents=user_msg,
                    config=types.GenerateContentConfig(
                        system_instruction=sys_prompt,
                        temperature=0.1,
                    ),
                )
                raw_ai = (getattr(resp, "text", None) or "").strip()
            except Exception:
                raw_ai = ""

        if raw_ai:
            cleaned_ai = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_ai, flags=re.IGNORECASE | re.DOTALL).strip()
            try:
                parsed = json.loads(cleaned_ai)
            except Exception:
                m_obj = re.search(r"\{.*\}", cleaned_ai, flags=re.DOTALL)
                try:
                    parsed = json.loads(m_obj.group(0)) if m_obj else None
                except Exception:
                    parsed = None
            if isinstance(parsed, dict) and isinstance(parsed.get("steps"), list):
                ai_steps: list[dict[str, Any]] = []
                for raw_st in parsed["steps"]:
                    norm = _normalize_step(raw_st)
                    if norm is None:
                        continue
                    if not had_power and norm["action"] in {"power", "close_all_apps"}:
                        continue
                    ai_steps.append(norm)
                if ai_steps:
                    ai_name = (name_hint or str(parsed.get("name") or "") or default_name).strip().lower()
                    ai_trigs = explicit_triggers or [
                        str(t).strip().lower()
                        for t in (parsed.get("triggers") or [])
                        if str(t).strip()
                    ] or [ai_name]
                    ai_reply = str(parsed.get("reply") or default_reply).strip() or default_reply
                    return {
                        "ok": True,
                        "name": ai_name,
                        "triggers": ai_trigs,
                        "reply": ai_reply,
                        "steps": ai_steps[:25],
                        "raw_count": len(raw_steps),
                        "clean_count": len(ai_steps[:25]),
                        "source": "ai",
                    }

    return {
        "ok": True,
        "name": default_name,
        "triggers": default_triggers,
        "reply": default_reply,
        "steps": local_clean,
        "raw_count": len(raw_steps),
        "clean_count": len(local_clean),
        "source": "local",
    }


class MacroRecorderService:
    """Background semantic desktop action recorder + cleaner -> reusable Friday preset."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._recording = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._name_hint = ""
        self._triggers_csv = ""
        self._started_at = 0.0
        self._max_duration_sec = 120.0
        self._raw_steps: list[dict[str, Any]] = []

        self._last_hwnd = 0
        self._last_app = ""
        self._last_url = ""
        self._last_url_poll_ts = 0.0
        self._prev_lbutton_down = False
        self._prev_pressed_vks: set[int] = set()

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    def start(
        self,
        *,
        name: str = "",
        triggers_csv: str = "",
        max_duration_sec: float = 120.0,
        source: str = "macro_recorder",
        start_poller: bool = True,
    ) -> dict[str, Any]:
        """Begin semantic recording of apps, browser URLs, UIA controls, and modifier hotkeys."""
        with self._lock:
            if self._recording:
                return {"status": "ok", "ok": True, "already_recording": True, **self.status()}
            self._recording = True
            self._stop_event.clear()
            self._name_hint = (name or "").strip()
            self._triggers_csv = (triggers_csv or "").strip()
            self._started_at = time.time()
            self._max_duration_sec = max(10.0, min(600.0, float(max_duration_sec or 120.0)))
            self._raw_steps.clear()
            self._last_hwnd = 0
            self._last_app = ""
            self._last_url = ""
            self._last_url_poll_ts = 0.0
            self._prev_lbutton_down = False
            self._prev_pressed_vks = set()

            if start_poller:
                self._start_poller_thread()

        st = self.status()
        emit(TOPIC_MACRO_RECORD_START, dict(st), source=source)
        return {"status": "ok", "ok": True, **st}

    def _start_poller_thread(self) -> None:
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="friday-macro-recorder",
            daemon=True,
        )
        self._thread.start()

    def _poll_loop(self) -> None:
        deadline = time.monotonic() + self._max_duration_sec
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            try:
                self._poll_once()
            except Exception:
                pass
            self._stop_event.wait(0.025)

    def _poll_once(self) -> None:
        user32 = _USER32
        now_m = time.monotonic()

        # 1. Active foreground window/app change
        fg = win32gui.GetForegroundWindow()
        if fg and fg != self._last_hwnd and not is_own_window(fg):
            try:
                cls = win32gui.GetClassName(fg) or ""
            except Exception:
                cls = ""
            if cls not in _SHELL_CLASSES:
                self._last_hwnd = fg
                app_alias = normalize_app_name(_get_process_name(fg))
                if app_alias and app_alias != self._last_app:
                    self._last_app = app_alias
                    self.record_step({"action": "open_app", "target": app_alias})

        # 2. Active browser tab URL change (throttled every ~0.7s)
        if (now_m - self._last_url_poll_ts) >= 0.7:
            self._last_url_poll_ts = now_m
            url, _title = _poll_active_browser_url()
            if url and url != self._last_url:
                self._last_url = url
                self.record_step({"action": "open_url", "target": url})

        # 3. Left mouse button rising edge -> inspect UI Automation element under cursor
        l_down = bool(user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)
        if l_down and not self._prev_lbutton_down:
            pt = ctypes.wintypes.POINT()
            if user32.GetCursorPos(ctypes.byref(pt)):
                ui_step = _inspect_clicked_ui_control(int(pt.x), int(pt.y))
                if ui_step is not None:
                    self.record_step(ui_step)
        self._prev_lbutton_down = l_down

        # 4. Modifier hotkey detection (Ctrl/Alt/Win + key; never logs plain typing)
        cur_vks: set[int] = set()
        for vk in (*_ALL_MOD_VKS, *_VK_KEY_NAMES.keys()):
            if user32.GetAsyncKeyState(vk) & 0x8000:
                cur_vks.add(vk)
        newly_pressed = cur_vks - self._prev_pressed_vks
        self._prev_pressed_vks = cur_vks
        if newly_pressed:
            combo = detect_modifier_hotkey(cur_vks, newly_pressed)
            if combo:
                self.record_step({"action": "hotkey", "target": combo})

    def record_step(self, step: dict[str, Any]) -> dict[str, Any] | None:
        """Append one semantic recorded action while recording is active and emit Event Bus step."""
        if not isinstance(step, dict):
            return None
        act = str(step.get("action") or "").strip().lower()
        tgt = str(step.get("target") or "").strip()
        if not act:
            return None

        entry: dict[str, Any] = {
            "action": act,
            "target": tgt,
            "ts": round(time.time(), 3),
        }
        if step.get("app"):
            entry["app"] = str(step["app"]).strip().lower()
        if step.get("control_type"):
            entry["control_type"] = str(step["control_type"]).strip()

        with self._lock:
            if not self._recording:
                return None
            if len(self._raw_steps) >= 120:
                return None
            self._raw_steps.append(entry)
            count = len(self._raw_steps)

        summary = _step_summary(entry)
        emit(
            TOPIC_MACRO_RECORD_STEP,
            {"count": count, "step": dict(entry), "summary": summary},
            source="macro_recorder",
        )
        return dict(entry)

    def stop(
        self,
        *,
        name: str = "",
        triggers_csv: str = "",
        save: bool = True,
        use_llm: bool = True,
        source: str = "macro_recorder",
    ) -> dict[str, Any]:
        """Stop recording, clean raw steps (deterministic + optional LLM), and save routine."""
        with self._lock:
            was_recording = self._recording
            self._recording = False
            self._stop_event.set()
            worker = self._thread
            self._thread = None
            raw_copy = [dict(s) for s in self._raw_steps]
            eff_name_hint = (name or self._name_hint).strip()
            eff_triggers = (triggers_csv or self._triggers_csv).strip()

        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.5)

        if not was_recording and not raw_copy:
            return {"status": "not_recording", "ok": False, "error": "Запись действий сейчас не запущена."}

        cleaned = clean_recorded_steps(
            raw_copy,
            name_hint=eff_name_hint,
            triggers_csv=eff_triggers,
            use_llm=use_llm,
        )
        if not cleaned.get("ok"):
            emit(
                TOPIC_MACRO_RECORD_STOP,
                {"ok": False, "saved": False, "raw_count": len(raw_copy), "clean_count": 0},
                source=source,
            )
            return {**cleaned, "status": "empty", "saved": False}

        saved_ok = False
        save_res: dict[str, Any] = {}
        if save:
            save_res = save_user_routine(
                name=cleaned["name"],
                steps_json=json.dumps(cleaned["steps"], ensure_ascii=False),
                triggers_csv=",".join(cleaned["triggers"]),
                reply=cleaned["reply"],
            )
            saved_ok = save_res.get("status") == "saved"

        preview = format_steps_summary_ru(cleaned["steps"])
        preview_suffix = f" ({preview})" if preview else ""
        out: dict[str, Any] = {
            "status": "ok",
            "ok": True,
            "saved": saved_ok,
            "name": cleaned["name"],
            "triggers": cleaned["triggers"],
            "reply": cleaned["reply"],
            "steps": cleaned["steps"],
            "steps_preview": preview,
            "raw_count": cleaned["raw_count"],
            "clean_count": cleaned["clean_count"],
            "source": cleaned["source"],
            "message": (
                f"Запомнила команду «{cleaned['name']}» ({cleaned['clean_count']} шагов){preview_suffix}."
                if saved_ok
                else f"Очистила {cleaned['clean_count']} шагов сценария «{cleaned['name']}»{preview_suffix}."
            ),
        }
        emit(TOPIC_MACRO_RECORD_STOP, dict(out), source=source)
        return out

    def cancel(self, *, source: str = "macro_recorder") -> dict[str, Any]:
        """Abort active recording without saving."""
        with self._lock:
            was_recording = self._recording
            raw_count = len(self._raw_steps)
            self._recording = False
            self._stop_event.set()
            worker = self._thread
            self._thread = None
            self._raw_steps.clear()

        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.5)

        if was_recording:
            emit(
                TOPIC_MACRO_RECORD_STOP,
                {"ok": True, "canceled": True, "saved": False, "raw_count": raw_count, "clean_count": 0},
                source=source,
            )
        return {
            "status": "ok",
            "ok": True,
            "was_recording": was_recording,
            "discarded": raw_count,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "recording": self._recording,
                "name_hint": self._name_hint,
                "triggers_csv": self._triggers_csv,
                "raw_count": len(self._raw_steps),
                "recent_steps": [_step_summary(s) for s in self._raw_steps[-6:]],
                "elapsed_sec": round(max(0.0, time.time() - self._started_at), 1)
                if (self._recording and self._started_at > 0)
                else 0.0,
            }


_RECORDER_LOCK = threading.Lock()
_RECORDER: MacroRecorderService | None = None


def get_macro_recorder() -> MacroRecorderService:
    global _RECORDER
    with _RECORDER_LOCK:
        if _RECORDER is None:
            _RECORDER = MacroRecorderService()
        return _RECORDER


def start_macro_recording(
    *,
    name: str = "",
    triggers_csv: str = "",
    max_duration_sec: float = 120.0,
    source: str = "macro_recorder",
    start_poller: bool = True,
) -> dict[str, Any]:
    return get_macro_recorder().start(
        name=name,
        triggers_csv=triggers_csv,
        max_duration_sec=max_duration_sec,
        source=source,
        start_poller=start_poller,
    )


def stop_macro_recording(
    *,
    name: str = "",
    triggers_csv: str = "",
    save: bool = True,
    use_llm: bool = True,
    source: str = "macro_recorder",
) -> dict[str, Any]:
    return get_macro_recorder().stop(
        name=name,
        triggers_csv=triggers_csv,
        save=save,
        use_llm=use_llm,
        source=source,
    )


def cancel_macro_recording(*, source: str = "macro_recorder") -> dict[str, Any]:
    return get_macro_recorder().cancel(source=source)


def get_macro_recorder_status() -> dict[str, Any]:
    return get_macro_recorder().status()
