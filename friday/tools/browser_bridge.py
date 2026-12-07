"""Local WebSocket server (127.0.0.1:18765) bridging TARS with the Brave/Chrome extension."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import json
import re
import threading
import time
import uuid
from typing import Any

import uiautomation as auto
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from friday.config import PROJECT_ROOT
from friday.core.prewarm import get_cached, invalidate, set_cached
from friday.core.security import is_allowed_local_host, is_allowed_ws_origin
from friday.core.storage_utils import atomic_write_json
from friday.core.text_utils import extract_url_domain
from friday.core.wait_utils import poll_until, poll_value
from friday.logger import log_event
from friday.tools.windows_manager import (
    _normalize_and_encode_url,
    focus_or_open_app,
    list_open_windows,
    open_url_in_browser,
)

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 18765


class BrowserBridgeServer:
    """Thread-safe local WebSocket bridge for direct browser tab, DOM, and video control."""

    def __init__(self, host: str = BRIDGE_HOST, port: int = BRIDGE_PORT) -> None:
        self.host = host
        self.port = port
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client: ServerConnection | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._started = False
        self._lock = threading.Lock()
        self._stop_event: asyncio.Event | None = None
        self._on_status_change: Any = None

    def set_status_callback(self, callback: Any) -> None:
        self._on_status_change = callback

    @property
    def is_connected(self) -> bool:
        return self._client is not None

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True

        ready = threading.Event()

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._stop_event = asyncio.Event()

            async def _main() -> None:
                try:
                    async with serve(
                        self._handler,
                        self.host,
                        self.port,
                        process_request=self._check_handshake,
                    ):
                        ready.set()
                        assert self._stop_event is not None
                        await self._stop_event.wait()
                except OSError:
                    ready.set()

            try:
                loop.run_until_complete(_main())
            finally:
                loop.close()

        self._thread = threading.Thread(target=_runner, name="tars-browser-bridge", daemon=True)
        self._thread.start()
        ready.wait(timeout=2.0)

    def stop(self) -> None:
        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass

    def _check_handshake(self, connection: ServerConnection, request: Request) -> Response | None:
        host_hdr = request.headers.get("Host", "")
        origin_hdr = request.headers.get("Origin", "")
        if not is_allowed_local_host(host_hdr, self.port) or not is_allowed_ws_origin(
            origin_hdr, allowed_kind="browser_extension"
        ):
            return connection.respond(HTTPStatus.FORBIDDEN, "Forbidden\n")
        return None

    async def _handler(self, websocket: ServerConnection) -> None:
        was_connected = self._client is not None
        self._client = websocket
        if not was_connected and self._on_status_change:
            try:
                self._on_status_change(True)
            except Exception:
                pass
        try:
            async for raw in websocket:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                req_id = msg.get("id")
                if req_id and req_id in self._pending:
                    fut = self._pending.pop(req_id)
                    if not fut.done():
                        fut.set_result(msg)
        except Exception:
            pass
        finally:
            if self._client is websocket:
                self._client = None
                if self._on_status_change:
                    try:
                        self._on_status_change(False)
                    except Exception:
                        pass
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(ConnectionError("Соединение с расширением браузера прервано."))
            self._pending.clear()

    def call(self, cmd: str, params: dict[str, Any] | None = None, timeout: float = 8.0) -> dict[str, Any]:
        if not self._loop or not self._client:
            return {
                "error": (
                    "Расширение Пятница Browser Bridge не подключено к браузеру. "
                    "Открой страницу расширений браузера (chrome://extensions, edge://extensions или brave://extensions), "
                    "включи «Режим разработчика» и загрузи папку "
                    f"{PROJECT_ROOT / 'browser_extension'}."
                )
            }

        async def _send() -> dict[str, Any]:
            if self._client is None:
                raise ConnectionError("Расширение браузера отключено.")
            req_id = uuid.uuid4().hex[:10]
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._pending[req_id] = fut
            await self._client.send(
                json.dumps({"id": req_id, "cmd": cmd, "params": params or {}}, ensure_ascii=False)
            )
            return await asyncio.wait_for(fut, timeout=timeout)

        try:
            future = asyncio.run_coroutine_threadsafe(_send(), self._loop)
            resp = future.result(timeout=timeout + 1.0)
        except Exception as exc:
            return {"error": f"Ошибка связи с расширением браузера: {exc}"}

        if not resp.get("ok"):
            return {"error": str(resp.get("error") or "Неизвестная ошибка расширения.")}
        data = resp.get("data")
        return data if isinstance(data, dict) else {"result": data}


_BRIDGE = BrowserBridgeServer()


def start_browser_bridge(on_status_change: Any = None) -> None:
    """Start the singleton TARS Browser Bridge WebSocket server on 127.0.0.1:18765."""
    if on_status_change is not None:
        _BRIDGE.set_status_callback(on_status_change)
    _BRIDGE.start()


def stop_browser_bridge() -> None:
    """Stop the singleton TARS Browser Bridge server."""
    _BRIDGE.stop()


def is_bridge_connected() -> bool:
    """Return True if the Brave/Chrome extension is currently connected."""
    return _BRIDGE.is_connected


def _parse_ref(element_ref: str, tab_id: int = 0) -> tuple[int, int]:
    clean = str(element_ref or "").strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1].strip()
    if not clean or any(ch in clean for ch in ("/", "[", "]", "@", "=", "(", ")", ">", "#", ".", " ")):
        raise ValueError(element_ref)
    if ":" in clean:
        f_str, d_str = clean.split(":", 1)
        f_num = re.sub(r"[^\d]", "", f_str)
        d_num = re.sub(r"[^\d]", "", d_str)
        if not f_num or not d_num:
            raise ValueError(element_ref)
        f_int = int(f_num)
        if (tab_id > 0 and f_int == tab_id) or f_int > 100000:
            f_int = 0
        return f_int, int(d_num)
    if not clean.isdigit():
        raise ValueError(element_ref)
    return 0, int(clean)


def _call_dom_with_frame_fallback(cmd: str, params: dict[str, Any]) -> dict[str, Any]:
    res = _BRIDGE.call(cmd, params)
    if "error" in res and int(params.get("frame_id") or 0) != 0:
        err_low = str(res.get("error") or "").lower()
        if "no frame with id" in err_low:
            retry_params = {**params, "frame_id": 0}
            return _BRIDGE.call(cmd, retry_params)
    return res


def browser_list_tabs(use_cache: bool = True) -> dict[str, Any]:
    """List all open tabs in Brave/Chrome via the TARS Browser Bridge extension."""
    if use_cache:
        cached = get_cached("browser_tabs", max_age=2.0)
        if isinstance(cached, dict) and "error" not in cached:
            return cached
    res = _BRIDGE.call("list_tabs")
    if isinstance(res, dict) and "error" not in res:
        set_cached("browser_tabs", res)
    return res


def browser_switch_tab(tab_id: int) -> dict[str, Any]:
    """Switch to an already-open tab by its tab_id."""
    invalidate("browser_tabs")
    invalidate("browser_page")
    return _BRIDGE.call("switch_tab", {"tab_id": int(tab_id)})


def browser_close_tab(tab_id: int = 0) -> dict[str, Any]:
    """Close a browser tab by tab_id (defaults to the currently active tab)."""
    target_id = int(tab_id)
    closed_url = ""
    closed_title = ""
    try:
        tabs_res = browser_list_tabs(use_cache=False)
        if isinstance(tabs_res, dict) and "error" in tabs_res:
            if target_id <= 0:
                return tabs_res
        else:
            tabs = tabs_res.get("tabs", []) if isinstance(tabs_res, dict) else []
            if target_id <= 0:
                matched = next((t for t in tabs if t.get("active")), None)
            else:
                matched = next((t for t in tabs if int(t.get("id") or 0) == target_id), None)
            if matched:
                if target_id <= 0 and matched.get("id"):
                    target_id = int(matched["id"])
                closed_url = str(matched.get("url") or "").strip()
                closed_title = str(matched.get("title") or "").strip()
    except Exception:
        pass
    if target_id <= 0:
        return {"error": "Не найдена активная вкладка для закрытия."}
    invalidate("browser_tabs")
    invalidate("browser_page")
    res = _BRIDGE.call("close_tab", {"tab_id": target_id})
    if isinstance(res, dict) and "error" not in res and res.get("status") != "protected" and closed_url:
        try:
            from friday.core.undo import record_undo

            record_undo(
                "browser_close_tab",
                f"закрытие вкладки {closed_title or closed_url}",
                {"url": closed_url, "title": closed_title},
                source="browser_bridge",
            )
        except Exception:
            pass
    return res


def browser_open_url(
    url: str,
    browser_name: str = "",
    force_new_tab: bool = False,
    scan_after: bool = False,
) -> dict[str, Any]:
    """Open URL via Browser Bridge with smart tab reuse (falls back to OS launch if disconnected)."""
    clean_url = _normalize_and_encode_url(url)
    clean_browser = (browser_name or "").strip().lower()
    use_bridged = not clean_browser or clean_browser in {
        "brave",
        "брейв",
        "браузер",
        "browser",
        "chrome",
        "хром",
        "edge",
        "эдж",
        "yandex",
        "яндекс",
        "opera",
        "опера",
        "vivaldi",
        "arc",
    }
    if use_bridged and is_bridge_connected():
        res = _BRIDGE.call(
            "open_tab",
            {
                "url": clean_url,
                "reuse_same_domain": not force_new_tab,
                "force_new_tab": bool(force_new_tab),
                "wait_load": bool(scan_after),
            },
            timeout=10.0 if scan_after else 8.0,
        )
        if isinstance(res, dict) and "error" not in res:
            invalidate("browser_tabs")
            invalidate("browser_page")
            if list_open_windows():
                focus_or_open_app("браузер")
            if scan_after:
                opened_tab_id = int(res.get("tab_id") or 0)
                page = browser_scan_page(tab_id=opened_tab_id, use_cache=False)
                if isinstance(page, dict) and "error" not in page:
                    set_cached("browser_page", page)
                res["page"] = page
            return res
    return open_url_in_browser(url=clean_url, browser=browser_name)


def browser_scan_page(filter_query: str = "", tab_id: int = 0, use_cache: bool = True) -> dict[str, Any]:
    """Read interactive DOM elements and video players across ALL frames (including iframes) in the active tab."""
    if use_cache and not filter_query and tab_id == 0:
        cached = get_cached("browser_page", max_age=2.0)
        if isinstance(cached, dict) and "error" not in cached:
            return cached
    params: dict[str, Any] = {"filter_query": filter_query}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _BRIDGE.call("scan_page", params)
    if isinstance(res, dict) and "error" not in res:
        if int(res.get("total_elements") or 0) <= 10:
            read_params: dict[str, Any] = {"max_chars": 300}
            if tab_id > 0:
                read_params["tab_id"] = int(tab_id)
            txt_res = _BRIDGE.call("read_text", read_params)
            if isinstance(txt_res, dict) and txt_res.get("text"):
                res["page_snippet"] = str(txt_res["text"])[:300]
        if not filter_query and tab_id == 0:
            set_cached("browser_page", res)
    return res


def _poll_browser_page(
    tab_id: int,
    *,
    prev_page: dict[str, Any] | None,
    timeout: float,
    initial_delay: float,
    interval: float = 0.15,
    require_change: bool = False,
) -> dict[str, Any]:
    """Poll active page DOM until elements populate or navigation/DOM change settles."""
    prev_url = str(prev_page.get("url") or "") if isinstance(prev_page, dict) else ""
    prev_count = int(prev_page.get("total_elements") or 0) if isinstance(prev_page, dict) else None

    def _is_ready(page: Any) -> bool:
        if not isinstance(page, dict) or "error" in page:
            return True
        count = int(page.get("total_elements") or 0)
        url = str(page.get("url") or "")
        if require_change and prev_count is not None:
            return (bool(url) and bool(prev_url) and url != prev_url and count >= 5) or (
                count != prev_count and count >= 5
            )
        return count >= 12

    return poll_value(
        lambda: browser_scan_page(tab_id=tab_id, use_cache=False),
        _is_ready,
        timeout=timeout,
        interval=interval,
        initial_delay=initial_delay,
    )


def browser_click(
    element_ref: str,
    physical_click: bool = False,
    scan_after: bool = True,
    wait_after_ms: int = 500,
    tab_id: int = 0,
) -> dict[str, Any]:
    """Click a DOM element by its 'frameId:domId' ref (works inside iframes too!)."""
    try:
        frame_id, dom_id = _parse_ref(element_ref, tab_id=int(tab_id))
    except ValueError:
        return {"error": f"Неверный формат element_ref '{element_ref}'. Ожидается 'frameId:domId', например '0:12'."}

    params: dict[str, Any] = {
        "frame_id": frame_id,
        "dom_id": dom_id,
        "physical_click": bool(physical_click),
    }
    if tab_id > 0:
        params["tab_id"] = int(tab_id)

    prev_page = get_cached("browser_page", max_age=30.0) if scan_after else None
    res = _call_dom_with_frame_fallback("click_dom", params)
    if "error" in res:
        return res

    invalidate("browser_tabs")
    invalidate("browser_page")

    if physical_click and isinstance(res.get("screen_coords"), dict):
        coords = res["screen_coords"]
        x, y = int(coords["x"]), int(coords["y"])
        focus_or_open_app("браузер")
        time.sleep(0.1)
        with auto.UIAutomationInitializerInThread():
            auto.Click(x, y, waitTime=0.05)
        res["physical_clicked"] = [x, y]

    if scan_after:
        budget_s = max(0.20, min(2.0, int(wait_after_ms) / 1000.0))
        res["page"] = _poll_browser_page(
            tab_id,
            prev_page=prev_page,
            timeout=budget_s + 0.35,
            initial_delay=min(0.14, budget_s * 0.4),
            require_change=False,
        )
    return res


def browser_type(
    element_ref: str,
    text: str,
    press_enter: bool = True,
    scan_after: bool = True,
    wait_after_ms: int = 500,
    tab_id: int = 0,
) -> dict[str, Any]:
    """Type clean Russian/English text directly into a web input/textarea by 'frameId:domId'."""
    try:
        frame_id, dom_id = _parse_ref(element_ref, tab_id=int(tab_id))
    except ValueError:
        return {"error": f"Неверный формат element_ref '{element_ref}'."}

    prev_page = get_cached("browser_page", max_age=30.0)

    params: dict[str, Any] = {
        "frame_id": frame_id,
        "dom_id": dom_id,
        "text": text,
        "press_enter": bool(press_enter),
    }
    if tab_id > 0:
        params["tab_id"] = int(tab_id)

    res = _call_dom_with_frame_fallback("type_dom", params)
    if "error" in res:
        return res

    invalidate("browser_tabs")
    invalidate("browser_page")

    if scan_after:
        if press_enter:
            budget_s = max(1.5, min(3.0, int(wait_after_ms) / 1000.0 + 1.0))
            res["page"] = _poll_browser_page(
                tab_id,
                prev_page=prev_page,
                timeout=budget_s,
                initial_delay=0.20,
                interval=0.16,
                require_change=True,
            )
        else:
            budget_s = max(0.10, min(2.0, int(wait_after_ms) / 1000.0))
            res["page"] = _poll_browser_page(
                tab_id,
                prev_page=prev_page,
                timeout=budget_s,
                initial_delay=min(0.10, budget_s),
                interval=0.12,
                require_change=False,
            )
    return res


def browser_read_text(max_chars: int = 3500, tab_id: int = 0) -> dict[str, Any]:
    """Read actual visible text (articles, chat replies, etc.) from the active or specified browser tab."""
    params: dict[str, Any] = {"max_chars": int(max_chars)}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _BRIDGE.call("read_text", params)


def browser_scroll(direction: str = "down", pixels: int = 650, tab_id: int = 0) -> dict[str, Any]:
    """Scroll active browser tab ('down', 'up', 'top', 'bottom', 'to_video')."""
    invalidate("browser_page")
    params: dict[str, Any] = {
        "direction": (direction or "down").strip().lower(),
        "pixels": max(120, min(3000, int(pixels))),
    }
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _BRIDGE.call("scroll_page", params)


def _parse_clock_seconds(raw: str) -> float | None:
    """Parse 'HH:MM:SS', 'MM:SS', or decimal seconds string into float seconds."""
    s = (raw or "").strip()
    if not s:
        return None
    if ":" in s:
        parts = s.split(":")
        if len(parts) in {2, 3} and all(p.isdigit() for p in parts):
            nums = [int(p) for p in parts]
            if len(nums) == 3:
                return float(nums[0] * 3600 + nums[1] * 60 + nums[2])
            return float(nums[0] * 60 + nums[1])
        return None
    try:
        val = float(s)
        return val if val >= 0 else None
    except ValueError:
        return None


def _parse_quality_target(raw: str) -> float:
    """Normalize quality label ('4k', '1080p', 'max') to target resolution height (0.0 = max)."""
    s = (raw or "").strip().lower()
    if not s or re.search(r"^(?:max|макс\w*|лучш\w*|высок\w*|auto|авто)$", s):
        return 0.0
    if re.search(r"(?:4\s*[kк]|uhd|2160)", s):
        return 2160.0
    if re.search(r"(?:2\s*[kк]|qhd|1440)", s):
        return 1440.0
    if re.search(r"(?:full\s*hd|fhd|фул+\s*хд|1080)", s):
        return 1080.0
    if re.search(r"(?:^hd$|720)", s):
        return 720.0
    m = re.search(r"\b(2160|1440|1080|720|480|360|240)\b", s)
    return float(int(m.group(1))) if m else 0.0


def _parse_video_command(action: str, seconds: float | None = None) -> tuple[str, float | None]:
    """Normalize video action string and extract optional timestamp/offset seconds."""
    clean = (action or "toggle").strip().lower()
    sec_out = float(seconds) if seconds is not None else None

    if clean == "quality":
        return "quality", sec_out if sec_out is not None else 0.0

    m = re.fullmatch(r"(seek|forward|backward|speed|quality)[:\s]+(.+)", clean)
    if m:
        act = m.group(1)
        if sec_out is None:
            raw_val = m.group(2).strip().replace(",", ".")
            if act == "speed":
                try:
                    sec_out = float(raw_val)
                except ValueError:
                    sec_out = None
            elif act == "quality":
                sec_out = _parse_quality_target(raw_val)
            else:
                sec_out = _parse_clock_seconds(raw_val)
        return act, sec_out

    direct_sec = _parse_clock_seconds(clean)
    if direct_sec is not None:
        return "seek", sec_out if sec_out is not None else direct_sec

    return clean or "toggle", sec_out


_FS_METHODS_PATH = PROJECT_ROOT / "cache" / "fullscreen_methods.json"


def _extract_domain(url: str) -> str:
    return extract_url_domain(url)


def _load_fullscreen_methods() -> dict[str, str]:
    try:
        if _FS_METHODS_PATH.is_file():
            data = json.loads(_FS_METHODS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _save_fullscreen_method(domain: str, method: str) -> None:
    if not domain or not method:
        return
    try:
        data = _load_fullscreen_methods()
        if data.get(domain) == method:
            return
        data[domain] = method
        atomic_write_json(_FS_METHODS_PATH, data)
    except Exception as exc:
        log_event("WARN", f"save_fullscreen_method: {exc}")


def _verify_video_fullscreen(tab_id: int = 0) -> bool:
    """Probe active player frame state to confirm browser fullscreen is active."""
    probe_params: dict[str, Any] = {"action": "status"}
    if tab_id > 0:
        probe_params["tab_id"] = int(tab_id)
    st = _BRIDGE.call("control_video", probe_params)
    return isinstance(st, dict) and bool(st.get("fullscreen"))


def browser_video(
    action: str,
    tab_id: int = 0,
    seconds: float | None = None,
    preferred_method: str = "",
) -> dict[str, Any]:
    """Control HTML5 video player across frames: play, pause, toggle, seek, forward, backward, speed, fullscreen, exit_fullscreen, status."""
    parsed_action, parsed_seconds = _parse_video_command(action, seconds)
    params: dict[str, Any] = {"action": parsed_action}
    if parsed_seconds is not None and parsed_seconds >= 0:
        params["seconds"] = float(parsed_seconds)
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    if parsed_action == "fullscreen":
        pref = (preferred_method or "").strip().lower()
        if not pref:
            pref = _load_fullscreen_methods().get("__last__", "")
        if pref:
            params["preferred_method"] = pref

    res = _BRIDGE.call("control_video", params)
    if "error" in res:
        return res

    cdp_fs_trig = str(res.get("fullscreen_triggered") or "")
    if parsed_action == "fullscreen" and res.get("fullscreen") and cdp_fs_trig.startswith("cdp_"):
        domain = _extract_domain(str(res.get("frame_href") or ""))
        trig_map = {
            "cdp_user_gesture": "user_gesture",
            "cdp_fullscreen_button": "button",
            "cdp_key_f": "key_f",
            "cdp_double_click": "double_click",
        }
        mapped = trig_map.get(cdp_fs_trig, "")
        if domain and mapped:
            _save_fullscreen_method(domain, mapped)

    # Bypass Chromium User Activation block on Fullscreen/Play with multi-step verification & domain method cache
    if (
        res.get("needs_physical_click")
        or (parsed_action == "fullscreen" and not res.get("fullscreen"))
    ) and isinstance(res.get("screen_coords"), dict):
        coords = res["screen_coords"]
        vx, vy = int(coords["x"]), int(coords["y"])
        btn_coords = res.get("btn_coords")
        play_btn_coords = res.get("play_btn_coords")
        if tab_id > 0:
            _BRIDGE.call("switch_tab", {"tab_id": int(tab_id)})
        focus_or_open_app("браузер")
        time.sleep(0.12)

        if parsed_action == "fullscreen":
            verified = bool(res.get("fullscreen"))
            domain = _extract_domain(str(res.get("frame_href") or ""))
            preferred = (preferred_method or "").strip().lower() or (
                _load_fullscreen_methods().get(domain, "") if domain else ""
            )
            methods = ["button", "key_f", "double_click"]
            if preferred in methods:
                methods.remove(preferred)
                methods.insert(0, preferred)

            with auto.UIAutomationInitializerInThread():
                for method in methods:
                    if verified:
                        break
                    if method == "button":
                        if not isinstance(btn_coords, dict):
                            continue
                        bx, by = int(btn_coords["x"]), int(btn_coords["y"])
                        auto.MoveTo(vx, vy)
                        time.sleep(0.15)
                        auto.Click(bx, by, waitTime=0.05)
                        res["fullscreen_triggered"] = "physical_fullscreen_button"
                    elif method == "key_f":
                        auto.Click(vx, vy, waitTime=0.05)
                        time.sleep(0.08)
                        auto.SendKeys("f", waitTime=0.05)
                        res["fullscreen_triggered"] = "physical_key_f"
                    else:
                        if hasattr(auto, "DoubleClick"):
                            auto.DoubleClick(vx, vy, waitTime=0.05)
                        else:
                            auto.Click(vx, vy, waitTime=0.05)
                            time.sleep(0.06)
                            auto.Click(vx, vy, waitTime=0.05)
                        res["fullscreen_triggered"] = "physical_double_click"

                    verified = bool(
                        poll_until(
                            lambda: _verify_video_fullscreen(tab_id),
                            timeout=0.35,
                            interval=0.06,
                            initial_delay=0.08,
                        )
                    )
                    if verified and domain:
                        _save_fullscreen_method(domain, method)

            res["clicked_coords"] = [vx, vy]
            res["fullscreen"] = verified
            res["fullscreen_verified"] = verified
            if not verified:
                res["warning"] = "Не удалось подтвердить переход плеера в полноэкранный режим."
        elif parsed_action in {"play", "toggle"}:
            target_xy = play_btn_coords if isinstance(play_btn_coords, dict) else coords
            tx, ty = int(target_xy["x"]), int(target_xy["y"])
            with auto.UIAutomationInitializerInThread():
                auto.Click(tx, ty, waitTime=0.05)
            status_params = {"action": "status", **({"tab_id": int(tab_id)} if tab_id > 0 else {})}
            st_after = poll_value(
                lambda: _BRIDGE.call("control_video", status_params),
                lambda st: isinstance(st, dict) and bool(st.get("found")) and not st.get("paused"),
                timeout=0.55,
                interval=0.10,
                initial_delay=0.12,
            )
            if isinstance(st_after, dict) and st_after.get("found"):
                res["paused"] = bool(st_after.get("paused"))
                res["current_time"] = st_after.get("current_time")
                res["duration"] = st_after.get("duration")
                res["has_src"] = bool(st_after.get("has_src"))
                res["verified_playing"] = bool(not res["paused"] and (res["has_src"] or int(st_after.get("ready_state") or 0) >= 2))
            res["play_triggered"] = "physical_click"
            res["clicked_coords"] = [tx, ty]

    # Safety net: restore fullscreen if player accidentally dropped it during a seek
    if (
        parsed_action in {"seek", "forward", "backward"}
        and res.get("was_fullscreen")
        and not res.get("fullscreen")
    ):
        fs_res = browser_video("fullscreen", tab_id=tab_id)
        restored = bool(fs_res.get("fullscreen"))
        res["fullscreen_restored"] = restored
        res["fullscreen"] = restored

    return res


def browser_select_episode(
    season: int = 0,
    episode: int = 0,
    relative: int = 0,
    tab_id: int = 0,
    autoplay: bool = True,
    translation: str = "",
) -> dict[str, Any]:
    """Deterministically switch season/episode/translation in Alloha/Kodik/<select> or iframe URL params."""
    invalidate("browser_page")
    params: dict[str, Any] = {
        "season": int(season),
        "episode": int(episode),
        "relative": int(relative),
        "autoplay": bool(autoplay),
    }
    if (translation or "").strip():
        params["translation"] = translation.strip()
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _BRIDGE.call("select_player_episode", params, timeout=12.0)


def browser_run_selector(
    selector: str,
    action: str = "click",
    text: str = "",
    press_enter: bool = True,
    frame_id: int = 0,
    scan_after: bool = True,
    wait_after_ms: int = 700,
    tab_id: int = 0,
) -> dict[str, Any]:
    """Execute a learned CSS selector directly in browser without a prior DOM scan."""
    prev_page = get_cached("browser_page", max_age=30.0) if scan_after else None
    invalidate("browser_tabs")
    invalidate("browser_page")
    params: dict[str, Any] = {
        "selector": str(selector or "").strip(),
        "action": (action or "click").strip().lower(),
        "text": text,
        "press_enter": bool(press_enter),
        "frame_id": int(frame_id),
    }
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _BRIDGE.call("run_selector", params, timeout=10.0)
    if not isinstance(res, dict) or not res.get("ok"):
        return res if isinstance(res, dict) else {"ok": False, "reason": "bridge_error"}
    if scan_after:
        is_submit = params["action"] == "type" and press_enter
        budget_s = max(1.4, int(wait_after_ms) / 1000.0) if is_submit else max(0.20, min(2.0, int(wait_after_ms) / 1000.0))
        res["page"] = _poll_browser_page(
            tab_id,
            prev_page=prev_page,
            timeout=budget_s,
            initial_delay=0.20 if is_submit else min(0.14, budget_s * 0.4),
            interval=0.15,
            require_change=is_submit,
        )
    return res


def browser_reload_tab(tab_id: int = 0) -> dict[str, Any]:
    """Reload active or specified browser tab via extension."""
    invalidate("browser_page")
    params: dict[str, Any] = {}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _BRIDGE.call("reload_tab", params)


def browser_mute_tab(mute: bool | None = None, tab_id: int = 0) -> dict[str, Any]:
    """Mute, unmute, or toggle mute on the active or specified browser tab."""
    invalidate("browser_tabs")
    params: dict[str, Any] = {}
    if mute is not None:
        params["mute"] = bool(mute)
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _BRIDGE.call("mute_tab", params)


def browser_inspect_player(tab_id: int = 0) -> dict[str, Any]:
    """Read current active tab URL/title + player season, episode, and timestamp."""
    params: dict[str, Any] = {}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    return _BRIDGE.call("inspect_player", params)


def browser_open_video_index(index: int = 1, tab_id: int = 0) -> dict[str, Any]:
    """Open the N-th non-ad video link on the current page (with DOM scan fallback)."""
    idx = max(1, min(30, int(index)))
    params: dict[str, Any] = {"index": idx}
    if tab_id > 0:
        params["tab_id"] = int(tab_id)
    res = _BRIDGE.call("open_video_index", params, timeout=6.0)
    if isinstance(res, dict) and "неизвестная команда" in str(res.get("error") or "").lower():
        page = browser_scan_page(tab_id=tab_id, use_cache=False)
        urls: list[tuple[str, str]] = []
        seen_v: set[str] = set()
        for el in (page.get("elements") or []) if isinstance(page, dict) else []:
            href = str(el.get("href") or el.get("url") or "").strip()
            if not href or "/shorts/" in href or not ("/watch?v=" in href or "/video" in href):
                continue
            vid_k = href.split("&pp=")[0].split("#")[0]
            if vid_k not in seen_v:
                seen_v.add(vid_k)
                urls.append((href, str(el.get("text") or el.get("title") or "").strip()))
        if len(urls) >= idx:
            picked_url, picked_title = urls[idx - 1]
            opened = browser_open_url(picked_url, force_new_tab=False)
            if isinstance(opened, dict) and "error" not in opened:
                return {**opened, "status": "ok", "index": idx, "url": picked_url, "title": picked_title}
    if isinstance(res, dict) and "error" not in res:
        invalidate("browser_tabs")
        invalidate("browser_page")
    return res
