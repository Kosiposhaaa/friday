"""Zero-bloat MCP Hub & 1-click Official Registry Store (registry.modelcontextprotocol.io)."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, suppress
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx2

from friday.config import PROJECT_ROOT, get_projects_dir
from friday.core.storage_utils import atomic_write_json
from friday.network import build_clean_subprocess_env, get_httpx_client_kwargs

MCP_CONFIG_FILE: Path = PROJECT_ROOT / "data" / "mcp_servers.json"
REGISTRY_API_URL = "https://registry.modelcontextprotocol.io/v0/servers"

_DEFAULT_MCP_DIR = str(get_projects_dir())

# Reliable starter catalog merged with live Official Registry search
FEATURED_MCP_SERVERS: list[dict[str, Any]] = [
    {
        "name": "modelcontextprotocol/filesystem",
        "title": "Filesystem (Локальные файлы)",
        "description": f"Чтение, поиск и редактирование файлов в указанной папке (по умолчанию {_DEFAULT_MCP_DIR}).",
        "version": "npm",
        "repo_url": "https://github.com/modelcontextprotocol/servers",
        "install_kind": "npm",
        "identifier": "@modelcontextprotocol/server-filesystem",
        "extra_args": [_DEFAULT_MCP_DIR],
        "transport": "stdio",
        "command_preview": f"npx -y @modelcontextprotocol/server-filesystem {_DEFAULT_MCP_DIR}",
        "env_vars": [],
        "headers": [],
        "featured": True,
    },
    {
        "name": "modelcontextprotocol/fetch",
        "title": "Web Fetch (Загрузка сайтов)",
        "description": "Быстрое скачивание веб-страниц и превращение HTML в чистый Markdown без браузера.",
        "version": "pypi",
        "repo_url": "https://github.com/modelcontextprotocol/servers",
        "install_kind": "pypi",
        "identifier": "mcp-server-fetch",
        "extra_args": [],
        "transport": "stdio",
        "command_preview": "pip/python -m mcp_server_fetch",
        "env_vars": [],
        "headers": [],
        "featured": True,
    },
    {
        "name": "modelcontextprotocol/sequential-thinking",
        "title": "Sequential Thinking",
        "description": "Пошаговый граф рассуждений для сложных задач и архитектуры.",
        "version": "npm",
        "repo_url": "https://github.com/modelcontextprotocol/servers",
        "install_kind": "npm",
        "identifier": "@modelcontextprotocol/server-sequential-thinking",
        "extra_args": [],
        "transport": "stdio",
        "command_preview": "npx -y @modelcontextprotocol/server-sequential-thinking",
        "env_vars": [],
        "headers": [],
        "featured": True,
    },
    {
        "name": "modelcontextprotocol/memory",
        "title": "Knowledge Graph Memory",
        "description": "Локальный граф сущностей и связей в JSON для долговременного контекста.",
        "version": "npm",
        "repo_url": "https://github.com/modelcontextprotocol/servers",
        "install_kind": "npm",
        "identifier": "@modelcontextprotocol/server-memory",
        "extra_args": [],
        "transport": "stdio",
        "command_preview": "npx -y @modelcontextprotocol/server-memory",
        "env_vars": [],
        "headers": [],
        "featured": True,
    },
    {
        "name": "modelcontextprotocol/github",
        "title": "GitHub (Репозитории, PR, Issues)",
        "description": "Работа с репозиториями, коммитами, ветками, issues и pull requests на GitHub.",
        "version": "npm",
        "repo_url": "https://github.com/modelcontextprotocol/servers",
        "install_kind": "npm",
        "identifier": "@modelcontextprotocol/server-github",
        "extra_args": [],
        "transport": "stdio",
        "command_preview": "npx -y @modelcontextprotocol/server-github",
        "env_vars": [
            {
                "name": "GITHUB_PERSONAL_ACCESS_TOKEN",
                "description": "GitHub Personal Access Token (ghp_...)",
                "required": True,
                "secret": True,
            }
        ],
        "headers": [],
        "featured": True,
    },
    {
        "name": "anaisbetts/mcp-youtube",
        "title": "YouTube Субтитры (Пересказ видео)",
        "description": "Мгновенно достаёт транскрипт и субтитры любого YouTube-ролика по ссылке.",
        "version": "npm",
        "repo_url": "https://github.com/anaisbetts/mcp-youtube",
        "install_kind": "npm",
        "identifier": "@anaisbetts/mcp-youtube",
        "extra_args": [],
        "transport": "stdio",
        "command_preview": "npx -y @anaisbetts/mcp-youtube",
        "env_vars": [],
        "headers": [],
        "featured": True,
    },
]


def _slug_id(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip().lower()).strip("-")
    return clean[:48] or f"mcp-{int(time.time())}"


def _find_npx() -> str:
    return shutil.which("npx.cmd") or shutil.which("npx") or "npx.cmd"


def _find_uvx() -> str | None:
    return shutil.which("uvx.exe") or shutil.which("uvx")


def _extract_env_specs(raw_vars: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_vars, list):
        return out
    for v in raw_vars:
        if not isinstance(v, dict) or not v.get("name"):
            continue
        nm = str(v["name"]).strip()
        is_sec = bool(v.get("isSecret")) or any(
            k in nm.lower() for k in ("token", "key", "secret", "pass", "auth")
        )
        out.append(
            {
                "name": nm,
                "description": str(v.get("description") or "").strip()[:180],
                "required": bool(v.get("isRequired", False)),
                "secret": is_sec,
            }
        )
    return out


def _parse_registry_entry(item: dict[str, Any]) -> dict[str, Any] | None:
    srv = item.get("server") if isinstance(item, dict) else None
    if not isinstance(srv, dict) or not srv.get("name"):
        return None
    name = str(srv["name"]).strip()
    title = str(srv.get("title") or "").strip() or name.split("/")[-1]
    desc = str(srv.get("description") or "").strip()
    repo_obj = srv.get("repository") if isinstance(srv.get("repository"), dict) else {}
    repo_url = str(repo_obj.get("url") or srv.get("websiteUrl") or "").strip()
    version = str(srv.get("version") or "").strip()

    install_kind = ""
    identifier = ""
    transport = ""
    url = ""
    command_preview = ""
    env_vars: list[dict[str, Any]] = []
    headers: list[dict[str, Any]] = []
    extra_args: list[str] = []

    packages = srv.get("packages") if isinstance(srv.get("packages"), list) else []
    # Prefer npm, then pypi
    chosen_pkg: dict[str, Any] | None = None
    for reg_pref in ("npm", "pypi"):
        chosen_pkg = next(
            (
                p
                for p in packages
                if isinstance(p, dict)
                and str(p.get("registryType") or "").lower() == reg_pref
                and p.get("identifier")
            ),
            None,
        )
        if chosen_pkg:
            break

    if chosen_pkg:
        reg_type = str(chosen_pkg.get("registryType") or "").lower()
        identifier = str(chosen_pkg["identifier"]).strip()
        install_kind = reg_type
        t_obj = chosen_pkg.get("transport") if isinstance(chosen_pkg.get("transport"), dict) else {}
        transport = str(t_obj.get("type") or "stdio").lower()
        env_vars = _extract_env_specs(chosen_pkg.get("environmentVariables"))
        for pa in chosen_pkg.get("packageArguments") or []:
            if isinstance(pa, dict) and pa.get("value"):
                extra_args.append(str(pa["value"]))
        if reg_type == "npm":
            command_preview = f"npx -y {identifier}" + (f" {' '.join(extra_args)}" if extra_args else "")
        else:
            command_preview = f"pip/python ({identifier})"
    else:
        remotes = srv.get("remotes") if isinstance(srv.get("remotes"), list) else []
        chosen_rem = next(
            (
                r
                for r in remotes
                if isinstance(r, dict)
                and r.get("url")
                and str(r.get("type") or "").lower() in {"streamable-http", "sse"}
            ),
            None,
        )
        if chosen_rem:
            install_kind = "remote"
            transport = str(chosen_rem.get("type") or "streamable-http").lower()
            url = str(chosen_rem["url"]).strip()
            command_preview = url
            headers = _extract_env_specs(chosen_rem.get("headers"))

    if not install_kind:
        return None

    return {
        "name": name,
        "title": title,
        "description": desc,
        "version": version,
        "repo_url": repo_url,
        "install_kind": install_kind,
        "identifier": identifier,
        "extra_args": extra_args,
        "transport": transport,
        "url": url,
        "command_preview": command_preview,
        "env_vars": env_vars,
        "headers": headers,
        "featured": False,
    }


def _resolve_pypi_entrypoint(pkg_name: str, scripts_before: set[str]) -> tuple[str, list[str]]:
    venv_dir = Path(sys.executable).resolve().parent
    scripts_after = {p.name.lower(): p for p in venv_dir.iterdir() if p.is_file()}
    new_exes = [
        p
        for nm, p in scripts_after.items()
        if nm not in scripts_before and nm.endswith(".exe") and not nm.startswith(("pip", "python"))
    ]
    if new_exes:
        return str(new_exes[0]), []

    # Check distribution console_scripts entry points
    try:
        dist = importlib.metadata.distribution(pkg_name)
        for ep in dist.entry_points:
            if ep.group == "console_scripts":
                cand = venv_dir / f"{ep.name}.exe"
                if cand.is_file():
                    return str(cand), []
                if ":" in ep.value:
                    mod = ep.value.split(":", 1)[0].strip()
                    if mod:
                        return sys.executable, ["-m", mod]
    except Exception:
        pass

    mod_guess = pkg_name.strip().replace("-", "_")
    return sys.executable, ["-m", mod_guess]


class McpHubManager:
    """Thread-safe lifecycle & tool execution hub for dynamically installed MCP servers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._stop_event: asyncio.Event | None = None

        self._configs: dict[str, dict[str, Any]] = {}
        self._live: dict[str, dict[str, Any]] = {}
        self._errors: dict[str, str] = {}
        self._health: dict[str, dict[str, Any]] = {}
        self._watchdog_interval_sec: float = 30.0

    def _get_health(self, server_id: str) -> dict[str, Any]:
        """Return mutable per-server health telemetry dictionary."""
        return self._health.setdefault(
            server_id,
            {
                "reconnect_count": 0,
                "consecutive_failures": 0,
                "last_ok_ts": 0.0,
                "last_error_ts": 0.0,
                "next_retry_ts": 0.0,
            },
        )

    def _load_configs(self) -> None:
        MCP_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not MCP_CONFIG_FILE.is_file():
            self._configs = {}
            return
        try:
            raw = json.loads(MCP_CONFIG_FILE.read_text(encoding="utf-8"))
            self._configs = raw if isinstance(raw, dict) else {}
        except Exception:
            self._configs = {}

    def _save_configs(self) -> None:
        atomic_write_json(MCP_CONFIG_FILE, self._configs)

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        self._load_configs()

        ready = threading.Event()

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._stop_event = asyncio.Event()

            async def _main() -> None:
                ready.set()
                await self._connect_enabled_servers()
                watchdog_task = asyncio.create_task(self._watchdog_loop())
                assert self._stop_event is not None
                await self._stop_event.wait()
                watchdog_task.cancel()
                with suppress(asyncio.CancelledError):
                    await watchdog_task
                await self._disconnect_all()

            try:
                loop.run_until_complete(_main())
            finally:
                loop.close()

        self._thread = threading.Thread(target=_runner, name="friday-mcp-hub", daemon=True)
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

    def _run_coro(self, coro: Any, timeout: float = 25.0) -> Any:
        if not self._started or self._loop is None:
            self.start()
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    async def _disconnect_one(self, server_id: str) -> None:
        entry = self._live.pop(server_id, None)
        if entry is None:
            return
        stack: AsyncExitStack | None = entry.get("stack")
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:
                pass

    async def _disconnect_all(self) -> None:
        for sid in list(self._live.keys()):
            await self._disconnect_one(sid)

    async def _watchdog_loop(self) -> None:
        """Periodically attempt exponential-backoff reconnects for disconnected enabled servers."""
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._watchdog_interval_sec)
                break
            except TimeoutError:
                pass
            now = time.time()
            for sid, cfg in list(self._configs.items()):
                if not cfg.get("enabled", True) or sid in self._live:
                    continue
                if now >= float(self._get_health(sid).get("next_retry_ts", 0.0)):
                    try:
                        await self._connect_one(sid, is_reconnect=True)
                    except Exception:
                        continue

    async def _connect_enabled_servers(self) -> None:
        for sid, cfg in list(self._configs.items()):
            if cfg.get("enabled", True):
                try:
                    await self._connect_one(sid)
                except Exception:
                    continue

    async def _connect_one(self, server_id: str, *, is_reconnect: bool = False) -> dict[str, Any]:
        cfg = self._configs.get(server_id)
        if not cfg:
            return {"ok": False, "error": f"MCP-сервер '{server_id}' не найден."}
        await self._disconnect_one(server_id)
        self._errors.pop(server_id, None)

        stack = AsyncExitStack()
        transport = str(cfg.get("transport") or "stdio").lower()
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.sse import sse_client
            from mcp.client.stdio import stdio_client
            from mcp.client.streamable_http import streamable_http_client

            if transport == "stdio":
                cmd = str(cfg.get("command") or "").strip()
                if not cmd:
                    raise ValueError("Не указана command для stdio MCP-сервера.")
                args = [str(a) for a in (cfg.get("args") or [])]
                merged_env = build_clean_subprocess_env()
                for ek, ev in (cfg.get("env") or {}).items():
                    if ev not in (None, ""):
                        merged_env[str(ek)] = str(ev)
                devnull = stack.enter_context(open(os.devnull, "w", encoding="utf-8", errors="ignore"))
                params = StdioServerParameters(command=cmd, args=args, env=merged_env)
                read_s, write_s = await stack.enter_async_context(stdio_client(params, errlog=devnull))
            elif transport in {"streamable-http", "streamable_http", "http"}:
                url = str(cfg.get("url") or "").strip()
                if not url:
                    raise ValueError("Не указан URL для remote MCP-сервера.")
                hdrs = {str(k): str(v) for k, v in (cfg.get("headers") or {}).items() if v}
                http_cli = await stack.enter_async_context(
                    httpx2.AsyncClient(headers=hdrs or None, timeout=20.0, **get_httpx_client_kwargs(url))
                )
                streams = await stack.enter_async_context(
                    streamable_http_client(url, http_client=http_cli)
                )
                read_s, write_s = streams[0], streams[1]
            elif transport == "sse":
                url = str(cfg.get("url") or "").strip()
                if not url:
                    raise ValueError("Не указан URL для SSE MCP-сервера.")
                hdrs = {str(k): str(v) for k, v in (cfg.get("headers") or {}).items() if v}

                def sse_factory(**kw: Any) -> httpx2.AsyncClient:
                    return httpx2.AsyncClient(**{**kw, **get_httpx_client_kwargs(url)})

                streams = await stack.enter_async_context(
                    sse_client(url, headers=hdrs or None, timeout=15.0, httpx_client_factory=sse_factory)
                )
                read_s, write_s = streams[0], streams[1]
            else:
                raise ValueError(f"Неподдерживаемый транспорт MCP: {transport}")

            session = await stack.enter_async_context(ClientSession(read_s, write_s))
            await asyncio.wait_for(session.initialize(), timeout=18.0)
            tools_res = await asyncio.wait_for(session.list_tools(), timeout=12.0)
            tools = []
            for t in getattr(tools_res, "tools", []) or []:
                tools.append(
                    {
                        "name": str(t.name),
                        "description": str(getattr(t, "description", "") or "")[:240],
                        "inputSchema": getattr(t, "inputSchema", None) or {"type": "object", "properties": {}},
                    }
                )
            self._live[server_id] = {"stack": stack, "session": session, "tools": tools}
            h = self._get_health(server_id)
            h["consecutive_failures"] = 0
            h["last_ok_ts"] = time.time()
            h["next_retry_ts"] = 0.0
            if is_reconnect:
                h["reconnect_count"] += 1
            return {"ok": True, "server_id": server_id, "tools": tools}
        except Exception as exc:
            self._errors[server_id] = str(exc)
            h = self._get_health(server_id)
            h["consecutive_failures"] += 1
            now = time.time()
            h["last_error_ts"] = now
            delay = min(300.0, 5.0 * (2 ** (h["consecutive_failures"] - 1)))
            h["next_retry_ts"] = now + delay
            try:
                await stack.aclose()
            except Exception:
                pass
            return {"ok": False, "server_id": server_id, "error": str(exc)}

    def search_registry(self, query: str = "", limit: int = 18) -> dict[str, Any]:
        self._load_configs()
        installed_ids = {
            c.get("identifier") or c.get("url") or sid
            for sid, c in self._configs.items()
        }
        q = (query or "").strip()
        q_low = q.lower()

        items: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        # Curated starter servers first when browsing or matching keyword
        for feat in FEATURED_MCP_SERVERS:
            hay = f"{feat['title']} {feat['name']} {feat['description']} {feat['identifier']}".lower()
            if not q_low or q_low in hay:
                copy_item = dict(feat)
                copy_item["installed"] = feat["identifier"] in installed_ids or _slug_id(feat["name"]) in self._configs
                items.append(copy_item)
                seen_keys.add(feat["identifier"].lower())

        registry_error = ""
        try:
            params: dict[str, Any] = {"limit": min(40, max(limit * 2, 20))}
            if q:
                params["search"] = q
            with httpx2.Client(timeout=12.0, **get_httpx_client_kwargs()) as client:
                resp = client.get(REGISTRY_API_URL, params=params)
                resp.raise_for_status()
                raw_servers = resp.json().get("servers") or []

            for raw_item in raw_servers:
                parsed = _parse_registry_entry(raw_item)
                if not parsed:
                    continue
                dedup_key = (parsed.get("identifier") or parsed.get("url") or parsed["name"]).lower()
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
                parsed["installed"] = (
                    parsed.get("identifier") in installed_ids
                    or parsed.get("url") in installed_ids
                    or _slug_id(parsed["name"]) in self._configs
                )
                items.append(parsed)
                if len(items) >= limit:
                    break
        except Exception as exc:
            registry_error = str(exc)

        return {
            "ok": True,
            "query": q,
            "count": len(items),
            "servers": items[:limit],
            "registry_error": registry_error,
        }

    def install_server(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._load_configs()
        kind = str(payload.get("install_kind") or "custom").strip().lower()
        raw_name = str(payload.get("name") or payload.get("identifier") or payload.get("url") or "").strip()
        title = str(payload.get("title") or "").strip() or (raw_name.split("/")[-1] if raw_name else "custom-mcp")
        sid = _slug_id(str(payload.get("id") or raw_name or title))
        env = {str(k): str(v) for k, v in (payload.get("env") or {}).items() if v not in (None, "")}
        headers = {str(k): str(v) for k, v in (payload.get("headers") or {}).items() if v not in (None, "")}
        extra_raw = payload.get("extra_args")
        if isinstance(extra_raw, str):
            extra_args = (
                [p.strip("\"'") for p in shlex.split(extra_raw, posix=False) if p.strip("\"'")]
                if extra_raw.strip()
                else []
            )
        elif isinstance(extra_raw, list):
            extra_args = [str(a) for a in extra_raw if str(a).strip()]
        else:
            extra_args = []

        cfg: dict[str, Any] = {
            "id": sid,
            "name": raw_name or sid,
            "title": title,
            "description": str(payload.get("description") or "").strip()[:240],
            "repo_url": str(payload.get("repo_url") or "").strip(),
            "enabled": True,
            "env": env,
            "headers": headers,
        }

        if kind == "npm":
            ident = str(payload.get("identifier") or "").strip()
            if not ident:
                return {"ok": False, "error": "Не указан npm-пакет (identifier)."}
            cfg["identifier"] = ident
            cfg["transport"] = "stdio"
            cfg["command"] = _find_npx()
            cfg["args"] = ["-y", ident, *extra_args]
        elif kind == "pypi":
            ident = str(payload.get("identifier") or "").strip()
            if not ident:
                return {"ok": False, "error": "Не указан PyPI-пакет (identifier)."}
            cfg["identifier"] = ident
            cfg["transport"] = "stdio"
            uvx_bin = _find_uvx()
            if uvx_bin:
                cfg["command"] = uvx_bin
                cfg["args"] = [ident, *extra_args]
            else:
                venv_dir = Path(sys.executable).resolve().parent
                pip_exe = venv_dir / "pip.exe"
                before_scripts = {p.name.lower() for p in venv_dir.iterdir() if p.is_file()}
                pip_cmd = [str(pip_exe) if pip_exe.is_file() else sys.executable]
                if not pip_exe.is_file():
                    pip_cmd.extend(["-m", "pip"])
                pip_cmd.extend(["install", ident])
                proc = subprocess.run(
                    pip_cmd,
                    capture_output=True,
                    text=True,
                    timeout=90,
                    encoding="utf-8",
                    errors="replace",
                )
                if proc.returncode != 0:
                    return {
                        "ok": False,
                        "error": f"pip install {ident} завершился с ошибкой: {(proc.stderr or proc.stdout)[:400]}",
                    }
                exe_cmd, base_args = _resolve_pypi_entrypoint(ident, before_scripts)
                cfg["command"] = exe_cmd
                cfg["args"] = [*base_args, *extra_args]
        elif kind == "remote":
            url = str(payload.get("url") or "").strip()
            if not url:
                return {"ok": False, "error": "Не указан URL удалённого MCP-сервера."}
            tr = str(payload.get("transport") or "streamable-http").lower()
            cfg["transport"] = "sse" if tr == "sse" else "streamable-http"
            cfg["url"] = url
            cfg["identifier"] = url
        else:
            # Custom manual stdio or URL
            url = str(payload.get("url") or "").strip()
            cmd_line = str(payload.get("command") or "").strip()
            if url:
                tr = str(payload.get("transport") or "streamable-http").lower()
                cfg["transport"] = "sse" if tr == "sse" else "streamable-http"
                cfg["url"] = url
                cfg["identifier"] = url
            elif cmd_line:
                parts = [p.strip("\"'") for p in shlex.split(cmd_line, posix=False) if p.strip("\"'")]
                raw_args = payload.get("args")
                if isinstance(raw_args, list) and raw_args:
                    cfg["command"] = parts[0]
                    cfg["args"] = [str(a) for a in raw_args]
                else:
                    cfg["command"] = parts[0]
                    cfg["args"] = [*parts[1:], *extra_args]
                if cfg["command"].lower() in {"npx", "npx.cmd"}:
                    cfg["command"] = _find_npx()
                cfg["transport"] = "stdio"
                cfg["identifier"] = raw_name or cmd_line
            else:
                return {"ok": False, "error": "Укажи команду запуска или URL MCP-сервера."}

        self._configs[sid] = cfg
        self._save_configs()

        conn_res = self._run_coro(self._connect_one(sid), timeout=28.0)
        if not conn_res.get("ok"):
            return {
                "ok": False,
                "saved": True,
                "server_id": sid,
                "error": conn_res.get("error") or "Не удалось запустить MCP-сервер (проверь токен/параметры).",
            }
        return {
            "ok": True,
            "server_id": sid,
            "tools": conn_res.get("tools", []),
            "tools_count": len(conn_res.get("tools", [])),
        }

    def uninstall_server(self, server_id: str) -> dict[str, Any]:
        sid = (server_id or "").strip()
        if not sid:
            return {"ok": False, "error": "Не указан id сервера."}
        try:
            self._run_coro(self._disconnect_one(sid), timeout=8.0)
        except Exception:
            pass
        self._load_configs()
        self._configs.pop(sid, None)
        self._errors.pop(sid, None)
        self._health.pop(sid, None)
        self._save_configs()
        return {"ok": True, "removed": sid}

    def toggle_server(self, server_id: str, enabled: bool) -> dict[str, Any]:
        self._load_configs()
        sid = (server_id or "").strip()
        if sid not in self._configs:
            return {"ok": False, "error": f"Сервер '{sid}' не найден."}
        self._configs[sid]["enabled"] = bool(enabled)
        self._save_configs()
        if enabled:
            return self._run_coro(self._connect_one(sid), timeout=25.0)
        self._run_coro(self._disconnect_one(sid), timeout=8.0)
        return {"ok": True, "server_id": sid, "enabled": False}

    def reconnect_server(self, server_id: str) -> dict[str, Any]:
        self._load_configs()
        sid = (server_id or "").strip()
        if sid not in self._configs:
            return {"ok": False, "error": f"Сервер '{sid}' не найден."}
        return self._run_coro(self._connect_one(sid), timeout=25.0)

    def list_installed(self) -> dict[str, Any]:
        self._load_configs()
        servers: list[dict[str, Any]] = []
        connected_count = 0
        for sid, cfg in self._configs.items():
            live = self._live.get(sid)
            is_conn = live is not None
            if is_conn:
                connected_count += 1
            tools = live.get("tools", []) if live else []
            servers.append(
                {
                    "id": sid,
                    "title": cfg.get("title") or sid,
                    "description": cfg.get("description") or "",
                    "transport": cfg.get("transport") or "stdio",
                    "command_preview": cfg.get("url")
                    or f"{cfg.get('command', '')} {' '.join(cfg.get('args') or [])}".strip(),
                    "repo_url": cfg.get("repo_url") or "",
                    "enabled": bool(cfg.get("enabled", True)),
                    "connected": is_conn,
                    "error": self._errors.get(sid, ""),
                    "health": dict(self._get_health(sid)),
                    "tools_count": len(tools),
                    "tools": [{"name": t["name"], "description": t["description"]} for t in tools[:30]],
                }
            )
        return {
            "status": "ok",
            "count": len(servers),
            "connected_count": connected_count,
            "servers": servers,
        }

    def list_tools_for_agent(self, query: str = "") -> dict[str, Any]:
        q = (query or "").strip().lower()
        matches: list[dict[str, Any]] = []
        for sid, live in list(self._live.items()):
            for t in live.get("tools") or []:
                hay = f"{sid} {t['name']} {t.get('description', '')}".lower()
                if not q or q in hay:
                    props = (t.get("inputSchema") or {}).get("properties") or {}
                    req = (t.get("inputSchema") or {}).get("required") or []
                    matches.append(
                        {
                            "target": f"{sid}:{t['name']}",
                            "description": t.get("description", "")[:160],
                            "params": list(props.keys())[:10],
                            "required": list(req),
                        }
                    )
        return {
            "status": "ok",
            "connected_servers": list(self._live.keys()),
            "count": len(matches),
            "tools": matches[:25],
        }

    async def _call_tool_async(self, target: str, args_dict: dict[str, Any]) -> dict[str, Any]:
        clean = (target or "").strip()
        if not clean:
            return {"status": "error", "error": "Укажи target в формате 'server_id:tool_name'."}
        sid = ""
        tname = clean
        if ":" in clean:
            sid, tname = clean.split(":", 1)
            sid = sid.strip()
            tname = tname.strip()

        live_entry = None
        resolved_sid = sid
        if sid:
            live_entry = self._live.get(sid)
            if live_entry is None and sid in self._configs and self._configs[sid].get("enabled", True):
                await self._connect_one(sid, is_reconnect=True)
                live_entry = self._live.get(sid)
            if live_entry is None:
                return {"status": "error", "error": f"MCP-сервер '{sid}' не подключён."}
        else:
            for cand_sid, entry in self._live.items():
                if any(t["name"] == tname for t in entry.get("tools", [])):
                    live_entry = entry
                    resolved_sid = cand_sid
                    break
            if live_entry is None:
                return {"status": "error", "error": f"Инструмент '{tname}' не найден ни в одном подключённом MCP."}

        session: Any = live_entry["session"]
        try:
            res = await asyncio.wait_for(session.call_tool(tname, arguments=args_dict), timeout=20.0)
        except Exception as exc:
            self._errors[resolved_sid] = str(exc)
            h_err = self._get_health(resolved_sid)
            h_err["consecutive_failures"] += 1
            h_err["last_error_ts"] = time.time()
            if resolved_sid in self._configs and self._configs[resolved_sid].get("enabled", True):
                re = await self._connect_one(resolved_sid, is_reconnect=True)
                if re.get("ok") and resolved_sid in self._live:
                    session = self._live[resolved_sid]["session"]
                    res = await asyncio.wait_for(session.call_tool(tname, arguments=args_dict), timeout=20.0)
                else:
                    raise
            else:
                raise
        self._errors.pop(resolved_sid, None)
        h_ok = self._get_health(resolved_sid)
        h_ok["last_ok_ts"] = time.time()
        h_ok["consecutive_failures"] = 0
        h_ok["next_retry_ts"] = 0.0
        texts: list[str] = []
        for block in getattr(res, "content", []) or []:
            txt = getattr(block, "text", None)
            if txt:
                texts.append(str(txt))
            else:
                texts.append(str(block))
        joined = "\n".join(texts).strip()
        if len(joined) > 2600:
            joined = joined[:2580] + "..."
        return {
            "status": "error" if getattr(res, "isError", False) else "ok",
            "target": f"{resolved_sid}:{tname}",
            "output": joined or "(пустой ответ)",
        }

    def call_tool_for_agent(self, target: str, arguments_json: str = "{}") -> dict[str, Any]:
        raw = (arguments_json or "").strip()
        if not raw:
            args_dict: dict[str, Any] = {}
        else:
            try:
                parsed = json.loads(raw)
                args_dict = parsed if isinstance(parsed, dict) else {}
            except Exception as exc:
                return {"status": "error", "error": f"Некорректный JSON в arguments_json: {exc}"}
        try:
            return self._run_coro(self._call_tool_async(target, args_dict), timeout=24.0)
        except Exception as exc:
            return {"status": "error", "error": f"Ошибка вызова MCP '{target}': {exc}"}


_MCP_HUB = McpHubManager()


def start_mcp_hub() -> None:
    _MCP_HUB.start()


def stop_mcp_hub() -> None:
    _MCP_HUB.stop()


def search_mcp_registry(query: str = "", limit: int = 18) -> dict[str, Any]:
    return _MCP_HUB.search_registry(query=query, limit=limit)


def install_mcp_server(payload: dict[str, Any]) -> dict[str, Any]:
    return _MCP_HUB.install_server(payload)


def uninstall_mcp_server(server_id: str) -> dict[str, Any]:
    return _MCP_HUB.uninstall_server(server_id)


def toggle_mcp_server(server_id: str, enabled: bool) -> dict[str, Any]:
    return _MCP_HUB.toggle_server(server_id, enabled)


def reconnect_mcp_server(server_id: str) -> dict[str, Any]:
    return _MCP_HUB.reconnect_server(server_id)


def list_installed_mcp() -> dict[str, Any]:
    return _MCP_HUB.list_installed()


def mcp_list_tools(query: str = "") -> dict[str, Any]:
    return _MCP_HUB.list_tools_for_agent(query=query)


def mcp_call_tool(target: str, arguments_json: str = "{}") -> dict[str, Any]:
    return _MCP_HUB.call_tool_for_agent(target=target, arguments_json=arguments_json)
