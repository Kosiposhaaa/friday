"""Local WebSocket server (127.0.0.1:18767) bridging Пятница with Spicetify in background."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import json
import os
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from friday.config import PROJECT_ROOT
from friday.core.security import is_allowed_local_host, is_allowed_ws_origin

SPICETIFY_HOST = "127.0.0.1"
SPICETIFY_PORT = 18767
EXTENSION_SOURCE = PROJECT_ROOT / "spicetify_extension" / "friday_bridge.js"


class SpicetifyBridgeServer:
    """Thread-safe local WebSocket bridge for zero-focus background Spotify control via Spicetify."""

    def __init__(self, host: str = SPICETIFY_HOST, port: int = SPICETIFY_PORT) -> None:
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

        self._thread = threading.Thread(target=_runner, name="friday-spicetify-bridge", daemon=True)
        self._thread.start()
        ready.wait(timeout=2.0)

    def stop(self) -> None:
        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        with self._lock:
            self._started = False

    def _check_handshake(self, connection: ServerConnection, request: Request) -> Response | None:
        host_hdr = request.headers.get("Host", "")
        origin_hdr = request.headers.get("Origin", "")
        if not is_allowed_local_host(host_hdr, self.port) or not is_allowed_ws_origin(
            origin_hdr, allowed_kind="spicetify"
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
                    fut.set_exception(ConnectionError("Соединение со Spicetify прервано."))
            self._pending.clear()

    def call(self, cmd: str, params: dict[str, Any] | None = None, timeout: float = 6.0) -> dict[str, Any]:
        if not self._loop or not self._client:
            return {"error": "Мост Spicetify не подключён (проверь, что Spotify запущен и расширение установлено)."}

        async def _send() -> dict[str, Any]:
            if self._client is None:
                raise ConnectionError("Spicetify отключён.")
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
            return {"error": f"Ошибка связи со Spicetify: {exc}"}

        if not resp.get("ok"):
            return {"error": str(resp.get("error") or "Неизвестная ошибка Spicetify.")}
        data = resp.get("data")
        return data if isinstance(data, dict) else {"result": data}


_SPICETIFY_BRIDGE = SpicetifyBridgeServer()


def start_spicetify_bridge(on_status_change: Any = None) -> None:
    """Start the singleton Spicetify WebSocket bridge on 127.0.0.1:18767."""
    if on_status_change is not None:
        _SPICETIFY_BRIDGE.set_status_callback(on_status_change)
    _SPICETIFY_BRIDGE.start()


def stop_spicetify_bridge() -> None:
    """Stop the singleton Spicetify WebSocket bridge."""
    _SPICETIFY_BRIDGE.stop()


def is_spicetify_connected() -> bool:
    """Return True if Spicetify extension is currently connected."""
    return _SPICETIFY_BRIDGE.is_connected


def spicetify_call(cmd: str, params: dict[str, Any] | None = None, timeout: float = 6.0) -> dict[str, Any]:
    """Call an RPC command inside the running Spotify/Spicetify client."""
    return _SPICETIFY_BRIDGE.call(cmd=cmd, params=params, timeout=timeout)


def spicetify_now_playing() -> dict[str, Any]:
    """Return current track, artist, playback status, and volume from Spicetify."""
    res = spicetify_call("now_playing", timeout=3.0)
    if "error" in res:
        return res
    res["source"] = "spicetify"
    return res


def spicetify_play(query: str, add_to_queue: bool = False) -> dict[str, Any]:
    """Search and play track/artist/playlist or add to Spotify queue in background (< 150 ms)."""
    clean = (query or "").strip()
    if not clean:
        return {"error": "Укажи название трека, артиста или плейлиста."}
    return spicetify_call(
        "search_and_play",
        {"query": clean, "add_to_queue": bool(add_to_queue)},
        timeout=8.0,
    )


def spicetify_control(action: str, value: float | int | bool | None = None) -> dict[str, Any]:
    """Control Spotify playback/volume/heart/shuffle cleanly in background via Spicetify."""
    act = (action or "").strip().lower()
    if act in {"play", "pause", "toggle", "next", "prev", "play_liked"}:
        return spicetify_call(act, timeout=4.0)
    if act == "seek":
        return spicetify_call("seek", {"ms": int(value or 0)}, timeout=4.0)
    if act == "set_volume":
        pct = max(0, min(100, int(value if value is not None else 50)))
        return spicetify_call("set_volume", {"percent": pct}, timeout=4.0)
    if act == "like":
        params = {} if value is None else {"state": bool(value)}
        return spicetify_call("like", params, timeout=4.0)
    if act == "shuffle":
        params = {} if value is None else {"state": bool(value)}
        return spicetify_call("shuffle", params, timeout=4.0)
    return {"error": f"Неизвестное действие Spicetify: {action}"}


def _find_spicetify_exe() -> str | None:
    found = shutil.which("spicetify")
    if found and os.path.isfile(found):
        return found
    for env_key, sub in (
        ("LOCALAPPDATA", Path("spicetify/spicetify.exe")),
        ("USERPROFILE", Path("spicetify-cli/spicetify.exe")),
        ("APPDATA", Path("spicetify/spicetify.exe")),
    ):
        base = os.getenv(env_key, "")
        if base:
            cand = Path(base) / sub
            if cand.is_file():
                return str(cand)
    return None


def install_spicetify_extension() -> dict[str, Any]:
    """Copy friday_bridge.js to Spicetify Extensions, enable it, and run safe spicetify apply."""
    if not EXTENSION_SOURCE.is_file():
        return {"ok": False, "error": f"Файл расширения не найден: {EXTENSION_SOURCE}"}

    appdata = os.getenv("APPDATA", "")
    if not appdata:
        return {"ok": False, "error": "Не найдена переменная окружения APPDATA."}

    ext_dir = Path(appdata) / "spicetify" / "Extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    dest = ext_dir / "friday_bridge.js"
    shutil.copy2(EXTENSION_SOURCE, dest)

    exe = _find_spicetify_exe()
    if not exe:
        return {
            "ok": True,
            "copied_to": str(dest),
            "applied": False,
            "warning": "Файл скопирован, но spicetify.exe не найден в PATH — выполни `spicetify config extensions friday_bridge.js && spicetify apply` вручную.",
        }

    cfg_proc = subprocess.run(
        [exe, "config", "extensions", "friday_bridge.js"],
        capture_output=True,
        text=True,
        timeout=15,
        encoding="utf-8",
        errors="replace",
    )
    if cfg_proc.returncode != 0:
        return {
            "ok": False,
            "copied_to": str(dest),
            "stage": "config",
            "returncode": cfg_proc.returncode,
            "stdout": (cfg_proc.stdout or "")[:1000],
            "stderr": (cfg_proc.stderr or "")[:1000],
        }

    apply_proc = subprocess.run(
        [exe, "apply", "--no-restart"],
        capture_output=True,
        text=True,
        timeout=45,
        encoding="utf-8",
        errors="replace",
    )
    if apply_proc.returncode != 0:
        # Fallback if --no-restart flag isn't supported or needs plain apply
        plain_apply = subprocess.run(
            [exe, "apply"],
            capture_output=True,
            text=True,
            timeout=45,
            encoding="utf-8",
            errors="replace",
        )
        return {
            "ok": plain_apply.returncode == 0,
            "copied_to": str(dest),
            "applied": plain_apply.returncode == 0,
            "returncode": plain_apply.returncode,
            "stdout": (plain_apply.stdout or "")[:1500],
            "stderr": (plain_apply.stderr or "")[:1000],
        }

    return {
        "ok": True,
        "copied_to": str(dest),
        "applied": True,
        "returncode": 0,
        "stdout": (apply_proc.stdout or "")[:1500],
        "stderr": (apply_proc.stderr or "")[:1000],
    }
